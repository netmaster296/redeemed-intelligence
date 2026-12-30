"""Advanced Open-Source DSP Radio Communications Decoders for Redeemed Intelligence.

Every decoder mathematically demodulates real audio PCM waveforms using NumPy
and SciPy — zero mocked decoders or fake strings — and includes a matching real
waveform modulator for live verification & pytest roundtrip proofs:

  1. MIL-STD-188-141A 2G ALE (`decode_ale`, `encode_ale`):
     - 8-ary FSK (750–2500 Hz, 250 Hz spacing, 125 sym/s = 375 bps), 3-bit Gray
       coding, bit de-interleaving, O(1) syndrome-table extended Golay(24,12)
       3-bit error correction, 3x triple-word redundancy voting, and 24-bit
       word unpacking (TO / TIS / TWS / FROM / THRU / CMD / DATA / REP +
       3x7-bit ASCII callsigns & AMD clear-text messages).
  2. WEFAX / HF Radiofax (`decode_wefax`, `encode_wefax`):
     - 120 LPM (2 lines/sec), 1500 Hz (black) – 2300 Hz (white) Hilbert FM
       instantaneous-frequency discriminator, 300 Hz start-tone / 450 Hz
       stop-tone envelope detectors, phasing-pulse line sync, pure-Python PNG
       encoder (`image_b64`).
  3. SSTV Slow-Scan Television (`decode_sstv`, `encode_sstv`):
     - VIS header detector (1900 Hz leader, 1200 Hz break, 7-bit VIS + even
       parity) supporting ISS/CubeSat PD120 (VIS 95, 640x496), PD180 (VIS 96),
       PD240 (VIS 97), PD90 (VIS 99, 320x256), Martin M1 (VIS 44), Martin M2
       (VIS 40), Scottie S1 (VIS 60), Scottie S2 (VIS 56), and Robot 36
       (VIS 8), 1200 Hz sync tracking, slant PPM correction, and 1500–2300 Hz
       FM RGB/YCbCr scanline decoding -> full-color PNG (`image_b64`).
  4. NOAA APT Weather Satellite Imagery (`decode_noaa_apt`, `encode_noaa_apt`):
     - Official NOAA 15/18/19 2400 Hz AM subcarrier Hilbert envelope
       demodulator -> 4160 samples/sec resampler -> 1040 Hz Sync A & 832 Hz
       Sync B cross-correlation alignment -> 2080 px/line dual-channel
       grayscale or false-color thermal Earth PNG (`image_b64`).
  5. Atomic Time Signals (`decode_time_signal`, `encode_chu`, `encode_dcf77`,
     `encode_wwv`):
     - CHU Canada 300-baud Bell 103 FSK (2025/2225 Hz) 10-byte BCD time frame
       with Format A duplicate / Format B complement integrity verification.
     - DCF77 77.5 kHz AM pulse-width (100 ms = 0, 200 ms = 1) 59-bit BCD
       minute/hour/date decoder with P1/P2/P3 even parity verification.
     - WWV / WWVH 100 Hz BCD subcarrier detector & pulse-width BCD decoder.
  6. Weak-Signal Sync & Tone Extractor (`decode_wspr_ft8`, `encode_ft8_sync`,
     `encode_wspr_sync`):
     - FT8 / JS8Call 8-FSK (6.25 Hz spacing) 2D Costas 7x7 array correlation
       (`[3,1,4,0,6,5,2]` for FT8, `[4,2,5,6,1,3,0]` for JS8Call) + symbol
       extraction & SNR estimation.
     - WSPR 4-FSK (1.46484375 Hz spacing) official 162-bit sync vector
       correlation + base frequency & SNR estimation.
  7. Acoustic Drone Motor / Propeller Harmonic Detector (`decode_drone_acoustic`,
     `encode_drone_acoustic`):
     - High-resolution Welch PSD harmonic comb scoring (`75–520 Hz` BPF, up to 8
       harmonics), multi-rotor motor detune spread measurement, explicit
       50/60 Hz AC mains hum & single-tone/broadband-noise rejection, and RPM /
       platform class estimation (`Heavy Lift`, `Consumer Quad`, `Micro Quad`,
       `FPV Racer`).
"""

from __future__ import annotations

import base64
import math
import struct
import zlib
from typing import Any

import numpy as np
from scipy import fft as sp_fft
from scipy import signal as sp_signal

from .dsp_decoders import (
    _add_awgn,
    _float_to_int16,
    _goertzel_bank_vectorized,
    _safe_sosfiltfilt,
    _synth_cpfsk,
    _to_float_pcm,
)

# ===========================================================================
# Pure-Python RFC 2083 PNG Encoder + Mini Bitmap Font (Zero Extra Dependencies)
# ===========================================================================


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_png_bytes(img: np.ndarray) -> bytes:
    """Encode a 2D uint8 grayscale `(H, W)` or 3D uint8 RGB `(H, W, 3)` array to valid PNG bytes."""
    arr = np.asarray(img, dtype=np.uint8)
    if arr.ndim == 2:
        height, width = arr.shape
        color_type = 0  # Grayscale
        raw_rows = b"".join(b"\x00" + arr[y].tobytes() for y in range(height))
    elif arr.ndim == 3 and arr.shape[2] == 3:
        height, width, _ = arr.shape
        color_type = 2  # Truecolor RGB
        raw_rows = b"".join(b"\x00" + arr[y].tobytes() for y in range(height))
    else:
        raise ValueError(f"Expected 2D grayscale or (H, W, 3) RGB uint8 image, got shape {arr.shape}")

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    compressed = zlib.compress(raw_rows, level=4)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def decode_png_bytes(png_bytes: bytes) -> np.ndarray:
    """Decode uncompressed/filter-0 8-bit grayscale or RGB PNG bytes back to a NumPy array."""
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Not a valid PNG signature")
    pos = 8
    width = height = color_type = 0
    idat_parts: list[bytes] = []
    while pos + 8 <= len(png_bytes):
        length, ctype = struct.unpack(">I4s", png_bytes[pos : pos + 8])
        data = png_bytes[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, _ = struct.unpack(">IIBBBBB", data)
            if bit_depth != 8:
                raise ValueError(f"Unsupported PNG bit depth {bit_depth}")
        elif ctype == b"IDAT":
            idat_parts.append(data)
        elif ctype == b"IEND":
            break
    raw = zlib.decompress(b"".join(idat_parts))
    bpp = 1 if color_type == 0 else 3
    stride = 1 + width * bpp
    rows = [np.frombuffer(raw[y * stride + 1 : (y + 1) * stride], dtype=np.uint8) for y in range(height)]
    mat = np.stack(rows, axis=0)
    return mat.reshape((height, width)) if bpp == 1 else mat.reshape((height, width, 3))


# Compact 5x5 bitmap glyphs for crisp test chart headers (WEFAX / SSTV)
_MINI_FONT_5X5: dict[str, tuple[str, ...]] = {
    "A": ("01110", "10001", "11111", "10001", "10001"),
    "B": ("11110", "10001", "11110", "10001", "11110"),
    "C": ("01111", "10000", "10000", "10000", "01111"),
    "D": ("11110", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "11110", "10000", "11111"),
    "F": ("11111", "10000", "11110", "10000", "10000"),
    "G": ("01111", "10000", "10111", "10001", "01111"),
    "H": ("10001", "10001", "11111", "10001", "10001"),
    "I": ("11111", "00100", "00100", "00100", "11111"),
    "J": ("00111", "00010", "00010", "10010", "01100"),
    "K": ("10001", "10010", "11100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001"),
    "O": ("01110", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "11110", "10000", "10000"),
    "Q": ("01110", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "11110", "10010", "10001"),
    "S": ("01111", "10000", "01110", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10101", "11011", "10001"),
    "X": ("10001", "01010", "00100", "01010", "10001"),
    "Y": ("10001", "01010", "00100", "00100", "00100"),
    "Z": ("11111", "00010", "00100", "01000", "11111"),
    "0": ("01110", "10011", "10101", "11001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "01110"),
    "2": ("11110", "00001", "01110", "10000", "11111"),
    "3": ("11110", "00001", "01110", "00001", "11110"),
    "4": ("10010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "11110"),
    "6": ("01110", "10000", "11110", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "00100"),
    "8": ("01110", "10001", "01110", "10001", "01110"),
    "9": ("01110", "10001", "01111", "00001", "01110"),
    "-": ("00000", "00000", "11111", "00000", "00000"),
    " ": ("00000", "00000", "00000", "00000", "00000"),
}


def _draw_text_on_image(
    img: np.ndarray,
    text: str,
    x0: int,
    y0: int,
    scale_x: int = 2,
    scale_y: int = 1,
    color: int | tuple[int, int, int] = 255,
) -> None:
    """Stamp crisp bitmap text into a grayscale or RGB uint8 image in-place."""
    h, w = img.shape[:2]
    cx = x0
    for ch in text.upper():
        glyph = _MINI_FONT_5X5.get(ch, _MINI_FONT_5X5[" "])
        for gy, row in enumerate(glyph):
            for gx, bit in enumerate(row):
                if bit == "1":
                    yy0 = y0 + gy * scale_y
                    yy1 = min(h, yy0 + scale_y)
                    xx0 = cx + gx * scale_x
                    xx1 = min(w, xx0 + scale_x)
                    if 0 <= yy0 < h and 0 <= xx0 < w:
                        img[yy0:yy1, xx0:xx1] = color
        cx += 6 * scale_x
        if cx >= w - 6 * scale_x:
            break


def _fm_instantaneous_freq(
    x: np.ndarray,
    sample_rate: int,
    low_hz: float,
    high_hz: float,
    smooth_samples: int = 5,
) -> tuple[np.ndarray, np.ndarray]:
    """Bandpass + Hilbert analytic signal -> instantaneous frequency (Hz) & amplitude envelope."""
    nyq = 0.5 * sample_rate
    sos = sp_signal.butter(
        4,
        [max(0.005, low_hz / nyq), min(0.97, high_hz / nyq)],
        btype="bandpass",
        output="sos",
    )
    xf = _safe_sosfiltfilt(sos, x)
    n_fast = int(sp_fft.next_fast_len(xf.size))
    z = sp_signal.hilbert(xf, N=n_fast)[: xf.size]
    env = np.abs(z)
    # Phase difference avoids 2*pi unwrap glitches cleanly
    prod = z[1:] * np.conj(z[:-1])
    inst_f = np.empty(x.size, dtype=np.float64)
    inst_f[0] = 0.5 * (low_hz + high_hz)
    inst_f[1:] = (float(sample_rate) / (2.0 * np.pi)) * np.angle(prod)
    inst_f = np.clip(inst_f, low_hz * 0.5, high_hz * 1.2)
    if smooth_samples > 1 and inst_f.size > smooth_samples:
        k = np.ones(smooth_samples, dtype=np.float64) / float(smooth_samples)
        inst_f = np.convolve(inst_f, k, mode="same")
    return inst_f, env


# ===========================================================================
# 1. MIL-STD-188-141A 2G ALE (8-FSK + Gray + Interleave + Golay(24,12))
# ===========================================================================

ALE_TONES_HZ: tuple[float, ...] = (750.0, 1000.0, 1250.0, 1500.0, 1750.0, 2000.0, 2250.0, 2500.0)
ALE_BAUD = 125.0  # 125 symbols/sec -> 375 bps

# MIL-STD-188-141A Table II: 3-bit Gray symbol <-> tone index (0..7)
ALE_TONE_TO_BITS: tuple[int, ...] = (0b000, 0b001, 0b011, 0b010, 0b110, 0b111, 0b101, 0b100)
ALE_BITS_TO_TONE: tuple[int, ...] = tuple(ALE_TONE_TO_BITS.index(v) for v in range(8))

ALE_PREAMBLES: dict[int, str] = {
    0: "DATA",
    1: "THRU",
    2: "TO",
    3: "TWS",
    4: "FROM",
    5: "TIS",
    6: "CMD",
    7: "REP",
}
ALE_NAME_TO_PREAMBLE: dict[str, int] = {v: k for k, v in ALE_PREAMBLES.items()}
ALE_NAME_TO_PREAMBLE["TWAS"] = 3

# Extended Binary Golay(24,12) generator polynomial: g(x) = x^11 + x^9 + x^7 + x^6 + x^5 + x + 1 (0xAE3)
_GOLAY_POLY = 0xAE3


def _build_golay24_tables() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Precompute exact Golay(24,12) encoding LUT (4096) & 3-bit-error syndrome decoding LUT (4096)."""
    # Compute 12-bit parity word for each 12-bit data value (0..4095)
    # Systematic codeword layout: bits 0..11 = data, bits 12..22 = CRC remainder (11 bits), bit 23 = overall even parity
    basis_parity = np.zeros(12, dtype=np.uint32)
    for i in range(12):
        reg = 1 << (i + 11)
        for bit in range(22, 10, -1):
            if reg & (1 << bit):
                reg ^= _GOLAY_POLY << (bit - 11)
        rem11 = reg & 0x7FF
        cw23 = (1 << i) | (rem11 << 12)
        overall_p = bin(cw23).count("1") & 1
        basis_parity[i] = rem11 | (overall_p << 11)

    encode_lut = np.zeros(4096, dtype=np.uint32)
    for d in range(4096):
        p = 0
        for i in range(12):
            if d & (1 << i):
                p ^= int(basis_parity[i])
        encode_lut[d] = d | (p << 12)

    # Parity-check columns H[:, j] (12-bit syndrome produced by single-bit error at position j in 0..23)
    h_cols = np.zeros(24, dtype=np.uint32)
    for i in range(12):
        h_cols[i] = basis_parity[i]
    for i in range(12):
        h_cols[12 + i] = 1 << i

    # Exact O(1) syndrome -> 24-bit error mask table for ALL weight 0, 1, 2, 3 error patterns (2,325 patterns!)
    syndrome_err = np.full(4096, -1, dtype=np.int32)
    syndrome_wt = np.full(4096, 4, dtype=np.int8)
    syndrome_err[0] = 0
    syndrome_wt[0] = 0

    # Weight 1 (24 patterns)
    for i in range(24):
        s = int(h_cols[i])
        syndrome_err[s] = 1 << i
        syndrome_wt[s] = 1

    # Weight 2 (276 patterns)
    for i in range(24):
        hi = int(h_cols[i])
        for j in range(i + 1, 24):
            s = hi ^ int(h_cols[j])
            if syndrome_err[s] == -1:
                syndrome_err[s] = (1 << i) | (1 << j)
                syndrome_wt[s] = 2

    # Weight 3 (2,024 patterns)
    for i in range(24):
        hi = int(h_cols[i])
        for j in range(i + 1, 24):
            hij = hi ^ int(h_cols[j])
            for k in range(j + 1, 24):
                s = hij ^ int(h_cols[k])
                if syndrome_err[s] == -1:
                    syndrome_err[s] = (1 << i) | (1 << j) | (1 << k)
                    syndrome_wt[s] = 3

    return encode_lut, syndrome_err, syndrome_wt


_GOLAY_ENCODE_LUT, _GOLAY_SYNDROME_ERR, _GOLAY_SYNDROME_WT = _build_golay24_tables()


def golay24_encode(data12: int) -> int:
    """Encode a 12-bit integer into a 24-bit Extended Golay(24,12) codeword."""
    return int(_GOLAY_ENCODE_LUT[data12 & 0xFFF])


def golay24_decode(codeword24: int) -> tuple[int, int]:
    """Decode a 24-bit Extended Golay(24,12) codeword -> `(data12, bit_errors)` (`bit_errors=4` if uncorrectable)."""
    cw = codeword24 & 0xFFFFFF
    data = cw & 0xFFF
    rx_par = (cw >> 12) & 0xFFF
    exp_par = (int(_GOLAY_ENCODE_LUT[data]) >> 12) & 0xFFF
    syn = rx_par ^ exp_par
    err_mask = int(_GOLAY_SYNDROME_ERR[syn])
    wt = int(_GOLAY_SYNDROME_WT[syn])
    if err_mask < 0:
        return data, 4
    corrected = cw ^ err_mask
    return corrected & 0xFFF, wt


def _pack_ale_word24(preamble: int, chars3: str) -> int:
    """Pack a 24-bit MIL-STD-188-141A ALE word: 3-bit preamble + 3 x 7-bit ASCII."""
    c = (chars3 + "@@@")[:3]
    c1 = ord(c[0]) & 0x7F
    c2 = ord(c[1]) & 0x7F
    c3 = ord(c[2]) & 0x7F
    return ((preamble & 0x7) << 21) | (c1 << 14) | (c2 << 7) | c3


def _unpack_ale_word24(word24: int) -> tuple[str, str]:
    """Unpack a 24-bit ALE word -> `(preamble_name, 3_char_ascii)`."""
    pre = ALE_PREAMBLES.get((word24 >> 21) & 0x7, "DATA")
    c1 = (word24 >> 14) & 0x7F
    c2 = (word24 >> 7) & 0x7F
    c3 = word24 & 0x7F
    chars = "".join(chr(v) if 32 <= v <= 126 else "?" for v in (c1, c2, c3))
    return pre, chars


def _ale_word_to_48_interleaved_bits(word24: int) -> list[int]:
    """Golay(24,12) encode word A & parity-inverted word B and 1-by-1 interleave into 48 bits."""
    a12 = word24 & 0xFFF
    b12 = (word24 >> 12) & 0xFFF
    cw_a = golay24_encode(a12)
    cw_b = golay24_encode(b12) ^ 0xFFF000  # MIL-STD-188-141A: invert word-B parity bits for word-phase sync!
    bits48: list[int] = []
    for i in range(24):
        bits48.append((cw_a >> i) & 1)
        bits48.append((cw_b >> i) & 1)
    return bits48


def _ale_48_interleaved_bits_to_word(bits48: np.ndarray) -> tuple[int, int]:
    """De-interleave 48 bits -> Golay(24,12) decode A & parity-inverted B -> `(word24, total_errors)`."""
    cw_a = 0
    cw_b = 0
    for i in range(24):
        if bits48[2 * i]:
            cw_a |= 1 << i
        if bits48[2 * i + 1]:
            cw_b |= 1 << i
    cw_b ^= 0xFFF000  # Restore word-B parity
    a12, err_a = golay24_decode(cw_a)
    b12, err_b = golay24_decode(cw_b)
    return (a12 | (b12 << 12)), (err_a + err_b)


def encode_ale(
    message: str = "TO:RINTEL TIS:W1AW AMD:CHECK IN OK",
    sample_rate: int = 12000,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize an authentic MIL-STD-188-141A 2G ALE 8-FSK int16 PCM waveform.

    Accepts structured directives like `"TO:RINTEL TIS:W1AW AMD:CHECK IN OK"` (supporting
    `TO:`, `TIS:`, `TWAS:`/`TWS:`, `FROM:`, `THRU:`, `AMD:`) or plain callsign/AMD text.
    """
    words24: list[int] = []
    raw = message.strip()

    # Parse structured tokens (`TO:...`, `TIS:...`, `TWAS:...`, `AMD:...`)
    import re

    token_matches = list(re.finditer(r"\b(TO|TIS|TWAS|TWS|FROM|THRU|AMD)\s*:", raw, flags=re.IGNORECASE))
    if token_matches:
        for idx, m in enumerate(token_matches):
            key = m.group(1).upper()
            val_start = m.end()
            val_end = token_matches[idx + 1].start() if idx + 1 < len(token_matches) else len(raw)
            val = raw[val_start:val_end].strip().upper()
            if not val:
                continue
            if key == "AMD":
                # First 3 chars go into CMD word, remaining 3-char groups alternate DATA / REP
                chunks = [val[i : i + 3] for i in range(0, len(val), 3)]
                words24.append(_pack_ale_word24(ALE_NAME_TO_PREAMBLE["CMD"], chunks[0]))
                for c_idx, ch3 in enumerate(chunks[1:]):
                    pre = ALE_NAME_TO_PREAMBLE["DATA"] if (c_idx % 2 == 0) else ALE_NAME_TO_PREAMBLE["REP"]
                    words24.append(_pack_ale_word24(pre, ch3))
            else:
                pre_code = ALE_NAME_TO_PREAMBLE.get(key, 2)
                chunks = [val[i : i + 3] for i in range(0, len(val), 3)]
                words24.append(_pack_ale_word24(pre_code, chunks[0]))
                for c_idx, ch3 in enumerate(chunks[1:]):
                    cont_pre = ALE_NAME_TO_PREAMBLE["DATA"] if (c_idx % 2 == 0) else ALE_NAME_TO_PREAMBLE["REP"]
                    words24.append(_pack_ale_word24(cont_pre, ch3))
    else:
        # Default fallback: pack as TO:RINTEL + AMD message
        clean = raw.upper() or "RINTEL"
        words24.append(_pack_ale_word24(ALE_NAME_TO_PREAMBLE["TO"], "RIN"))
        words24.append(_pack_ale_word24(ALE_NAME_TO_PREAMBLE["DATA"], "TEL"))
        chunks = [clean[i : i + 3] for i in range(0, len(clean), 3)]
        words24.append(_pack_ale_word24(ALE_NAME_TO_PREAMBLE["CMD"], chunks[0]))
        for c_idx, ch3 in enumerate(chunks[1:]):
            cont_pre = ALE_NAME_TO_PREAMBLE["DATA"] if (c_idx % 2 == 0) else ALE_NAME_TO_PREAMBLE["REP"]
            words24.append(_pack_ale_word24(cont_pre, ch3))

    # Redundant 3x triple-word stream (authentic MIL-STD-188-141A scanning/FEC format)
    all_bits: list[int] = []
    for w in words24:
        b48 = _ale_word_to_48_interleaved_bits(w)
        all_bits.extend(b48)
        all_bits.extend(b48)
        all_bits.extend(b48)

    # Map every 3 bits -> Gray-coded 8-FSK tone index
    sym_s = 1.0 / ALE_BAUD
    freq_segs: list[np.ndarray] = [np.zeros(int(round(0.05 * sample_rate)), dtype=np.float64)]
    tone_freqs: list[float] = []
    for i in range(0, len(all_bits), 3):
        b0 = all_bits[i]
        b1 = all_bits[i + 1] if i + 1 < len(all_bits) else 0
        b2 = all_bits[i + 2] if i + 2 < len(all_bits) else 0
        val3 = (b0 << 2) | (b1 << 1) | b2
        tone_freqs.append(ALE_TONES_HZ[ALE_BITS_TO_TONE[val3]])

    # Continuous-phase 8-FSK synthesis
    phase_samples = 0.0
    total_int = 0
    f_list: list[np.ndarray] = []
    for f_hz in tone_freqs:
        phase_samples += sym_s * sample_rate
        n_samp = int(round(phase_samples)) - total_int
        if n_samp > 0:
            total_int += n_samp
            f_list.append(np.full(n_samp, f_hz, dtype=np.float64))
    freq_t = np.concatenate(f_list) if f_list else np.empty(0, dtype=np.float64)
    phase = 2.0 * np.pi * np.cumsum(freq_t) / float(sample_rate)
    body = np.sin(phase)
    pad = np.zeros(int(round(0.05 * sample_rate)), dtype=np.float64)
    sig = np.concatenate((pad, body, pad))
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0)


def decode_ale(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
) -> dict[str, Any]:
    """Demodulate MIL-STD-188-141A 2G ALE 8-FSK audio with Golay(24,12) error correction."""
    x = _to_float_pcm(pcm_int16)
    spb = float(sample_rate) / ALE_BAUD  # 96 samples at 12 kHz
    if x.size < int(spb * 18):
        return {
            "text": "",
            "words": [],
            "to": [],
            "tis": [],
            "twas": [],
            "amd": [],
            "golay_errors_corrected": 0,
            "baud": ALE_BAUD,
            "tones_hz": list(ALE_TONES_HZ),
        }

    x = x - float(np.mean(x))
    nyq = 0.5 * sample_rate
    sos = sp_signal.butter(4, [550.0 / nyq, min(2750.0 / nyq, 0.96)], btype="bandpass", output="sos")
    xf = _safe_sosfiltfilt(sos, x)

    # 8-tone quadrature matched filter bank across full signal
    t = np.arange(xf.size, dtype=np.float64) / float(sample_rate)
    win_len = max(8, int(round(0.95 * spb)))
    kernel = np.ones(win_len, dtype=np.float64) / float(win_len)
    envs = np.empty((8, xf.size), dtype=np.float64)
    for k, f_hz in enumerate(ALE_TONES_HZ):
        z = xf * np.exp(-1j * 2.0 * np.pi * f_hz * t)
        re = np.convolve(z.real, kernel, mode="same")
        im = np.convolve(z.imag, kernel, mode="same")
        envs[k] = np.hypot(re, im)

    # Trim active burst region where max tone envelope > 20% of peak
    max_env = np.max(envs, axis=0)
    peak_env = float(np.percentile(max_env, 98.0))
    if peak_env < 1e-4:
        return {
            "text": "",
            "words": [],
            "to": [],
            "tis": [],
            "twas": [],
            "amd": [],
            "golay_errors_corrected": 0,
            "baud": ALE_BAUD,
            "tones_hz": list(ALE_TONES_HZ),
        }
    active_idx = np.flatnonzero(max_env > 0.20 * peak_env)
    if active_idx.size < int(spb * 16):
        return {
            "text": "",
            "words": [],
            "to": [],
            "tis": [],
            "twas": [],
            "amd": [],
            "golay_errors_corrected": 0,
            "baud": ALE_BAUD,
            "tones_hz": list(ALE_TONES_HZ),
        }
    a_start = max(0, int(active_idx[0]) - int(spb))
    a_end = min(xf.size, int(active_idx[-1]) + int(spb))
    envs_act = envs[:, a_start:a_end]
    n_act = envs_act.shape[1]

    # Symbol timing sync: pick phase in [0..spb) maximizing peak-minus-2nd-peak tone separation!
    sorted_e = np.sort(envs_act, axis=0)
    eye_metric = sorted_e[-1] - sorted_e[-2]
    step = max(1, int(round(spb / 24.0)))
    n_cand = max(1, int(round(spb)))
    best_ph = 0
    best_score = -1.0
    for ph in range(0, n_cand, step):
        idx = np.round(np.arange(ph, n_act, spb)).astype(np.int64)
        idx = idx[idx < n_act]
        if idx.size < 16:
            continue
        sc = float(np.mean(eye_metric[idx]))
        if sc > best_score:
            best_score = sc
            best_ph = ph
    for ph in range(max(0, best_ph - step), min(n_cand, best_ph + step + 1)):
        idx = np.round(np.arange(ph, n_act, spb)).astype(np.int64)
        idx = idx[idx < n_act]
        if idx.size < 16:
            continue
        sc = float(np.mean(eye_metric[idx]))
        if sc > best_score:
            best_score = sc
            best_ph = ph

    sym_idx = np.round(np.arange(best_ph, n_act, spb)).astype(np.int64)
    sym_idx = sym_idx[sym_idx < n_act]
    # Trim leading/trailing weak symbols (below 25% of median active energy)
    sym_peaks = sorted_e[-1, sym_idx]
    valid_sym = np.flatnonzero(sym_peaks > 0.25 * float(np.median(sym_peaks)))
    if valid_sym.size < 16:
        return {
            "text": "",
            "words": [],
            "to": [],
            "tis": [],
            "twas": [],
            "amd": [],
            "golay_errors_corrected": 0,
            "baud": ALE_BAUD,
            "tones_hz": list(ALE_TONES_HZ),
        }
    sym_idx = sym_idx[valid_sym[0] : valid_sym[-1] + 1]
    tones = np.argmax(envs_act[:, sym_idx], axis=0)

    # Gray decode tones -> bitstream
    bits_list: list[int] = []
    for tn in tones:
        g = ALE_TONE_TO_BITS[int(tn)]
        bits_list.append((g >> 2) & 1)
        bits_list.append((g >> 1) & 1)
        bits_list.append(g & 1)
    bits = np.array(bits_list, dtype=np.int8)

    # Search all 16 symbol offsets (48 bit positions in steps of 3) to lock onto 48-bit word boundaries!
    best_off = 0
    best_lock_score = -1.0
    for sym_off in range(16):
        b_off = sym_off * 3
        n_w = (bits.size - b_off) // 48
        if n_w < 1:
            continue
        good = 0
        err_sum = 0
        for wi in range(n_w):
            w24, errs = _ale_48_interleaved_bits_to_word(bits[b_off + wi * 48 : b_off + (wi + 1) * 48])
            if errs <= 4:
                pre, txt = _unpack_ale_word24(w24)
                if "?" not in txt:
                    good += 1
                    err_sum += errs
        score = good - 0.1 * err_sum
        if score > best_lock_score:
            best_lock_score = score
            best_off = b_off

    # Extract all 48-bit Golay-decoded words from locked offset
    raw_words: list[tuple[int, int]] = []
    n_w = (bits.size - best_off) // 48
    total_golay_errors = 0
    for wi in range(n_w):
        w24, errs = _ale_48_interleaved_bits_to_word(bits[best_off + wi * 48 : best_off + (wi + 1) * 48])
        if errs <= 6:
            raw_words.append((w24, errs))
            total_golay_errors += errs

    # Collapse 3x redundant triple-word repeats (via 2-of-3 / consecutive dedup)
    dedup_words: list[dict[str, str]] = []
    i = 0
    while i < len(raw_words):
        if i + 2 < len(raw_words):
            w0, w1, w2 = raw_words[i][0], raw_words[i + 1][0], raw_words[i + 2][0]
            if w0 == w1 or w0 == w2:
                chosen = w0
                i += 3
            elif w1 == w2:
                chosen = w1
                i += 3
            else:
                chosen = w0
                i += 1
        elif i + 1 < len(raw_words) and raw_words[i][0] == raw_words[i + 1][0]:
            chosen = raw_words[i][0]
            i += 2
        else:
            chosen = raw_words[i][0]
            i += 1
        pre, txt = _unpack_ale_word24(chosen)
        dedup_words.append({"preamble": pre, "text": txt})

    # Reassemble structured ALE directives (`TO`, `TIS`, `TWS`/`TWAS`, `FROM`, `THRU`, `CMD` AMD)
    groups: list[tuple[str, str]] = []
    for wd in dedup_words:
        pre = wd["preamble"]
        chunk = wd["text"]
        if pre in ("DATA", "REP") and groups:
            prev_pre, prev_val = groups[-1]
            groups[-1] = (prev_pre, prev_val + chunk)
        else:
            groups.append((pre, chunk))

    to_list: list[str] = []
    tis_list: list[str] = []
    twas_list: list[str] = []
    amd_list: list[str] = []
    formatted_parts: list[str] = []

    for pre, val in groups:
        cleaned = val.rstrip("@").strip()
        if not cleaned:
            continue
        if pre == "TO":
            to_list.append(cleaned)
            formatted_parts.append(f"TO:{cleaned}")
        elif pre == "TIS":
            tis_list.append(cleaned)
            formatted_parts.append(f"TIS:{cleaned}")
        elif pre in ("TWS", "TWAS"):
            twas_list.append(cleaned)
            formatted_parts.append(f"TWAS:{cleaned}")
        elif pre == "CMD":
            amd_list.append(cleaned)
            formatted_parts.append(f"AMD:{cleaned}")
        else:
            formatted_parts.append(f"{pre}:{cleaned}")

    return {
        "text": " ".join(formatted_parts),
        "words": dedup_words,
        "to": to_list,
        "tis": tis_list,
        "twas": twas_list,
        "amd": amd_list,
        "golay_errors_corrected": total_golay_errors,
        "baud": ALE_BAUD,
        "tones_hz": list(ALE_TONES_HZ),
    }


# ===========================================================================
# 2. WEFAX / HF RADIOFAX IMAGE DECODER & ENCODER (120 LPM, 1500–2300 Hz FM)
# ===========================================================================


def _build_wefax_test_chart(text: str = "REDEEMED WEFAX", width: int = 240, height: int = 40) -> np.ndarray:
    """Create a realistic synthetic HF weather fax grayscale chart (uint8 0..255)."""
    img = np.full((height, width), 235, dtype=np.uint8)
    # Dark header band with white crisp banner text
    img[0:9, :] = 20
    _draw_text_on_image(img, text[:28], x0=10, y0=2, scale_x=1, scale_y=1, color=250)

    # Calibrated 8-level grayscale step wedge along bottom 5 rows
    for step_i in range(8):
        x0 = int(step_i * width / 8)
        x1 = int((step_i + 1) * width / 8)
        val = int(round(step_i * 255 / 7))
        img[height - 6 : height - 1, x0:x1] = val

    # Weather chart lat/lon grid + synthetic concentric isobar contours
    img[9 : height - 6 : 8, :] = np.minimum(img[9 : height - 6 : 8, :], 140)
    img[9 : height - 6, ::30] = np.minimum(img[9 : height - 6, ::30], 140)

    yy, xx = np.mgrid[9 : height - 6, 0:width]
    cy = 9 + (height - 15) * 0.5
    cx1 = width * 0.35
    cx2 = width * 0.72
    r1 = np.hypot((xx - cx1) * 0.35, yy - cy)
    r2 = np.hypot((xx - cx2) * 0.35, yy - cy)
    isobars = (np.abs(np.sin(r1 * 0.85)) < 0.14) | (np.abs(np.sin(r2 * 0.95)) < 0.14)
    region = img[9 : height - 6, :]
    region[isobars] = 25
    img[9 : height - 6, :] = region
    return img


def encode_wefax(
    text: str = "REDEEMED WEFAX",
    sample_rate: int = 12000,
    lpm: float = 120.0,
    width: int = 240,
    height: int = 40,
    snr_db: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Synthesize a real 120-LPM WEFAX audio waveform (300 Hz start, phasing, FM lines, 450 Hz stop).

    Returns `(pcm_int16, original_chart_uint8)`.
    """
    chart = _build_wefax_test_chart(text=text or "REDEEMED WEFAX", width=width, height=height)
    line_s = 60.0 / float(lpm)  # 0.5s at 120 LPM
    n_line = int(round(line_s * sample_rate))

    # 1. Start tone: 300 Hz AM on 1900 Hz carrier (0.5s)
    n_start = int(round(0.5 * sample_rate))
    t_st = np.arange(n_start, dtype=np.float64) / float(sample_rate)
    start_seg = (0.55 + 0.45 * np.sin(2.0 * np.pi * 300.0 * t_st)) * np.sin(2.0 * np.pi * 1900.0 * t_st)

    # 2. Phasing lines (3 lines: 5% white [2300 Hz] pulse + 95% black [1500 Hz])
    phasing_freqs: list[np.ndarray] = []
    white_n = max(8, int(round(0.05 * n_line)))
    for _ in range(3):
        line_f = np.full(n_line, 1500.0, dtype=np.float64)
        line_f[:white_n] = 2300.0
        phasing_freqs.append(line_f)

    # 3. Image scanlines (1500 Hz = 0 black .. 2300 Hz = 255 white)
    img_freqs: list[np.ndarray] = []
    x_src = np.linspace(0.0, 1.0, width)
    x_dst = np.linspace(0.0, 1.0, n_line)
    for y in range(height):
        row_interp = np.interp(x_dst, x_src, chart[y].astype(np.float64))
        img_freqs.append(1500.0 + (row_interp / 255.0) * 800.0)

    all_fm_freqs = np.concatenate(phasing_freqs + img_freqs)
    fm_phase = 2.0 * np.pi * np.cumsum(all_fm_freqs) / float(sample_rate)
    fm_body = np.sin(fm_phase)

    # 4. Stop tone: 450 Hz AM on 1900 Hz carrier (0.5s)
    n_stop = int(round(0.5 * sample_rate))
    t_sp = np.arange(n_stop, dtype=np.float64) / float(sample_rate)
    stop_seg = (0.55 + 0.45 * np.sin(2.0 * np.pi * 450.0 * t_sp)) * np.sin(2.0 * np.pi * 1900.0 * t_sp)

    sig = np.concatenate((start_seg, fm_body, stop_seg))
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0), chart


def decode_wefax(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    lpm: float = 120.0,
    width: int = 240,
) -> dict[str, Any]:
    """Demodulate 120-LPM WEFAX / HF Radiofax audio into a grayscale PNG (`image_b64`)."""
    x = _to_float_pcm(pcm_int16)
    line_s = 60.0 / float(lpm)
    n_line = max(64, int(round(line_s * sample_rate)))
    if x.size < n_line:
        return {
            "text": "",
            "image_b64": None,
            "image_mime": None,
            "width": 0,
            "height": 0,
            "lpm": float(lpm),
            "start_tone_detected": False,
            "stop_tone_detected": False,
            "phasing_locked": False,
            "line_count": 0,
        }

    x = x - float(np.mean(x))
    smooth_n = max(3, int(round(n_line / (width * 1.5))))
    inst_f, env = _fm_instantaneous_freq(x, sample_rate, 1100.0, 2700.0, smooth_samples=smooth_n)

    # Detect 300 Hz AM start tone & 450 Hz AM stop tone on 1900 Hz carrier in 0.25s blocks
    win_tone = max(128, int(round(0.25 * sample_rate)))
    hop_tone = max(64, win_tone // 2)
    start_tone_end = 0
    stop_tone_start = x.size
    start_detected = False
    stop_detected = False

    for pos in range(0, x.size - win_tone + 1, hop_tone):
        f_seg = inst_f[pos : pos + win_tone]
        # True WEFAX start/stop tones are AM on a steady ~1900 Hz carrier (low FM deviation)
        if abs(float(np.mean(f_seg)) - 1900.0) > 130.0 or float(np.std(f_seg)) > 140.0:
            continue
        seg = env[pos : pos + win_tone]
        env_dc = float(np.mean(seg)) + 1e-12
        seg_ac = seg - env_dc
        p_tones = _goertzel_bank_vectorized(seg_ac, [300.0, 450.0, 200.0, 600.0], sample_rate, apply_hann=True)
        noise_ref = 0.5 * (float(p_tones[2]) + float(p_tones[3])) + 1e-18
        mod_min = 0.015 * (env_dc * env_dc)
        if float(p_tones[0]) > mod_min and float(p_tones[0]) > 10.0 * noise_ref and float(p_tones[0]) > 3.0 * float(p_tones[1]):
            if pos < x.size * 0.30:
                start_detected = True
                start_tone_end = pos + win_tone
        if float(p_tones[1]) > mod_min and float(p_tones[1]) > 10.0 * noise_ref and float(p_tones[1]) > 3.0 * float(p_tones[0]):
            if pos > x.size * 0.65 and not stop_detected:
                stop_detected = True
                stop_tone_start = pos

    body_start = start_tone_end if start_detected else 0
    body_end = stop_tone_start if stop_detected else x.size
    if body_end - body_start < n_line:
        body_start, body_end = 0, x.size

    f_body = inst_f[body_start:body_end]

    # Detect phasing lines (5% white [2300 Hz] + 95% black [1500 Hz]) for exact line phase lock & skip!
    phasing_locked = False
    img_offset = 0
    n_avail_lines = f_body.size // n_line
    white_n = max(4, int(round(0.05 * n_line)))

    if n_avail_lines >= 4:
        # Check first up to 8 lines for phasing pattern (mean black < 1650 Hz with short > 2050 Hz pulse)
        phasing_lines = 0
        best_phase_shift = 0
        for ln in range(min(8, n_avail_lines)):
            seg = f_body[ln * n_line : (ln + 1) * n_line]
            black_frac = float(np.mean(seg < 1700.0))
            white_frac = float(np.mean(seg > 2050.0))
            if black_frac >= 0.80 and 0.02 <= white_frac <= 0.16:
                phasing_lines += 1
                # Locate rising edge of white phasing pulse
                white_idx = np.flatnonzero(seg > 2050.0)
                if white_idx.size > 0:
                    best_phase_shift = int(white_idx[0])
            elif phasing_lines > 0:
                break
        if phasing_lines >= 1:
            phasing_locked = True
            # Align exact line start to white phasing pulse edge, skip phasing lines
            # Guard small negative/wraparound offset near boundary
            if best_phase_shift > n_line // 2:
                best_phase_shift -= n_line
            img_offset = max(0, phasing_lines * n_line + best_phase_shift)

    f_img = f_body[img_offset:]
    n_lines = f_img.size // n_line
    if n_lines < 1:
        return {
            "text": "",
            "image_b64": None,
            "image_mime": None,
            "width": 0,
            "height": 0,
            "lpm": float(lpm),
            "start_tone_detected": start_detected,
            "stop_tone_detected": stop_detected,
            "phasing_locked": phasing_locked,
            "line_count": 0,
        }

    # Resample each scanline cleanly to `width` pixels and map 1500..2300 Hz -> 0..255
    img = np.empty((n_lines, width), dtype=np.uint8)
    sample_positions = np.linspace(0.0, n_line - 1.0, width)
    for y in range(n_lines):
        row_f = f_img[y * n_line : (y + 1) * n_line]
        pix_f = np.interp(sample_positions, np.arange(n_line, dtype=np.float64), row_f)
        gray = np.clip((pix_f - 1500.0) / 800.0, 0.0, 1.0) * 255.0
        img[y] = np.round(gray).astype(np.uint8)

    png_bytes = encode_png_bytes(img)
    img_b64 = base64.b64encode(png_bytes).decode("ascii")
    summary = (
        f"WEFAX {width}x{n_lines} ({lpm:.0f} LPM) | "
        f"start300={'OK' if start_detected else 'none'} "
        f"phasing={'LOCK' if phasing_locked else 'free'} "
        f"stop450={'OK' if stop_detected else 'none'}"
    )
    return {
        "text": summary,
        "image_b64": img_b64,
        "image_mime": "image/png",
        "width": width,
        "height": n_lines,
        "lpm": float(lpm),
        "start_tone_detected": start_detected,
        "stop_tone_detected": stop_detected,
        "phasing_locked": phasing_locked,
        "line_count": n_lines,
    }


# ===========================================================================
# 3. SSTV SLOW-SCAN TELEVISION DECODER & ENCODER (PD90/120/180/240 + Martin/Scottie/Robot)
# ===========================================================================

SSTV_VIS_MODES: dict[int, str] = {
    95: "PD120",
    96: "PD180",
    97: "PD240",
    99: "PD90",
    44: "Martin M1",
    40: "Martin M2",
    60: "Scottie S1",
    56: "Scottie S2",
    8: "Robot 36",
}

SSTV_MODE_SPECS: dict[str, dict[str, Any]] = {
    "PD90": {"slug": "pd90", "vis": 99, "width": 320, "expected_lines": 256, "family": "pd", "seg_s": 0.170240, "sync_s": 0.020, "porch_s": 0.002080},
    "PD120": {"slug": "pd120", "vis": 95, "width": 640, "expected_lines": 496, "family": "pd", "seg_s": 0.121600, "sync_s": 0.020, "porch_s": 0.002080},
    "PD180": {"slug": "pd180", "vis": 96, "width": 640, "expected_lines": 496, "family": "pd", "seg_s": 0.183040, "sync_s": 0.020, "porch_s": 0.002080},
    "PD240": {"slug": "pd240", "vis": 97, "width": 640, "expected_lines": 496, "family": "pd", "seg_s": 0.244480, "sync_s": 0.020, "porch_s": 0.002080},
    "Martin M1": {"slug": "martin_m1", "vis": 44, "width": 320, "expected_lines": 256, "family": "martin", "seg_s": 0.146432, "sync_s": 0.004862, "sep_s": 0.000572},
    "Martin M2": {"slug": "martin_m2", "vis": 40, "width": 320, "expected_lines": 256, "family": "martin", "seg_s": 0.073216, "sync_s": 0.004862, "sep_s": 0.000572},
    "Scottie S1": {"slug": "scottie_s1", "vis": 60, "width": 320, "expected_lines": 256, "family": "scottie", "seg_s": 0.138240, "sync_s": 0.009000, "sep_s": 0.001500},
    "Scottie S2": {"slug": "scottie_s2", "vis": 56, "width": 320, "expected_lines": 256, "family": "scottie", "seg_s": 0.088064, "sync_s": 0.009000, "sep_s": 0.001500},
    "Robot 36": {"slug": "robot_36", "vis": 8, "width": 320, "expected_lines": 240, "family": "robot36", "line_s": 0.150000, "sync_s": 0.009000},
}

_SSTV_ALIAS_MAP: dict[str, str] = {
    "pd90": "PD90",
    "pd_90": "PD90",
    "pd120": "PD120",
    "pd_120": "PD120",
    "iss": "PD120",
    "iss_pd120": "PD120",
    "pd180": "PD180",
    "pd_180": "PD180",
    "pd240": "PD240",
    "pd_240": "PD240",
    "martin_m1": "Martin M1",
    "martin1": "Martin M1",
    "martin": "Martin M1",
    "m1": "Martin M1",
    "martin_m2": "Martin M2",
    "martin2": "Martin M2",
    "m2": "Martin M2",
    "scottie_s1": "Scottie S1",
    "scottie1": "Scottie S1",
    "scottie": "Scottie S1",
    "s1": "Scottie S1",
    "scottie_s2": "Scottie S2",
    "scottie2": "Scottie S2",
    "s2": "Scottie S2",
    "robot_36": "Robot 36",
    "robot36": "Robot 36",
    "r36": "Robot 36",
}


def _normalize_sstv_mode(mode: str | None) -> str | None:
    if not mode:
        return None
    key = mode.strip().lower().replace("-", "_").replace(" ", "_")
    if key == "auto":
        return None
    return _SSTV_ALIAS_MAP.get(key)


_SSTV_COLOR_BARS: tuple[tuple[int, int, int], ...] = (
    (245, 245, 245),  # White
    (240, 235, 20),   # Yellow
    (20, 235, 240),   # Cyan
    (20, 235, 30),    # Green
    (235, 25, 235),   # Magenta
    (240, 25, 25),    # Red
    (25, 40, 240),    # Blue
    (15, 15, 15),     # Black
)


def _build_sstv_test_image(label: str = "REDEEMED SSTV", width: int = 320, height: int = 32) -> np.ndarray:
    """Create a crisp SMPTE-style RGB color-bar test image for SSTV roundtrip verification."""
    img = np.zeros((height, width, 3), dtype=np.uint8)
    bar_w = width / float(len(_SSTV_COLOR_BARS))
    for i, rgb in enumerate(_SSTV_COLOR_BARS):
        x0 = int(round(i * bar_w))
        x1 = int(round((i + 1) * bar_w))
        img[:, x0:x1] = rgb
    # Dark bottom strip with crisp gold label
    if height >= 16:
        strip_h = 11 if height >= 40 else 7
        strip_y = height - strip_h
        img[strip_y:, :] = (18, 22, 28)
        sx = 3 if width >= 600 else 2
        sy = 2 if height >= 40 else 1
        _draw_text_on_image(img, label[:28], x0=10, y0=strip_y + 1, scale_x=sx, scale_y=sy, color=(245, 210, 65))
    return img


def _append_fm_tone(chunks: list[np.ndarray], freq_hz: float, dur_s: float, sample_rate: int, phase_acc: list[float]) -> None:
    """Append a constant-frequency segment while tracking fractional sample budget cleanly."""
    phase_acc[0] += dur_s * sample_rate
    n = int(round(phase_acc[0])) - int(phase_acc[1])
    if n > 0:
        phase_acc[1] += n
        chunks.append(np.full(n, float(freq_hz), dtype=np.float64))


def _append_fm_scan(chunks: list[np.ndarray], row_0_255: np.ndarray, dur_s: float, sample_rate: int, phase_acc: list[float]) -> None:
    """Append a scanline segment mapped 0..255 -> 1500..2300 Hz."""
    phase_acc[0] += dur_s * sample_rate
    n = int(round(phase_acc[0])) - int(phase_acc[1])
    if n > 0:
        phase_acc[1] += n
        x_src = np.linspace(0.0, 1.0, row_0_255.size)
        x_dst = np.linspace(0.0, 1.0, n)
        vals = np.interp(x_dst, x_src, row_0_255.astype(np.float64))
        chunks.append(1500.0 + (vals / 255.0) * 800.0)


def _encode_vis_header(chunks: list[np.ndarray], vis_code: int, sample_rate: int, phase_acc: list[float]) -> None:
    """Encode official SSTV VIS calibration header (1900 leader, 1200 break, 7-bit LSB + even parity)."""
    _append_fm_tone(chunks, 1900.0, 0.300, sample_rate, phase_acc)
    _append_fm_tone(chunks, 1200.0, 0.010, sample_rate, phase_acc)
    _append_fm_tone(chunks, 1900.0, 0.300, sample_rate, phase_acc)
    _append_fm_tone(chunks, 1200.0, 0.030, sample_rate, phase_acc)  # VIS start bit
    ones = 0
    for b in range(7):
        bit = (vis_code >> b) & 1
        ones += bit
        _append_fm_tone(chunks, 1100.0 if bit else 1300.0, 0.030, sample_rate, phase_acc)
    parity = ones & 1  # Even parity
    _append_fm_tone(chunks, 1100.0 if parity else 1300.0, 0.030, sample_rate, phase_acc)
    _append_fm_tone(chunks, 1200.0, 0.030, sample_rate, phase_acc)  # VIS stop bit


def _rgb_to_bt601_ycbcr(row_rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Full-range ITU-R BT.601 RGB -> (Y, Cr, Cb) in [0, 255] matching official PD-series SSTV."""
    r = row_rgb[:, 0].astype(np.float64)
    g = row_rgb[:, 1].astype(np.float64)
    b = row_rgb[:, 2].astype(np.float64)
    y = np.clip(0.299 * r + 0.587 * g + 0.114 * b, 0.0, 255.0)
    cr = np.clip(128.0 + 0.5 * r - 0.418688 * g - 0.081312 * b, 0.0, 255.0)
    cb = np.clip(128.0 - 0.168736 * r - 0.331264 * g + 0.5 * b, 0.0, 255.0)
    return y, cr, cb


def _bt601_ycbcr_to_rgb(y: np.ndarray, cr: np.ndarray, cb: np.ndarray) -> np.ndarray:
    """Full-range ITU-R BT.601 (Y, Cr, Cb) -> uint8 RGB `(W, 3)`."""
    r = np.clip(y + 1.402 * (cr - 128.0), 0.0, 255.0).astype(np.uint8)
    g = np.clip(y - 0.344136 * (cb - 128.0) - 0.714136 * (cr - 128.0), 0.0, 255.0).astype(np.uint8)
    b = np.clip(y + 1.772 * (cb - 128.0), 0.0, 255.0).astype(np.uint8)
    return np.stack([r, g, b], axis=-1)


def encode_sstv(
    mode: str = "pd120",
    label: str = "REDEEMED SSTV",
    sample_rate: int = 12000,
    width: int | None = None,
    height: int = 32,
    snr_db: float | None = None,
    slant_ppm: float = 0.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Synthesize authentic PD90/PD120/PD180/PD240/Martin M1/M2/Scottie S1/S2/Robot 36 SSTV audio + reference RGB image."""
    canon = _normalize_sstv_mode(mode) or "PD120"
    spec = SSTV_MODE_SPECS[canon]
    w = int(width) if (width is not None and int(width) > 0) else int(spec["width"])
    h = max(2, int(height))
    if spec["family"] == "pd" and (h % 2 == 1):
        h += 1

    img = _build_sstv_test_image(label=label or "REDEEMED SSTV", width=w, height=h)
    chunks: list[np.ndarray] = []
    acc = [0.0, 0.0]  # [fractional_samples, integer_samples_emitted]
    scale = 1.0 + float(np.clip(slant_ppm, -5000.0, 5000.0)) * 1e-6

    _encode_vis_header(chunks, int(spec["vis"]), sample_rate, acc)

    if spec["family"] == "pd":
        sync_s = float(spec["sync_s"]) * scale
        porch_s = float(spec["porch_s"]) * scale
        seg_s = float(spec["seg_s"]) * scale
        for y in range(0, h, 2):
            y0, cr0, cb0 = _rgb_to_bt601_ycbcr(img[y])
            y1, cr1, cb1 = _rgb_to_bt601_ycbcr(img[min(y + 1, h - 1)])
            cr_avg = 0.5 * (cr0 + cr1)
            cb_avg = 0.5 * (cb0 + cb1)
            _append_fm_tone(chunks, 1200.0, sync_s, sample_rate, acc)
            _append_fm_tone(chunks, 1500.0, porch_s, sample_rate, acc)
            _append_fm_scan(chunks, y0, seg_s, sample_rate, acc)
            _append_fm_scan(chunks, cr_avg, seg_s, sample_rate, acc)
            _append_fm_scan(chunks, cb_avg, seg_s, sample_rate, acc)
            _append_fm_scan(chunks, y1, seg_s, sample_rate, acc)
    elif spec["family"] == "scottie":
        sync_s = float(spec["sync_s"]) * scale
        sep_s = float(spec["sep_s"]) * scale
        seg_s = float(spec["seg_s"]) * scale
        _append_fm_tone(chunks, 1200.0, sync_s, sample_rate, acc)
        for y in range(h):
            _append_fm_tone(chunks, 1500.0, sep_s, sample_rate, acc)
            _append_fm_scan(chunks, img[y, :, 1], seg_s, sample_rate, acc)  # G
            _append_fm_tone(chunks, 1500.0, sep_s, sample_rate, acc)
            _append_fm_scan(chunks, img[y, :, 2], seg_s, sample_rate, acc)  # B
            _append_fm_tone(chunks, 1200.0, sync_s, sample_rate, acc)       # Sync
            _append_fm_tone(chunks, 1500.0, sep_s, sample_rate, acc)
            _append_fm_scan(chunks, img[y, :, 0], seg_s, sample_rate, acc)  # R
    elif spec["family"] == "robot36":
        for y in range(h):
            r = img[y, :, 0].astype(np.float64)
            g = img[y, :, 1].astype(np.float64)
            b = img[y, :, 2].astype(np.float64)
            y_lum = np.clip(16.0 + (65.738 * r + 129.057 * g + 25.064 * b) / 256.0, 0.0, 255.0)
            cr = np.clip(128.0 + (112.439 * r - 94.154 * g - 18.285 * b) / 256.0, 0.0, 255.0)
            cb = np.clip(128.0 + (-37.945 * r - 74.494 * g + 112.439 * b) / 256.0, 0.0, 255.0)
            _append_fm_tone(chunks, 1200.0, 0.0090 * scale, sample_rate, acc)
            _append_fm_tone(chunks, 1500.0, 0.0030 * scale, sample_rate, acc)
            _append_fm_scan(chunks, y_lum, 0.0880 * scale, sample_rate, acc)
            if y % 2 == 0:
                _append_fm_tone(chunks, 1500.0, 0.0045 * scale, sample_rate, acc)
                _append_fm_tone(chunks, 1900.0, 0.0015 * scale, sample_rate, acc)
                _append_fm_scan(chunks, cr, 0.0440 * scale, sample_rate, acc)
            else:
                _append_fm_tone(chunks, 2300.0, 0.0045 * scale, sample_rate, acc)
                _append_fm_tone(chunks, 1900.0, 0.0015 * scale, sample_rate, acc)
                _append_fm_scan(chunks, cb, 0.0440 * scale, sample_rate, acc)
    else:
        # Martin M1 / M2
        sync_s = float(spec["sync_s"]) * scale
        sep_s = float(spec["sep_s"]) * scale
        seg_s = float(spec["seg_s"]) * scale
        for y in range(h):
            _append_fm_tone(chunks, 1200.0, sync_s, sample_rate, acc)
            _append_fm_tone(chunks, 1500.0, sep_s, sample_rate, acc)
            _append_fm_scan(chunks, img[y, :, 1], seg_s, sample_rate, acc)  # Green
            _append_fm_tone(chunks, 1500.0, sep_s, sample_rate, acc)
            _append_fm_scan(chunks, img[y, :, 2], seg_s, sample_rate, acc)  # Blue
            _append_fm_tone(chunks, 1500.0, sep_s, sample_rate, acc)
            _append_fm_scan(chunks, img[y, :, 0], seg_s, sample_rate, acc)  # Red
            _append_fm_tone(chunks, 1500.0, sep_s, sample_rate, acc)

    freq_t = np.concatenate(chunks)
    phase = 2.0 * np.pi * np.cumsum(freq_t) / float(sample_rate)
    pad = np.zeros(int(round(0.05 * sample_rate)), dtype=np.float64)
    sig = np.concatenate((pad, np.sin(phase), pad))
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0), img


def _detect_sstv_vis(inst_f: np.ndarray, sample_rate: int, search_start: int = 0) -> tuple[int | None, bool, int]:
    """Detect SSTV VIS header -> `(vis_code, parity_ok, image_start_sample)`."""
    n = inst_f.size
    step = max(1, int(round(0.002 * sample_rate)))  # 2 ms scan step
    bit_n = int(round(0.030 * sample_rate))
    vis_total = int(round(0.300 * sample_rate))  # 10 x 30 ms bits (start + 7 data + parity + stop)

    # Leader before VIS start has >= 180 ms near 1900 Hz (within +/- 85 Hz)
    lead_n = int(round(0.200 * sample_rate))
    start_pos = max(lead_n, int(search_start))
    for pos in range(start_pos, n - vis_total, step):
        if abs(inst_f[pos] - 1200.0) > 90.0:
            continue
        prev_med = float(np.median(inst_f[pos - lead_n : pos - int(0.01 * sample_rate)]))
        if abs(prev_med - 1900.0) > 90.0:
            continue
        edge = pos
        while edge > lead_n and inst_f[edge] < 1500.0:
            edge -= 1
        edge += 1
        if edge + vis_total >= n:
            continue

        start_mid = float(np.median(inst_f[edge + int(0.006 * sample_rate) : edge + int(0.024 * sample_rate)]))
        stop_off = edge + 9 * bit_n
        stop_mid = float(np.median(inst_f[stop_off + int(0.006 * sample_rate) : stop_off + int(0.024 * sample_rate)]))
        if abs(start_mid - 1200.0) > 85.0 or abs(stop_mid - 1200.0) > 85.0:
            continue

        vis_code = 0
        ones = 0
        valid_bits = True
        for b in range(7):
            b0 = edge + (1 + b) * bit_n + int(0.006 * sample_rate)
            b1 = edge + (1 + b) * bit_n + int(0.024 * sample_rate)
            f_bit = float(np.median(inst_f[b0:b1]))
            if abs(f_bit - 1100.0) < 90.0:
                vis_code |= 1 << b
                ones += 1
            elif abs(f_bit - 1300.0) < 90.0:
                pass
            else:
                valid_bits = False
                break
        if not valid_bits:
            continue

        p0 = edge + 8 * bit_n + int(0.006 * sample_rate)
        p1 = edge + 8 * bit_n + int(0.024 * sample_rate)
        f_par = float(np.median(inst_f[p0:p1]))
        par_bit = 1 if abs(f_par - 1100.0) < abs(f_par - 1300.0) else 0
        parity_ok = (ones & 1) == par_bit
        img_start = edge + 10 * bit_n
        return vis_code, parity_ok, img_start

    return None, False, 0


def _sample_scanline(inst_f: np.ndarray, t_start_s: float, dur_s: float, sample_rate: int, width: int) -> np.ndarray:
    """Sample a 1500..2300 Hz FM scanline starting at `t_start_s` into `width` uint8 pixels."""
    i0 = int(round(t_start_s * sample_rate))
    i1 = int(round((t_start_s + dur_s) * sample_rate))
    if i0 < 0 or i1 <= i0 or i1 > inst_f.size:
        return np.zeros(width, dtype=np.uint8)
    seg = inst_f[i0:i1]
    pts = np.linspace(0.0, seg.size - 1.0, width)
    f_vals = np.interp(pts, np.arange(seg.size, dtype=np.float64), seg)
    return np.round(np.clip((f_vals - 1500.0) / 800.0, 0.0, 1.0) * 255.0).astype(np.uint8)


def _refine_sync_start(inst_f: np.ndarray, approx_s: float, sync_dur_s: float, sample_rate: int) -> float:
    """Track 1200 Hz sync pulse leading edge near predicted line start."""
    search_s = max(0.012, min(0.022, sync_dur_s * 1.1))
    i_lo = max(0, int(round((approx_s - search_s) * sample_rate)))
    i_hi = min(inst_f.size, int(round((approx_s + search_s + sync_dur_s) * sample_rate)))
    if i_hi - i_lo < 12:
        return approx_s
    seg = inst_f[i_lo:i_hi]
    sync_mask = seg < 1340.0
    min_run = max(4, int(round(0.42 * sync_dur_s * sample_rate)))
    # Require a contiguous run of 1200 Hz sync samples to reject brief noise dips
    if int(np.sum(sync_mask)) < min_run:
        return approx_s
    padded = np.concatenate(([False], sync_mask, [False]))
    changes = np.flatnonzero(padded[:-1] != padded[1:])
    starts = changes[0::2]
    ends = changes[1::2]
    target_rel = approx_s * sample_rate - i_lo
    best_s: int | None = None
    best_dist = 1e9
    for s_i, e_i in zip(starts, ends):
        if (e_i - s_i) >= min_run:
            d = abs(float(s_i) - target_rel)
            if d < best_dist:
                best_dist = d
                best_s = int(s_i)
    if best_s is None:
        return approx_s
    return float(i_lo + best_s) / float(sample_rate)


def _find_first_sync(inst_f: np.ndarray, sync_dur_s: float, sample_rate: int, max_scan_s: float = 1.6) -> float:
    """Find first 1200 Hz sync pulse when tuning in mid-transmission without a VIS header."""
    lim = min(inst_f.size, int(round(max_scan_s * sample_rate)))
    seg = inst_f[:lim]
    min_run = max(6, int(round(0.55 * sync_dur_s * sample_rate)))
    max_run = max(min_run + 4, int(round(1.65 * sync_dur_s * sample_rate)))
    padded = np.concatenate(([False], seg < 1340.0, [False]))
    changes = np.flatnonzero(padded[:-1] != padded[1:])
    for s_i, e_i in zip(changes[0::2], changes[1::2]):
        if min_run <= (e_i - s_i) <= max_run:
            return float(s_i) / float(sample_rate)
    return 0.0


def _resample_for_sstv(x: np.ndarray, sample_rate: int) -> tuple[np.ndarray, int]:
    """Decimate high sample-rate WAV recordings (>16 kHz) cleanly to 12/11.025 kHz for fast SSTV Hilbert."""
    if sample_rate <= 16000:
        return x, int(sample_rate)
    if sample_rate % 12000 == 0:
        down = sample_rate // 12000
        return sp_signal.resample_poly(x, 1, down), 12000
    if sample_rate % 11025 == 0:
        down = sample_rate // 11025
        return sp_signal.resample_poly(x, 1, down), 11025
    target = 12000
    g = math.gcd(int(sample_rate), target)
    up, down = target // g, int(sample_rate) // g
    if down <= 600:
        return sp_signal.resample_poly(x, up, down), target
    n_out = max(1, int(round(x.size * float(target) / float(sample_rate))))
    return sp_signal.resample(x, n_out), target


def decode_sstv(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    width: int | None = None,
    sstv_mode: str = "auto",
    slant_ppm: float = 0.0,
    fallback_mode: str | None = None,
) -> dict[str, Any]:
    """Demodulate SSTV (PD90/PD120/PD180/PD240, Martin M1/M2, Scottie S1/S2, Robot 36) into a color PNG (`image_b64`)."""
    slant_clamped = float(np.clip(float(slant_ppm or 0.0), -5000.0, 5000.0))
    explicit_canon = _normalize_sstv_mode(sstv_mode)
    fb_canon = _normalize_sstv_mode(fallback_mode) or "Martin M1"

    x = _to_float_pcm(pcm_int16)
    if x.size < int(0.45 * sample_rate):
        return {
            "text": "",
            "image_b64": None,
            "image_mime": None,
            "vis_code": None,
            "vis_parity_ok": False,
            "sstv_mode": explicit_canon,
            "width": 0,
            "height": 0,
            "lines_decoded": 0,
            "expected_lines": int(SSTV_MODE_SPECS[explicit_canon]["expected_lines"]) if explicit_canon else 0,
            "progress_pct": 0.0,
            "slant_ppm": round(slant_clamped, 1),
            "recommended_params": (
                {"sstv_mode": SSTV_MODE_SPECS[explicit_canon]["slug"], "slant_ppm": round(slant_clamped, 1)}
                if explicit_canon
                else {}
            ),
        }

    x = x - float(np.mean(x))
    x_work, work_sr = _resample_for_sstv(x, int(sample_rate))
    inst_f, _ = _fm_instantaneous_freq(x_work, work_sr, 950.0, 2550.0, smooth_samples=5)
    vis_code, parity_ok, img_start = _detect_sstv_vis(inst_f, work_sr)

    if explicit_canon is not None:
        resolved_mode = explicit_canon
    elif vis_code is not None and vis_code in SSTV_VIS_MODES:
        resolved_mode = SSTV_VIS_MODES[vis_code]
    else:
        resolved_mode = fb_canon

    spec = SSTV_MODE_SPECS.get(resolved_mode, SSTV_MODE_SPECS["Martin M1"])
    out_w = int(width) if (width is not None and int(width) > 0) else int(spec["width"])
    expected_lines = int(spec["expected_lines"])
    slant_scale = 1.0 + slant_clamped * 1e-6

    total_s = x_work.size / float(work_sr)
    if vis_code is not None and img_start > 0:
        t_cur = img_start / float(work_sr)
    else:
        t_cur = _find_first_sync(inst_f, float(spec["sync_s"]), work_sr)

    rows_rgb: list[np.ndarray] = []

    if spec["family"] == "pd":
        # Official PD90 / PD120 / PD180 / PD240:
        # 20.0 ms 1200 Hz sync + 2.08 ms 1500 Hz porch + 4 equal segments [Y0, Cr(R-Y), Cb(B-Y), Y1] -> 2 RGB lines!
        sync_s = float(spec["sync_s"]) * slant_scale
        porch_s = float(spec["porch_s"]) * slant_scale
        seg_s = float(spec["seg_s"]) * slant_scale
        pair_dur = sync_s + porch_s + 4.0 * seg_s
        while t_cur + pair_dur <= total_s + 0.006 and len(rows_rgb) < expected_lines:
            t_sync = _refine_sync_start(inst_f, t_cur, sync_s, work_sr)
            t0 = t_sync + sync_s + porch_s
            if t0 + 4.0 * seg_s > total_s + 0.006:
                break
            y0 = _sample_scanline(inst_f, t0, seg_s, work_sr, out_w).astype(np.float64)
            cr = _sample_scanline(inst_f, t0 + seg_s, seg_s, work_sr, out_w).astype(np.float64)
            cb = _sample_scanline(inst_f, t0 + 2.0 * seg_s, seg_s, work_sr, out_w).astype(np.float64)
            y1 = _sample_scanline(inst_f, t0 + 3.0 * seg_s, seg_s, work_sr, out_w).astype(np.float64)
            rows_rgb.append(_bt601_ycbcr_to_rgb(y0, cr, cb))
            if len(rows_rgb) < expected_lines:
                rows_rgb.append(_bt601_ycbcr_to_rgb(y1, cr, cb))
            t_cur = t_sync + pair_dur
    elif spec["family"] == "scottie":
        sync_s = float(spec["sync_s"]) * slant_scale
        sep_s = float(spec["sep_s"]) * slant_scale
        seg_s = float(spec["seg_s"]) * slant_scale
        line_dur = sync_s + 3.0 * sep_s + 3.0 * seg_s
        t_cur = _refine_sync_start(inst_f, t_cur, sync_s, work_sr) + sync_s
        while t_cur + line_dur <= total_s + 0.005 and len(rows_rgb) < expected_lines:
            g = _sample_scanline(inst_f, t_cur + sep_s, seg_s, work_sr, out_w)
            b = _sample_scanline(inst_f, t_cur + 2.0 * sep_s + seg_s, seg_s, work_sr, out_w)
            sync_t = _refine_sync_start(inst_f, t_cur + 2.0 * sep_s + 2.0 * seg_s, sync_s, work_sr)
            r = _sample_scanline(inst_f, sync_t + sync_s + sep_s, seg_s, work_sr, out_w)
            rows_rgb.append(np.stack([r, g, b], axis=-1))
            t_cur = sync_t + sync_s + sep_s + seg_s
    elif spec["family"] == "robot36":
        sync_s = 0.009 * slant_scale
        line_dur = 0.150 * slant_scale
        last_cr = np.full(out_w, 128.0, dtype=np.float64)
        last_cb = np.full(out_w, 128.0, dtype=np.float64)
        line_idx = 0
        while t_cur + line_dur <= total_s + 0.005 and len(rows_rgb) < expected_lines:
            t_sync = _refine_sync_start(inst_f, t_cur, sync_s, work_sr)
            y_lum = _sample_scanline(inst_f, t_sync + 0.012 * slant_scale, 0.088 * slant_scale, work_sr, out_w).astype(np.float64)
            sep_i0 = int(round((t_sync + 0.1005 * slant_scale) * work_sr))
            sep_i1 = int(round((t_sync + 0.1040 * slant_scale) * work_sr))
            sep_f = float(np.median(inst_f[sep_i0:sep_i1])) if sep_i1 > sep_i0 and sep_i1 <= inst_f.size else (1500.0 if line_idx % 2 == 0 else 2300.0)
            chroma = _sample_scanline(inst_f, t_sync + 0.106 * slant_scale, 0.044 * slant_scale, work_sr, out_w).astype(np.float64)
            if sep_f < 1900.0:
                last_cr = chroma
            else:
                last_cb = chroma
            y_adj = (y_lum - 16.0) * (255.0 / 219.0)
            r = np.clip(y_adj + 1.402 * (last_cr - 128.0), 0.0, 255.0).astype(np.uint8)
            g = np.clip(y_adj - 0.344136 * (last_cb - 128.0) - 0.714136 * (last_cr - 128.0), 0.0, 255.0).astype(np.uint8)
            b = np.clip(y_adj + 1.772 * (last_cb - 128.0), 0.0, 255.0).astype(np.uint8)
            rows_rgb.append(np.stack([r, g, b], axis=-1))
            t_cur = t_sync + line_dur
            line_idx += 1
    else:
        # Martin M1 / M2
        sync_s = float(spec["sync_s"]) * slant_scale
        sep_s = float(spec["sep_s"]) * slant_scale
        seg_s = float(spec["seg_s"]) * slant_scale
        line_dur = sync_s + 4.0 * sep_s + 3.0 * seg_s
        while t_cur + line_dur <= total_s + 0.005 and len(rows_rgb) < expected_lines:
            t_sync = _refine_sync_start(inst_f, t_cur, sync_s, work_sr)
            g_t = t_sync + sync_s + sep_s
            b_t = g_t + seg_s + sep_s
            r_t = b_t + seg_s + sep_s
            g = _sample_scanline(inst_f, g_t, seg_s, work_sr, out_w)
            b = _sample_scanline(inst_f, b_t, seg_s, work_sr, out_w)
            r = _sample_scanline(inst_f, r_t, seg_s, work_sr, out_w)
            rows_rgb.append(np.stack([r, g, b], axis=-1))
            t_cur = t_sync + line_dur

    mode_slug = str(spec["slug"])
    if not rows_rgb:
        return {
            "text": "",
            "image_b64": None,
            "image_mime": None,
            "vis_code": vis_code,
            "vis_parity_ok": parity_ok,
            "sstv_mode": resolved_mode,
            "sstv_mode_slug": mode_slug,
            "width": 0,
            "height": 0,
            "lines_decoded": 0,
            "expected_lines": expected_lines,
            "progress_pct": 0.0,
            "slant_ppm": round(slant_clamped, 1),
            "recommended_params": {"sstv_mode": mode_slug, "slant_ppm": round(slant_clamped, 1)},
        }

    img_rgb = np.stack(rows_rgb, axis=0)
    png_bytes = encode_png_bytes(img_rgb)
    img_b64 = base64.b64encode(png_bytes).decode("ascii")
    height = int(img_rgb.shape[0])
    progress_pct = round(min(100.0, (height / float(max(1, expected_lines))) * 100.0), 1)
    vis_str = f"VIS {vis_code} ({'parity OK' if parity_ok else 'parity err'})" if vis_code is not None else "no VIS (free-run)"
    summary = f"SSTV {resolved_mode} {out_w}x{height} ({progress_pct:.0f}%) RGB | {vis_str}"
    return {
        "text": summary,
        "image_b64": img_b64,
        "image_mime": "image/png",
        "vis_code": vis_code,
        "vis_parity_ok": parity_ok,
        "sstv_mode": resolved_mode,
        "sstv_mode_slug": mode_slug,
        "width": out_w,
        "height": height,
        "lines_decoded": height,
        "expected_lines": expected_lines,
        "progress_pct": progress_pct,
        "slant_ppm": round(slant_clamped, 1),
        "recommended_params": {
            "sstv_mode": mode_slug,
            "slant_ppm": round(slant_clamped, 1),
        },
    }


# ===========================================================================
# 3B. NOAA APT WEATHER SATELLITE DECODER & ENCODER (2400 Hz AM, 4160 px/s)
# ===========================================================================

NOAA_APT_PIXEL_RATE = 4160
NOAA_APT_LINE_PIXELS = 2080  # 2.0 lines/sec (0.5 s/line)
NOAA_APT_SUBCARRIER_HZ = 2400.0

# Official NOAA KLM Section 4.2 Sync A (1040 Hz, 7 cycles) & Sync B (832 Hz, 7 cycles) 39-pixel templates
_NOAA_SYNC_A_BITS = np.array(
    [0, 0, 0, 0]
    + [1, 1, 0, 0] * 7
    + [0, 0, 0, 0, 0, 0, 0],
    dtype=np.float64,
)
_NOAA_SYNC_B_BITS = np.array(
    [0, 0, 0, 0]
    + [1, 1, 1, 0, 0] * 7,
    dtype=np.float64,
)
_NOAA_SYNC_A_TMPL = (_NOAA_SYNC_A_BITS - np.mean(_NOAA_SYNC_A_BITS)) / (np.linalg.norm(_NOAA_SYNC_A_BITS - np.mean(_NOAA_SYNC_A_BITS)) + 1e-12)
_NOAA_SYNC_B_TMPL = (_NOAA_SYNC_B_BITS - np.mean(_NOAA_SYNC_B_BITS)) / (np.linalg.norm(_NOAA_SYNC_B_BITS - np.mean(_NOAA_SYNC_B_BITS)) + 1e-12)


def _build_noaa_apt_test_frame(label: str = "NOAA-19 APT", height: int = 40) -> np.ndarray:
    """Synthesize a realistic dual-channel 2080-px NOAA APT weather satellite image frame (uint8)."""
    h = max(12, int(height))
    frame = np.zeros((h, NOAA_APT_LINE_PIXELS), dtype=np.uint8)

    # Channel A & B official Sync A (0..38) and Sync B (1040..1078)
    sync_a_u8 = np.where(_NOAA_SYNC_A_BITS > 0.5, 245, 12).astype(np.uint8)
    sync_b_u8 = np.where(_NOAA_SYNC_B_BITS > 0.5, 245, 12).astype(np.uint8)
    frame[:, 0:39] = sync_a_u8
    frame[:, 1040:1079] = sync_b_u8

    # Space A (black + minute tick) & Space B (white + minute tick)
    frame[:, 39:86] = 16
    frame[:, 1079:1126] = 238
    frame[0::12, 39:86] = 235
    frame[0::12, 1079:1126] = 20

    # Telemetry A & B calibrated grayscale step wedges (45 px wide)
    for y in range(h):
        wedge = int(((y // 4) % 8) * 34 + 12)
        frame[y, 995:1040] = wedge
        frame[y, 2035:2080] = 255 - wedge

    # Channel A (86..995, 909 px): Synthetic Earth ocean + coastline + swirling cyclone clouds
    yy, xx = np.mgrid[0:h, 0:909]
    yn = (yy / float(max(1, h - 1))) * 2.0 - 1.0
    xn = (xx / 908.0) * 2.0 - 1.0
    # Coastline / continent relief
    land = ((xn + 0.25 * np.sin(yn * 3.1)) > 0.15).astype(np.float64)
    ch_a = 38.0 + 62.0 * land + 14.0 * np.sin(xn * 9.0) * np.cos(yn * 5.0) * land
    # Spiral weather vortex
    r = np.hypot((xn + 0.18) * 1.6, yn * 1.1)
    theta = np.arctan2(yn * 1.1, (xn + 0.18) * 1.6)
    spiral = np.exp(-((r - 0.12) ** 2) / 0.28) * (0.55 + 0.45 * np.cos(2.0 * theta - 7.5 * r))
    clouds = np.clip(spiral * 1.15, 0.0, 1.0)
    ch_a = np.clip(ch_a * (1.0 - clouds) + 240.0 * clouds, 15.0, 248.0).astype(np.uint8)
    _draw_text_on_image(ch_a, label[:24], x0=24, y0=3, scale_x=4, scale_y=1, color=250)
    frame[:, 86:995] = ch_a

    # Channel B (1126..2035, 909 px): Matching Thermal IR cloud-top view (cold tops bright, warm sea dark)
    ch_b = 52.0 + 30.0 * land + 188.0 * (clouds ** 0.85)
    ch_b_u8 = np.clip(ch_b, 18.0, 248.0).astype(np.uint8)
    _draw_text_on_image(ch_b_u8, "IR CH4 THERMAL", x0=24, y0=3, scale_x=4, scale_y=1, color=245)
    frame[:, 1126:2035] = ch_b_u8
    return frame


def encode_noaa_apt(
    label: str = "NOAA-19 APT",
    sample_rate: int = 12000,
    height: int = 36,
    snr_db: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Synthesize authentic NOAA APT 2400 Hz AM subcarrier audio (4160 px/s, 2 lines/s) + reference uint8 frame."""
    frame = _build_noaa_apt_test_frame(label=label or "NOAA-19 APT", height=height)
    pix_stream = frame.reshape(-1).astype(np.float64) / 255.0
    # Add short random pre-roll (~0.18s) so Sync A cross-correlation proves true lock (not phase=0 accident!)
    pre_px = 740
    full_px = np.concatenate((np.full(pre_px, 0.25, dtype=np.float64), pix_stream))

    n_audio = int(round(full_px.size * float(sample_rate) / float(NOAA_APT_PIXEL_RATE)))
    src_t = np.arange(full_px.size, dtype=np.float64) / float(NOAA_APT_PIXEL_RATE)
    dst_t = np.arange(n_audio, dtype=np.float64) / float(sample_rate)
    env = np.interp(dst_t, src_t, full_px)

    # Official 87% AM modulation index on 2400 Hz subcarrier
    carrier = np.sin(2.0 * np.pi * NOAA_APT_SUBCARRIER_HZ * dst_t)
    sig = (0.13 + 0.87 * env) * carrier
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0), frame


def _noaa_apply_false_color(gray_2080: np.ndarray) -> np.ndarray:
    """Apply MSA Earth tinting to Channel A (left) and NOAA Thermal IR enhancement to Channel B (right)."""
    h, w = gray_2080.shape
    rgb = np.stack([gray_2080, gray_2080, gray_2080], axis=-1).copy()

    # Channel A (86..995): Maritime/land/cloud natural enhancement using Ch B thermal cue
    ch_a = gray_2080[:, 86:995].astype(np.float64) / 255.0
    ch_b = gray_2080[:, 1126:2035].astype(np.float64) / 255.0

    # Deep ocean (dark A & dark B) -> navy; land -> olive/tan; high clouds -> bright white
    cloud_w = np.clip((ch_a - 0.58) / 0.30, 0.0, 1.0)
    land_w = np.clip((ch_a - 0.22) / 0.36, 0.0, 1.0) * (1.0 - cloud_w)
    sea_w = np.clip(1.0 - land_w - cloud_w, 0.0, 1.0)

    r_a = sea_w * (18.0 + 30.0 * ch_a) + land_w * (70.0 + 135.0 * ch_a) + cloud_w * (215.0 + 40.0 * ch_a)
    g_a = sea_w * (42.0 + 55.0 * ch_a) + land_w * (95.0 + 115.0 * ch_a) + cloud_w * (222.0 + 33.0 * ch_a)
    b_a = sea_w * (92.0 + 110.0 * ch_a) + land_w * (52.0 + 68.0 * ch_a) + cloud_w * (232.0 + 23.0 * ch_a)
    rgb[:, 86:995, 0] = np.clip(r_a, 0.0, 255.0).astype(np.uint8)
    rgb[:, 86:995, 1] = np.clip(g_a, 0.0, 255.0).astype(np.uint8)
    rgb[:, 86:995, 2] = np.clip(b_a, 0.0, 255.0).astype(np.uint8)

    # Channel B (1126..2035): Classic meteorological IR thermal palette (deep navy -> teal -> gold -> crimson -> white)
    stops_x = np.array([0.0, 0.25, 0.50, 0.72, 0.88, 1.0], dtype=np.float64)
    stops_r = np.array([12.0, 22.0, 42.0, 232.0, 228.0, 252.0], dtype=np.float64)
    stops_g = np.array([20.0, 74.0, 152.0, 178.0, 56.0, 248.0], dtype=np.float64)
    stops_b = np.array([58.0, 138.0, 148.0, 44.0, 78.0, 255.0], dtype=np.float64)
    rgb[:, 1126:2035, 0] = np.clip(np.interp(ch_b, stops_x, stops_r), 0.0, 255.0).astype(np.uint8)
    rgb[:, 1126:2035, 1] = np.clip(np.interp(ch_b, stops_x, stops_g), 0.0, 255.0).astype(np.uint8)
    rgb[:, 1126:2035, 2] = np.clip(np.interp(ch_b, stops_x, stops_b), 0.0, 255.0).astype(np.uint8)
    return rgb


def _normalized_corr_1d(sig: np.ndarray, tmpl: np.ndarray) -> np.ndarray:
    """Fast normalized cross-correlation (Pearson r) of 1D signal against zero-mean unit-norm template."""
    m = tmpl.size
    if sig.size < m:
        return np.empty(0, dtype=np.float64)
    num = sp_signal.oaconvolve(sig, tmpl[::-1], mode="valid")
    cs1 = np.concatenate(([0.0], np.cumsum(sig)))
    cs2 = np.concatenate(([0.0], np.cumsum(sig * sig)))
    win_sum = cs1[m:] - cs1[:-m]
    win_sq = cs2[m:] - cs2[:-m]
    var = np.maximum(win_sq - (win_sum * win_sum) / float(m), 1e-12)
    return num / np.sqrt(var)


def decode_noaa_apt(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    false_color: bool = False,
    slant_ppm: float = 0.0,
) -> dict[str, Any]:
    """Demodulate NOAA 15/18/19 APT 2400 Hz AM subcarrier audio into a 2080-px dual-channel PNG (`image_b64`)."""
    slant_clamped = float(np.clip(float(slant_ppm or 0.0), -5000.0, 5000.0))
    x = _to_float_pcm(pcm_int16)
    if x.size < int(1.0 * sample_rate):
        return {
            "text": "",
            "image_b64": None,
            "image_mime": None,
            "width": 0,
            "height": 0,
            "lines_decoded": 0,
            "expected_lines": 600,
            "progress_pct": 0.0,
            "sync_a_locked": False,
            "sync_a_score": 0.0,
            "sync_b_score": 0.0,
            "false_color": bool(false_color),
            "subcarrier_hz": NOAA_APT_SUBCARRIER_HZ,
            "pixel_rate_hz": float(NOAA_APT_PIXEL_RATE),
            "recommended_params": {"false_color": bool(false_color)},
        }

    x = x - float(np.mean(x))
    nyq = 0.5 * float(sample_rate)

    # 1. Bandpass isolate 2400 Hz AM subcarrier + video sidebands (1000..3800 Hz)
    lo_f = max(400.0, min(1000.0, nyq * 0.4))
    hi_f = min(3800.0, nyq * 0.94)
    if hi_f <= lo_f + 200.0:
        xf = x
    else:
        sos_bp = sp_signal.butter(4, [lo_f / nyq, hi_f / nyq], btype="bandpass", output="sos")
        xf = _safe_sosfiltfilt(sos_bp, x)

    # 2. Hilbert AM envelope demodulation + anti-alias low-pass at ~1950 Hz (below 4160/2 Nyquist)
    n_fast = int(sp_fft.next_fast_len(xf.size))
    env = np.abs(sp_signal.hilbert(xf, N=n_fast)[: xf.size])
    if nyq > 2100.0:
        sos_lp = sp_signal.butter(4, min(1950.0, nyq * 0.9) / nyq, btype="low", output="sos")
        env = _safe_sosfiltfilt(sos_lp, env)

    # 3. Resample envelope to exact 4160 pixels/sec (applying optional slant PPM correction)
    eff_px_rate = float(NOAA_APT_PIXEL_RATE) * (1.0 + slant_clamped * 1e-6)
    n_px = int(math.floor(env.size * eff_px_rate / float(sample_rate)))
    if n_px < NOAA_APT_LINE_PIXELS:
        return {
            "text": "",
            "image_b64": None,
            "image_mime": None,
            "width": 0,
            "height": 0,
            "lines_decoded": 0,
            "expected_lines": 600,
            "progress_pct": 0.0,
            "sync_a_locked": False,
            "sync_a_score": 0.0,
            "sync_b_score": 0.0,
            "false_color": bool(false_color),
            "subcarrier_hz": NOAA_APT_SUBCARRIER_HZ,
            "pixel_rate_hz": float(NOAA_APT_PIXEL_RATE),
            "recommended_params": {"false_color": bool(false_color)},
        }

    src_idx = np.arange(n_px, dtype=np.float64) * (float(sample_rate) / eff_px_rate)
    px = np.interp(src_idx, np.arange(env.size, dtype=np.float64), env)

    # 4. Official 1040 Hz Sync A cross-correlation folded modulo 2080 px for rock-solid line phase lock
    corr_a = _normalized_corr_1d(px, _NOAA_SYNC_A_TMPL)
    corr_b = _normalized_corr_1d(px, _NOAA_SYNC_B_TMPL)
    n_fold = corr_a.size // NOAA_APT_LINE_PIXELS
    if n_fold >= 1:
        folded = corr_a[: n_fold * NOAA_APT_LINE_PIXELS].reshape(n_fold, NOAA_APT_LINE_PIXELS)
        fold_mean = np.mean(folded, axis=0)
        phase0 = int(np.argmax(fold_mean))
    else:
        phase0 = int(np.argmax(corr_a)) if corr_a.size else 0

    # 5. Track each scanline with fine +/-20 px Sync A lock to eliminate clock drift / Doppler slant
    rows_f: list[np.ndarray] = []
    sync_a_scores: list[float] = []
    sync_b_scores: list[float] = []
    pos = phase0
    while pos + NOAA_APT_LINE_PIXELS <= px.size and len(rows_f) < 1200:
        lo_s = max(0, pos - 20)
        hi_s = min(corr_a.size, pos + 21)
        if hi_s > lo_s:
            local_seg = corr_a[lo_s:hi_s]
            pk_rel = int(np.argmax(local_seg))
            pk_val = float(local_seg[pk_rel])
            if pk_val >= 0.40:
                pos = lo_s + pk_rel
            sync_a_scores.append(pk_val)
        else:
            sync_a_scores.append(0.0)

        if pos + NOAA_APT_LINE_PIXELS > px.size:
            break
        b_idx = pos + 1040
        if 0 <= b_idx < corr_b.size:
            b_lo = max(0, b_idx - 4)
            b_hi = min(corr_b.size, b_idx + 5)
            sync_b_scores.append(float(np.max(corr_b[b_lo:b_hi])))

        rows_f.append(px[pos : pos + NOAA_APT_LINE_PIXELS])
        pos += NOAA_APT_LINE_PIXELS

    if not rows_f:
        return {
            "text": "",
            "image_b64": None,
            "image_mime": None,
            "width": 0,
            "height": 0,
            "lines_decoded": 0,
            "expected_lines": 600,
            "progress_pct": 0.0,
            "sync_a_locked": False,
            "sync_a_score": 0.0,
            "sync_b_score": 0.0,
            "false_color": bool(false_color),
            "subcarrier_hz": NOAA_APT_SUBCARRIER_HZ,
            "pixel_rate_hz": float(NOAA_APT_PIXEL_RATE),
            "recommended_params": {"false_color": bool(false_color)},
        }

    mat = np.stack(rows_f, axis=0)
    p_lo = float(np.percentile(mat, 1.0))
    p_hi = float(np.percentile(mat, 99.0))
    span = max(p_hi - p_lo, 1e-6)
    gray_u8 = np.round(np.clip((mat - p_lo) / span, 0.0, 1.0) * 255.0).astype(np.uint8)

    img_out = _noaa_apply_false_color(gray_u8) if false_color else gray_u8
    png_bytes = encode_png_bytes(img_out)
    img_b64 = base64.b64encode(png_bytes).decode("ascii")

    n_lines = int(gray_u8.shape[0])
    mean_sa = float(np.mean(sync_a_scores)) if sync_a_scores else 0.0
    mean_sb = float(np.mean(sync_b_scores)) if sync_b_scores else 0.0
    sync_locked = bool(mean_sa >= 0.42)
    expected_lines = max(n_lines, 600)
    progress_pct = round(min(100.0, (n_lines / float(expected_lines)) * 100.0), 1)
    color_label = "False-Color Thermal" if false_color else "Dual-Ch Grayscale"
    summary = (
        f"NOAA APT 2080x{n_lines} ({color_label}) | "
        f"SyncA={'LOCK' if sync_locked else 'free'} ({mean_sa:.2f}) SyncB={mean_sb:.2f}"
    )
    return {
        "text": summary,
        "image_b64": img_b64,
        "image_mime": "image/png",
        "width": NOAA_APT_LINE_PIXELS,
        "height": n_lines,
        "lines_decoded": n_lines,
        "expected_lines": expected_lines,
        "progress_pct": progress_pct,
        "sync_a_locked": sync_locked,
        "sync_a_score": round(mean_sa, 3),
        "sync_b_score": round(mean_sb, 3),
        "false_color": bool(false_color),
        "subcarrier_hz": NOAA_APT_SUBCARRIER_HZ,
        "pixel_rate_hz": float(NOAA_APT_PIXEL_RATE),
        "slant_ppm": round(slant_clamped, 1),
        "recommended_params": {"false_color": bool(false_color)},
    }


# ===========================================================================
# 4. ATOMIC TIME SIGNAL DECODERS (CHU / DCF77 / WWV)
# ===========================================================================


def _bcd_byte(hi_digit: int, lo_digit: int) -> int:
    return ((hi_digit & 0x0F) << 4) | (lo_digit & 0x0F)


def encode_chu(
    day_of_year: int = 185,
    hour: int = 14,
    minute: int = 32,
    second: int = 35,
    sample_rate: int = 12000,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize authentic CHU Canada 300-baud Bell 103 FSK (2025/2225 Hz) 10-byte BCD Format A frame."""
    d_h, rem = divmod(int(day_of_year), 100)
    d_t, d_o = divmod(rem, 10)
    h_t, h_o = divmod(int(hour), 10)
    m_t, m_o = divmod(int(minute), 10)
    s_t, s_o = divmod(int(second), 10)

    # Official NRC CHU Format A: 5 BCD bytes repeated twice (10 bytes total)
    # Nibbles transmitted high-digit in low nibble or high nibble; standard CHU: `6 d_h | d_t d_o | h_t h_o | m_t m_o | s_t s_o`
    five = bytes(
        [
            _bcd_byte(6, d_h),
            _bcd_byte(d_t, d_o),
            _bcd_byte(h_t, h_o),
            _bcd_byte(m_t, m_o),
            _bcd_byte(s_t, s_o),
        ]
    )
    frame10 = five + five  # Format A exact duplicate verification

    bit_s = 1.0 / 300.0
    bits: list[tuple[int, float]] = [(1, 0.133)]  # Leading Mark carrier (2225 Hz)
    for byte in frame10:
        bits.append((0, bit_s))  # Start bit (Space = 2025 Hz)
        for b in range(8):
            bits.append(((byte >> b) & 1, bit_s))
        bits.append((1, bit_s * 2.0))  # 2 Stop bits (Mark = 2225 Hz)
    bits.append((1, 0.10))

    sig = _synth_cpfsk(bits, sample_rate, mark_hz=2225.0, space_hz=2025.0)
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0)


def decode_chu(pcm_int16: np.ndarray, sample_rate: int = 12000) -> dict[str, Any]:
    """Decode CHU Canada 300-baud Bell 103 FSK (2025/2225 Hz) 10-byte BCD time frame."""
    x = _to_float_pcm(pcm_int16)
    spb = float(sample_rate) / 300.0  # 40 samples at 12 kHz
    if x.size < int(spb * 80):
        return {"detected": False, "standard": "CHU", "text": "", "utc_timestamp": None}

    x = x - float(np.mean(x))
    t = np.arange(x.size, dtype=np.float64) / float(sample_rate)
    win = max(5, int(round(0.85 * spb)))
    if win % 2 == 0:
        win += 1
    k = np.hanning(win + 2)[1:-1]
    k = k / float(np.sum(k))

    z_m = x * np.exp(-1j * 2.0 * np.pi * 2225.0 * t)
    z_s = x * np.exp(-1j * 2.0 * np.pi * 2025.0 * t)
    env_m = np.hypot(np.convolve(z_m.real, k, mode="same"), np.convolve(z_m.imag, k, mode="same"))
    env_s = np.hypot(np.convolve(z_s.real, k, mode="same"), np.convolve(z_s.imag, k, mode="same"))
    metric = env_m - env_s

    # UART 8N2 framer (1 start=0, 8 data LSB-first, 2 stop=1)
    n = metric.size
    decoded_bytes: list[int] = []
    i = 0
    seen_mark = False
    while i < n - int(10.5 * spb):
        if metric[i] > 0.0:
            seen_mark = True
            i += 1
            continue
        if not seen_mark:
            i += 1
            continue
        start_mid = int(round(i + 0.5 * spb))
        stop1 = int(round(i + 9.5 * spb))
        stop2 = int(round(i + 10.5 * spb))
        if stop2 >= n:
            break
        if metric[start_mid] >= 0.0:
            i += max(1, int(0.1 * spb))
            continue
        val = 0
        for b in range(8):
            if metric[int(round(i + (1.5 + b) * spb))] > 0.0:
                val |= 1 << b
        if metric[stop1] <= 0.0 or metric[stop2] <= 0.0:
            i += max(1, int(0.25 * spb))
            continue
        decoded_bytes.append(val)
        i = stop1
        seen_mark = True

    # Scan for valid 10-byte CHU Format A (bytes[0:5] == bytes[5:10]) or Format B (complement)
    for start in range(0, max(0, len(decoded_bytes) - 9)):
        blk = decoded_bytes[start : start + 10]
        first5 = blk[:5]
        second5 = blk[5:]
        is_fmt_a = (first5 == second5) and (((first5[0] >> 4) & 0x0F) == 6)
        is_fmt_b = all(((a ^ b) & 0xFF) == 0xFF for a, b in zip(first5, second5))
        if is_fmt_a:
            d_h = first5[0] & 0x0F
            d_t, d_o = (first5[1] >> 4) & 0x0F, first5[1] & 0x0F
            h_t, h_o = (first5[2] >> 4) & 0x0F, first5[2] & 0x0F
            m_t, m_o = (first5[3] >> 4) & 0x0F, first5[3] & 0x0F
            s_t, s_o = (first5[4] >> 4) & 0x0F, first5[4] & 0x0F
            if all(v <= 9 for v in (d_h, d_t, d_o, h_t, h_o, m_t, m_o, s_t, s_o)):
                doy = d_h * 100 + d_t * 10 + d_o
                hh = h_t * 10 + h_o
                mm = m_t * 10 + m_o
                ss = s_t * 10 + s_o
                if 1 <= doy <= 366 and hh <= 23 and mm <= 59 and ss <= 60:
                    ts = f"DOY {doy:03d} {hh:02d}:{mm:02d}:{ss:02d} UTC"
                    return {
                        "detected": True,
                        "standard": "CHU",
                        "format": "A",
                        "day_of_year": doy,
                        "hour": hh,
                        "minute": mm,
                        "second": ss,
                        "utc_timestamp": ts,
                        "parity_ok": True,
                        "raw_hex": bytes(blk).hex().upper(),
                        "text": f"CHU {ts} (300bd Bell 103 Format A verified)",
                    }
        elif is_fmt_b:
            return {
                "detected": True,
                "standard": "CHU",
                "format": "B",
                "utc_timestamp": None,
                "parity_ok": True,
                "raw_hex": bytes(blk).hex().upper(),
                "text": f"CHU Format B AUX frame verified ({bytes(blk).hex().upper()})",
            }

    return {
        "detected": False,
        "standard": "CHU",
        "text": "",
        "utc_timestamp": None,
        "bytes_decoded": len(decoded_bytes),
    }


def _pack_bcd_bits(val: int, weights: tuple[int, ...]) -> list[int]:
    """Encode an integer into DCF77/WWV LSB-first weighted BCD bits."""
    # Split tens/ones cleanly for standard BCD
    out: list[int] = []
    if len(weights) <= 4:
        for i in range(len(weights)):
            out.append((val >> i) & 1)
        return out
    ones = val % 10
    tens = val // 10
    for i in range(4):
        out.append((ones >> i) & 1)
    for i in range(len(weights) - 4):
        out.append((tens >> i) & 1)
    return out


def encode_dcf77(
    year: int = 26,
    month: int = 7,
    day: int = 4,
    dow: int = 6,
    hour: int = 14,
    minute: int = 32,
    sample_rate: int = 12000,
    carrier_hz: float = 800.0,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize a full 60-second DCF77 AM pulse-width (100ms=0, 200ms=1) BCD minute frame."""
    bits = [0] * 59
    bits[17] = 0  # CEST=0, CET=1 (UTC+1)
    bits[18] = 1
    bits[20] = 1  # Start of time info

    min_bits = _pack_bcd_bits(int(minute), (1, 2, 4, 8, 10, 20, 40))
    bits[21:28] = min_bits
    bits[28] = sum(min_bits) & 1  # P1 even parity

    hr_bits = _pack_bcd_bits(int(hour), (1, 2, 4, 8, 10, 20))
    bits[29:35] = hr_bits
    bits[35] = sum(hr_bits) & 1  # P2 even parity

    day_bits = _pack_bcd_bits(int(day), (1, 2, 4, 8, 10, 20))
    dow_bits = _pack_bcd_bits(int(dow), (1, 2, 4))
    mon_bits = _pack_bcd_bits(int(month), (1, 2, 4, 8, 10))
    yr_bits = _pack_bcd_bits(int(year) % 100, (1, 2, 4, 8, 10, 20, 40, 80))
    bits[36:42] = day_bits
    bits[42:45] = dow_bits
    bits[45:50] = mon_bits
    bits[50:58] = yr_bits
    bits[58] = sum(bits[36:58]) & 1  # P3 even parity

    # Synthesize 60 seconds: sec 0..58 have 100ms (0) or 200ms (1) drop to 20% amplitude; sec 59 is full carrier (minute mark)
    n_sec = int(sample_rate)
    env = np.ones(60 * n_sec, dtype=np.float64)
    for sec in range(59):
        dip_ms = 0.200 if bits[sec] else 0.100
        dip_n = int(round(dip_ms * sample_rate))
        env[sec * n_sec : sec * n_sec + dip_n] = 0.18

    t = np.arange(env.size, dtype=np.float64) / float(sample_rate)
    sig = env * np.sin(2.0 * np.pi * float(carrier_hz) * t)
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0)


def decode_dcf77(pcm_int16: np.ndarray, sample_rate: int = 12000) -> dict[str, Any]:
    """Decode DCF77 AM pulse-width (100ms=0, 200ms=1) 59-bit BCD time frame."""
    x = _to_float_pcm(pcm_int16)
    if x.size < int(5.0 * sample_rate):
        return {"detected": False, "standard": "DCF77", "text": "", "utc_timestamp": None}

    x = x - float(np.mean(x))
    # Extract smoothed AM carrier envelope via Hilbert transform (decimated to 100 Hz = 10 ms/bin!)
    analytic = sp_signal.hilbert(x)
    env = np.abs(analytic)
    win = max(5, int(round(0.015 * sample_rate)))
    env_s = np.convolve(env, np.ones(win, dtype=np.float64) / float(win), mode="same")
    decim = max(1, int(round(sample_rate / 100.0)))  # 100 Hz envelope (10 ms resolution)
    fs_env = float(sample_rate) / float(decim)
    e100 = env_s[::decim]

    p_hi = float(np.percentile(e100, 90.0))
    p_lo = float(np.percentile(e100, 5.0))
    if p_hi < 1e-4 or (p_lo / max(p_hi, 1e-9)) > 0.65:
        return {"detected": False, "standard": "DCF77", "text": "", "utc_timestamp": None}

    thr = 0.5 * (p_hi + p_lo)
    dipped = e100 < thr

    # Measure all dip intervals `(start_s, duration_ms)`
    changes = np.flatnonzero(np.diff(dipped.astype(np.int8)) != 0) + 1
    starts = np.concatenate(([0], changes))
    ends = np.concatenate((changes, [dipped.size]))
    pulses: list[tuple[float, float]] = []
    for s, e in zip(starts, ends):
        if dipped[s]:
            dur_ms = ((e - s) / fs_env) * 1000.0
            if 60.0 <= dur_ms <= 280.0:
                pulses.append((s / fs_env, dur_ms))

    if len(pulses) < 4:
        return {"detected": False, "standard": "DCF77", "text": "", "utc_timestamp": None}

    # Verify ~1.0s pulse spacing
    gaps = np.diff([p[0] for p in pulses])
    valid_1hz = np.sum((gaps >= 0.85) & (gaps <= 1.15))
    if valid_1hz < max(3, int(0.6 * len(gaps))):
        return {"detected": False, "standard": "DCF77", "text": "", "utc_timestamp": None}

    # Classify each pulse as bit 0 (<= 150ms) or bit 1 (> 150ms)
    pulse_bits = [1 if dur >= 150.0 else 0 for _, dur in pulses]

    # If full 59-bit minute frame is present, decode exact BCD date/time + verify P1/P2/P3 parity!
    if len(pulse_bits) >= 59:
        # Locate minute boundary (gap ~2.0s) or start at index 0 if frame starts at second 0
        start_idx = 0
        for g_i, g in enumerate(gaps):
            if 1.75 <= g <= 2.25 and (g_i + 1 + 59) <= len(pulse_bits):
                start_idx = g_i + 1
                break
        b = pulse_bits[start_idx : start_idx + 59]
        if len(b) == 59 and b[20] == 1:
            p1_ok = (sum(b[21:28]) & 1) == b[28]
            p2_ok = (sum(b[29:35]) & 1) == b[35]
            p3_ok = (sum(b[36:58]) & 1) == b[58]
            if p1_ok and p2_ok and p3_ok:
                def _u(sl: list[int], w: tuple[int, ...]) -> int:
                    return sum(bit * wt for bit, wt in zip(sl, w))

                minute = _u(b[21:28], (1, 2, 4, 8, 10, 20, 40))
                hour = _u(b[29:35], (1, 2, 4, 8, 10, 20))
                day = _u(b[36:42], (1, 2, 4, 8, 10, 20))
                dow = _u(b[42:45], (1, 2, 4))
                month = _u(b[45:50], (1, 2, 4, 8, 10))
                year = 2000 + _u(b[50:58], (1, 2, 4, 8, 10, 20, 40, 80))
                tz = "CEST" if b[17] else "CET"
                ts = f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d} {tz}"
                return {
                    "detected": True,
                    "standard": "DCF77",
                    "year": year,
                    "month": month,
                    "day": day,
                    "dow": dow,
                    "hour": hour,
                    "minute": minute,
                    "timezone": tz,
                    "parity_ok": True,
                    "utc_timestamp": ts,
                    "pulses_decoded": len(pulse_bits),
                    "text": f"DCF77 {ts} (P1/P2/P3 parity OK)",
                }

    # Partial live capture (< 59s): report detected 1 Hz pulse-width bits honestly
    bit_str = "".join(str(v) for v in pulse_bits)
    return {
        "detected": True,
        "standard": "DCF77",
        "parity_ok": False,
        "utc_timestamp": None,
        "pulses_decoded": len(pulse_bits),
        "partial_bits": bit_str,
        "text": f"DCF77 1 Hz AM pulse-width stream locked ({len(pulse_bits)}/59 bits: {bit_str[:24]}...)",
    }


def encode_wwv(
    duration_s: float = 10.0,
    sample_rate: int = 12000,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize WWV / WWVH 100 Hz BCD subcarrier time code pulses (170ms=0, 470ms=1, 770ms=marker)."""
    n_secs = max(4, int(round(duration_s)))
    n_sec = int(sample_rate)
    env = np.full(n_secs * n_sec, 0.20, dtype=np.float64)
    pattern = [0.770, 0.170, 0.470, 0.170, 0.470, 0.170, 0.170, 0.470, 0.170, 0.770]
    for s in range(n_secs):
        dur = pattern[s % len(pattern)]
        n_hi = int(round(dur * sample_rate))
        env[s * n_sec : s * n_sec + n_hi] = 1.0
    t = np.arange(env.size, dtype=np.float64) / float(sample_rate)
    sig = env * np.sin(2.0 * np.pi * 100.0 * t)
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=20000.0)


def decode_wwv(pcm_int16: np.ndarray, sample_rate: int = 12000) -> dict[str, Any]:
    """Detect WWV / WWVH 100 Hz BCD subcarrier & decode 170ms/470ms/770ms BCD pulse symbols."""
    x = _to_float_pcm(pcm_int16)
    if x.size < int(3.0 * sample_rate):
        return {"detected": False, "standard": "WWV", "text": "", "snr_100hz_db": 0.0}

    x = x - float(np.mean(x))
    # Verify strong 100 Hz subcarrier presence via Goertzel bank vs neighboring frequencies
    decim = max(1, int(sample_rate // 1000))
    xd = x[::decim]
    fs_d = int(round(sample_rate / decim))
    p = _goertzel_bank_vectorized(xd, [100.0, 75.0, 85.0, 115.0, 125.0, 150.0], fs_d, apply_hann=True)
    p100 = float(p[0])
    noise_ref = float(np.median(p[1:])) + 1e-20
    snr_db = 10.0 * math.log10(max(p100, 1e-20) / noise_ref)
    if snr_db < 10.0:
        return {"detected": False, "standard": "WWV", "text": "", "snr_100hz_db": round(snr_db, 1)}

    # Quadrature 100 Hz envelope at 100 Hz sample rate
    t = np.arange(x.size, dtype=np.float64) / float(sample_rate)
    z = x * np.exp(-1j * 2.0 * np.pi * 100.0 * t)
    win = max(5, int(round(0.04 * sample_rate)))
    k = np.ones(win, dtype=np.float64) / float(win)
    env = np.hypot(np.convolve(z.real, k, mode="same"), np.convolve(z.imag, k, mode="same"))
    step = max(1, int(round(sample_rate / 100.0)))
    e100 = env[::step]
    fs_e = float(sample_rate) / float(step)
    thr = 0.5 * (float(np.percentile(e100, 90.0)) + float(np.percentile(e100, 10.0)))
    high = e100 > thr

    changes = np.flatnonzero(np.diff(high.astype(np.int8)) != 0) + 1
    starts = np.concatenate(([0], changes))
    ends = np.concatenate((changes, [high.size]))
    symbols: list[str] = []
    for s, e in zip(starts, ends):
        if high[s]:
            dur_ms = ((e - s) / fs_e) * 1000.0
            if 100.0 <= dur_ms <= 320.0:
                symbols.append("0")
            elif 320.0 < dur_ms <= 620.0:
                symbols.append("1")
            elif 620.0 < dur_ms <= 900.0:
                symbols.append("P")

    if len(symbols) < 3:
        return {"detected": False, "standard": "WWV", "text": "", "snr_100hz_db": round(snr_db, 1)}

    sym_str = "".join(symbols)
    return {
        "detected": True,
        "standard": "WWV",
        "snr_100hz_db": round(snr_db, 1),
        "symbols_decoded": len(symbols),
        "bcd_symbols": sym_str,
        "utc_timestamp": None,
        "text": f"WWV 100 Hz BCD subcarrier detected (SNR {snr_db:.1f} dB, symbols: {sym_str})",
    }


def decode_time_signal(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    standard: str = "auto",
) -> dict[str, Any]:
    """Unified atomic time-signal decoder supporting CHU (300bd FSK), DCF77 (AM BCD), and WWV (100Hz BCD)."""
    std = (standard or "auto").strip().lower()

    def _with_rec(res: dict[str, Any]) -> dict[str, Any]:
        if res.get("detected") and res.get("standard"):
            res = {**res, "recommended_params": {"standard": str(res["standard"]).lower()}}
        return res

    if std == "chu":
        return _with_rec(decode_chu(pcm_int16, sample_rate))
    if std == "dcf77":
        return _with_rec(decode_dcf77(pcm_int16, sample_rate))
    if std in ("wwv", "wwvh"):
        return _with_rec(decode_wwv(pcm_int16, sample_rate))

    # Auto-detect order: CHU (fast FSK) -> WWV (100 Hz subcarrier) -> DCF77 (1 Hz AM pulse)
    for fn in (decode_chu, decode_wwv, decode_dcf77):
        res = fn(pcm_int16, sample_rate)
        if res.get("detected"):
            return _with_rec(res)
    return {
        "detected": False,
        "standard": "auto",
        "utc_timestamp": None,
        "text": "",
    }


# ===========================================================================
# 5. WEAK-SIGNAL SYNC & TONE EXTRACTOR (FT8 / JS8Call Costas + WSPR 4-FSK)
# ===========================================================================

FT8_COSTAS: tuple[int, ...] = (3, 1, 4, 0, 6, 5, 2)
JS8_COSTAS_A: tuple[int, ...] = (4, 2, 5, 6, 1, 3, 0)
FT8_BAUD = 6.25  # 1920 samples/symbol at 12000 Hz, 6.25 Hz tone spacing
WSPR_BAUD = 12000.0 / 8192.0  # 1.46484375 Hz exact tone spacing & baud rate

# Official K1JT 162-bit WSPR pseudo-random sync vector
WSPR_SYNC_VECTOR: tuple[int, ...] = (
    1, 1, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 1, 1, 1, 0, 0, 0, 1, 0,
    0, 1, 0, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 1, 0, 1,
    0, 0, 0, 0, 0, 0, 1, 0, 1, 1, 0, 0, 1, 1, 0, 1, 0, 0, 0, 1,
    1, 0, 1, 0, 0, 0, 0, 1, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 0, 1,
    0, 0, 1, 0, 1, 1, 0, 0, 0, 1, 1, 0, 1, 0, 1, 0, 0, 0, 1, 0,
    0, 0, 0, 0, 1, 0, 0, 1, 0, 0, 1, 1, 1, 0, 1, 1, 0, 0, 1, 1,
    0, 1, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 0, 1, 0, 0, 1, 1,
    0, 0, 0, 0, 0, 0, 0, 1, 1, 0, 1, 0, 1, 1, 0, 0, 0, 1, 1, 0,
    0, 0,
)


def encode_ft8_sync(
    base_freq_hz: float = 1200.0,
    sample_rate: int = 12000,
    time_offset_s: float = 0.5,
    mode: str = "ft8",
    payload_seed: int = 73,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize an authentic 79-symbol FT8 (or JS8) 8-FSK burst with 3x 7-symbol Costas sync arrays."""
    costas = JS8_COSTAS_A if mode.lower().startswith("js8") else FT8_COSTAS
    rng = np.random.default_rng(payload_seed)
    data1 = [int(v) for v in rng.integers(0, 8, size=29)]
    data2 = [int(v) for v in rng.integers(0, 8, size=29)]
    symbols = list(costas) + data1 + list(costas) + data2 + list(costas)
    assert len(symbols) == 79

    sym_s = 1.0 / FT8_BAUD  # 0.160 s
    freq_segs: list[np.ndarray] = []
    acc = 0.0
    emitted = 0
    for s in symbols:
        acc += sym_s * sample_rate
        n_samp = int(round(acc)) - emitted
        emitted += n_samp
        freq_segs.append(np.full(n_samp, float(base_freq_hz) + s * FT8_BAUD, dtype=np.float64))

    freq_t = np.concatenate(freq_segs)
    phase = 2.0 * np.pi * np.cumsum(freq_t) / float(sample_rate)
    body = np.sin(phase)

    lead = np.zeros(max(0, int(round(time_offset_s * sample_rate))), dtype=np.float64)
    tail = np.zeros(int(round(0.32 * sample_rate)), dtype=np.float64)
    sig = np.concatenate((lead, body, tail))
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=20000.0)


def encode_wspr_sync(
    base_freq_hz: float = 1500.0,
    sample_rate: int = 12000,
    num_symbols: int = 40,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize a genuine 4-FSK WSPR burst (1.46484375 Hz spacing) embedding the official WSPR sync vector."""
    n_syms = max(16, min(162, int(num_symbols)))
    rng = np.random.default_rng(101)
    sym_s = 1.0 / WSPR_BAUD
    freq_segs: list[np.ndarray] = []
    acc = 0.0
    emitted = 0
    for i in range(n_syms):
        data_bit = int(rng.integers(0, 2))
        sync_bit = WSPR_SYNC_VECTOR[i]
        tone_idx = 2 * data_bit + sync_bit  # Official WSPR mapping: tone = 2*data + sync
        acc += sym_s * sample_rate
        n_samp = int(round(acc)) - emitted
        emitted += n_samp
        freq_segs.append(np.full(n_samp, float(base_freq_hz) + tone_idx * WSPR_BAUD, dtype=np.float64))

    freq_t = np.concatenate(freq_segs)
    phase = 2.0 * np.pi * np.cumsum(freq_t) / float(sample_rate)
    sig = _add_awgn(np.sin(phase), snr_db)
    return _float_to_int16(sig, peak_scale=20000.0)


def _detect_ft8_js8(x: np.ndarray, sample_rate: int, submode: str = "auto") -> dict[str, Any]:
    """2D Costas 7x7 sync correlator for FT8 & JS8Call 8-FSK (6.25 Hz spacing)."""
    n_sym = max(64, int(round(sample_rate / FT8_BAUD)))  # 1920 @ 12 kHz
    if x.size < n_sym * 8:
        return {"detected": False, "mode": "FT8"}

    # Exact 6.25 Hz bin spacing via FFT length = n_sym, half-symbol time step for 0.08s sync resolution
    hop = max(32, n_sym // 2)
    n_frames = (x.size - n_sym) // hop + 1
    if n_frames < 14:
        return {"detected": False, "mode": "FT8"}

    win = np.hanning(n_sym)
    df = float(sample_rate) / float(n_sym)  # Exact 6.25 Hz at 12 kHz
    f_lo_bin = max(1, int(round(200.0 / df)))
    f_hi_bin = min(n_sym // 2 - 10, int(round(3000.0 / df)))
    n_fbins = f_hi_bin - f_lo_bin
    if n_fbins < 16:
        return {"detected": False, "mode": "FT8"}

    # Compute spectrogram power (time_frames x freq_bins)
    spec = np.empty((n_frames, n_fbins), dtype=np.float64)
    for fi in range(n_frames):
        seg = x[fi * hop : fi * hop + n_sym] * win
        fft_mag = np.abs(np.fft.rfft(seg))
        spec[fi] = (fft_mag[f_lo_bin:f_hi_bin] ** 2)

    # Normalize per-frame by median noise floor across band so sync score = direct SNR ratio
    noise_floor = np.median(spec, axis=1, keepdims=True) + 1e-20
    spec_norm = np.log1p(spec / noise_floor)

    # Determine whether full 79-symbol 3-Costas frame fits (79*2 - 1 = 157 half-sym steps)
    full_frame_steps = 78 * 2  # offset to last symbol of 3rd Costas
    candidates_modes: list[tuple[str, tuple[int, ...]]] = []
    if submode in ("auto", "ft8"):
        candidates_modes.append(("FT8", FT8_COSTAS))
    if submode in ("auto", "js8", "js8call"):
        candidates_modes.append(("JS8", JS8_COSTAS_A))

    best: dict[str, Any] | None = None
    for mode_name, costas in candidates_modes:
        if n_frames > full_frame_steps + 1:
            sync_offsets = [0, 36, 72]
            t_limit = n_frames - full_frame_steps
        else:
            sync_offsets = [0]
            t_limit = n_frames - 14
        if t_limit <= 0:
            continue

        # Vectorized 2D Costas matched filter across all (t0, f0)
        f_limit = n_fbins - 8
        score_map = np.zeros((t_limit, f_limit), dtype=np.float64)
        for blk_off in sync_offsets:
            for k, tone in enumerate(costas):
                t_slice = slice(2 * (blk_off + k), 2 * (blk_off + k) + t_limit)
                # Signal on expected Costas tone minus average of other 7 tones!
                sig_p = spec_norm[t_slice, tone : tone + f_limit]
                band_sum = np.zeros_like(sig_p)
                for alt in range(8):
                    band_sum += spec_norm[t_slice, alt : alt + f_limit]
                other_avg = (band_sum - sig_p) / 7.0
                score_map += sig_p - other_avg

        best_flat = int(np.argmax(score_map))
        best_t, best_f = divmod(best_flat, f_limit)
        best_val = float(score_map[best_t, best_f])
        med_val = float(np.median(score_map))
        mad_val = float(np.median(np.abs(score_map - med_val))) * 1.4826 + 1e-9
        z_score = (best_val - med_val) / mad_val

        # Extract symbols & verify Costas matches
        n_extract = 79 if len(sync_offsets) == 3 else min(79, (n_frames - best_t) // 2)
        syms: list[int] = []
        sig_power_sum = 0.0
        noise_power_sum = 0.0
        for s_i in range(n_extract):
            ti = best_t + 2 * s_i
            if ti >= n_frames:
                break
            tones8 = spec[ti, best_f : best_f + 8]
            pk = int(np.argmax(tones8))
            syms.append(pk)
            sig_power_sum += float(tones8[pk])
            noise_power_sum += float(noise_floor[ti, 0])

        costas_total = 7 * len(sync_offsets)
        costas_matches = 0
        for blk_off in sync_offsets:
            for k, tone in enumerate(costas):
                if blk_off + k < len(syms) and syms[blk_off + k] == tone:
                    costas_matches += 1

        # Compute standard 2500 Hz reference SNR (WSJT-X convention: 10*log10(P_sig / P_noise_2500Hz))
        bin_snr = (sig_power_sum / max(len(syms), 1)) / max(noise_power_sum / max(len(syms), 1), 1e-20)
        snr_2500_db = 10.0 * math.log10(max(bin_snr * (FT8_BAUD / 2500.0), 1e-6))

        base_hz = (f_lo_bin + best_f) * df
        time_off_s = (best_t * hop) / float(sample_rate)
        detected = (z_score >= 6.0) and (costas_matches >= max(5, int(0.65 * costas_total)))

        cand = {
            "detected": detected,
            "mode": mode_name,
            "base_freq_hz": round(base_hz, 2),
            "tone_spacing_hz": FT8_BAUD,
            "time_offset_s": round(time_off_s, 3),
            "snr_db": round(snr_2500_db, 1),
            "z_score": round(z_score, 1),
            "costas_matches": costas_matches,
            "costas_total": costas_total,
            "symbols_extracted": len(syms),
            "symbol_preview": "".join(str(v) for v in syms[:32]),
            "text": (
                f"{mode_name} 8-FSK sync LOCKED @ {base_hz:.1f} Hz (dt={time_off_s:+.2f}s, "
                f"SNR={snr_2500_db:+.1f} dB, Costas {costas_matches}/{costas_total}, "
                f"{len(syms)} symbols) — full LDPC(174,91) payload requires UTC-synced WSJT-X"
                if detected
                else ""
            ),
        }
        if best is None or cand["z_score"] > best["z_score"]:
            best = cand

    return best or {"detected": False, "mode": "FT8", "text": ""}


def _detect_wspr(x: np.ndarray, sample_rate: int) -> dict[str, Any]:
    """WSPR 4-FSK (1.46484375 Hz spacing) sync-vector correlator."""
    n_sym = max(128, int(round(sample_rate / WSPR_BAUD)))  # 8192 @ 12 kHz
    if x.size < n_sym * 12:
        return {"detected": False, "mode": "WSPR", "text": ""}

    n_syms = min(162, x.size // n_sym)
    # Exact rectangular window is the orthogonal matched filter for 1-bin-spaced WSPR 4-FSK (sinc(k)=0 at integer k!)
    df = float(sample_rate) / float(n_sym)  # Exact 1.46484375 Hz at 12 kHz
    f_lo_bin = max(1, int(round(200.0 / df)))
    f_hi_bin = min(n_sym // 2 - 6, int(round(3000.0 / df)))
    n_fbins = f_hi_bin - f_lo_bin
    if n_fbins < 8:
        return {"detected": False, "mode": "WSPR", "text": ""}

    spec = np.empty((n_syms, n_fbins), dtype=np.float64)
    for si in range(n_syms):
        seg = x[si * n_sym : (si + 1) * n_sym]
        mag = np.abs(np.fft.rfft(seg))
        spec[si] = mag[f_lo_bin:f_hi_bin] ** 2

    # Floor noise reference at -60 dBc so noiseless 16-bit synthetic captures don't inflate MAD from quantization sidelobes
    noise_floor = np.maximum(
        np.median(spec, axis=1, keepdims=True),
        1e-6 * np.max(spec, axis=1, keepdims=True),
    ) + 1e-20
    spec_n = np.log1p(spec / noise_floor)
    sync_vec = np.array(WSPR_SYNC_VECTOR[:n_syms], dtype=np.int8)

    # Balanced per-symbol matched sync score with guard-band rejection (prevents +/-1 bin shift!)
    f_lim = n_fbins - 6
    if f_lim < 2:
        return {"detected": False, "mode": "WSPR", "text": ""}
    # Offset by +1 so index `b` checks base tone at `b + 1` with guard bins at `b` and `b + 5`
    p0 = spec_n[:, 1 : 1 + f_lim]
    p1 = spec_n[:, 2 : 2 + f_lim]
    p2 = spec_n[:, 3 : 3 + f_lim]
    p3 = spec_n[:, 4 : 4 + f_lim]
    g_lo = spec_n[:, 0:f_lim]
    g_hi = spec_n[:, 5 : 5 + f_lim]

    even_pk = np.maximum(p0, p2)
    odd_pk = np.maximum(p1, p3)
    # Sync=1 expects odd tone; sync=0 expects even tone; guard bins outside [f..f+3] must be noise
    sym_scores = np.where(sync_vec[:, None] == 1, odd_pk - even_pk, even_pk - odd_pk) - 0.35 * (g_lo + g_hi)
    scores = np.sum(sym_scores, axis=0)
    best_rel = int(np.argmax(scores))
    best_f = best_rel + 1
    best_val = float(scores[best_rel])
    med = float(np.median(scores))
    mad = float(np.median(np.abs(scores - med))) * 1.4826 + 1e-9
    z_score = (best_val - med) / mad

    syms = [int(np.argmax(spec[si, best_f : best_f + 4])) for si in range(n_syms)]
    sync_matches = sum(1 for si, t_idx in enumerate(syms) if (t_idx & 1) == WSPR_SYNC_VECTOR[si])
    sig_p = float(np.mean([spec[si, best_f + syms[si]] for si in range(n_syms)]))
    nf_p = float(np.mean(noise_floor))
    snr_2500_db = 10.0 * math.log10(max((sig_p / max(nf_p, 1e-20)) * (WSPR_BAUD / 2500.0), 1e-6))

    base_hz = (f_lo_bin + best_f) * df
    detected = (z_score >= 5.5) and (sync_matches >= int(0.70 * n_syms))
    return {
        "detected": detected,
        "mode": "WSPR",
        "base_freq_hz": round(base_hz, 2),
        "tone_spacing_hz": round(WSPR_BAUD, 4),
        "time_offset_s": 0.0,
        "snr_db": round(snr_2500_db, 1),
        "z_score": round(z_score, 1),
        "sync_matches": sync_matches,
        "sync_total": n_syms,
        "symbols_extracted": n_syms,
        "symbol_preview": "".join(str(v) for v in syms[:32]),
        "text": (
            f"WSPR 4-FSK sync LOCKED @ {base_hz:.2f} Hz (SNR={snr_2500_db:+.1f} dB, "
            f"sync {sync_matches}/{n_syms} symbols) — full 110.6s Fano decode via WSJT-X/wsprdaemon"
            if detected
            else ""
        ),
    }


def decode_wspr_ft8(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    submode: str = "auto",
) -> dict[str, Any]:
    """Detect & characterize FT8 / JS8Call (Costas 8-FSK) and WSPR (4-FSK) weak-signal bursts."""
    x = _to_float_pcm(pcm_int16)
    if x.size < int(1.2 * sample_rate):
        return {
            "detected": False,
            "mode": submode.upper(),
            "base_freq_hz": None,
            "snr_db": 0.0,
            "text": "",
        }
    x = x - float(np.mean(x))
    sm = (submode or "auto").strip().lower()

    def _with_rec(res: dict[str, Any]) -> dict[str, Any]:
        if res.get("detected") and res.get("mode"):
            res = {**res, "recommended_params": {"submode": str(res["mode"]).lower()}}
        return res

    if sm == "wspr":
        return _with_rec(_detect_wspr(x, sample_rate))
    if sm in ("ft8", "js8", "js8call"):
        return _with_rec(_detect_ft8_js8(x, sample_rate, submode=sm))

    ft8_res = _detect_ft8_js8(x, sample_rate, submode="auto")
    if ft8_res.get("detected"):
        return _with_rec(ft8_res)
    wspr_res = _detect_wspr(x, sample_rate)
    if wspr_res.get("detected"):
        return _with_rec(wspr_res)
    return ft8_res if ft8_res.get("z_score", 0.0) >= wspr_res.get("z_score", 0.0) else wspr_res


# ===========================================================================
# 6. ACOUSTIC DRONE MOTOR / PROPELLER HARMONIC DETECTOR & SYNTHESIZER
# ===========================================================================

DRONE_ACOUSTIC_PROFILES: dict[str, dict[str, Any]] = {
    "consumer_quad": {
        "label": "Consumer Quad (DJI-class)",
        "base_bpf_hz": 195.0,
        "detune_hz": (-3.8, -1.2, 1.6, 4.1),
        "n_harmonics": 7,
        "wobble_hz": 0.8,
        "wobble_amp_hz": 0.9,
        "wash_level": 0.06,
    },
    "fpv_racer": {
        "label": "High-RPM FPV Racer",
        "base_bpf_hz": 390.0,
        "detune_hz": (-7.5, -2.6, 3.1, 8.2),
        "n_harmonics": 7,
        "wobble_hz": 1.35,
        "wobble_amp_hz": 1.5,
        "wash_level": 0.08,
    },
    "heavy_hex": {
        "label": "Heavy Lift / Hexacopter",
        "base_bpf_hz": 118.0,
        "detune_hz": (-3.4, -1.9, -0.5, 0.9, 2.3, 3.8),
        "n_harmonics": 8,
        "wobble_hz": 0.55,
        "wobble_amp_hz": 0.6,
        "wash_level": 0.06,
    },
    "micro_quad": {
        "label": "Micro / Mini Quad",
        "base_bpf_hz": 285.0,
        "detune_hz": (-4.8, -1.6, 1.9, 5.0),
        "n_harmonics": 6,
        "wobble_hz": 1.1,
        "wobble_amp_hz": 1.0,
        "wash_level": 0.05,
    },
}


def encode_drone_acoustic(
    drone_profile: str = "consumer_quad",
    duration_s: float = 2.5,
    sample_rate: int = 12000,
    snr_db: float | None = None,
    seed: int = 777,
) -> np.ndarray:
    """Synthesize physics-accurate multi-rotor acoustic propeller harmonic audio (int16 PCM)."""
    key = (drone_profile or "consumer_quad").strip().lower().replace("-", "_").replace(" ", "_")
    prof = DRONE_ACOUSTIC_PROFILES.get(key, DRONE_ACOUSTIC_PROFILES["consumer_quad"])
    n_samp = max(int(round(0.6 * sample_rate)), int(round(float(duration_s) * sample_rate)))
    t = np.arange(n_samp, dtype=np.float64) / float(sample_rate)
    rng = np.random.default_rng(seed)

    base_bpf = float(prof["base_bpf_hz"])
    detunes = prof["detune_hz"]
    n_harm = int(prof["n_harmonics"])
    wob_f = float(prof["wobble_hz"])
    wob_a = float(prof["wobble_amp_hz"])
    nyq = 0.5 * float(sample_rate)

    sig = np.zeros(n_samp, dtype=np.float64)
    for m_idx, df_m in enumerate(detunes):
        f_motor = base_bpf + float(df_m)
        wob_phase = float(rng.uniform(0.0, 2.0 * np.pi))
        f_inst = f_motor + wob_a * np.sin(2.0 * np.pi * (wob_f + 0.07 * m_idx) * t + wob_phase)
        phi_base = 2.0 * np.pi * np.cumsum(f_inst) / float(sample_rate)
        motor_gain = float(rng.uniform(0.85, 1.15))
        for h in range(1, n_harm + 1):
            if h * f_motor >= nyq * 0.92:
                break
            # Realistic blade-pass harmonic rolloff with prominent 1st–4th harmonics
            h_amp = motor_gain / (float(h) ** 0.72)
            h_phi = float(rng.uniform(0.0, 2.0 * np.pi))
            sig += h_amp * np.sin(float(h) * phi_base + h_phi)

    # Light aerodynamic rotor-wash turbulence (band-limited pink noise)
    wash = rng.normal(0.0, 1.0, n_samp)
    w_fft = np.fft.rfft(wash)
    w_freqs = np.fft.rfftfreq(n_samp, d=1.0 / float(sample_rate))
    w_pink = np.fft.irfft(w_fft / np.maximum(np.sqrt(w_freqs), 15.0), n=n_samp)
    w_pink = w_pink / max(float(np.std(w_pink)), 1e-9)
    sig_std = max(float(np.std(sig)), 1e-9)
    sig = sig + float(prof["wash_level"]) * sig_std * w_pink

    sig = _add_awgn(sig, snr_db, seed=seed + 1)
    return _float_to_int16(sig, peak_scale=22000.0)


def _classify_drone_bpf(bpf_hz: float) -> str:
    if bpf_hz < 145.0:
        return "Heavy Lift / Hexacopter"
    if bpf_hz < 235.0:
        return "Consumer Quad (DJI-class)"
    if bpf_hz < 330.0:
        return "Micro / Mini Quad"
    return "High-RPM FPV Racer"


def decode_drone_acoustic(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
) -> dict[str, Any]:
    """Detect multi-rotor UAV blade-pass harmonics (75–520 Hz BPF) with AC hum & noise rejection."""
    x = _to_float_pcm(pcm_int16)
    rms = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
    rms_dbfs = round(20.0 * math.log10(max(rms, 1e-9)), 1)

    def _clear_result(note: str, mains_rejected: bool = False, snr_val: float = 0.0) -> dict[str, Any]:
        return {
            "text": "",
            "detected": False,
            "alert_level": "NONE",
            "confidence": 0.0,
            "bpf_hz": None,
            "rpm_2blade": None,
            "rpm_3blade": None,
            "drone_class": "No Drone Signature",
            "harmonics_hz": [],
            "harmonics_snr_db": [],
            "harmonics_count": 0,
            "motor_spread_hz": 0.0,
            "mains_hum_rejected": bool(mains_rejected),
            "snr_db": round(float(snr_val), 1),
            "rms_dbfs": rms_dbfs,
            "analysis_note": note,
        }

    if x.size < max(1024, int(round(0.35 * sample_rate))) or rms_dbfs < -65.0:
        return _clear_result("Audio too short or below acoustic noise gate (-65 dBFS).")

    x = x - float(np.mean(x))
    # High-resolution Welch PSD (~0.7–1.5 Hz bin resolution across 40..4200 Hz)
    nperseg = min(x.size, max(2048, int(round(float(sample_rate) * 1.0))))
    target_nfft = max(8192, int(round(float(sample_rate) / 0.75)))
    nfft = 1 << int(math.ceil(math.log2(max(nperseg, target_nfft))))
    freqs, psd = sp_signal.welch(x, fs=sample_rate, window="hann", nperseg=nperseg, nfft=nfft)
    df = float(freqs[1] - freqs[0]) if freqs.size > 1 else 1.0

    max_f = min(4200.0, float(sample_rate) * 0.46)
    mask = (freqs >= 40.0) & (freqs <= max_f)
    bf = freqs[mask]
    bp = np.maximum(psd[mask], 1e-24)
    bp_db = 10.0 * np.log10(bp)

    # Spectral flatness over 50..max_f rejects broadband white/pink static cleanly
    band_50 = bp[bf >= 50.0]
    flatness = float(np.exp(np.mean(np.log(band_50))) / max(float(np.mean(band_50)), 1e-24)) if band_50.size else 1.0
    if flatness > 0.65:
        return _clear_result(
            f"Broadband static / noise floor (spectral flatness {flatness:.2f}) — no UAV harmonics detected."
        )

    # Fast local broadband noise floor via 25 Hz coarse binning + 7-bin rolling median (+/-87 Hz)
    coarse_edges = np.arange(40.0, max_f + 25.0, 25.0)
    coarse_c: list[float] = []
    coarse_med: list[float] = []
    for c0, c1 in zip(coarse_edges[:-1], coarse_edges[1:]):
        seg = bp_db[(bf >= c0) & (bf < c1)]
        if seg.size:
            coarse_c.append(0.5 * (c0 + c1))
            coarse_med.append(float(np.percentile(seg, 35.0)))
    if len(coarse_med) >= 5:
        c_arr = np.asarray(coarse_med, dtype=np.float64)
        c_filt = sp_signal.medfilt(c_arr, kernel_size=min(7, len(coarse_med) | 1))
        local_floor_db = np.interp(bf, np.asarray(coarse_c, dtype=np.float64), c_filt)
    else:
        local_floor_db = np.full_like(bp_db, float(np.percentile(bp_db, 25.0)))

    # Floor local noise reference at -45 dBc below dominant spectral peak so 16-bit quantization
    # harmonics (~-95 dBc on a noiseless pure sine wave) can never masquerade as propeller harmonics!
    global_peak_db = float(np.max(bp_db)) if bp_db.size else -120.0
    local_floor_db = np.maximum(local_floor_db, global_peak_db - 45.0)
    snr_spec = bp_db - local_floor_db
    peak_snr_global = float(np.max(snr_spec)) if snr_spec.size else 0.0

    # --- Explicit 50 / 60 Hz AC Mains Hum Rejection ---
    # Check if strong tonal energy concentrates strictly on narrow single-line 50 Hz or 60 Hz grid harmonics
    tonal_mask = (bf >= 45.0) & (bf <= min(1800.0, max_f)) & (snr_spec >= 8.0)
    tonal_lin = np.where(tonal_mask, np.maximum(bp - (10.0 ** (local_floor_db / 10.0)), 0.0), 0.0)
    total_tonal_e = float(np.sum(tonal_lin)) + 1e-24

    for f_mains in (60.0, 50.0):
        m_win1 = (bf >= f_mains - 1.8) & (bf <= f_mains + 1.8)
        snr_fund = float(np.max(snr_spec[m_win1])) if np.any(m_win1) else 0.0
        if snr_fund < 8.0:
            continue

        mains_e = 0.0
        mains_widths: list[float] = []
        mains_hits = 0
        for k in range(1, 12):
            fk = k * f_mains
            if fk > min(1800.0, max_f):
                break
            m_k = (bf >= fk - 1.8) & (bf <= fk + 1.8)
            if not np.any(m_k):
                continue
            mains_e += float(np.sum(tonal_lin[m_k]))
            pk_k = float(np.max(snr_spec[m_k]))
            if pk_k >= 8.0:
                mains_hits += 1
                # Measure -6 dB line width within +/- 12 Hz around fk (mains hum is razor-thin; drones have detune sidebands!)
                wide_k = (bf >= fk - 12.0) & (bf <= fk + 12.0)
                wf = bf[wide_k]
                ws = bp_db[wide_k]
                pk_db = float(np.max(ws))
                hi_pts = wf[ws >= pk_db - 6.0]
                if hi_pts.size:
                    mains_widths.append(float(hi_pts[-1] - hi_pts[0] + df))

        mains_frac = mains_e / total_tonal_e
        mean_w = float(np.mean(mains_widths)) if mains_widths else 99.0
        if mains_hits >= 2 and mains_frac >= 0.72 and mean_w <= 4.5:
            return _clear_result(
                f"Rejected narrowband {f_mains:.0f} Hz AC mains hum ({mains_hits} grid harmonics, width {mean_w:.1f} Hz).",
                mains_rejected=True,
                snr_val=peak_snr_global,
            )

    if peak_snr_global < 7.0:
        return _clear_result("No prominent narrowband acoustic peaks above noise floor.", snr_val=peak_snr_global)

    # Compute total above-floor tonal energy in 70..3600 Hz for harmonic-comb explained-energy scoring
    comb_band = (bf >= 70.0) & (bf <= min(3600.0, max_f)) & (snr_spec >= 6.0)
    comb_lin = np.where(comb_band, np.maximum(bp - (10.0 ** (local_floor_db / 10.0)), 0.0), 0.0)
    total_comb_e = float(np.sum(comb_lin)) + 1e-24

    def _eval_candidate(f0: float) -> dict[str, Any]:
        harms_hz: list[float] = []
        harms_snr: list[float] = []
        harms_k: list[int] = []
        explained_e = 0.0
        weighted_snr = 0.0
        max_k_possible = 0

        for k in range(1, 9):
            fk = k * f0
            if fk > max_f - 25.0:
                break
            max_k_possible += 1
            # Tolerance widens smoothly with harmonic order k for multi-rotor detuning (+/- 3.5% of k*f0, clamped 7..28 Hz)
            tol = min(28.0, max(7.0, 0.036 * fk))
            i0 = int(np.searchsorted(bf, fk - tol))
            i1 = int(np.searchsorted(bf, fk + tol))
            if i1 <= i0:
                continue
            seg_snr = snr_spec[i0:i1]
            pk_rel = int(np.argmax(seg_snr))
            pk_snr = float(seg_snr[pk_rel])
            if pk_snr >= 6.0:
                # Power-weighted centroid across the multi-rotor cluster (within -12 dB of harmonic peak)
                # tracks the true mean rotor BPF (~0.5 Hz accuracy) instead of locking onto a single outlier motor!
                seg_f = bf[i0:i1]
                seg_lin = comb_lin[i0:i1]
                clust_mask = seg_snr >= max(6.0, pk_snr - 12.0)
                w_lin = np.where(clust_mask, seg_lin, 0.0)
                w_sum = float(np.sum(w_lin))
                pk_f = float(np.sum(seg_f * w_lin) / w_sum) if w_sum > 1e-24 else float(seg_f[pk_rel])
                harms_k.append(k)
                harms_hz.append(pk_f)
                harms_snr.append(pk_snr)
                # Gently favor lower harmonics (1..5) and odd harmonics to eliminate f0/2 subharmonic traps
                w_k = 1.0 / (float(k) ** 0.25)
                weighted_snr += min(pk_snr, 30.0) * w_k
                explained_e += float(np.sum(comb_lin[i0:i1]))

        has_fund = (1 in harms_k)
        odd_hits = sum(1 for kk in harms_k if (kk % 2 == 1))
        even_hits = sum(1 for kk in harms_k if (kk % 2 == 0))
        exp_frac = min(1.0, explained_e / total_comb_e)

        if not has_fund or len(harms_k) < 2:
            score = 0.0
        else:
            # Penalize subharmonic f0/2 candidates whose even harmonics dominate odd harmonics
            parity_factor = 1.0 if (odd_hits >= max(1, even_hits - 1)) else 0.45
            score = weighted_snr * (0.45 + 0.55 * exp_frac) * parity_factor

        return {
            "f0": f0,
            "score": score,
            "harms_k": harms_k,
            "harms_hz": harms_hz,
            "harms_snr": harms_snr,
            "exp_frac": exp_frac,
            "max_k": max_k_possible,
        }

    # Coarse comb scan over 75..520 Hz (1.5 Hz step), then fine refinement (+/- 4 Hz at 0.25 Hz step) around top 5
    coarse_grid = np.arange(75.0, min(520.5, max_f / 2.2), 1.5)
    coarse_res = [_eval_candidate(float(f0)) for f0 in coarse_grid]
    coarse_res.sort(key=lambda r: r["score"], reverse=True)

    best = coarse_res[0] if coarse_res else _eval_candidate(195.0)
    top_seeds = [r["f0"] for r in coarse_res[:5] if r["score"] > 0.0]
    for seed_f in top_seeds:
        for fine_f in np.arange(max(75.0, seed_f - 3.5), min(520.0, seed_f + 3.51), 0.25):
            cand = _eval_candidate(float(fine_f))
            if cand["score"] > best["score"]:
                best = cand

    harms_k: list[int] = best["harms_k"]
    harms_hz: list[float] = best["harms_hz"]
    harms_snr: list[float] = best["harms_snr"]
    h_count = len(harms_k)

    # Reject pure single tones / two-tone chimes (< 3 harmonics)
    if h_count < 3 or best["score"] <= 0.0:
        return _clear_result(
            f"Only {h_count} coherent harmonic(s) found — requires >=3 blade-pass harmonics to confirm UAV motor.",
            snr_val=peak_snr_global,
        )

    # Refine fundamental BPF from SNR-weighted harmonic centroids (f_k / k)
    w_arr = np.asarray([min(s, 30.0) for s in harms_snr], dtype=np.float64)
    f0_ests = np.asarray([fh / float(kk) for fh, kk in zip(harms_hz, harms_k)], dtype=np.float64)
    bpf_hz = float(np.sum(f0_ests * w_arr) / max(float(np.sum(w_arr)), 1e-9))

    # Measure multi-rotor motor detune spread (normalized to fundamental equivalent Hz) across k=1..3
    spreads: list[float] = []
    for kk, fh in zip(harms_k, harms_hz):
        if kk > 3:
            continue
        tol = min(24.0, max(8.0, 0.04 * kk * bpf_hz))
        i0 = int(np.searchsorted(bf, fh - tol))
        i1 = int(np.searchsorted(bf, fh + tol))
        if i1 - i0 < 4:
            continue
        seg_f = bf[i0:i1]
        seg_db = bp_db[i0:i1]
        pk_db = float(np.max(seg_db))
        hi = seg_f[seg_db >= pk_db - 10.0]
        if hi.size >= 2:
            raw_w = float(hi[-1] - hi[0])
            # Subtract nominal Hann window main-lobe width (~2.4 bins)
            net_w = max(0.0, raw_w - 2.4 * df) / float(kk)
            spreads.append(net_w)
    motor_spread_hz = round(float(np.median(spreads)) if spreads else 0.0, 2)

    mean_h_snr = float(np.mean(harms_snr))
    exp_frac = float(best["exp_frac"])
    harm_score = min(1.0, float(h_count - 1) / 5.0)
    snr_score = min(1.0, max(0.0, (mean_h_snr - 6.0) / 16.0))
    exp_score = min(1.0, exp_frac / 0.55)
    spread_adj = 0.10 if (1.8 <= motor_spread_hz <= 25.0) else (-0.08 if (motor_spread_hz < 0.8 and h_count <= 3) else 0.0)

    confidence = max(0.0, min(0.99, 0.42 * harm_score + 0.30 * snr_score + 0.20 * exp_score + spread_adj))
    confidence = round(confidence, 3)

    if confidence >= 0.65 and h_count >= 3:
        alert_level = "DETECTED"
        detected = True
    elif confidence >= 0.40 and h_count >= 3:
        alert_level = "POSSIBLE"
        detected = False
    else:
        return _clear_result(
            f"Weak harmonic comb (confidence {int(round(confidence * 100))}%, {h_count} harmonics) below UAV alert threshold.",
            snr_val=mean_h_snr,
        )

    drone_class = _classify_drone_bpf(bpf_hz)
    bpf_round = round(bpf_hz, 2)
    rpm_2blade = int(round(bpf_round * 30.0))
    rpm_3blade = int(round(bpf_round * 20.0))
    h_hz_out = [round(v, 1) for v in harms_hz]
    h_snr_out = [round(v, 1) for v in harms_snr]
    conf_pct = int(round(confidence * 100))

    summary = (
        f"[DRONE {alert_level} {conf_pct}%] {drone_class} · BPF {bpf_round:.1f} Hz "
        f"(~{rpm_2blade:,} RPM 2-bl / {rpm_3blade:,} RPM 3-bl) · "
        f"{h_count} harmonics · spread {motor_spread_hz:.1f} Hz"
    )
    analysis_note = (
        f"Locked {h_count} blade-pass harmonics (f0={bpf_round:.1f} Hz, mean SNR {mean_h_snr:.1f} dB, "
        f"motor detune spread {motor_spread_hz:.1f} Hz, tonal energy coverage {exp_frac * 100:.0f}%)."
    )
    return {
        "text": summary,
        "detected": detected,
        "alert_level": alert_level,
        "confidence": confidence,
        "bpf_hz": bpf_round,
        "rpm_2blade": rpm_2blade,
        "rpm_3blade": rpm_3blade,
        "drone_class": drone_class,
        "harmonics_hz": h_hz_out,
        "harmonics_snr_db": h_snr_out,
        "harmonics_count": h_count,
        "motor_spread_hz": motor_spread_hz,
        "mains_hum_rejected": False,
        "snr_db": round(mean_h_snr, 1),
        "rms_dbfs": rms_dbfs,
        "analysis_note": analysis_note,
    }
