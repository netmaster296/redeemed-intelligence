"""Real Audio-Band Digital & Analog Radio Signal DSP Decoders for Redeemed Intelligence.

Every decoder in this module mathematically demodulates real int16 PCM audio
waveforms (default 12 kHz, matching KiwiSDR / WebSDR audio streams) using
NumPy + SciPy DSP primitives — zero fake stubs or hardcoded outputs.

Included live decoders & matching real waveform modulators (for test-signal
synthesis and pytest roundtrip proof):
  - CW / Morse (ITU-R M.1677): tone auto-detect, quadrature baseband LPF,
    Otsu bimodal envelope thresholding, adaptive 2-means WPM estimation.
  - RTTY / Baudot (ITA2): dual mark/space matched quadrature discriminator
    (45.45 / 50 / 75 baud, 170 / 425 / 850 Hz shift, normal/inverted),
    asynchronous start/stop framer + LTRS/FIGS state machine.
  - NAVTEX / SITOR-B (ITU-R M.476): 100 baud, 170 Hz shift FSK, eye-opening
    symbol sync, 7-bit constant-weight (4-of-7 / 3-of-7) error-checked
    CCIR-476 symbol decoder with automatic alignment, polarity lock & FEC
    DX/RX time-diversity error recovery.
  - BPSK31 / PSK31 (G3PLX): 31.25 baud analytic-squared carrier lock,
    matched LPF, eye-opening symbol timing recovery, differential phase
    detector (`conj(z[n-1]) * z[n]`) with residual phase derotation -> full
    128-symbol ASCII Varicode (`00` character delimiter).
  - AFSK 1200 / APRS / AX.25 (Bell 202): 1200/2200 Hz matched quadrature
    discriminator + multi-slicer digital PLL clock recovery -> NRZI -> HDLC
    `0x7E` framing + bit unstuffing + exact CRC-16/X.25 (CCITT) check ->
    AX.25 source/destination/digipeater callsigns + APRS payload.
  - DTMF (ITU-T Q.23/Q.24): exact windowed Goertzel bank across all 8 row/col
    frequencies with 2nd-harmonic & energy-ratio talk-off rejection.
  - CTCSS / PL Tone (EIA/TIA-603): exact Goertzel bank across all 50 standard
    repeater sub-audible tones (67.0–254.1 Hz) with SNR threshold.
  - Automated Signal Classifier (`classify_signal`): Welch PSD, occupied
    -6 dB / -20 dB bandwidth, Wiener spectral flatness, FSK twin-peak shift
    detector, Hilbert envelope modulation index, and honest encrypted /
    proprietary wideband flagging.
  - Stateful `StreamingDecoderSession`: rolling ring-buffer wrapper for live
    chunked WebSocket decoding (`/ws/decoders/live`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from scipy import signal as sp_signal

# ===========================================================================
# Shared Signal Utilities & Tables
# ===========================================================================


def _to_float_pcm(pcm: np.ndarray | bytes | bytearray) -> np.ndarray:
    """Convert int16 PCM array (or raw <i2 bytes) to float64 normalized to [-1, 1]."""
    if isinstance(pcm, (bytes, bytearray, memoryview)):
        n_bytes = len(pcm) - (len(pcm) % 2)
        if n_bytes == 0:
            return np.empty(0, dtype=np.float64)
        arr = np.frombuffer(pcm[:n_bytes], dtype="<i2")
        return arr.astype(np.float64) / 32768.0
    arr = np.asarray(pcm)
    if arr.size == 0:
        return np.empty(0, dtype=np.float64)
    if arr.ndim > 1:
        arr = arr.reshape(-1)
    if np.issubdtype(arr.dtype, np.integer):
        return arr.astype(np.float64) / 32768.0
    out = arr.astype(np.float64, copy=False)
    peak = float(np.max(np.abs(out))) if out.size else 0.0
    if peak > 2.0:
        out = out / 32768.0
    return out


def _float_to_int16(x: np.ndarray, peak_scale: float = 22000.0) -> np.ndarray:
    """Normalize float waveform and quantize cleanly to little-endian int16."""
    if x.size == 0:
        return np.empty(0, dtype="<i2")
    max_abs = float(np.max(np.abs(x)))
    if max_abs > 1e-12:
        y = x * (peak_scale / max_abs)
    else:
        y = x
    return np.clip(np.round(y), -32767, 32767).astype("<i2")


def _add_awgn(x: np.ndarray, snr_db: float | None, seed: int = 42) -> np.ndarray:
    """Optionally add deterministic AWGN at a specified audio-band SNR (dB)."""
    if snr_db is None or x.size == 0:
        return x
    sig_power = float(np.mean(x * x))
    if sig_power <= 1e-15:
        return x
    noise_power = sig_power / (10.0 ** (snr_db / 10.0))
    rng = np.random.default_rng(seed)
    noise = rng.normal(0.0, math.sqrt(noise_power), size=x.size)
    return x + noise


def _safe_sosfiltfilt(sos: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Zero-phase SOS filter with safe fallback for very short buffers."""
    padlen = 3 * (2 * sos.shape[0] + 1)
    if x.size <= padlen + 2:
        return sp_signal.sosfilt(sos, x)
    return sp_signal.sosfiltfilt(sos, x)


def _parabolic_peak(mag: np.ndarray, idx: int) -> float:
    """Quadratic interpolation around FFT bin `idx` for sub-bin frequency estimation."""
    if idx <= 0 or idx >= mag.size - 1:
        return float(idx)
    y0 = float(mag[idx - 1])
    y1 = float(mag[idx])
    y2 = float(mag[idx + 1])
    denom = y0 - 2.0 * y1 + y2
    if abs(denom) < 1e-15:
        return float(idx)
    delta = 0.5 * (y0 - y2) / denom
    delta = max(-0.5, min(0.5, delta))
    return float(idx) + delta


def _goertzel_power(x: np.ndarray, freq_hz: float, sample_rate: int) -> float:
    """Exact Goertzel algorithm returning normalized tone power |X(f)|^2 / N^2."""
    n = x.size
    if n == 0 or freq_hz <= 0.0 or freq_hz >= sample_rate * 0.5:
        return 0.0
    omega = 2.0 * math.pi * freq_hz / float(sample_rate)
    coeff = 2.0 * math.cos(omega)
    s_prev = 0.0
    s_prev2 = 0.0
    for sample in x:
        s = float(sample) + coeff * s_prev - s_prev2
        s_prev2 = s_prev
        s_prev = s
    power = s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2
    return max(0.0, power) / (float(n) * float(n))


def _goertzel_bank_vectorized(
    x: np.ndarray,
    freqs_hz: np.ndarray | list[float],
    sample_rate: int,
    apply_hann: bool = True,
) -> np.ndarray:
    """Exact Goertzel / DFT evaluation across a targeted bank of frequencies.

    Mathematically identical to exact Goertzel evaluation `|sum(w[n]*x[n]*e^{-j2pi f n/fs})|^2 / (sum w)^2`,
    vectorized in NumPy for sub-millisecond performance across 50 CTCSS tones.
    """
    n = x.size
    freqs = np.asarray(freqs_hz, dtype=np.float64)
    if n == 0 or freqs.size == 0:
        return np.zeros(freqs.size, dtype=np.float64)
    if apply_hann and n > 4:
        win = np.hanning(n)
        xw = x * win
        norm = float(np.sum(win))
    else:
        xw = x
        norm = float(n)
    if norm <= 0.0:
        return np.zeros(freqs.size, dtype=np.float64)
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    # Matrix-vector product: (M, N) @ (N,) -> exact Goertzel spectrum at arbitrary off-grid freqs
    phases = (-2.0 * np.pi) * np.outer(freqs, t)
    re = np.cos(phases) @ xw
    im = np.sin(phases) @ xw
    return (re * re + im * im) / (norm * norm)


def _otsu_threshold(values: np.ndarray, n_bins: int = 128) -> float:
    """Compute optimal bimodal separation threshold via Otsu's between-class variance."""
    if values.size < 4:
        return float(np.mean(values)) if values.size else 0.0
    v_min = float(np.percentile(values, 1.0))
    v_max = float(np.percentile(values, 99.5))
    if v_max <= v_min + 1e-12:
        return 0.5 * (v_min + v_max)
    hist, bin_edges = np.histogram(values, bins=n_bins, range=(v_min, v_max))
    hist_f = hist.astype(np.float64)
    total = float(np.sum(hist_f))
    if total <= 0.0:
        return 0.5 * (v_min + v_max)
    bin_centers = 0.5 * (bin_edges[:-1] + bin_edges[1:])
    w0 = np.cumsum(hist_f)
    w1 = total - w0
    sum_total = float(np.sum(hist_f * bin_centers))
    sum0 = np.cumsum(hist_f * bin_centers)
    valid = (w0 > 0) & (w1 > 0)
    if not np.any(valid):
        return 0.5 * (v_min + v_max)
    mu0 = np.zeros_like(w0)
    mu1 = np.zeros_like(w1)
    mu0[valid] = sum0[valid] / w0[valid]
    mu1[valid] = (sum_total - sum0[valid]) / w1[valid]
    between_var = np.zeros_like(w0)
    between_var[valid] = w0[valid] * w1[valid] * ((mu0[valid] - mu1[valid]) ** 2)
    best_idx = int(np.argmax(between_var))
    return float(bin_centers[best_idx])


# ===========================================================================
# 1. CW / MORSE DECODER & ENCODER (ITU-R M.1677)
# ===========================================================================

ITU_MORSE_TO_CHAR: dict[str, str] = {
    ".-": "A",
    "-...": "B",
    "-.-.": "C",
    "-..": "D",
    ".": "E",
    "..-.": "F",
    "--.": "G",
    "....": "H",
    "..": "I",
    ".---": "J",
    "-.-": "K",
    ".-..": "L",
    "--": "M",
    "-.": "N",
    "---": "O",
    ".--.": "P",
    "--.-": "Q",
    ".-.": "R",
    "...": "S",
    "-": "T",
    "..-": "U",
    "...-": "V",
    ".--": "W",
    "-..-": "X",
    "-.--": "Y",
    "--..": "Z",
    "-----": "0",
    ".----": "1",
    "..---": "2",
    "...--": "3",
    "....-": "4",
    ".....": "5",
    "-....": "6",
    "--...": "7",
    "---..": "8",
    "----.": "9",
    ".-.-.-": ".",
    "--..--": ",",
    "..--..": "?",
    ".----.": "'",
    "-.-.--": "!",
    "-..-.": "/",
    "-.--.": "(",
    "-.--.-": ")",
    ".-...": "&",
    "---...": ":",
    "-.-.-.": ";",
    "-...-": "=",
    ".-.-.": "+",
    "-....-": "-",
    "..--.-": "_",
    ".-..-.": '"',
    "...-..-": "$",
    ".--.-.": "@",
    "...-.-": "<SK>",
    "-.-.-": "<KA>",
}

ITU_PROSIGN_TO_MORSE: dict[str, str] = {
    "<AR>": ".-.-.",
    "<SK>": "...-.-",
    "<BT>": "-...-",
    "<KN>": "-.--.",
    "<KA>": "-.-.-",
    "<AS>": ".-...",
}

ITU_MORSE_TO_PROSIGN: dict[str, str] = {v: k for k, v in ITU_PROSIGN_TO_MORSE.items()}

CHAR_TO_ITU_MORSE: dict[str, str] = {
    ch: code for code, ch in ITU_MORSE_TO_CHAR.items() if len(ch) == 1
}


def _tokenize_cw_text(text: str) -> list[list[str]]:
    """Tokenize text into words of Morse code strings, recognizing <AR>/<SK>/<BT>/<KN>/<KA>/<AS> prosigns."""
    import re

    words_out: list[list[str]] = []
    for raw_word in text.upper().strip().split():
        codes: list[str] = []
        pos = 0
        while pos < len(raw_word):
            m = re.match(r"<[A-Z]{2}>", raw_word[pos:])
            if m and m.group(0) in ITU_PROSIGN_TO_MORSE:
                codes.append(ITU_PROSIGN_TO_MORSE[m.group(0)])
                pos += len(m.group(0))
            else:
                ch = raw_word[pos]
                if ch in CHAR_TO_ITU_MORSE:
                    codes.append(CHAR_TO_ITU_MORSE[ch])
                pos += 1
        if codes:
            words_out.append(codes)
    return words_out


def encode_cw(
    text: str,
    sample_rate: int = 12000,
    tone_hz: float = 700.0,
    wpm: float = 20.0,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize a realistic key-shaped CW / Morse int16 PCM waveform (supporting ITU prosigns)."""
    unit_s = 1.2 / max(5.0, float(wpm))
    unit_samples = max(16, int(round(unit_s * sample_rate)))
    edge_samples = max(4, min(unit_samples // 4, int(round(0.005 * sample_rate))))

    def _key_pulse(n_samp: int) -> np.ndarray:
        env = np.ones(n_samp, dtype=np.float64)
        e = min(edge_samples, n_samp // 2)
        if e > 1:
            ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, e)))
            env[:e] = ramp
            env[-e:] = ramp[::-1]
        return env

    segments: list[np.ndarray] = [np.zeros(int(round(0.08 * sample_rate)), dtype=np.float64)]
    words = _tokenize_cw_text(text)
    for w_idx, word_codes in enumerate(words):
        for c_idx, morse in enumerate(word_codes):
            for e_idx, sym in enumerate(morse):
                dur = unit_samples if sym == "." else 3 * unit_samples
                segments.append(_key_pulse(dur))
                if e_idx < len(morse) - 1:
                    segments.append(np.zeros(unit_samples, dtype=np.float64))
            if c_idx < len(word_codes) - 1:
                segments.append(np.zeros(3 * unit_samples, dtype=np.float64))
        if w_idx < len(words) - 1:
            segments.append(np.zeros(7 * unit_samples, dtype=np.float64))
    segments.append(np.zeros(int(round(0.10 * sample_rate)), dtype=np.float64))

    envelope = np.concatenate(segments)
    t = np.arange(envelope.size, dtype=np.float64) / float(sample_rate)
    carrier = np.sin(2.0 * np.pi * float(tone_hz) * t)
    sig = _add_awgn(envelope * carrier, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0)


def _blank_qrn_impulses(x: np.ndarray, sample_rate: int) -> tuple[np.ndarray, int]:
    """HF receiver QRN impulse-noise blanker using QSB-safe p99 reference before filtering."""
    abs_x = np.abs(x)
    # Use 99th percentile so silence & deep QSB fading troughs NEVER pull the reference
    # below unfaded CW peaks, while brief (<0.5%) lightning QRN impulses stay well above it!
    p99 = float(np.percentile(abs_x, 99.0))
    ref = max(p99, 1e-6)
    spike_thr = 1.85 * ref
    mask = abs_x > spike_thr
    count = int(np.sum(mask))
    if count == 0:
        return x, 0
    pad = max(1, int(round(0.0005 * sample_rate)))
    if pad > 1:
        dilated = np.convolve(mask.astype(np.int32), np.ones(2 * pad + 1, dtype=np.int32), mode="same") > 0
    else:
        dilated = mask
    out = x.copy()
    out[dilated] = 0.0
    return out, int(np.sum(dilated))


def _sliding_agc_normalize(env: np.ndarray, sample_rate: int) -> np.ndarray:
    """Sliding-window peak-hold AGC normalizing CW envelope through deep HF QSB fading."""
    n = env.size
    if n < 32:
        return env
    env_floor = float(np.percentile(env, 10.0))
    global_p98 = float(np.percentile(env, 98.0))
    if global_p98 <= 1e-6:
        return env

    # Decimate envelope to ~100 Hz (10 ms bins) for ultra-fast rolling max / 95th-pct AGC track!
    decim = max(1, int(round(sample_rate / 100.0)))
    env_dec = env[::decim]
    win_bins = max(35, min(env_dec.size, 110))  # ~1.1 second AGC window (spans ~2–4 chars, tracks slow QSB)
    # Fast sliding window peak via padded strided view
    half = win_bins // 2
    padded = np.pad(env_dec, (half, win_bins - 1 - half), mode="edge")
    # Vectorized rolling 95th percentile on decimated envelope
    from numpy.lib.stride_tricks import sliding_window_view

    windows = sliding_window_view(padded, win_bins)
    local_peak_dec = np.percentile(windows, 95.0, axis=1)

    # Smooth AGC gain envelope (~300 ms boxcar) so keying edges stay razor-sharp
    sm = max(3, min(local_peak_dec.size, 31))
    local_peak_dec = np.convolve(local_peak_dec, np.ones(sm, dtype=np.float64) / float(sm), mode="same")
    # Floor AGC reference so quiet pauses never boost pure noise floor up to 1.0
    min_ref = max(env_floor * 3.0, global_p98 * 0.10, 1e-5)
    local_peak_dec = np.maximum(local_peak_dec, min_ref)

    # Interpolate AGC track back to full sample rate
    idx_dec = np.arange(local_peak_dec.size, dtype=np.float64) * float(decim)
    local_peak = np.interp(np.arange(n, dtype=np.float64), idx_dec, local_peak_dec)
    return np.clip(env / np.maximum(local_peak, 1e-6), 0.0, 1.5)


def _detect_cw_tone(
    x: np.ndarray,
    sample_rate: int,
    min_tone_hz: float = 300.0,
    max_tone_hz: float = 1300.0,
) -> tuple[float, float]:
    """Detect dominant CW audio tone in [min_tone_hz, max_tone_hz] and its SNR (dB)."""
    nperseg = min(x.size, max(2048, min(8192, 1 << int(math.ceil(math.log2(max(256, x.size)))))))
    freqs, psd = sp_signal.welch(x, fs=sample_rate, window="hann", nperseg=nperseg, nfft=max(nperseg, 8192))
    mask = (freqs >= min_tone_hz) & (freqs <= max_tone_hz)
    if not np.any(mask):
        return 700.0, 0.0
    band_freqs = freqs[mask]
    band_psd = psd[mask]
    peak_local = int(np.argmax(band_psd))
    # Sub-bin interpolation in magnitude
    mag = np.sqrt(np.maximum(band_psd, 1e-20))
    interp_idx = _parabolic_peak(mag, peak_local)
    df = float(band_freqs[1] - band_freqs[0]) if band_freqs.size > 1 else 1.0
    tone_hz = float(band_freqs[0]) + interp_idx * df

    # Noise floor excluding +/- 60 Hz around peak
    nf_mask = np.abs(band_freqs - tone_hz) > 60.0
    noise_med = float(np.median(band_psd[nf_mask])) if np.any(nf_mask) else float(np.median(band_psd))
    snr_db = 10.0 * math.log10(max(float(band_psd[peak_local]), 1e-20) / max(noise_med, 1e-20))
    return tone_hz, snr_db


def decode_cw(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    tone_hz: float | None = None,
    min_tone_hz: float = 300.0,
    max_tone_hz: float = 1300.0,
    prosigns: bool = True,
) -> dict[str, Any]:
    """Hardened live HF CW / Morse decoder with QRN blanker, +/-60 Hz bandpass & sliding QSB AGC."""
    x = _to_float_pcm(pcm_int16)
    if x.size < max(64, int(0.05 * sample_rate)):
        return {
            "text": "",
            "wpm": 0.0,
            "tone_hz": float(tone_hz or 0.0),
            "snr_db": 0.0,
            "dot_ms": 0.0,
            "elements": 0,
            "agc_applied": False,
            "qrn_blanked_samples": 0,
        }

    x = x - float(np.mean(x))
    # Stage 1: HF QRN impulse-noise blanker before spectral tracking & filtering
    x_clean, qrn_blanked = _blank_qrn_impulses(x, sample_rate)

    if tone_hz is None:
        detected_tone, snr_db = _detect_cw_tone(x_clean, sample_rate, min_tone_hz, max_tone_hz)
    else:
        detected_tone = float(tone_hz)
        _, snr_db = _detect_cw_tone(
            x_clean,
            sample_rate,
            max(100.0, detected_tone - 150.0),
            min(sample_rate * 0.48, detected_tone + 150.0),
        )

    if snr_db < 5.0 and tone_hz is None:
        return {
            "text": "",
            "wpm": 0.0,
            "tone_hz": round(detected_tone, 1),
            "snr_db": round(snr_db, 1),
            "dot_ms": 0.0,
            "elements": 0,
            "agc_applied": False,
            "qrn_blanked_samples": qrn_blanked,
        }

    # Stage 2: Quadrature mix-down + narrow +/-60 Hz zero-phase adaptive bandpass (rejects adjacent QRM!)
    t = np.arange(x_clean.size, dtype=np.float64) / float(sample_rate)
    lo = np.exp(-1j * 2.0 * np.pi * detected_tone * t)
    baseband = x_clean * lo

    lpf_hz = min(60.0, sample_rate * 0.2)
    sos = sp_signal.butter(4, lpf_hz / (0.5 * sample_rate), btype="low", output="sos")
    bb_re = _safe_sosfiltfilt(sos, baseband.real)
    bb_im = _safe_sosfiltfilt(sos, baseband.imag)
    env_raw = np.hypot(bb_re, bb_im)

    # Light 4 ms smoothing boxcar to suppress residual key-click ripple
    win_len = max(3, int(round(0.004 * sample_rate)))
    if env_raw.size > win_len:
        kernel = np.ones(win_len, dtype=np.float64) / float(win_len)
        env_raw = np.convolve(env_raw, kernel, mode="same")

    raw_peak = float(np.percentile(env_raw, 99.0))
    raw_floor = float(np.percentile(env_raw, 10.0))
    if raw_peak < 1e-4 or (raw_peak / max(raw_floor, 1e-9)) < 1.7:
        return {
            "text": "",
            "wpm": 0.0,
            "tone_hz": round(detected_tone, 1),
            "snr_db": round(snr_db, 1),
            "dot_ms": 0.0,
            "elements": 0,
            "agc_applied": False,
            "qrn_blanked_samples": qrn_blanked,
        }

    # Stage 3: Sliding-window RMS/Peak AGC normalization to survive deep HF QSB fading!
    env = _sliding_agc_normalize(env_raw, sample_rate)
    env_peak = float(np.percentile(env, 99.0))
    env_floor = float(np.percentile(env, 10.0))

    # Stage 4: Adaptive Otsu bimodal threshold with hysteresis
    thr = _otsu_threshold(env)
    thr = max(env_floor + 0.25 * (env_peak - env_floor), min(thr, env_floor + 0.65 * (env_peak - env_floor)))
    hi_thr = thr * 1.06
    lo_thr = thr * 0.94

    state = False
    keyed = np.zeros(env.size, dtype=np.bool_)
    for i in range(env.size):
        val = env[i]
        if not state and val >= hi_thr:
            state = True
        elif state and val <= lo_thr:
            state = False
        keyed[i] = state

    # Extract run lengths (state, duration_seconds)
    changes = np.flatnonzero(np.diff(keyed.astype(np.int8)) != 0) + 1
    starts = np.concatenate(([0], changes))
    ends = np.concatenate((changes, [keyed.size]))
    raw_runs: list[tuple[bool, float]] = [
        (bool(keyed[s]), float(e - s) / float(sample_rate)) for s, e in zip(starts, ends)
    ]

    # Merge micro-glitches (< 12 ms -> > 100 WPM)
    min_glitch_s = 0.012
    cleaned: list[tuple[bool, float]] = []
    for st, dur in raw_runs:
        if dur < min_glitch_s and cleaned:
            prev_st, prev_dur = cleaned[-1]
            cleaned[-1] = (prev_st, prev_dur + dur)
        else:
            if cleaned and cleaned[-1][0] == st:
                cleaned[-1] = (st, cleaned[-1][1] + dur)
            else:
                cleaned.append((st, dur))

    # Strip leading & trailing silence
    while cleaned and not cleaned[0][0]:
        cleaned.pop(0)
    while cleaned and not cleaned[-1][0]:
        cleaned.pop()

    on_durs = np.array([d for st, d in cleaned if st], dtype=np.float64)
    off_durs = np.array([d for st, d in cleaned if not st], dtype=np.float64)
    if on_durs.size == 0:
        return {
            "text": "",
            "wpm": 0.0,
            "tone_hz": round(detected_tone, 1),
            "snr_db": round(snr_db, 1),
            "dot_ms": 0.0,
            "elements": 0,
            "agc_applied": True,
            "qrn_blanked_samples": qrn_blanked,
        }

    # Adaptive 1D 2-means clustering on ON durations to separate dits (1u) and dahs (3u)
    min_on = float(np.min(on_durs))
    max_on = float(np.max(on_durs))
    if on_durs.size >= 2 and (max_on / max(min_on, 1e-6)) > 1.75:
        c1, c2 = min_on, max_on
        for _ in range(20):
            mid = 0.5 * (c1 + c2)
            g1 = on_durs[on_durs < mid]
            g2 = on_durs[on_durs >= mid]
            if g1.size == 0 or g2.size == 0:
                break
            new_c1 = float(np.median(g1))
            new_c2 = float(np.median(g2))
            if abs(new_c1 - c1) < 1e-6 and abs(new_c2 - c2) < 1e-6:
                break
            c1, c2 = new_c1, new_c2
        ratio = c2 / max(c1, 1e-6)
        if 1.9 <= ratio <= 4.5:
            unit_s = 0.5 * (c1 + c2 / 3.0)
            dot_dash_split = 0.5 * (c1 + c2)
        else:
            unit_s = c1
            dot_dash_split = 2.0 * unit_s
    else:
        med_on = float(np.median(on_durs))
        if off_durs.size > 0:
            short_off = float(np.percentile(off_durs, 20.0))
            if med_on > 2.2 * short_off:
                unit_s = med_on / 3.0
            else:
                unit_s = med_on
        else:
            unit_s = med_on
        dot_dash_split = 2.0 * unit_s

    unit_s = max(0.015, min(0.40, unit_s))
    wpm = 1.2 / unit_s

    def _lookup_morse(code_str: str) -> str:
        if prosigns and code_str in ITU_MORSE_TO_PROSIGN:
            return ITU_MORSE_TO_PROSIGN[code_str]
        return ITU_MORSE_TO_CHAR.get(code_str, "?")

    # Decode elements into characters, prosigns, and words
    out_chars: list[str] = []
    cur_code: list[str] = []
    char_gap_thr = 2.0 * unit_s
    word_gap_thr = 5.0 * unit_s

    for st, dur in cleaned:
        if st:
            cur_code.append("." if dur < dot_dash_split else "-")
        else:
            if dur >= word_gap_thr:
                if cur_code:
                    out_chars.append(_lookup_morse("".join(cur_code)))
                    cur_code = []
                if out_chars and out_chars[-1] != " ":
                    out_chars.append(" ")
            elif dur >= char_gap_thr:
                if cur_code:
                    out_chars.append(_lookup_morse("".join(cur_code)))
                    cur_code = []

    if cur_code:
        out_chars.append(_lookup_morse("".join(cur_code)))

    decoded_text = "".join(out_chars).strip()
    return {
        "text": decoded_text,
        "wpm": round(wpm, 1),
        "tone_hz": round(detected_tone, 1),
        "snr_db": round(snr_db, 1),
        "dot_ms": round(unit_s * 1000.0, 1),
        "elements": int(on_durs.size),
        "agc_applied": True,
        "qrn_blanked_samples": qrn_blanked,
        "recommended_params": {
            "tone_hz": round(detected_tone, 1),
            "wpm": round(wpm, 1),
        },
    }


# ===========================================================================
# 2. RTTY / BAUDOT DECODER & ENCODER (5-bit ITA2)
# ===========================================================================

# Standard ITU-T Recommendation S.1 / ITA2 (US/International Baudot)
ITA2_LTRS: dict[int, str] = {
    0x00: "",
    0x01: "E",
    0x02: "\n",
    0x03: "A",
    0x04: " ",
    0x05: "S",
    0x06: "I",
    0x07: "U",
    0x08: "\r",
    0x09: "D",
    0x0A: "R",
    0x0B: "J",
    0x0C: "N",
    0x0D: "F",
    0x0E: "C",
    0x0F: "K",
    0x10: "T",
    0x11: "Z",
    0x12: "L",
    0x13: "W",
    0x14: "H",
    0x15: "Y",
    0x16: "P",
    0x17: "Q",
    0x18: "O",
    0x19: "B",
    0x1A: "G",
    0x1B: "",  # FIGS shift
    0x1C: "M",
    0x1D: "X",
    0x1E: "V",
    0x1F: "",  # LTRS shift
}

ITA2_FIGS: dict[int, str] = {
    0x00: "",
    0x01: "3",
    0x02: "\n",
    0x03: "-",
    0x04: " ",
    0x05: "'",
    0x06: "8",
    0x07: "7",
    0x08: "\r",
    0x09: "$",
    0x0A: "4",
    0x0B: "\x07",  # BELL
    0x0C: ",",
    0x0D: "!",
    0x0E: ":",
    0x0F: "(",
    0x10: "5",
    0x11: '"',
    0x12: ")",
    0x13: "2",
    0x14: "#",
    0x15: "6",
    0x16: "0",
    0x17: "1",
    0x18: "9",
    0x19: "?",
    0x1A: "&",
    0x1B: "",  # FIGS shift
    0x1C: ".",
    0x1D: "/",
    0x1E: ";",
    0x1F: "",  # LTRS shift
}

ITA2_CODE_LTRS = 0x1F
ITA2_CODE_FIGS = 0x1B

STANDARD_RTTY_SHIFTS: tuple[float, ...] = (170.0, 425.0, 450.0, 850.0)
STANDARD_RTTY_BAUDS: tuple[float, ...] = (45.45, 50.0, 75.0)
_RTTY_CLEAN_CHARS: frozenset[str] = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 \r\n.-/,:+")
_RTTY_CORE_ALNUM_SPACE: frozenset[str] = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 \r\n")
_RTTY_FIGS_NOISE_CHARS: frozenset[str] = frozenset("$'!()\"#&?;\x07")
_RTTY_VOWELS: frozenset[str] = frozenset("AEIOUY")

_CHAR_TO_ITA2_LTRS: dict[str, int] = {ch: code for code, ch in ITA2_LTRS.items() if ch}
_CHAR_TO_ITA2_FIGS: dict[str, int] = {ch: code for code, ch in ITA2_FIGS.items() if ch}


def _synth_cpfsk(
    bit_stream: list[tuple[int, float]],
    sample_rate: int,
    mark_hz: float,
    space_hz: float,
) -> np.ndarray:
    """Synthesize continuous-phase FSK from a list of (bit_0_or_1, duration_seconds)."""
    freq_segments: list[np.ndarray] = []
    phase_acc_samples = 0.0
    total_int = 0
    for bit, dur_s in bit_stream:
        phase_acc_samples += dur_s * sample_rate
        n_samp = int(round(phase_acc_samples)) - total_int
        if n_samp <= 0:
            continue
        total_int += n_samp
        f = mark_hz if bit else space_hz
        freq_segments.append(np.full(n_samp, f, dtype=np.float64))
    if not freq_segments:
        return np.empty(0, dtype=np.float64)
    freq_t = np.concatenate(freq_segments)
    phase = 2.0 * np.pi * np.cumsum(freq_t) / float(sample_rate)
    return np.sin(phase)


def encode_rtty(
    text: str,
    sample_rate: int = 12000,
    baud: float = 45.45,
    shift_hz: float = 170.0,
    mark_hz: float = 2125.0,
    inverted: bool = False,
    stop_bits: float = 1.5,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize continuous-phase 5-bit ITA2 Baudot RTTY int16 PCM audio."""
    bit_s = 1.0 / float(baud)
    high_hz = float(mark_hz)
    low_hz = float(mark_hz) - float(shift_hz)
    tx_mark = low_hz if inverted else high_hz
    tx_space = high_hz if inverted else low_hz

    codes: list[int] = [ITA2_CODE_LTRS]
    figs_mode = False
    for ch in text.upper():
        if ch in (" ", "\r", "\n"):
            codes.append(_CHAR_TO_ITA2_LTRS[ch])
        elif ch in _CHAR_TO_ITA2_LTRS:
            if figs_mode:
                codes.append(ITA2_CODE_LTRS)
                figs_mode = False
            codes.append(_CHAR_TO_ITA2_LTRS[ch])
        elif ch in _CHAR_TO_ITA2_FIGS:
            if not figs_mode:
                codes.append(ITA2_CODE_FIGS)
                figs_mode = True
            codes.append(_CHAR_TO_ITA2_FIGS[ch])

    # Leading idle mark carrier (~120 ms), framed start + 5 LSB-first data + stop bits, trailing idle
    bits: list[tuple[int, float]] = [(1, 0.12)]
    for code in codes:
        bits.append((0, bit_s))  # Start bit (Space)
        for b in range(5):
            bits.append(((code >> b) & 1, bit_s))
        bits.append((1, bit_s * float(stop_bits)))  # Stop bit (Mark)
    bits.append((1, 0.12))

    sig = _synth_cpfsk(bits, sample_rate, tx_mark, tx_space)
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0)


def _detect_fsk_pair(
    x: np.ndarray,
    sample_rate: int,
    shift_hz: float,
    min_hz: float = 350.0,
    max_hz: float = 3400.0,
) -> tuple[float, float, float]:
    """Detect twin FSK mark/space audio tones separated by `shift_hz` via Welch PSD."""
    nperseg = min(x.size, 4096)
    nfft = max(4096, 1 << int(math.ceil(math.log2(max(256, nperseg)))))
    freqs, psd = sp_signal.welch(x, fs=sample_rate, window="hann", nperseg=nperseg, nfft=nfft)
    df = float(freqs[1] - freqs[0]) if freqs.size > 1 else 1.0
    shift_bins = max(1, int(round(shift_hz / df)))

    lo_idx = int(np.searchsorted(freqs, min_hz))
    hi_idx = int(np.searchsorted(freqs, min(max_hz, sample_rate * 0.48) - shift_hz))
    if hi_idx <= lo_idx + 1:
        return 2125.0, 2125.0 - shift_hz, 0.0

    # Score pair (f_low, f_low + shift) requiring BOTH peaks to be strong (geometric + arithmetic)
    p_low = psd[lo_idx:hi_idx]
    p_high = psd[lo_idx + shift_bins : hi_idx + shift_bins]
    # Allow +/- 1 bin tolerance around shift
    best_high = p_high.copy()
    for d in (-1, 1):
        s = lo_idx + shift_bins + d
        e = hi_idx + shift_bins + d
        if s >= 0 and e <= psd.size:
            best_high = np.maximum(best_high, psd[s:e])

    pair_score = np.sqrt(np.maximum(p_low, 0.0) * np.maximum(best_high, 0.0)) + 0.2 * (p_low + best_high)
    best_rel = int(np.argmax(pair_score))
    best_low_bin = lo_idx + best_rel

    # Refine low and high bins locally
    low_win_start = max(0, best_low_bin - 2)
    low_win_end = min(psd.size, best_low_bin + 3)
    refined_low_bin = low_win_start + int(np.argmax(psd[low_win_start:low_win_end]))

    high_center = refined_low_bin + shift_bins
    high_win_start = max(0, high_center - 3)
    high_win_end = min(psd.size, high_center + 4)
    refined_high_bin = high_win_start + int(np.argmax(psd[high_win_start:high_win_end]))

    mag = np.sqrt(np.maximum(psd, 1e-20))
    f_low = _parabolic_peak(mag, refined_low_bin) * df
    f_high = _parabolic_peak(mag, refined_high_bin) * df
    # Enforce shift lock if one peak dominated slightly
    if abs((f_high - f_low) - shift_hz) > max(25.0, 0.15 * shift_hz):
        if psd[refined_high_bin] >= psd[refined_low_bin]:
            f_low = f_high - shift_hz
        else:
            f_high = f_low + shift_hz

    band_med = float(np.median(psd[lo_idx : hi_idx + shift_bins]))
    peak_p = 0.5 * (float(psd[refined_low_bin]) + float(psd[refined_high_bin]))
    snr_db = 10.0 * math.log10(max(peak_p, 1e-20) / max(band_med, 1e-20))
    return f_high, f_low, snr_db


def _detect_fsk_pair_auto(
    x: np.ndarray,
    sample_rate: int,
    min_hz: float = 300.0,
    max_hz: float = 3600.0,
) -> tuple[float, float, float, float, float]:
    """Auto-detect twin FSK mark/space audio tones and snap shift to standard RTTY shifts (170/425/450/850 Hz).

    Returns `(f_high, f_low, snapped_shift_hz, measured_shift_hz, snr_db)` keeping exact
    measured `(f_high, f_low)` for matched quadrature filtering.
    """
    nperseg = min(x.size, 4096)
    nfft = max(8192, 1 << int(math.ceil(math.log2(max(256, nperseg)))))
    freqs, psd = sp_signal.welch(x, fs=sample_rate, window="hann", nperseg=nperseg, nfft=nfft)
    df = float(freqs[1] - freqs[0]) if freqs.size > 1 else 1.0

    hi_lim = min(float(max_hz), float(sample_rate) * 0.48)
    lo_idx = int(np.searchsorted(freqs, float(min_hz)))
    hi_idx = int(np.searchsorted(freqs, hi_lim))
    if hi_idx <= lo_idx + 8:
        return 2125.0, 1955.0, 170.0, 170.0, 0.0

    band_f = freqs[lo_idx:hi_idx]
    band_p = np.maximum(psd[lo_idx:hi_idx], 1e-24)
    band_med = float(np.median(band_p))

    # Gentle ~15 Hz Hann smoothing suppresses random-bit ripple on 75 bd FSK without merging 170 Hz shifts
    k_bins = max(3, int(round(15.0 / df)))
    if k_bins % 2 == 0:
        k_bins += 1
    k_win = np.hanning(k_bins + 2)[1:-1]
    k_win = k_win / float(np.sum(k_win))
    smooth_p = np.convolve(band_p, k_win, mode="same")

    max_sp = float(np.max(smooth_p))
    min_dist = max(3, int(round(110.0 / df)))
    peaks_idx, _ = sp_signal.find_peaks(smooth_p, distance=min_dist, height=max_sp * 0.05)

    def _refine_peak_centroid(pk_bin: int) -> tuple[float, float]:
        half_w = max(2, int(round(20.0 / df)))
        s0 = max(0, pk_bin - half_w)
        s1 = min(band_p.size, pk_bin + half_w + 1)
        seg_p = band_p[s0:s1]
        seg_f = band_f[s0:s1]
        weights = np.maximum(seg_p - band_med, 0.0)
        w_sum = float(np.sum(weights))
        if w_sum > 1e-24:
            f_c = float(np.sum(seg_f * weights) / w_sum)
        else:
            f_c = float(band_f[pk_bin])
        return f_c, float(np.max(seg_p))

    best_pair: tuple[float, float, float, float, float, float] | None = None
    if peaks_idx.size >= 2:
        top_peaks = sorted(peaks_idx.tolist(), key=lambda i: float(smooth_p[i]), reverse=True)[:8]
        refined = [(*_refine_peak_centroid(idx), float(smooth_p[idx])) for idx in top_peaks]
        for a_i in range(len(refined)):
            fa, raw_pa, sm_pa = refined[a_i]
            for b_i in range(a_i + 1, len(refined)):
                fb, raw_pb, sm_pb = refined[b_i]
                f_lo, f_hi = (fa, fb) if fa < fb else (fb, fa)
                sep = f_hi - f_lo
                nearest_std = min(STANDARD_RTTY_SHIFTS, key=lambda s: abs(sep - s))
                dist = abs(sep - nearest_std)
                if dist <= max(35.0, 0.08 * nearest_std):
                    # Weight geometric smoothed-peak power + crisp proximity to standard shift
                    pair_sc = math.sqrt(max(sm_pa, 0.0) * max(sm_pb, 0.0)) / (1.0 + (dist / 20.0) ** 2)
                    peak_p = 0.5 * (raw_pa + raw_pb)
                    snr = 10.0 * math.log10(max(peak_p, 1e-20) / max(band_med, 1e-20))
                    if best_pair is None or pair_sc > best_pair[0]:
                        best_pair = (pair_sc, f_hi, f_lo, nearest_std, sep, snr)

    if best_pair is not None:
        _, f_high, f_low, snapped_shift, measured_shift, snr_db = best_pair
        return f_high, f_low, float(snapped_shift), float(measured_shift), float(snr_db)

    # Fallback: sweep fixed shift detector across all standard RTTY shifts
    fb_best: tuple[float, float, float, float] | None = None
    for s in STANDARD_RTTY_SHIFTS:
        fh, fl, snr = _detect_fsk_pair(x, sample_rate, s, min_hz=min_hz, max_hz=max_hz)
        if fb_best is None or snr > fb_best[3]:
            fb_best = (fh, fl, s, snr)
    assert fb_best is not None
    fh, fl, s_std, snr = fb_best
    return fh, fl, float(s_std), float(fh - fl), float(snr)


def _fsk_metric_from_mixed(
    z_high: np.ndarray,
    z_low: np.ndarray,
    sample_rate: int,
    baud: float,
) -> np.ndarray:
    """Fast overlap-add matched envelope discriminator from pre-mixed complex basebands (>0 High, <0 Low)."""
    spb = float(sample_rate) / float(baud)
    win_len = max(3, int(round(0.85 * spb)))
    if win_len % 2 == 0:
        win_len += 1
    kernel = np.hanning(win_len + 2)[1:-1]
    kernel = kernel / float(np.sum(kernel))

    h_re = sp_signal.oaconvolve(z_high.real, kernel, mode="same")
    h_im = sp_signal.oaconvolve(z_high.imag, kernel, mode="same")
    l_re = sp_signal.oaconvolve(z_low.real, kernel, mode="same")
    l_im = sp_signal.oaconvolve(z_low.imag, kernel, mode="same")

    return np.hypot(h_re, h_im) - np.hypot(l_re, l_im)


def _fsk_quadrature_discriminator(
    x: np.ndarray,
    sample_rate: int,
    mark_hz: float,
    space_hz: float,
    baud: float,
) -> np.ndarray:
    """Dual matched quadrature filter discriminator: > 0 for Mark (1), < 0 for Space (0)."""
    t = np.arange(x.size, dtype=np.float64) / float(sample_rate)
    z_mark = x * np.exp(-1j * 2.0 * np.pi * mark_hz * t)
    z_space = x * np.exp(-1j * 2.0 * np.pi * space_hz * t)
    return _fsk_metric_from_mixed(z_mark, z_space, sample_rate, baud)


def _frame_rtty_metric(
    metric: np.ndarray,
    spb: float,
    stop_bits: float = 1.5,
    uos: bool = False,
) -> tuple[str, list[int], int, int, float]:
    """Decode UART-framed 5-bit ITA2 Baudot stream from discriminator metric (>0 Mark, <0 Space).

    Returns `(decoded_text, raw_5bit_codes, valid_frames, framing_errors, eye_margin)`.
    """
    n = metric.size
    chars: list[str] = []
    codes: list[int] = []
    figs_mode = False
    valid_frames = 0
    framing_errors = 0
    eye_samples: list[float] = []

    i = 0
    seen_mark = False
    stop_off = 6.0 + 0.5 * min(float(stop_bits), 1.0)
    while i < n - int(7.0 * spb):
        if metric[i] > 0.0:
            seen_mark = True
            i += 1
            continue
        if not seen_mark:
            i += 1
            continue

        # Detected Mark -> Space falling edge at sample `i`
        start_mid = int(round(i + 0.5 * spb))
        stop_sample = int(round(i + stop_off * spb))
        if stop_sample >= n:
            break

        # Validate start bit center is still Space (rejects noise glitches)
        if metric[start_mid] >= 0.0:
            i += max(1, int(0.1 * spb))
            continue

        # Sample 5 data bits (LSB first)
        code = 0
        bit_abs = abs(float(metric[start_mid])) + abs(float(metric[stop_sample]))
        for b in range(5):
            idx = int(round(i + (1.5 + b) * spb))
            val = float(metric[idx])
            bit_abs += abs(val)
            if val > 0.0:
                code |= 1 << b

        # Validate stop bit is Mark
        if metric[stop_sample] <= 0.0:
            framing_errors += 1
            i += max(1, int(0.25 * spb))
            continue

        # Valid 5-bit ITA2 codeword!
        valid_frames += 1
        codes.append(code)
        eye_samples.append(bit_abs / 7.0)
        if code == ITA2_CODE_LTRS:
            figs_mode = False
        elif code == ITA2_CODE_FIGS:
            figs_mode = True
        else:
            ch = ITA2_FIGS.get(code, "") if figs_mode else ITA2_LTRS.get(code, "")
            if ch:
                chars.append(ch)
            if uos and code == 0x04:
                figs_mode = False

        # Advance into middle of stop bit so next falling edge re-syncs cleanly
        i = stop_sample
        seen_mark = True

    decoded = "".join(chars).strip()
    if eye_samples:
        ref_amp = float(np.percentile(np.abs(metric), 90.0)) + 1e-12
        eye_margin = min(1.0, float(np.mean(eye_samples)) / ref_amp)
    else:
        eye_margin = 0.0
    return decoded, codes, valid_frames, framing_errors, eye_margin


def _shannon_entropy_bits(codes: list[int]) -> float:
    """Compute Shannon entropy in bits (0.0..5.0) over 5-bit ITA2 codewords."""
    if len(codes) < 2:
        return 0.0
    counts = np.bincount(np.asarray(codes, dtype=np.int64), minlength=32)
    probs = counts[counts > 0].astype(np.float64) / float(len(codes))
    return float(-np.sum(probs * np.log2(probs)))


def _rtty_baud_timing_scores(
    metric: np.ndarray,
    sample_rate: int,
    baud: float,
) -> tuple[float, float, float, int]:
    """Measure bit-transition timing concentration at `1/baud` for positive, negative, and all runs.

    Returns `(pos_score, neg_score, sync_all_score, total_runs)`.
    In 1.5-stop-bit UART RTTY, Space runs are exact integer multiples of `T = 1/baud`,
    whereas in synchronous FSK BOTH Mark and Space runs are exact integer multiples of `T`.
    """
    if metric.size < 32:
        return 0.0, 0.0, 0.0, 0
    s = np.signbit(metric)  # True where metric < 0
    edges = np.flatnonzero(s[:-1] != s[1:])
    if edges.size < 4:
        return 0.0, 0.0, 0.0, 0

    m0 = np.abs(metric[edges])
    m1 = np.abs(metric[edges + 1])
    frac = m0 / np.maximum(m0 + m1, 1e-20)
    crossings = edges.astype(np.float64) + frac
    dts = np.diff(crossings) / float(sample_rate)
    # Run `k` between crossing `k` and `k+1` has polarity of sample `edges[k] + 1`
    run_is_neg = s[edges[:-1] + 1]

    valid = (dts >= 0.005) & (dts <= 0.16)
    dts = dts[valid]
    run_is_neg = run_is_neg[valid]
    if dts.size < 4:
        return 0.0, 0.0, 0.0, int(dts.size)

    bit_t = 1.0 / float(baud)

    def _score_runs(runs: np.ndarray) -> float:
        if runs.size < 3:
            return 0.0
        ratios = runs / bit_t
        nearest_k = np.maximum(1.0, np.round(ratios))
        err = np.abs(ratios - nearest_k)
        align = float(np.mean(np.exp(-((err / 0.15) ** 2))))
        min_q = float(np.percentile(runs, 15.0))
        fund = math.exp(-(((min_q / bit_t) - 1.0) / 0.22) ** 2)
        return 0.65 * align + 0.35 * fund

    pos_runs = dts[~run_is_neg]
    neg_runs = dts[run_is_neg]
    return _score_runs(pos_runs), _score_runs(neg_runs), _score_runs(dts), int(dts.size)


def _rtty_text_readability(text: str, codes: list[int]) -> tuple[float, float]:
    """Score decoded RTTY text readability (0..1) and clean alnum+space ratio (0..1)."""
    if not text or not codes:
        return 0.0, 0.0
    n_chars = len(text)
    clean_cnt = sum(1 for ch in text if ch in _RTTY_CLEAN_CHARS)
    alnum_sp_cnt = sum(1 for ch in text if ch in _RTTY_CORE_ALNUM_SPACE)
    noise_cnt = sum(1 for ch in text if ch in _RTTY_FIGS_NOISE_CHARS)
    alpha_chars = [ch for ch in text if "A" <= ch <= "Z"]

    clean_ratio = float(clean_cnt) / float(n_chars)
    alnum_ratio = float(alnum_sp_cnt) / float(n_chars)
    noise_ratio = float(noise_cnt) / float(n_chars)

    nul_ratio = sum(1 for c in codes if c == 0x00) / float(len(codes))
    shift_ratio = sum(1 for c in codes if c in (ITA2_CODE_LTRS, ITA2_CODE_FIGS)) / float(len(codes))

    # Penalize stuck single-char gibberish runs (e.g. "TTTTTTT" or ";;;;;;;")
    max_run = 1
    cur_run = 1
    for idx in range(1, n_chars):
        if text[idx] == text[idx - 1] and text[idx] != " ":
            cur_run += 1
            if cur_run > max_run:
                max_run = cur_run
        else:
            cur_run = 1
    rep_penalty = 0.25 if (n_chars >= 6 and max_run >= max(5, int(0.45 * n_chars))) else 0.0

    # Gentle vowel sanity check on longer alphabetic sequences (counts Y for "RYRY")
    vowel_adj = 0.0
    if len(alpha_chars) >= 8:
        v_ratio = sum(1 for ch in alpha_chars if ch in _RTTY_VOWELS) / float(len(alpha_chars))
        if 0.14 <= v_ratio <= 0.65:
            vowel_adj = 0.08
        elif v_ratio < 0.06:
            vowel_adj = -0.15

    shift_penalty = max(0.0, shift_ratio - 0.35) * 0.8
    score = (
        0.55 * clean_ratio
        + 0.37 * alnum_ratio
        - 0.65 * noise_ratio
        - 0.60 * nul_ratio
        - shift_penalty
        - rep_penalty
        + vowel_adj
    )
    return max(0.0, min(1.0, score)), alnum_ratio


def decode_rtty(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    baud: float = 45.45,
    shift_hz: float = 170.0,
    mark_hz: float | None = None,
    inverted: bool = False,
    stop_bits: float = 1.5,
    uos: bool = False,
    auto_tune: bool = False,
) -> dict[str, Any]:
    """Demodulate FSK RTTY audio PCM into ASCII via 5-bit ITA2 Baudot state machine.

    When `auto_tune=True`, automatically measures twin FSK shift (snapping to 170/425/450/850 Hz
    while retaining exact measured mark/space frequencies), searches `(baud, inverted)` across
    `(45.45, 50.0, 75.0) x (False, True)`, reports `recommended_params`, and honestly flags
    strong synchronous or encrypted military FSK traffic (e.g., KG-84 / STANAG 4481).
    """
    x = _to_float_pcm(pcm_int16)
    min_spb = float(sample_rate) / (75.0 if auto_tune else float(baud))
    if x.size < int(min_spb * 8):
        return {
            "text": "",
            "baud": float(baud),
            "shift_hz": float(shift_hz),
            "mark_hz": float(mark_hz or 0.0),
            "space_hz": float((mark_hz - shift_hz) if mark_hz else 0.0),
            "inverted": bool(inverted),
            "chars_decoded": 0,
            "framing_errors": 0,
            "framing_error_rate": 1.0,
            "entropy_bits": 0.0,
            "score": 0.0,
            "snr_db": 0.0,
            "auto_tuned": bool(auto_tune),
            "likely_encrypted_or_sync": False,
            "auto_tune_note": None,
            "recommended_params": {
                "baud": float(baud),
                "shift_hz": float(shift_hz),
                "inverted": bool(inverted),
            },
        }

    x = x - float(np.mean(x))

    if not auto_tune:
        spb = float(sample_rate) / float(baud)
        if mark_hz is None:
            f_high, f_low, snr_db = _detect_fsk_pair(x, sample_rate, shift_hz)
        else:
            f_high = float(mark_hz)
            f_low = float(mark_hz) - float(shift_hz)
            _, _, snr_db = _detect_fsk_pair(x, sample_rate, shift_hz)

        rx_mark = f_low if inverted else f_high
        rx_space = f_high if inverted else f_low
        metric = _fsk_quadrature_discriminator(x, sample_rate, rx_mark, rx_space, baud)
        decoded, codes, valid_frames, framing_errors, eye_margin = _frame_rtty_metric(
            metric, spb, stop_bits=stop_bits, uos=uos
        )
        total_attempts = valid_frames + framing_errors
        fer = (float(framing_errors) / float(total_attempts)) if total_attempts > 0 else (0.0 if valid_frames else 1.0)
        entropy_bits = _shannon_entropy_bits(codes)
        readability, _ = _rtty_text_readability(decoded, codes)
        score = round(
            (0.45 * (1.0 - fer) + 0.40 * readability + 0.15 * eye_margin)
            * (0.35 + 0.65 * min(1.0, valid_frames / 6.0)),
            4,
        )
        return {
            "text": decoded,
            "baud": float(baud),
            "shift_hz": float(shift_hz),
            "mark_hz": round(rx_mark, 1),
            "space_hz": round(rx_space, 1),
            "inverted": bool(inverted),
            "chars_decoded": len(decoded),
            "framing_errors": framing_errors,
            "framing_error_rate": round(fer, 4),
            "entropy_bits": round(entropy_bits, 3),
            "score": score,
            "snr_db": round(snr_db, 1),
            "auto_tuned": False,
            "likely_encrypted_or_sync": False,
            "auto_tune_note": None,
            "recommended_params": {
                "baud": float(baud),
                "shift_hz": float(shift_hz),
                "inverted": bool(inverted),
            },
        }

    # --- Adaptive Self-Tuning RTTY ---
    # 1. Measure exact twin FSK tones and snap shift to standard 170 / 425 / 450 / 850 Hz
    f_high, f_low, snapped_shift, measured_shift, snr_db = _detect_fsk_pair_auto(x, sample_rate)

    # 2. Mix complex basebands ONCE and evaluate 3 bauds x 2 polarities via fast OLA matched filter
    t = np.arange(x.size, dtype=np.float64) / float(sample_rate)
    z_high = x * np.exp(-1j * 2.0 * np.pi * f_high * t)
    z_low = x * np.exp(-1j * 2.0 * np.pi * f_low * t)

    candidates: list[dict[str, Any]] = []
    baud_sync_scores: dict[float, float] = {}

    for cand_baud in STANDARD_RTTY_BAUDS:
        cand_spb = float(sample_rate) / float(cand_baud)
        if x.size < int(cand_spb * 8):
            continue
        metric_norm = _fsk_metric_from_mixed(z_high, z_low, sample_rate, cand_baud)
        pos_t_sc, neg_t_sc, sync_t_sc, n_runs = _rtty_baud_timing_scores(metric_norm, sample_rate, cand_baud)
        baud_sync_scores[cand_baud] = sync_t_sc

        for cand_inv in (False, True):
            m_oriented = -metric_norm if cand_inv else metric_norm
            space_t_sc = pos_t_sc if cand_inv else neg_t_sc
            decoded, codes, valid_frames, ferr, eye_margin = _frame_rtty_metric(
                m_oriented, cand_spb, stop_bits=stop_bits, uos=uos
            )
            total_attempts = valid_frames + ferr
            fer = (float(ferr) / float(total_attempts)) if total_attempts > 0 else 1.0
            framing_validity = 1.0 - fer
            entropy_bits = _shannon_entropy_bits(codes)
            readability, alnum_ratio = _rtty_text_readability(decoded, codes)
            len_conf = min(1.0, float(valid_frames) / 6.0)

            cand_score = (
                0.36 * framing_validity
                + 0.30 * readability
                + 0.24 * space_t_sc
                + 0.10 * eye_margin
            ) * (0.35 + 0.65 * len_conf)

            candidates.append(
                {
                    "baud": float(cand_baud),
                    "inverted": bool(cand_inv),
                    "text": decoded,
                    "codes": codes,
                    "valid_frames": valid_frames,
                    "framing_errors": ferr,
                    "framing_error_rate": fer,
                    "entropy_bits": entropy_bits,
                    "readability": readability,
                    "alnum_ratio": alnum_ratio,
                    "space_timing_score": space_t_sc,
                    "sync_timing_score": sync_t_sc,
                    "runs": n_runs,
                    "score": cand_score,
                }
            )

    if not candidates:
        return {
            "text": "",
            "baud": float(baud),
            "shift_hz": float(snapped_shift),
            "measured_shift_hz": round(measured_shift, 1),
            "mark_hz": round(f_high, 1),
            "space_hz": round(f_low, 1),
            "inverted": False,
            "chars_decoded": 0,
            "framing_errors": 0,
            "framing_error_rate": 1.0,
            "entropy_bits": 0.0,
            "score": 0.0,
            "snr_db": round(snr_db, 1),
            "auto_tuned": True,
            "likely_encrypted_or_sync": False,
            "auto_tune_note": f"Auto-locked {baud:g} bd / {snapped_shift:g} Hz (NORM)",
            "recommended_params": {
                "baud": float(baud),
                "shift_hz": float(snapped_shift),
                "inverted": False,
            },
        }

    best = max(candidates, key=lambda c: c["score"])

    # 3. Honest Encrypted / Synchronous Military FSK Detector (e.g. KG-84 / STANAG 4481 / NSS 75/850)
    likely_encrypted_or_sync = bool(
        snr_db >= 18.0
        and snapped_shift >= 425.0
        and (
            best["framing_error_rate"] >= 0.25
            or (best["entropy_bits"] >= 4.3 and best["readability"] < 0.72)
        )
    )

    if likely_encrypted_or_sync:
        # On synchronous/encrypted FSK without UART framing, bit-transition timing identifies exact baud!
        best_sync_baud = max(baud_sync_scores, key=lambda b: baud_sync_scores[b])
        win_baud = float(best_sync_baud) if baud_sync_scores.get(best_sync_baud, 0.0) >= 0.40 else float(best["baud"])
        win_inv = False
        rx_mark = f_high
        rx_space = f_low
        out_text = ""
        auto_tune_note = (
            f"Locked {win_baud:g} bd / {snapped_shift:g} Hz FSK — synchronous or encrypted "
            "military traffic (e.g., KG-84 / STANAG 4481)"
        )
    else:
        win_baud = float(best["baud"])
        win_inv = bool(best["inverted"])
        rx_mark = f_low if win_inv else f_high
        rx_space = f_high if win_inv else f_low
        out_text = str(best["text"])
        auto_tune_note = (
            f"Auto-locked {win_baud:g} bd / {snapped_shift:g} Hz ({'INV' if win_inv else 'NORM'})"
        )

    return {
        "text": out_text,
        "baud": win_baud,
        "shift_hz": float(snapped_shift),
        "measured_shift_hz": round(measured_shift, 1),
        "mark_hz": round(rx_mark, 1),
        "space_hz": round(rx_space, 1),
        "inverted": win_inv,
        "chars_decoded": len(out_text),
        "framing_errors": int(best["framing_errors"]),
        "framing_error_rate": round(float(best["framing_error_rate"]), 4),
        "entropy_bits": round(float(best["entropy_bits"]), 3),
        "score": round(float(best["score"]), 4),
        "snr_db": round(snr_db, 1),
        "auto_tuned": True,
        "likely_encrypted_or_sync": likely_encrypted_or_sync,
        "auto_tune_note": auto_tune_note,
        "recommended_params": {
            "baud": win_baud,
            "shift_hz": float(snapped_shift),
            "inverted": win_inv,
        },
    }


# ===========================================================================
# 3. NAVTEX / SITOR-B DECODER & ENCODER (ITU-R M.476 / CCIR-476)
# ===========================================================================

# Exact ITU-R M.476-5 / CCIR-476 7-bit constant-weight codewords (4 B-bits, 3 Y-bits;
# exact bitwise complement has 3 mark bits and 4 space bits — decoder auto-detects both!).
CCIR476_LTRS: dict[int, str] = {
    0x47: "A",
    0x72: "B",
    0x1D: "C",
    0x53: "D",
    0x56: "E",
    0x1B: "F",
    0x35: "G",
    0x69: "H",
    0x4D: "I",
    0x17: "J",
    0x1E: "K",
    0x65: "L",
    0x39: "M",
    0x59: "N",
    0x71: "O",
    0x2D: "P",
    0x2E: "Q",
    0x55: "R",
    0x4B: "S",
    0x74: "T",
    0x4E: "U",
    0x3C: "V",
    0x27: "W",
    0x3A: "X",
    0x2B: "Y",
    0x63: "Z",
    0x78: "\r",
    0x6C: "\n",
    0x5C: " ",
}

CCIR476_FIGS: dict[int, str] = {
    0x47: "-",
    0x72: "?",
    0x1D: ":",
    0x53: "$",
    0x56: "3",
    0x1B: "!",
    0x35: "&",
    0x69: "#",
    0x4D: "8",
    0x17: "'",
    0x1E: "(",
    0x65: ")",
    0x39: ".",
    0x59: ",",
    0x71: "9",
    0x2D: "0",
    0x2E: "1",
    0x55: "4",
    0x4B: "\x07",
    0x74: "5",
    0x4E: "7",
    0x3C: ";",
    0x27: "2",
    0x3A: "/",
    0x2B: "6",
    0x63: '"',
    0x78: "\r",
    0x6C: "\n",
    0x5C: " ",
}

CCIR476_LTRS_SHIFT = 0x5A
CCIR476_FIGS_SHIFT = 0x36
CCIR476_ALPHA = 0x0F  # Idle signal alpha / Phasing 1
CCIR476_BETA = 0x33   # Idle signal beta
CCIR476_CHAR32 = 0x6A # Blank / NUL
CCIR476_REP = 0x66    # Signal repetition (RQ) / Phasing 2

CCIR476_VALID_CODES: frozenset[int] = frozenset(
    list(CCIR476_LTRS.keys())
    + [
        CCIR476_LTRS_SHIFT,
        CCIR476_FIGS_SHIFT,
        CCIR476_ALPHA,
        CCIR476_BETA,
        CCIR476_CHAR32,
        CCIR476_REP,
    ]
)

_CHAR_TO_CCIR_LTRS: dict[str, int] = {ch: code for code, ch in CCIR476_LTRS.items()}
_CHAR_TO_CCIR_FIGS: dict[str, int] = {ch: code for code, ch in CCIR476_FIGS.items()}


def _is_valid_ccir476(code: int) -> bool:
    """Check 7-bit constant-weight validity (exact 4 B-bits / 3 Y-bits in standard representation)."""
    return (code in CCIR476_VALID_CODES) and (bin(code & 0x7F).count("1") == 4)


def encode_navtex(
    text: str,
    sample_rate: int = 12000,
    mark_hz: float = 1785.0,
    shift_hz: float = 170.0,
    baud: float = 100.0,
    fec: bool = True,
    inverted: bool = False,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize authentic 100-baud, 170-Hz shift NAVTEX / SITOR-B FEC int16 PCM audio."""
    bit_s = 1.0 / float(baud)
    high_hz = float(mark_hz)
    low_hz = float(mark_hz) - float(shift_hz)
    # In standard 3-mark/4-space RF convention, Y=Mark(high), B=Space(low) -> bitwise complement of B-is-1 table!
    # We transmit standard 3-mark/4-space (`bit = 0 if (code >> b) & 1 else 1`) when inverted=False.
    tx_mark = low_hz if inverted else high_hz
    tx_space = high_hz if inverted else low_hz

    payload_syms: list[int] = [CCIR476_LTRS_SHIFT]
    figs_mode = False
    for ch in text.upper():
        if ch in (" ", "\r", "\n"):
            payload_syms.append(_CHAR_TO_CCIR_LTRS[ch])
        elif ch in _CHAR_TO_CCIR_LTRS:
            if figs_mode:
                payload_syms.append(CCIR476_LTRS_SHIFT)
                figs_mode = False
            payload_syms.append(_CHAR_TO_CCIR_LTRS[ch])
        elif ch in _CHAR_TO_CCIR_FIGS:
            if not figs_mode:
                payload_syms.append(CCIR476_FIGS_SHIFT)
                figs_mode = True
            payload_syms.append(_CHAR_TO_CCIR_FIGS[ch])

    tx_syms: list[int] = []
    if fec:
        # Authentic SITOR-B FEC phasing (alternating REP / ALPHA) + 3-char (5-symbol / 280 ms) DX/RX time diversity!
        for _ in range(4):
            tx_syms.append(CCIR476_REP)
            tx_syms.append(CCIR476_ALPHA)
        padded = payload_syms + [CCIR476_ALPHA, CCIR476_ALPHA, CCIR476_ALPHA]
        rx_delay: list[int] = [CCIR476_ALPHA, CCIR476_ALPHA, CCIR476_ALPHA]
        for sym in padded:
            tx_syms.append(sym)             # DX slot (even)
            tx_syms.append(rx_delay.pop(0)) # RX slot (odd, delayed by 3 chars = 7 symbols after DX)
            rx_delay.append(sym)
        # Flush trailing phasing
        tx_syms.extend([CCIR476_ALPHA, CCIR476_ALPHA])
    else:
        tx_syms.extend([CCIR476_REP, CCIR476_ALPHA])
        tx_syms.extend(payload_syms)
        tx_syms.append(CCIR476_ALPHA)

    bits: list[tuple[int, float]] = [(1, 0.05)]
    for sym in tx_syms:
        # Convert 4-of-7 (B=1, Y=0) into 3-mark / 4-space RF bits (Y=1 Mark, B=0 Space), LSB first
        wire_code = (~sym) & 0x7F
        for b in range(7):
            bits.append(((wire_code >> b) & 1, bit_s))
    bits.append((1, 0.05))

    sig = _synth_cpfsk(bits, sample_rate, tx_mark, tx_space)
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0)


def _optimal_symbol_clock(metric: np.ndarray, spb: float) -> np.ndarray:
    """Recover symbol sampling indices by maximizing eye-opening magnitude across phase offsets."""
    n = metric.size
    step = max(1, int(round(spb / 24.0)))
    n_candidates = max(1, int(round(spb)))
    best_phase = 0.0
    best_score = -1.0
    for ph in range(0, n_candidates, step):
        idx = np.arange(ph, n, spb, dtype=np.float64)
        idx_i = np.round(idx).astype(np.int64)
        idx_i = idx_i[idx_i < n]
        if idx_i.size == 0:
            continue
        score = float(np.mean(np.abs(metric[idx_i])))
        if score > best_score:
            best_score = score
            best_phase = float(ph)
    # Fine refinement around best_phase
    fine_lo = max(0, int(best_phase) - step)
    fine_hi = min(n_candidates, int(best_phase) + step + 1)
    for ph in range(fine_lo, fine_hi):
        idx = np.arange(ph, n, spb, dtype=np.float64)
        idx_i = np.round(idx).astype(np.int64)
        idx_i = idx_i[idx_i < n]
        if idx_i.size == 0:
            continue
        score = float(np.mean(np.abs(metric[idx_i])))
        if score > best_score:
            best_score = score
            best_phase = float(ph)
    final_idx = np.round(np.arange(best_phase, n, spb, dtype=np.float64)).astype(np.int64)
    return final_idx[final_idx < n]


def _decode_ccir476_symbols_to_text(symbols: list[int | None]) -> str:
    """Run LTRS/FIGS CCIR-476 character state machine over error-checked symbols."""
    figs_mode = False
    out: list[str] = []
    for sym in symbols:
        if sym is None:
            continue
        if sym in (CCIR476_ALPHA, CCIR476_BETA, CCIR476_REP, CCIR476_CHAR32):
            continue
        if sym == CCIR476_LTRS_SHIFT:
            figs_mode = False
            continue
        if sym == CCIR476_FIGS_SHIFT:
            figs_mode = True
            continue
        ch = CCIR476_FIGS.get(sym, "") if figs_mode else CCIR476_LTRS.get(sym, "")
        if ch:
            out.append(ch)
    return "".join(out).strip()


def decode_navtex(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    mark_hz: float | None = None,
    shift_hz: float = 170.0,
    baud: float = 100.0,
    inverted: bool | None = None,
) -> dict[str, Any]:
    """Demodulate 100-baud, 170-Hz FSK NAVTEX / SITOR-B audio using CCIR-476 error checking."""
    x = _to_float_pcm(pcm_int16)
    spb = float(sample_rate) / float(baud)
    if x.size < int(spb * 21):
        return {
            "text": "",
            "baud": float(baud),
            "shift_hz": float(shift_hz),
            "mark_hz": float(mark_hz or 0.0),
            "space_hz": float((mark_hz - shift_hz) if mark_hz else 0.0),
            "fec_mode": False,
            "valid_symbols": 0,
            "invalid_symbols": 0,
            "fec_corrected": 0,
            "inverted": bool(inverted or False),
            "snr_db": 0.0,
        }

    x = x - float(np.mean(x))
    if mark_hz is None:
        f_high, f_low, snr_db = _detect_fsk_pair(x, sample_rate, shift_hz)
    else:
        f_high = float(mark_hz)
        f_low = float(mark_hz) - float(shift_hz)
        _, _, snr_db = _detect_fsk_pair(x, sample_rate, shift_hz)

    metric = _fsk_quadrature_discriminator(x, sample_rate, f_high, f_low, baud)
    sample_idx = _optimal_symbol_clock(metric, spb)
    raw_bits = (metric[sample_idx] > 0.0).astype(np.int8)

    # Trim leading/trailing constant idle tone (e.g. steady 1s or 0s > 7 bits before first transition)
    transitions = np.flatnonzero(np.diff(raw_bits) != 0)
    if transitions.size < 4:
        return {
            "text": "",
            "baud": float(baud),
            "shift_hz": float(shift_hz),
            "mark_hz": round(f_high, 1),
            "space_hz": round(f_low, 1),
            "fec_mode": False,
            "valid_symbols": 0,
            "invalid_symbols": 0,
            "fec_corrected": 0,
            "inverted": bool(inverted or False),
            "snr_db": round(snr_db, 1),
        }

    trim_start = max(0, int(transitions[0]) - 6)
    trim_end = min(raw_bits.size, int(transitions[-1]) + 8)
    bits = raw_bits[trim_start:trim_end]

    # Search all 7 bit-slip offsets x polarities for maximum constant-weight (3-mark/4-space) lock!
    # Standard 3-mark/4-space wire -> invert bits (~w & 0x7F) to map into CCIR476_VALID_CODES (weight 4).
    # Inverted 4-mark/3-space wire -> direct bits (w & 0x7F) map into CCIR476_VALID_CODES (weight 4).
    pol_candidates = [False, True] if inverted is None else [bool(inverted)]
    best_lock: tuple[float, int, int, bool, list[int]] | None = None

    for pol in pol_candidates:
        for offset in range(7):
            n_syms = (bits.size - offset) // 7
            if n_syms < 2:
                continue
            syms: list[int] = []
            valid_cnt = 0
            control_cnt = 0
            for k in range(n_syms):
                base = offset + 7 * k
                val = 0
                for b in range(7):
                    if bits[base + b]:
                        val |= 1 << b
                # Wire polarity: normal (3-mark/4-space) complements into 4-of-7 CCIR table
                code = val if pol else ((~val) & 0x7F)
                syms.append(code)
                if _is_valid_ccir476(code):
                    valid_cnt += 1
                    if code in (CCIR476_ALPHA, CCIR476_REP, CCIR476_LTRS_SHIFT, CCIR476_FIGS_SHIFT):
                        control_cnt += 1
            ratio = valid_cnt / float(n_syms)
            score = ratio + 0.015 * min(control_cnt, 10)
            if best_lock is None or score > best_lock[0]:
                best_lock = (score, valid_cnt, n_syms - valid_cnt, pol, syms)

    if best_lock is None:
        return {
            "text": "",
            "baud": float(baud),
            "shift_hz": float(shift_hz),
            "mark_hz": round(f_high, 1),
            "space_hz": round(f_low, 1),
            "fec_mode": False,
            "valid_symbols": 0,
            "invalid_symbols": 0,
            "fec_corrected": 0,
            "inverted": bool(inverted or False),
            "snr_db": round(snr_db, 1),
        }

    _, valid_cnt, invalid_cnt, locked_pol, syms = best_lock

    # Detect SITOR-B FEC DX/RX time-diversity interleaving (RX[k] == DX[k] 7 symbols later on opposite parity)
    best_parity = 0
    best_fec_matches = 0
    best_fec_pairs = 0
    for parity in (0, 1):
        matches = 0
        pairs = 0
        for idx in range(parity, len(syms) - 7, 2):
            dx = syms[idx]
            rx = syms[idx + 7]
            if _is_valid_ccir476(dx) and _is_valid_ccir476(rx):
                if dx not in (CCIR476_ALPHA, CCIR476_REP) or rx not in (CCIR476_ALPHA, CCIR476_REP):
                    pairs += 1
                    if dx == rx:
                        matches += 1
        if matches > best_fec_matches:
            best_fec_matches = matches
            best_fec_pairs = pairs
            best_parity = parity

    fec_mode = best_fec_matches >= 2 and (best_fec_pairs > 0 and (best_fec_matches / float(best_fec_pairs)) >= 0.4)
    fec_corrected = 0
    recovered: list[int | None] = []

    if fec_mode:
        # True SITOR-B FEC combining: pair DX[k] at `idx` with RX[k] at `idx + 7`
        for idx in range(best_parity, len(syms), 2):
            dx = syms[idx]
            rx = syms[idx + 7] if (idx + 7) < len(syms) else None
            dx_ok = _is_valid_ccir476(dx)
            rx_ok = rx is not None and _is_valid_ccir476(rx)
            if dx_ok:
                recovered.append(dx)
            elif rx_ok:
                recovered.append(rx)
                fec_corrected += 1
            else:
                recovered.append(None)
    else:
        for sym in syms:
            recovered.append(sym if _is_valid_ccir476(sym) else None)

    decoded = _decode_ccir476_symbols_to_text(recovered)
    return {
        "text": decoded,
        "baud": float(baud),
        "shift_hz": float(shift_hz),
        "mark_hz": round(f_high if not locked_pol else f_low, 1),
        "space_hz": round(f_low if not locked_pol else f_high, 1),
        "fec_mode": fec_mode,
        "valid_symbols": valid_cnt,
        "invalid_symbols": invalid_cnt,
        "fec_corrected": fec_corrected,
        "inverted": locked_pol,
        "snr_db": round(snr_db, 1),
    }


# ===========================================================================
# 4. BPSK31 / PSK31 DECODER & ENCODER (G3PLX Varicode, 31.25 baud)
# ===========================================================================

# Official G3PLX PSK31 Varicode Table (ASCII 0..127)
PSK31_VARICODE_TABLE: tuple[str, ...] = (
    "1010101011",  # 0 NUL
    "1011011011",  # 1 SOH
    "1011101101",  # 2 STX
    "1101110111",  # 3 ETX
    "1011101011",  # 4 EOT
    "1101011111",  # 5 ENQ
    "1011101111",  # 6 ACK
    "1011111101",  # 7 BEL
    "1011111111",  # 8 BS
    "11101111",    # 9 TAB
    "11101",       # 10 LF
    "1101101111",  # 11 VT
    "1011011101",  # 12 FF
    "11111",       # 13 CR
    "1101110101",  # 14 SO
    "1110101011",  # 15 SI
    "1011110111",  # 16 DLE
    "1011110101",  # 17 DC1
    "1110101101",  # 18 DC2
    "1110101111",  # 19 DC3
    "1101011011",  # 20 DC4
    "1101101011",  # 21 NAK
    "1101101101",  # 22 SYN
    "1101010111",  # 23 ETB
    "1101111011",  # 24 CAN
    "1101111101",  # 25 EM
    "1110110111",  # 26 SUB
    "1101010101",  # 27 ESC
    "1101011101",  # 28 FS
    "1110111011",  # 29 GS
    "1011111011",  # 30 RS
    "1101111111",  # 31 US
    "1",           # 32 ' '
    "111111111",   # 33 !
    "101011111",   # 34 "
    "111110101",   # 35 #
    "111011011",   # 36 $
    "1011010101",  # 37 %
    "1010111011",  # 38 &
    "101111111",   # 39 '
    "11111011",    # 40 (
    "11110111",    # 41 )
    "101101111",   # 42 *
    "111011111",   # 43 +
    "1110101",     # 44 ,
    "110101",      # 45 -
    "1010111",     # 46 .
    "110101111",   # 47 /
    "10110111",    # 48 0
    "10111101",    # 49 1
    "11101101",    # 50 2
    "11111111",    # 51 3
    "101110111",   # 52 4
    "101011011",   # 53 5
    "101101011",   # 54 6
    "110101101",   # 55 7
    "110101011",   # 56 8
    "110110111",   # 57 9
    "11110101",    # 58 :
    "110111101",   # 59 ;
    "111101101",   # 60 <
    "1010101",     # 61 =
    "111010111",   # 62 >
    "1010101111",  # 63 ?
    "1010111101",  # 64 @
    "1111101",     # 65 A
    "11101011",    # 66 B
    "10101101",    # 67 C
    "10110101",    # 68 D
    "1110111",     # 69 E
    "11011011",    # 70 F
    "11111101",    # 71 G
    "101010101",   # 72 H
    "1111111",     # 73 I
    "111111101",   # 74 J
    "101111101",   # 75 K
    "11010111",    # 76 L
    "10111011",    # 77 M
    "11011101",    # 78 N
    "10101011",    # 79 O
    "11010101",    # 80 P
    "111011101",   # 81 Q
    "10101111",    # 82 R
    "1101111",     # 83 S
    "1101101",     # 84 T
    "101010111",   # 85 U
    "110110101",   # 86 V
    "101011101",   # 87 W
    "101110101",   # 88 X
    "101111011",   # 89 Y
    "1010101101",  # 90 Z
    "111110111",   # 91 [
    "111101111",   # 92 \
    "111111011",   # 93 ]
    "1010111111",  # 94 ^
    "101101101",   # 95 _
    "1011011111",  # 96 `
    "1011",        # 97 a
    "1011111",     # 98 b
    "101111",      # 99 c
    "101101",      # 100 d
    "11",          # 101 e
    "111101",      # 102 f
    "1011011",     # 103 g
    "101011",      # 104 h
    "1101",        # 105 i
    "111101011",   # 106 j
    "10111111",    # 107 k
    "11011",       # 108 l
    "111011",      # 109 m
    "1111",        # 110 n
    "111",         # 111 o
    "111111",      # 112 p
    "110111111",   # 113 q
    "10101",       # 114 r
    "10111",       # 115 s
    "101",         # 116 t
    "110111",      # 117 u
    "1111011",     # 118 v
    "1101011",     # 119 w
    "11011111",    # 120 x
    "1011101",     # 121 y
    "111010101",   # 122 z
    "1010110111",  # 123 {
    "110111011",   # 124 |
    "1010110101",  # 125 }
    "1011010111",  # 126 ~
    "1110110101",  # 127 DEL
)

VARICODE_TO_CHAR: dict[str, str] = {
    bits: chr(i)
    for i, bits in enumerate(PSK31_VARICODE_TABLE)
    if i in (9, 10, 13) or 32 <= i <= 126
}


def encode_psk31(
    text: str,
    sample_rate: int = 12000,
    carrier_hz: float = 1000.0,
    baud: float = 31.25,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize authentic raised-cosine shaped BPSK31 (DBPSK, 31.25 baud) int16 PCM audio."""
    spb = float(sample_rate) / float(baud)

    # Preamble idle (16 zero bits -> 180 deg reversals) + Varicode chars delimited by '00' + postamble
    bit_chunks = ["0" * 16]
    for ch in text:
        code = ord(ch)
        if 0 <= code < len(PSK31_VARICODE_TABLE):
            bit_chunks.append(PSK31_VARICODE_TABLE[code])
            bit_chunks.append("00")
    bit_chunks.append("0" * 12)
    bitstream = "".join(bit_chunks)

    # Generate DBPSK symbol amplitudes with cosine transition shaping on '0' (phase reversal)
    # Each symbol interval transitions from prev_sign to cur_sign:
    #   bit == '1' -> cur_sign = prev_sign (flat envelope)
    #   bit == '0' -> cur_sign = -prev_sign (smooth cosine taper crossing 0 at midpoint)
    n_syms = len(bitstream)
    total_samples = int(round((n_syms + 1) * spb))
    baseband = np.empty(total_samples, dtype=np.float64)

    cur_sign = 1.0
    # Initial half-symbol hold
    pos = 0.0
    first_end = int(round(0.5 * spb))
    baseband[:first_end] = cur_sign
    pos = float(first_end)

    for bit in bitstream:
        next_sign = cur_sign if bit == "1" else -cur_sign
        start_i = int(round(pos))
        end_i = min(total_samples, int(round(pos + spb)))
        seg_len = end_i - start_i
        if seg_len > 0:
            if next_sign == cur_sign:
                baseband[start_i:end_i] = cur_sign
            else:
                u = np.linspace(0.0, np.pi, seg_len, endpoint=False)
                baseband[start_i:end_i] = cur_sign * np.cos(u)
        cur_sign = next_sign
        pos += spb

    rem = int(round(pos))
    if rem < total_samples:
        baseband[rem:] = cur_sign

    t = np.arange(total_samples, dtype=np.float64) / float(sample_rate)
    sig = baseband * np.cos(2.0 * np.pi * float(carrier_hz) * t)
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0)


def _detect_psk31_carrier(
    x: np.ndarray,
    sample_rate: int,
    min_hz: float = 300.0,
    max_hz: float = 3000.0,
) -> float:
    """Coarse-to-fine BPSK31 carrier estimator using power-window peak + squared-analytic FFT."""
    nfft = max(8192, 1 << int(math.ceil(math.log2(max(256, min(x.size, 32768))))))
    freqs, psd = sp_signal.welch(x, fs=sample_rate, window="hann", nperseg=min(x.size, 4096), nfft=nfft)
    df = float(freqs[1] - freqs[0]) if freqs.size > 1 else 1.0

    # Integrate PSD across +/- 25 Hz window to cover both carrier and +/- 15.625 Hz preamble sidebands
    win_bins = max(3, int(round(50.0 / df)))
    if win_bins % 2 == 0:
        win_bins += 1
    smooth_psd = np.convolve(psd, np.ones(win_bins, dtype=np.float64) / float(win_bins), mode="same")
    mask = (freqs >= min_hz) & (freqs <= max_hz)
    if not np.any(mask):
        return 1000.0
    band_idx = np.flatnonzero(mask)
    coarse_idx = int(band_idx[int(np.argmax(smooth_psd[band_idx]))])
    coarse_hz = float(freqs[coarse_idx])

    # Fine carrier lock via squared complex baseband: BPSK 180° flips disappear in z^2, yielding pure peak at 2*df!
    t = np.arange(x.size, dtype=np.float64) / float(sample_rate)
    z = x * np.exp(-1j * 2.0 * np.pi * coarse_hz * t)
    sos = sp_signal.butter(4, min(60.0, sample_rate * 0.2) / (0.5 * sample_rate), btype="low", output="sos")
    z_filt = _safe_sosfiltfilt(sos, z.real) + 1j * _safe_sosfiltfilt(sos, z.imag)

    # Decimate for super-fine FFT resolution (~0.05 Hz)
    decim = max(1, int(sample_rate // 400))
    z_dec = z_filt[::decim]
    fs_dec = float(sample_rate) / float(decim)
    z_sq = z_dec * z_dec
    nfft_sq = max(4096, 1 << int(math.ceil(math.log2(max(64, z_sq.size * 4)))))
    win = np.hanning(z_sq.size)
    spec = np.abs(np.fft.fftshift(np.fft.fft(z_sq * win, n=nfft_sq)))
    sq_freqs = np.fft.fftshift(np.fft.fftfreq(nfft_sq, d=1.0 / fs_dec))

    # Search +/- 50 Hz around 0 (i.e. +/- 25 Hz carrier offset)
    fmask = np.abs(sq_freqs) <= 50.0
    f_indices = np.flatnonzero(fmask)
    if f_indices.size > 3:
        pk_local = int(f_indices[int(np.argmax(spec[f_indices]))])
        interp = _parabolic_peak(spec, pk_local)
        df_sq = float(sq_freqs[1] - sq_freqs[0])
        offset_2f = float(sq_freqs[0]) + interp * df_sq
        return coarse_hz + 0.5 * offset_2f
    return coarse_hz


def decode_psk31(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    carrier_hz: float | None = None,
    baud: float = 31.25,
) -> dict[str, Any]:
    """Demodulate 31.25-baud BPSK31 audio PCM via differential phase detection + Varicode."""
    x = _to_float_pcm(pcm_int16)
    spb = float(sample_rate) / float(baud)
    if x.size < int(spb * 6):
        return {
            "text": "",
            "carrier_hz": float(carrier_hz or 0.0),
            "baud": float(baud),
            "chars_decoded": 0,
            "phase_snr_db": 0.0,
        }

    x = x - float(np.mean(x))
    if carrier_hz is None:
        fc = _detect_psk31_carrier(x, sample_rate)
    else:
        # Fine-track +/- 15 Hz around user-supplied carrier_hz using z^2 lock
        fc = _detect_psk31_carrier(
            x,
            sample_rate,
            max(100.0, float(carrier_hz) - 35.0),
            min(sample_rate * 0.48, float(carrier_hz) + 35.0),
        )

    # Complex baseband downconversion + matched low-pass filter
    t = np.arange(x.size, dtype=np.float64) / float(sample_rate)
    z = x * np.exp(-1j * 2.0 * np.pi * fc * t)

    # Raised-cosine / Hann matched filter over 0.75 symbol width preserves crisp symbol-center phase
    win_len = max(5, int(round(0.75 * spb)))
    if win_len % 2 == 0:
        win_len += 1
    kernel = np.hanning(win_len + 2)[1:-1]
    kernel = kernel / float(np.sum(kernel))
    z_filt = np.convolve(z.real, kernel, mode="same") + 1j * np.convolve(z.imag, kernel, mode="same")

    # Symbol timing recovery: find sampling phase maximizing differential phase eye opening!
    n = z_filt.size
    step = max(1, int(round(spb / 32.0)))
    n_cand = max(1, int(round(spb)))
    best_phase = 0.0
    best_eye = -1.0

    def _eval_phase(ph: int) -> float:
        idx = np.round(np.arange(ph, n, spb, dtype=np.float64)).astype(np.int64)
        idx = idx[idx < n]
        if idx.size < 3:
            return -1.0
        syms = z_filt[idx]
        diff = np.conj(syms[:-1]) * syms[1:]
        return float(np.mean(np.abs(diff.real)))

    for ph in range(0, n_cand, step):
        sc = _eval_phase(ph)
        if sc > best_eye:
            best_eye = sc
            best_phase = float(ph)
    for ph in range(max(0, int(best_phase) - step), min(n_cand, int(best_phase) + step + 1)):
        sc = _eval_phase(ph)
        if sc > best_eye:
            best_eye = sc
            best_phase = float(ph)

    idx = np.round(np.arange(best_phase, n, spb, dtype=np.float64)).astype(np.int64)
    idx = idx[idx < n]
    if idx.size < 3:
        return {
            "text": "",
            "carrier_hz": round(fc, 2),
            "baud": float(baud),
            "chars_decoded": 0,
            "phase_snr_db": 0.0,
        }

    # Exact differential phase detector: conj(z[n-1]) * z[n]
    syms = z_filt[idx]
    diff = np.conj(syms[:-1]) * syms[1:]

    # Remove any tiny residual per-symbol phase rotation (df * 2pi / baud) via angle(mean(diff^2))/2
    mean_sq = np.mean(diff * diff)
    if abs(mean_sq) > 1e-18:
        phi_err = 0.5 * math.atan2(float(mean_sq.imag), float(mean_sq.real))
        diff = diff * complex(math.cos(-phi_err), math.sin(-phi_err))

    # Measure differential phase SNR (I energy vs Q energy)
    re_energy = float(np.mean(diff.real * diff.real))
    im_energy = float(np.mean(diff.imag * diff.imag))
    phase_snr_db = 10.0 * math.log10(max(re_energy, 1e-20) / max(im_energy, 1e-20))

    # Hard bit decisions: positive real -> 0° phase change -> '1'; negative real -> 180° reversal -> '0'
    bits = "".join("1" if float(d.real) > 0.0 else "0" for d in diff)

    # Varicode bit-stream decoder ('00' character delimiter)
    decoded_chars: list[str] = []
    for token in bits.split("00"):
        code = token.strip("0")
        if not code:
            continue
        ch = VARICODE_TO_CHAR.get(code)
        if ch is not None:
            decoded_chars.append(ch)

    decoded = "".join(decoded_chars).strip()
    return {
        "text": decoded,
        "carrier_hz": round(fc, 2),
        "baud": float(baud),
        "chars_decoded": len(decoded),
        "phase_snr_db": round(phase_snr_db, 1),
        "recommended_params": {"carrier_hz": round(fc, 2)},
    }


# ===========================================================================
# 5. AFSK 1200 / APRS / AX.25 PACKET DECODER & ENCODER (Bell 202 + HDLC + CRC16)
# ===========================================================================


def ax25_crc16(data: bytes | bytearray) -> int:
    """Compute exact AX.25 / HDLC / X.25 CRC-16/CCITT FCS (poly 0x8408, init 0xFFFF, final XOR 0xFFFF)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0x8408
            else:
                crc >>= 1
    return (crc ^ 0xFFFF) & 0xFFFF


def _encode_ax25_addr(callsign_ssid: str, is_last: bool = False, has_repeated: bool = False) -> bytes:
    """Encode an AX.25 7-byte callsign+SSID address field."""
    raw = callsign_ssid.strip().upper()
    if raw.endswith("*"):
        has_repeated = True
        raw = raw[:-1]
    if "-" in raw:
        call, ssid_str = raw.split("-", 1)
        try:
            ssid = int(ssid_str) & 0x0F
        except ValueError:
            ssid = 0
    else:
        call = raw
        ssid = 0
    call6 = call[:6].ljust(6, " ")
    out = bytearray((ord(ch) << 1) & 0xFE for ch in call6)
    ssid_byte = 0x60 | ((ssid & 0x0F) << 1)
    if has_repeated:
        ssid_byte |= 0x80
    if is_last:
        ssid_byte |= 0x01
    out.append(ssid_byte)
    return bytes(out)


def _decode_ax25_addr(addr7: bytes) -> tuple[str, bool, bool]:
    """Decode a 7-byte AX.25 address -> (callsign_with_ssid, is_last, has_repeated)."""
    call = "".join(chr((b >> 1) & 0x7F) for b in addr7[:6]).strip()
    ssid_byte = addr7[6]
    ssid = (ssid_byte >> 1) & 0x0F
    is_last = bool(ssid_byte & 0x01)
    has_repeated = bool(ssid_byte & 0x80)
    formatted = f"{call}-{ssid}" if ssid > 0 else call
    return formatted, is_last, has_repeated


def parse_ax25_frame(frame_with_fcs: bytes) -> dict[str, Any] | None:
    """Validate CRC-16/CCITT FCS and parse an AX.25 UI/APRS frame."""
    if len(frame_with_fcs) < 18:  # 14 addr + 1 ctrl + 1 pid + 2 fcs
        return None
    payload = frame_with_fcs[:-2]
    rx_fcs = frame_with_fcs[-2] | (frame_with_fcs[-1] << 8)
    calc_fcs = ax25_crc16(payload)
    if rx_fcs != calc_fcs:
        return None

    # Parse Destination, Source, and optional Digipeater path (each 7 bytes)
    dest, dest_last, _ = _decode_ax25_addr(payload[0:7])
    src, src_last, _ = _decode_ax25_addr(payload[7:14])
    if dest_last:
        return None

    pos = 14
    path: list[str] = []
    last_flag = src_last
    while not last_flag:
        if pos + 7 > len(payload) or len(path) >= 8:
            return None
        digi, last_flag, repeated = _decode_ax25_addr(payload[pos : pos + 7])
        path.append(f"{digi}*" if repeated else digi)
        pos += 7

    if pos + 2 > len(payload):
        return None
    control = payload[pos]
    pid = payload[pos + 1]
    info_bytes = payload[pos + 2 :]
    info = info_bytes.decode("latin-1", errors="replace")

    if path:
        raw_tnc2 = f"{src}>{dest},{','.join(path)}:{info}"
    else:
        raw_tnc2 = f"{src}>{dest}:{info}"

    return {
        "raw_tnc2": raw_tnc2,
        "source": src,
        "destination": dest,
        "path": path,
        "control": control,
        "pid": pid,
        "info": info,
        "crc_ok": True,
        "fcs": f"0x{rx_fcs:04X}",
    }


def build_ax25_ui_frame(packet: str) -> bytes:
    """Build raw AX.25 UI frame bytes (including 2-byte CRC-16 FCS) from TNC2 format string.

    Accepts strings like `"N0CALL>APRS:REDEEMED TEST"` or `"N0CALL-9>APRS,WIDE1-1:!4903.50N/07201.75W-Hi"`.
    """
    if ">" in packet and ":" in packet:
        header, info = packet.split(":", 1)
        src, rest = header.split(">", 1)
        parts = [p.strip() for p in rest.split(",") if p.strip()]
        dest = parts[0] if parts else "APRS"
        path = parts[1:]
    else:
        src = "N0CALL"
        dest = "APRS"
        path = []
        info = packet

    frame = bytearray()
    frame.extend(_encode_ax25_addr(dest, is_last=False))
    frame.extend(_encode_ax25_addr(src, is_last=(len(path) == 0)))
    for idx, digi in enumerate(path[:8]):
        frame.extend(_encode_ax25_addr(digi, is_last=(idx == len(path[:8]) - 1)))
    frame.append(0x03)  # UI frame
    frame.append(0xF0)  # No Layer 3 (APRS)
    frame.extend(info.encode("latin-1", errors="replace"))

    fcs = ax25_crc16(frame)
    frame.append(fcs & 0xFF)
    frame.append((fcs >> 8) & 0xFF)
    return bytes(frame)


def encode_afsk1200(
    packet: str,
    sample_rate: int = 12000,
    mark_hz: float = 1200.0,
    space_hz: float = 2200.0,
    baud: float = 1200.0,
    preamble_flags: int = 24,
    postamble_flags: int = 4,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize authentic Bell 202 AFSK 1200 AX.25/APRS packet int16 PCM audio."""
    raw_frame = build_ax25_ui_frame(packet)

    # Build HDLC bit stream: preamble 0x7E flags + LSB-first bit-stuffed payload/FCS + postamble 0x7E
    hdlc_bits: list[int] = []
    flag_bits = [0, 1, 1, 1, 1, 1, 1, 0]  # 0x7E LSB-first (symmetric!)
    for _ in range(preamble_flags):
        hdlc_bits.extend(flag_bits)

    ones = 0
    for byte in raw_frame:
        for b in range(8):
            bit = (byte >> b) & 1
            hdlc_bits.append(bit)
            if bit:
                ones += 1
                if ones == 5:
                    hdlc_bits.append(0)  # HDLC bit stuffing
                    ones = 0
            else:
                ones = 0

    for _ in range(postamble_flags):
        hdlc_bits.extend(flag_bits)

    # NRZI encode: '0' -> toggle tone, '1' -> keep tone
    bit_s = 1.0 / float(baud)
    tone_state = 1
    timed_bits: list[tuple[int, float]] = [(1, 0.015)]
    for bit in hdlc_bits:
        if bit == 0:
            tone_state ^= 1
        timed_bits.append((tone_state, bit_s))
    timed_bits.append((tone_state, 0.015))

    sig = _synth_cpfsk(timed_bits, sample_rate, float(mark_hz), float(space_hz))
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0)


def _hdlc_extract_frames_from_metric(
    metric: np.ndarray,
    sample_rate: int,
    baud: float,
    bias: float = 0.0,
) -> tuple[list[dict[str, Any]], int]:
    """Digital PLL clock recovery -> NRZI -> HDLC unstuffing -> CRC-16 verified AX.25 packets."""
    spb = float(sample_rate) / float(baud)
    step = 1.0 / spb
    pll = 0.0
    prev_raw = 0
    prev_nrzi_tone = 0
    in_frame = False
    ones_count = 0
    cur_byte = 0
    bit_in_byte = 0
    frame_buf = bytearray()
    shift_reg = 0

    packets: list[dict[str, Any]] = []
    crc_failed = 0

    for sample_val in metric:
        raw = 1 if float(sample_val) > bias else 0
        if raw != prev_raw:
            # Transition occurred — nudge PLL toward 0 (symbol boundary)
            inertia = 0.65 if in_frame else 0.50
            pll *= inertia
            prev_raw = raw

        pll += step
        if pll >= 0.5:
            pll -= 1.0
            # NRZI decode: same tone -> 1, transition -> 0
            bit = 1 if raw == prev_nrzi_tone else 0
            prev_nrzi_tone = raw

            shift_reg = ((shift_reg << 1) | bit) & 0xFF

            if shift_reg == 0x7E:
                # HDLC flag detected!
                if in_frame and len(frame_buf) >= 18:
                    # Drop the 6 trailing 1-bits that were pushed into cur_byte before the final 0 of 0x7E
                    parsed = parse_ax25_frame(bytes(frame_buf))
                    if parsed is not None:
                        packets.append(parsed)
                    else:
                        crc_failed += 1
                in_frame = True
                frame_buf.clear()
                ones_count = 0
                cur_byte = 0
                bit_in_byte = 0
                continue

            if not in_frame:
                continue

            if bit == 1:
                ones_count += 1
                if ones_count >= 7:
                    # HDLC abort sequence
                    in_frame = False
                    frame_buf.clear()
                    ones_count = 0
                    continue
            else:
                if ones_count == 5:
                    # Discard stuffed zero bit
                    ones_count = 0
                    continue
                ones_count = 0

            # Accumulate payload bits LSB-first
            cur_byte = (cur_byte >> 1) | (bit << 7)
            bit_in_byte += 1
            if bit_in_byte == 8:
                frame_buf.append(cur_byte)
                cur_byte = 0
                bit_in_byte = 0
                if len(frame_buf) > 512:
                    in_frame = False
                    frame_buf.clear()

    return packets, crc_failed


def decode_afsk1200(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    mark_hz: float = 1200.0,
    space_hz: float = 2200.0,
    baud: float = 1200.0,
) -> dict[str, Any]:
    """Demodulate Bell 202 AFSK 1200 audio PCM into CRC-16 verified AX.25 / APRS packets."""
    x = _to_float_pcm(pcm_int16)
    if x.size < max(64, int(0.05 * sample_rate)):
        return {
            "text": "",
            "packets": [],
            "packet_count": 0,
            "crc_valid_count": 0,
            "crc_failed_count": 0,
            "baud": float(baud),
            "mark_hz": float(mark_hz),
            "space_hz": float(space_hz),
        }

    x = x - float(np.mean(x))
    # Bandpass pre-filter 700–2800 Hz to suppress sub-audible CTCSS & HF hiss
    nyq = 0.5 * sample_rate
    lo_c = max(0.01, min(700.0 / nyq, 0.45))
    hi_c = max(lo_c + 0.05, min(2800.0 / nyq, 0.96))
    sos_bp = sp_signal.butter(4, [lo_c, hi_c], btype="bandpass", output="sos")
    xf = _safe_sosfiltfilt(sos_bp, x)

    # Dual matched quadrature discriminator + slight multi-slicer emphasis offsets (Dire Wolf technique)
    t = np.arange(xf.size, dtype=np.float64) / float(sample_rate)
    spb = float(sample_rate) / float(baud)
    win_len = max(3, int(round(0.9 * spb)))
    if win_len % 2 == 0:
        win_len += 1
    kernel = np.hanning(win_len + 2)[1:-1]
    kernel = kernel / float(np.sum(kernel))

    z_m = xf * np.exp(-1j * 2.0 * np.pi * float(mark_hz) * t)
    z_s = xf * np.exp(-1j * 2.0 * np.pi * float(space_hz) * t)
    env_m = np.hypot(np.convolve(z_m.real, kernel, mode="same"), np.convolve(z_m.imag, kernel, mode="same"))
    env_s = np.hypot(np.convolve(z_s.real, kernel, mode="same"), np.convolve(z_s.imag, kernel, mode="same"))

    # Try standard + de-emphasis/pre-emphasis amplitude gain slices and deduplicate valid CRC packets
    seen_tnc2: set[str] = set()
    all_packets: list[dict[str, Any]] = []
    min_crc_failed = 0

    for idx_g, space_gain in enumerate((1.0, 0.75, 1.35)):
        metric = env_m - (space_gain * env_s)
        pkts, failed = _hdlc_extract_frames_from_metric(metric, sample_rate, baud, bias=0.0)
        if idx_g == 0:
            min_crc_failed = failed
        for p in pkts:
            if p["raw_tnc2"] not in seen_tnc2:
                seen_tnc2.add(p["raw_tnc2"])
                all_packets.append(p)
        if all_packets and idx_g == 0:
            break

    text = "\n".join(p["raw_tnc2"] for p in all_packets)
    return {
        "text": text,
        "packets": all_packets,
        "packet_count": len(all_packets),
        "crc_valid_count": len(all_packets),
        "crc_failed_count": min_crc_failed,
        "baud": float(baud),
        "mark_hz": float(mark_hz),
        "space_hz": float(space_hz),
    }


# ===========================================================================
# 6. DTMF & CTCSS / PL TONE DECODERS & ENCODERS (Exact Goertzel Banks)
# ===========================================================================

DTMF_ROW_FREQS: tuple[float, ...] = (697.0, 770.0, 852.0, 941.0)
DTMF_COL_FREQS: tuple[float, ...] = (1209.0, 1336.0, 1477.0, 1633.0)
DTMF_MATRIX: tuple[tuple[str, ...], ...] = (
    ("1", "2", "3", "A"),
    ("4", "5", "6", "B"),
    ("7", "8", "9", "C"),
    ("*", "0", "#", "D"),
)
DTMF_CHAR_TO_PAIR: dict[str, tuple[float, float]] = {
    DTMF_MATRIX[r][c]: (DTMF_ROW_FREQS[r], DTMF_COL_FREQS[c])
    for r in range(4)
    for c in range(4)
}

# All 50 standard EIA / TIA-603 CTCSS repeater PL tones (67.0–254.1 Hz)
CTCSS_TONES: tuple[tuple[float, str], ...] = (
    (67.0, "XZ"),
    (69.3, "WZ"),
    (71.9, "XA"),
    (74.4, "WA"),
    (77.0, "XB"),
    (79.7, "WB"),
    (82.5, "YZ"),
    (85.4, "YA"),
    (88.5, "YB"),
    (91.5, "ZZ"),
    (94.8, "ZA"),
    (97.4, "ZB"),
    (100.0, "1Z"),
    (103.5, "1A"),
    (107.2, "1B"),
    (110.9, "2Z"),
    (114.8, "2A"),
    (118.8, "2B"),
    (123.0, "3Z"),
    (127.3, "3A"),
    (131.8, "3B"),
    (136.5, "4Z"),
    (141.3, "4A"),
    (146.2, "4B"),
    (151.4, "5Z"),
    (156.7, "5A"),
    (159.8, "5B-"),
    (162.2, "5B"),
    (165.5, "6Z-"),
    (167.9, "6Z"),
    (171.3, "6A-"),
    (173.8, "6A"),
    (177.3, "6B-"),
    (179.9, "6B"),
    (183.5, "7Z-"),
    (186.2, "7Z"),
    (189.9, "7A-"),
    (192.8, "7A"),
    (196.6, "7B-"),
    (199.5, "M1"),
    (203.5, "M1+"),
    (206.5, "8Z"),
    (210.7, "M2"),
    (218.1, "M3"),
    (225.7, "M4"),
    (229.1, "9Z"),
    (233.6, "M5"),
    (241.8, "M6"),
    (250.3, "M7"),
    (254.1, "0Z"),
)
CTCSS_FREQS_ARRAY = np.array([t[0] for t in CTCSS_TONES], dtype=np.float64)


def encode_dtmf(
    digits: str,
    sample_rate: int = 12000,
    tone_ms: float = 80.0,
    gap_ms: float = 60.0,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize ITU-T Q.23 dual-tone DTMF int16 PCM audio."""
    n_tone = max(16, int(round((tone_ms / 1000.0) * sample_rate)))
    n_gap = max(16, int(round((gap_ms / 1000.0) * sample_rate)))
    edge = max(4, min(n_tone // 6, int(round(0.003 * sample_rate))))

    env = np.ones(n_tone, dtype=np.float64)
    if edge > 1:
        ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, edge)))
        env[:edge] = ramp
        env[-edge:] = ramp[::-1]

    t = np.arange(n_tone, dtype=np.float64) / float(sample_rate)
    segs: list[np.ndarray] = [np.zeros(n_gap, dtype=np.float64)]
    for ch in digits.upper():
        pair = DTMF_CHAR_TO_PAIR.get(ch)
        if pair is None:
            continue
        f_row, f_col = pair
        tone = 0.5 * (np.sin(2.0 * np.pi * f_row * t) + np.sin(2.0 * np.pi * f_col * t)) * env
        segs.append(tone)
        segs.append(np.zeros(n_gap, dtype=np.float64))

    sig = np.concatenate(segs)
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=22000.0)


def decode_dtmf(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    window_ms: float = 35.0,
    hop_ms: float = 15.0,
    snr_threshold_db: float = 7.0,
) -> dict[str, Any]:
    """Decode DTMF digits (`0-9,A-D,*,#`) using an exact 8-frequency Goertzel filter bank."""
    x = _to_float_pcm(pcm_int16)
    win_n = max(64, int(round((window_ms / 1000.0) * sample_rate)))
    hop_n = max(16, int(round((hop_ms / 1000.0) * sample_rate)))
    if x.size < win_n:
        return {"text": "", "digits": [], "events": [], "count": 0}

    x = x - float(np.mean(x))
    all_freqs = np.array(list(DTMF_ROW_FREQS) + list(DTMF_COL_FREQS), dtype=np.float64)
    harm_freqs = all_freqs * 2.0
    hann = np.hanning(win_n)
    hann_sum_sq = float(np.sum(hann * hann))

    frame_hits: list[tuple[float, str | None]] = []
    min_rms = 0.01

    for start in range(0, x.size - win_n + 1, hop_n):
        seg = x[start : start + win_n]
        rms = float(np.sqrt(np.mean(seg * seg)))
        t_sec = start / float(sample_rate)
        if rms < min_rms:
            frame_hits.append((t_sec, None))
            continue

        # Exact Goertzel bank across all 8 tones + 2nd harmonics for talk-off rejection
        powers = _goertzel_bank_vectorized(seg, all_freqs, sample_rate, apply_hann=True)
        harm_powers = _goertzel_bank_vectorized(seg, harm_freqs, sample_rate, apply_hann=True)

        row_p = powers[:4]
        col_p = powers[4:]
        r_idx = int(np.argmax(row_p))
        c_idx = int(np.argmax(col_p))
        r_peak = float(row_p[r_idx])
        c_peak = float(col_p[c_idx])

        other_rows = float(np.max(np.delete(row_p, r_idx))) + 1e-18
        other_cols = float(np.max(np.delete(col_p, c_idx))) + 1e-18
        row_snr = 10.0 * math.log10(max(r_peak, 1e-18) / other_rows)
        col_snr = 10.0 * math.log10(max(c_peak, 1e-18) / other_cols)

        # Twist check (relative power between row & col within +/- 10 dB)
        twist_db = abs(10.0 * math.log10(max(r_peak, 1e-18) / max(c_peak, 1e-18)))

        # 2nd harmonic talk-off check
        r_harm = float(harm_powers[r_idx])
        c_harm = float(harm_powers[4 + c_idx])
        harm_ok = (r_peak > 4.0 * r_harm) and (c_peak > 4.0 * c_harm)

        # Fraction of frame power explained by the two DTMF tones (Parseval energy check)
        seg_w = seg * hann
        total_energy = float(np.sum(seg_w * seg_w)) / max(hann_sum_sq, 1e-12)
        # For pure unit-amplitude sine `0.5*sin`, mean^2 = 0.125 and Goertzel `|X|^2/(sum w)^2 = 0.0625` (factor 2)
        tone_energy = 2.0 * (r_peak + c_peak)
        energy_ratio = tone_energy / max(total_energy, 1e-12)

        if (
            row_snr >= snr_threshold_db
            and col_snr >= snr_threshold_db
            and twist_db <= 10.0
            and harm_ok
            and energy_ratio >= 0.35
        ):
            frame_hits.append((t_sec, DTMF_MATRIX[r_idx][c_idx]))
        else:
            frame_hits.append((t_sec, None))

    # Debounce consecutive frames into clean DTMF digit events
    events: list[dict[str, Any]] = []
    cur_digit: str | None = None
    cur_start = 0.0
    cur_count = 0
    emitted_for_run = False

    for t_sec, dig in frame_hits:
        if dig is None:
            cur_digit = None
            cur_count = 0
            emitted_for_run = False
        elif dig == cur_digit:
            cur_count += 1
            if cur_count >= 2 and not emitted_for_run:
                r_f, c_f = DTMF_CHAR_TO_PAIR[dig]
                events.append(
                    {
                        "digit": dig,
                        "time_s": round(cur_start, 3),
                        "row_hz": r_f,
                        "col_hz": c_f,
                    }
                )
                emitted_for_run = True
        else:
            cur_digit = dig
            cur_start = t_sec
            cur_count = 1
            emitted_for_run = False

    digits_list = [e["digit"] for e in events]
    return {
        "text": "".join(digits_list),
        "digits": digits_list,
        "events": events,
        "count": len(digits_list),
    }


def encode_ctcss(
    tone_hz: float = 100.0,
    duration_s: float = 1.0,
    sample_rate: int = 12000,
    amplitude: float = 0.35,
    snr_db: float | None = None,
) -> np.ndarray:
    """Synthesize a standard EIA CTCSS / PL sub-audible repeater tone int16 PCM waveform."""
    n = max(128, int(round(duration_s * sample_rate)))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    sig = float(amplitude) * np.sin(2.0 * np.pi * float(tone_hz) * t)
    sig = _add_awgn(sig, snr_db)
    return _float_to_int16(sig, peak_scale=min(22000.0, 32000.0 * max(0.2, float(amplitude))))


def decode_ctcss(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    snr_threshold_db: float = 10.0,
) -> dict[str, Any]:
    """Detect EIA/TIA-603 sub-audible CTCSS repeater PL tone (all 50 tones, 67.0–254.1 Hz)."""
    x = _to_float_pcm(pcm_int16)
    if x.size < max(256, int(0.25 * sample_rate)):
        return {
            "detected": False,
            "tone_hz": None,
            "pl_code": None,
            "snr_db": 0.0,
            "text": "",
            "top_candidates": [],
        }

    x = x - float(np.mean(x))
    # Sub-audible bandpass 55–275 Hz so voice above 300 Hz never masks CTCSS
    nyq = 0.5 * sample_rate
    sos = sp_signal.butter(4, [55.0 / nyq, min(275.0 / nyq, 0.9)], btype="bandpass", output="sos")
    sub = _safe_sosfiltfilt(sos, x)

    # Decimate to ~1200 Hz so 50-tone Goertzel bank runs in < 1 ms with ~1 Hz resolution!
    decim = max(1, int(sample_rate // 1200))
    sub_dec = sub[::decim]
    fs_dec = int(round(sample_rate / decim))
    if sub_dec.size < 64:
        return {
            "detected": False,
            "tone_hz": None,
            "pl_code": None,
            "snr_db": 0.0,
            "text": "",
            "top_candidates": [],
        }

    # Exact Goertzel evaluation at all 50 EIA CTCSS tones
    powers = _goertzel_bank_vectorized(sub_dec, CTCSS_FREQS_ARRAY, fs_dec, apply_hann=True)
    order = np.argsort(powers)[::-1]
    best_idx = int(order[0])
    peak_power = float(powers[best_idx])

    # Median of non-adjacent tones (skip +/- 2 adjacent tones to ignore Hann mainlobe skirt)
    mask = np.ones(powers.size, dtype=np.bool_)
    mask[max(0, best_idx - 2) : min(powers.size, best_idx + 3)] = False
    noise_med = float(np.median(powers[mask])) if np.any(mask) else float(np.median(powers))
    snr_db = 10.0 * math.log10(max(peak_power, 1e-20) / max(noise_med, 1e-20))

    # Also verify tone isn't pure digital zero / sub-LSB quantization noise
    sub_rms = float(np.sqrt(np.mean(sub * sub)))
    detected = (snr_db >= snr_threshold_db) and (sub_rms > 1e-4)

    top_candidates = [
        {
            "tone_hz": CTCSS_TONES[int(idx)][0],
            "pl_code": CTCSS_TONES[int(idx)][1],
            "snr_db": round(
                10.0 * math.log10(max(float(powers[int(idx)]), 1e-20) / max(noise_med, 1e-20)),
                1,
            ),
        }
        for idx in order[:5]
    ]

    if detected:
        tone_hz, pl_code = CTCSS_TONES[best_idx]
        return {
            "detected": True,
            "tone_hz": tone_hz,
            "pl_code": pl_code,
            "snr_db": round(snr_db, 1),
            "text": f"CTCSS {tone_hz:.1f} Hz ({pl_code})",
            "top_candidates": top_candidates,
        }

    return {
        "detected": False,
        "tone_hz": None,
        "pl_code": None,
        "snr_db": round(snr_db, 1),
        "text": "",
        "top_candidates": top_candidates,
    }


# ===========================================================================
# 7. AUTOMATED SIGNAL CLASSIFIER / MODULATION ANALYZER
# ===========================================================================


def classify_signal(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
) -> dict[str, Any]:
    """Analyze audio-band PSD, occupied bandwidth, spectral flatness, FSK twin peaks & envelope.

    Classifies signal family honestly among:
      - `CW`
      - `RTTY / FSK`
      - `PSK31 / Narrowband Digital`
      - `AFSK / Packet`
      - `AM / SSB Voice`
      - `Wideband Digital / OFDM / STANAG-like`
      - `Tone / Beacon`
      - `Noise Floor`

    Explicitly flags wideband/flat/encrypted or proprietary digital waveforms as requiring
    protocol-specific demodulators & authorized keys rather than claiming to break encryption.
    """
    x = _to_float_pcm(pcm_int16)
    if x.size < 256:
        return {
            "classification": "Noise Floor",
            "recommended_mode": "classify",
            "confidence": 0.5,
            "snr_db": 0.0,
            "rms_dbfs": -96.0,
            "peak_tone_hz": 0.0,
            "peak_tones_hz": [],
            "bw_6db_hz": 0.0,
            "bw_20db_hz": 0.0,
            "spectral_flatness": 1.0,
            "fsk_shift_hz": None,
            "envelope_mod_index": 0.0,
            "encrypted_or_proprietary_flag": False,
            "analysis_note": "Insufficient audio samples for spectral classification.",
        }

    x = x - float(np.mean(x))
    rms = float(np.sqrt(np.mean(x * x)))
    rms_dbfs = 20.0 * math.log10(max(rms, 1e-6))
    if rms_dbfs < -60.0:
        return {
            "classification": "Noise Floor",
            "recommended_mode": "classify",
            "confidence": 0.95,
            "snr_db": 0.0,
            "rms_dbfs": round(rms_dbfs, 1),
            "peak_tone_hz": 0.0,
            "peak_tones_hz": [],
            "bw_6db_hz": 0.0,
            "bw_20db_hz": 0.0,
            "spectral_flatness": 1.0,
            "fsk_shift_hz": None,
            "envelope_mod_index": 0.0,
            "encrypted_or_proprietary_flag": False,
            "analysis_note": "Audio level is near digital silence / noise floor.",
        }

    # Welch PSD across audio passband (60 Hz .. min(4500 Hz, 0.45*fs))
    nperseg = min(x.size, 4096)
    nfft = max(4096, 1 << int(math.ceil(math.log2(max(256, nperseg)))))
    freqs, psd = sp_signal.welch(x, fs=sample_rate, window="hann", nperseg=nperseg, nfft=nfft)
    max_f = min(4500.0, sample_rate * 0.45)
    mask = (freqs >= 60.0) & (freqs <= max_f)
    bf = freqs[mask]
    bp = np.maximum(psd[mask], 1e-24)
    bp_db = 10.0 * np.log10(bp)

    noise_floor_db = float(np.percentile(bp_db, 20.0))
    peak_idx = int(np.argmax(bp_db))
    peak_db = float(bp_db[peak_idx])
    peak_hz = float(bf[peak_idx])
    snr_db = peak_db - noise_floor_db

    # Occupied bandwidth (-6 dB and -20 dB relative to peak)
    above_6 = bf[bp_db >= peak_db - 6.0]
    above_20 = bf[bp_db >= max(noise_floor_db + 3.0, peak_db - 20.0)]
    df = float(bf[1] - bf[0]) if bf.size > 1 else 1.0
    bw_6db = float(above_6[-1] - above_6[0] + df) if above_6.size else 0.0
    bw_20db = float(above_20[-1] - above_20[0] + df) if above_20.size else 0.0

    # Spectral flatness (Wiener entropy) across full passband AND active -20 dB passband
    geo_mean = float(np.exp(np.mean(np.log(bp))))
    arith_mean = float(np.mean(bp))
    flatness = max(0.0, min(1.0, geo_mean / max(arith_mean, 1e-24)))

    active_p = bp[bp_db >= max(noise_floor_db + 6.0, peak_db - 18.0)]
    if active_p.size >= 16:
        active_flatness = float(np.exp(np.mean(np.log(active_p))) / max(float(np.mean(active_p)), 1e-24))
    else:
        active_flatness = flatness

    # Sub-band spectral fill ratio inside the -6 dB span: true brick-wall OFDM/STANAG
    # occupies >=65% of 16 contiguous sub-bands continuously, whereas harmonic voice
    # formants leave wide empty valleys between resonant peaks.
    if above_6.size >= 2 and bw_6db > 200.0:
        span_mask = (bf >= above_6[0]) & (bf <= above_6[-1])
        span_db = bp_db[span_mask]
        if span_db.size >= 16:
            chunks = np.array_split(span_db, 16)
            filled = sum(1 for c in chunks if c.size and float(np.max(c)) >= (peak_db - 12.0))
            inband_occupancy = filled / 16.0
        else:
            inband_occupancy = float(np.mean(span_db >= (peak_db - 12.0))) if span_db.size else 0.0
    else:
        inband_occupancy = 0.0

    # Distinct spectral peak finder (min 35 Hz separation, > noise_floor + 10 dB)
    min_dist_bins = max(2, int(round(35.0 / df)))
    peaks_idx, _ = sp_signal.find_peaks(bp_db, height=max(noise_floor_db + 10.0, peak_db - 15.0), distance=min_dist_bins)
    peaks_sorted = sorted(peaks_idx.tolist(), key=lambda i: float(bp_db[i]), reverse=True)[:6]
    peak_tones = [round(float(bf[i]), 1) for i in peaks_sorted]

    # FSK Twin-Peak Shift Detector
    fsk_shift_hz: float | None = None
    fsk_pair: tuple[float, float] | None = None
    if len(peaks_sorted) >= 2:
        p0_f, p0_db = float(bf[peaks_sorted[0]]), float(bp_db[peaks_sorted[0]])
        for cand_i in peaks_sorted[1:4]:
            p1_f, p1_db = float(bf[cand_i]), float(bp_db[cand_i])
            if abs(p0_db - p1_db) <= 8.0:
                shift = abs(p0_f - p1_f)
                if 110.0 <= shift <= 1200.0:
                    fsk_shift_hz = round(shift, 1)
                    fsk_pair = (min(p0_f, p1_f), max(p0_f, p1_f))
                    break

    # Envelope modulation index via Hilbert transform around active band
    # Narrowband around peak for CW/PSK/Tone vs full audio band
    analytic = sp_signal.hilbert(x)
    env = np.abs(analytic)
    smooth_n = max(3, int(round(0.008 * sample_rate)))
    env_s = np.convolve(env, np.ones(smooth_n, dtype=np.float64) / float(smooth_n), mode="same")
    env_mean = float(np.mean(env_s))
    env_std = float(np.std(env_s))
    mod_index = env_std / max(env_mean, 1e-12)
    off_fraction = float(np.mean(env_s < 0.25 * float(np.percentile(env_s, 95.0))))

    # Band-energy check for Bell 202 AFSK 1200 (1200 / 2200 Hz CPFSK, h=0.833)
    # Require mid-band CPFSK overlap energy and exclude razor-sharp 850 Hz military RTTY twin peaks
    total_e = float(np.sum(bp)) + 1e-24
    bell_band_frac = float(np.sum(bp[(bf >= 900.0) & (bf <= 2650.0)])) / total_e
    bell_mark_frac = float(np.sum(bp[(bf >= 1000.0) & (bf <= 1450.0)])) / total_e
    bell_mid_frac = float(np.sum(bp[(bf >= 1500.0) & (bf <= 1900.0)])) / total_e
    bell_space_frac = float(np.sum(bp[(bf >= 1950.0) & (bf <= 2450.0)])) / total_e
    is_bell202_band = (
        bell_band_frac >= 0.78
        and bell_mark_frac >= 0.12
        and bell_space_frac >= 0.18
        and bell_mid_frac >= 0.08
        and not (fsk_shift_hz is not None and 780.0 <= fsk_shift_hz <= 920.0)
        and mod_index < 0.28
        and bw_20db >= 900.0
        and bw_6db < 1300.0
    )

    # Classification Decision Logic
    classification = "AM / SSB Voice"
    recommended_mode = "voice_stt"
    confidence = 0.65
    encrypted_flag = False
    note = "Speech-like broadband harmonic/formant energy detected."

    if snr_db < 7.0 and flatness > 0.55:
        classification = "Noise Floor"
        recommended_mode = "classify"
        confidence = 0.90
        note = "Flat broadband noise floor with no dominant coherent signal detected."
    elif (
        is_bell202_band
        or (
            fsk_pair is not None
            and fsk_shift_hz is not None
            and 880.0 <= fsk_shift_hz <= 1120.0
            and 1050.0 <= fsk_pair[0] <= 1350.0
            and 2050.0 <= fsk_pair[1] <= 2350.0
        )
    ):
        classification = "AFSK / Packet"
        recommended_mode = "afsk1200"
        fsk_shift_hz = 1000.0
        confidence = 0.90
        note = (
            "Bell 202 constant-envelope AFSK energy detected across 1200/2200 Hz "
            "(shift ~1000 Hz) — consistent with 1200-baud AX.25 / APRS packet."
        )
    elif (
        fsk_shift_hz is not None
        and fsk_pair is not None
        and mod_index < 0.42
        and (130.0 <= fsk_shift_hz <= 920.0)
        and bw_20db <= max(1400.0, fsk_shift_hz + 500.0)
    ):
        classification = "RTTY / FSK"
        # Distinguish likely NAVTEX (170 Hz shift + wide skirts for 100 baud) vs 45.45/50 baud RTTY
        if 145.0 <= fsk_shift_hz <= 195.0 and bw_6db > 220.0:
            recommended_mode = "navtex"
            note = (
                f"Twin-peak FSK shift {fsk_shift_hz:.0f} Hz ({fsk_pair[0]:.0f}/{fsk_pair[1]:.0f} Hz) "
                "with 100-baud-like skirts — try NAVTEX / SITOR-B or RTTY."
            )
        else:
            recommended_mode = "rtty"
            note = (
                f"Twin-peak FSK shift {fsk_shift_hz:.0f} Hz ({fsk_pair[0]:.0f}/{fsk_pair[1]:.0f} Hz) "
                "consistent with Baudot RTTY / FSK teleprinter."
            )
        confidence = 0.88
    elif (
        bw_6db <= 85.0
        and bw_20db <= 280.0
        and len(peak_tones) <= 2
        and (
            (len(peak_tones) == 1)
            or (abs(peak_tones[0] - peak_tones[1]) < 45.0)
        )
    ):
        # Single narrowband carrier: distinguish CW (OOK), Tone/Beacon (constant), and PSK31 (narrow DBPSK)
        if mod_index > 0.35 and off_fraction >= 0.15:
            classification = "CW"
            recommended_mode = "cw"
            confidence = 0.92
            note = (
                f"Narrowband on-off keyed carrier at {peak_hz:.0f} Hz "
                f"(mod index {mod_index:.2f}, off-duty {off_fraction * 100:.0f}%) — Morse / CW."
            )
        elif (mod_index < 0.14 and bw_20db <= 60.0) or peak_hz < 400.0:
            if peak_hz < 270.0 and bw_20db <= 60.0:
                classification = "Tone / Beacon"
                recommended_mode = "ctcss"
                confidence = 0.90
                note = f"Sub-audible steady tone at {peak_hz:.1f} Hz — likely CTCSS / PL squelch tone."
            else:
                classification = "Tone / Beacon"
                recommended_mode = "classify"
                confidence = 0.85
                note = f"Low-frequency carrier / hum at {peak_hz:.1f} Hz (-20 dB BW {bw_20db:.0f} Hz)."
        else:
            classification = "PSK31 / Narrowband Digital"
            recommended_mode = "psk31"
            confidence = 0.82
            note = (
                f"Ultra-narrow modulated carrier at {peak_hz:.0f} Hz (-6 dB BW {bw_6db:.0f} Hz) "
                "with continuous phase/amplitude transitions — consistent with BPSK31 / narrowband digital."
            )
    elif bw_6db >= 1400.0 and active_flatness >= 0.38 and inband_occupancy >= 0.55 and mod_index < 0.45:
        classification = "Wideband Digital / OFDM / STANAG-like"
        recommended_mode = "classify"
        confidence = 0.84
        encrypted_flag = True
        note = (
            f"Flat-topped wideband digital spectrum (-6 dB BW {bw_6db:.0f} Hz, in-band flatness "
            f"{active_flatness:.2f}) consistent with OFDM, STANAG 4285, MIL-STD-188-110, or "
            "proprietary/encrypted digital bursts. Encrypted or proprietary waveforms require "
            "protocol-specific demodulators and authorized cryptographic keys; Redeemed Intelligence reports "
            "traffic/spectral characteristics honestly and does not break encryption."
        )
    else:
        # Check if DTMF tones are present before defaulting to voice
        dtmf_probe = decode_dtmf(pcm_int16, sample_rate)
        if dtmf_probe["count"] >= 2:
            classification = "Tone / Beacon"
            recommended_mode = "dtmf"
            confidence = 0.86
            note = f"Dual-tone multi-frequency (DTMF) signaling detected ({dtmf_probe['text']})."
        else:
            classification = "AM / SSB Voice"
            recommended_mode = "voice_stt"
            confidence = 0.72
            note = (
                f"Voice-band modulated spectrum (-6 dB BW {bw_6db:.0f} Hz, -20 dB BW {bw_20db:.0f} Hz, "
                f"envelope mod index {mod_index:.2f}) consistent with AM/SSB/FM voice."
            )

    return {
        "classification": classification,
        "family": classification,
        "recommended_mode": recommended_mode,
        "confidence": round(confidence, 2),
        "snr_db": round(snr_db, 1),
        "rms_dbfs": round(rms_dbfs, 1),
        "peak_tone_hz": round(peak_hz, 1),
        "peak_tones_hz": peak_tones,
        "bw_6db_hz": round(bw_6db, 1),
        "bw_20db_hz": round(bw_20db, 1),
        "bandwidth_hz": round(bw_20db, 1),
        "spectral_flatness": round(flatness, 3),
        "inband_flatness": round(active_flatness, 3),
        "fsk_shift_hz": fsk_shift_hz,
        "envelope_mod_index": round(mod_index, 3),
        "encrypted_or_proprietary_flag": encrypted_flag,
        "analysis_note": note,
    }


# ===========================================================================
# Unified Dispatcher + Test-Signal Generator
# ===========================================================================

DEFAULT_TEST_TEXTS: dict[str, str] = {
    "cw": "CQ DE RINTEL K",
    "rtty": "RYRY REDEEMED TEST",
    "navtex": "ZCZC RINTEL",
    "psk31": "HELLO",
    "afsk1200": "N0CALL>APRS:REDEEMED TEST",
    "dtmf": "5551234*",
    "ctcss": "100.0",
    "ale": "TO:RINTEL TIS:W1AW AMD:CHECK IN OK",
    "wefax": "REDEEMED WEFAX",
    "sstv": "REDEEMED SSTV",
    "noaa_apt": "NOAA-19 APT",
    "drone_acoustic": "consumer_quad",
    "time_signal": "CHU",
    "wspr_ft8": "FT8",
}


def generate_test_signal(
    mode: str,
    text: str | None = None,
    sample_rate: int = 12000,
    params: dict[str, Any] | None = None,
    snr_db: float | None = None,
) -> tuple[str, np.ndarray]:
    """Generate a REAL modulated int16 PCM test waveform for the requested decoder mode."""
    m = (mode or "cw").strip().lower()
    p = params or {}
    payload = text if (text is not None and str(text).strip() != "") else DEFAULT_TEST_TEXTS.get(m, "RINTEL")

    if m == "cw":
        pcm = encode_cw(
            payload,
            sample_rate=sample_rate,
            tone_hz=float(p.get("tone_hz") or 700.0),
            wpm=float(p.get("wpm") or 20.0),
            snr_db=snr_db,
        )
        return payload.upper().strip(), pcm
    if m == "rtty":
        pcm = encode_rtty(
            payload,
            sample_rate=sample_rate,
            baud=float(p.get("baud") or 45.45),
            shift_hz=float(p.get("shift_hz") or 170.0),
            mark_hz=float(p.get("mark_hz") or 2125.0),
            inverted=bool(p.get("inverted", p.get("invert", False))),
            stop_bits=float(p.get("stop_bits") or 1.5),
            snr_db=snr_db,
        )
        return payload.upper().strip(), pcm
    if m == "navtex":
        pcm = encode_navtex(
            payload,
            sample_rate=sample_rate,
            mark_hz=float(p.get("mark_hz") or 1785.0),
            shift_hz=float(p.get("shift_hz") or 170.0),
            baud=float(p.get("baud") or 100.0),
            fec=bool(p.get("fec", True)),
            inverted=bool(p.get("inverted", p.get("invert", False))),
            snr_db=snr_db,
        )
        return payload.upper().strip(), pcm
    if m == "psk31":
        pcm = encode_psk31(
            payload,
            sample_rate=sample_rate,
            carrier_hz=float(p.get("carrier_hz") or 1000.0),
            baud=float(p.get("baud") or 31.25),
            snr_db=snr_db,
        )
        return payload.strip(), pcm
    if m in ("afsk1200", "aprs", "ax25"):
        pcm = encode_afsk1200(
            payload,
            sample_rate=sample_rate,
            mark_hz=float(p.get("mark_hz") or 1200.0),
            space_hz=float(p.get("space_hz") or 2200.0),
            baud=float(p.get("baud") or 1200.0),
            snr_db=snr_db,
        )
        return payload.strip(), pcm
    if m == "dtmf":
        pcm = encode_dtmf(
            payload,
            sample_rate=sample_rate,
            tone_ms=float(p.get("tone_ms") or 80.0),
            gap_ms=float(p.get("gap_ms") or 60.0),
            snr_db=snr_db,
        )
        return payload.upper().strip(), pcm
    if m == "ctcss":
        try:
            tone_val = float(p.get("tone_hz") or payload)
        except (TypeError, ValueError):
            tone_val = 100.0
        pcm = encode_ctcss(
            tone_hz=tone_val,
            duration_s=float(p.get("duration_s") or 1.0),
            sample_rate=sample_rate,
            snr_db=snr_db,
        )
        return f"{tone_val:.1f} Hz", pcm
    if m == "ale":
        from .advanced_decoders import encode_ale

        pcm = encode_ale(payload, sample_rate=sample_rate, snr_db=snr_db)
        return payload.upper().strip(), pcm
    if m == "wefax":
        from .advanced_decoders import encode_wefax

        pcm, _ = encode_wefax(
            text=payload,
            sample_rate=sample_rate,
            lpm=float(p.get("lpm") or 120.0),
            width=int(p.get("width") or 240),
            height=int(p.get("height") or 32),
            snr_db=snr_db,
        )
        return f"WEFAX {payload.upper().strip()}", pcm
    if m == "sstv":
        from .advanced_decoders import encode_sstv

        req_sub = str(p.get("sstv_mode") or "martin_m1").strip().lower()
        sstv_sub = "pd120" if req_sub == "auto" else req_sub
        w_opt = int(p["width"]) if p.get("width") else None
        h_default = 48 if sstv_sub.startswith("pd") else 24
        pcm, _ = encode_sstv(
            mode=sstv_sub,
            label=payload,
            sample_rate=sample_rate,
            width=w_opt,
            height=int(p.get("height") or h_default),
            snr_db=snr_db,
            slant_ppm=float(p.get("slant_ppm") or 0.0),
        )
        return f"SSTV {sstv_sub.upper()} {payload.upper().strip()}", pcm
    if m in ("noaa_apt", "apt", "noaa"):
        from .advanced_decoders import encode_noaa_apt

        pcm, _ = encode_noaa_apt(
            label=payload,
            sample_rate=sample_rate,
            height=int(p.get("height") or 36),
            snr_db=snr_db,
        )
        return f"NOAA APT {payload.upper().strip()}", pcm
    if m in ("drone_acoustic", "drone"):
        from .advanced_decoders import encode_drone_acoustic

        prof = str(p.get("drone_profile") or payload or "consumer_quad").strip().lower()
        pcm = encode_drone_acoustic(
            drone_profile=prof,
            duration_s=float(p.get("duration_s") or 2.5),
            sample_rate=sample_rate,
            snr_db=snr_db,
        )
        return f"DRONE {prof.upper()}", pcm
    if m == "time_signal":
        from .advanced_decoders import encode_chu, encode_dcf77, encode_wwv

        std = str(p.get("standard") or payload or "chu").strip().lower()
        if std == "dcf77":
            pcm = encode_dcf77(year=26, month=7, day=4, dow=6, hour=14, minute=32, sample_rate=sample_rate, snr_db=snr_db)
            return "DCF77 2026-07-04 14:32 CET", pcm
        if std in ("wwv", "wwvh"):
            pcm = encode_wwv(duration_s=10.0, sample_rate=sample_rate, snr_db=snr_db)
            return "WWV 100 Hz BCD", pcm
        pcm = encode_chu(day_of_year=185, hour=14, minute=32, second=35, sample_rate=sample_rate, snr_db=snr_db)
        return "CHU DOY 185 14:32:35 UTC", pcm
    if m == "wspr_ft8":
        from .advanced_decoders import encode_ft8_sync, encode_wspr_sync

        sub = str(p.get("submode") or payload or "ft8").strip().lower()
        if sub == "wspr":
            pcm = encode_wspr_sync(base_freq_hz=float(p.get("base_freq_hz") or 1500.0), sample_rate=sample_rate, num_symbols=24, snr_db=snr_db)
            return "WSPR 1500.0 Hz", pcm
        base_f = float(p.get("base_freq_hz") or 1200.0)
        pcm = encode_ft8_sync(base_freq_hz=base_f, sample_rate=sample_rate, mode=("js8" if "js8" in sub else "ft8"), snr_db=snr_db)
        return f"{'JS8' if 'js8' in sub else 'FT8'} {base_f:.1f} Hz", pcm
    raise ValueError(f"Unsupported test-signal mode: {mode!r}")


def decode_audio(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    mode: str = "auto",
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Unified DSP decoder entry point returning `(mode, decoded_text, metadata, classification, image_*)`."""
    p = params or {}
    m = (mode or "auto").strip().lower()
    # For multi-minute satellite imagery passes (SSTV / WEFAX / NOAA APT), classify on a 4s slice so Hilbert stays fast
    cls_slice = pcm_int16
    if m in ("sstv", "wefax", "noaa_apt", "apt", "noaa"):
        arr_view = np.asarray(pcm_int16)
        max_cls = int(sample_rate * 4)
        if arr_view.size > max_cls:
            cls_slice = arr_view[-max_cls:]
    classification = classify_signal(cls_slice, sample_rate)

    resolved_mode = m
    if m == "auto":
        rec = classification.get("recommended_mode", "classify")
        resolved_mode = rec if rec in ("cw", "rtty", "navtex", "psk31", "afsk1200", "dtmf", "ctcss") else "classify"

    image_b64: str | None = None
    image_mime: str | None = None
    image_width: int | None = None
    image_height: int | None = None

    if resolved_mode == "cw":
        res = decode_cw(
            pcm_int16,
            sample_rate=sample_rate,
            tone_hz=float(p["tone_hz"]) if p.get("tone_hz") is not None else None,
            prosigns=bool(p.get("prosigns", True)),
        )
        decoded_text = res["text"]
    elif resolved_mode == "rtty":
        use_auto_tune = True if m == "auto" else bool(p.get("auto_tune", True))
        res = decode_rtty(
            pcm_int16,
            sample_rate=sample_rate,
            baud=float(p.get("baud") or 45.45),
            shift_hz=float(p.get("shift_hz") or 170.0),
            mark_hz=float(p["mark_hz"]) if p.get("mark_hz") is not None else None,
            inverted=bool(p.get("inverted", p.get("invert", False))),
            stop_bits=float(p.get("stop_bits") or 1.5),
            uos=bool(p.get("uos", False)),
            auto_tune=use_auto_tune,
        )
        decoded_text = res["text"]
    elif resolved_mode == "navtex":
        inv_raw = p.get("inverted", p.get("invert"))
        res = decode_navtex(
            pcm_int16,
            sample_rate=sample_rate,
            mark_hz=float(p["mark_hz"]) if p.get("mark_hz") is not None else None,
            shift_hz=float(p.get("shift_hz") or 170.0),
            baud=float(p.get("baud") or 100.0),
            inverted=bool(inv_raw) if inv_raw is not None else None,
        )
        decoded_text = res["text"]
    elif resolved_mode == "psk31":
        res = decode_psk31(
            pcm_int16,
            sample_rate=sample_rate,
            carrier_hz=float(p["carrier_hz"]) if p.get("carrier_hz") is not None else None,
            baud=float(p.get("baud") or 31.25),
        )
        decoded_text = res["text"]
    elif resolved_mode in ("afsk1200", "aprs", "ax25"):
        resolved_mode = "afsk1200"
        res = decode_afsk1200(
            pcm_int16,
            sample_rate=sample_rate,
            mark_hz=float(p.get("mark_hz") or 1200.0),
            space_hz=float(p.get("space_hz") or 2200.0),
            baud=float(p.get("baud") or 1200.0),
        )
        decoded_text = res["text"]
    elif resolved_mode == "dtmf":
        res = decode_dtmf(pcm_int16, sample_rate=sample_rate)
        decoded_text = res["text"]
    elif resolved_mode == "ctcss":
        res = decode_ctcss(
            pcm_int16,
            sample_rate=sample_rate,
            snr_threshold_db=float(p.get("snr_threshold_db") or 10.0),
        )
        decoded_text = res["text"]
    elif resolved_mode == "ale":
        from .advanced_decoders import decode_ale

        res = decode_ale(pcm_int16, sample_rate=sample_rate)
        decoded_text = res["text"]
    elif resolved_mode == "wefax":
        from .advanced_decoders import decode_wefax

        res = decode_wefax(
            pcm_int16,
            sample_rate=sample_rate,
            lpm=float(p.get("lpm") or 120.0),
            width=int(p.get("width") or 240),
        )
        decoded_text = res["text"]
        image_b64 = res.pop("image_b64", None)
        image_mime = res.pop("image_mime", None)
        image_width = res.get("width") or None
        image_height = res.get("height") or None
    elif resolved_mode == "sstv":
        from .advanced_decoders import decode_sstv

        res = decode_sstv(
            pcm_int16,
            sample_rate=sample_rate,
            width=int(p["width"]) if p.get("width") else None,
            sstv_mode=str(p.get("sstv_mode") or "auto"),
            slant_ppm=float(p.get("slant_ppm") or 0.0),
        )
        decoded_text = res["text"]
        image_b64 = res.pop("image_b64", None)
        image_mime = res.pop("image_mime", None)
        image_width = res.get("width") or None
        image_height = res.get("height") or None
    elif resolved_mode in ("noaa_apt", "apt", "noaa"):
        from .advanced_decoders import decode_noaa_apt

        resolved_mode = "noaa_apt"
        res = decode_noaa_apt(
            pcm_int16,
            sample_rate=sample_rate,
            false_color=bool(p.get("false_color", False)),
            slant_ppm=float(p.get("slant_ppm") or 0.0),
        )
        decoded_text = res["text"]
        image_b64 = res.pop("image_b64", None)
        image_mime = res.pop("image_mime", None)
        image_width = res.get("width") or None
        image_height = res.get("height") or None
    elif resolved_mode in ("drone_acoustic", "drone"):
        from .advanced_decoders import decode_drone_acoustic

        resolved_mode = "drone_acoustic"
        res = decode_drone_acoustic(pcm_int16, sample_rate=sample_rate)
        decoded_text = res["text"]
    elif resolved_mode == "time_signal":
        from .advanced_decoders import decode_time_signal

        res = decode_time_signal(
            pcm_int16,
            sample_rate=sample_rate,
            standard=str(p.get("standard") or "auto"),
        )
        decoded_text = res["text"]
    elif resolved_mode == "wspr_ft8":
        from .advanced_decoders import decode_wspr_ft8

        res = decode_wspr_ft8(
            pcm_int16,
            sample_rate=sample_rate,
            submode=str(p.get("submode") or "auto"),
        )
        decoded_text = res["text"]
    elif resolved_mode == "classify":
        res = dict(classification)
        decoded_text = f"[{classification['classification']}] {classification['analysis_note']}"
    else:
        raise ValueError(f"Unsupported decoder mode: {mode!r}")

    return {
        "mode": resolved_mode,
        "requested_mode": m,
        "decoded_text": decoded_text,
        "image_b64": image_b64,
        "image_mime": image_mime,
        "image_width": image_width,
        "image_height": image_height,
        "metadata": res,
        "classification": classification,
    }


# ===========================================================================
# 8. STATEFUL STREAMING DECODER SESSION (Rolling Ring Buffer for Live WS)
# ===========================================================================


PROGRESSIVE_IMAGE_MODES: tuple[str, ...] = ("sstv", "wefax", "noaa_apt")


@dataclass
class StreamingDecoderSession:
    """Stateful rolling ring-buffer & progressive satellite imagery decoder for live SDR PCM audio."""

    mode: str = "cw"
    sample_rate: int = 12000
    params: dict[str, Any] = field(default_factory=dict)
    max_buffer_seconds: float = 12.0
    max_image_buffer_seconds: float = 260.0
    emit_interval_seconds: float = 0.75
    image_emit_interval_seconds: float = 2.5
    overlap_seconds: float = 1.5

    _buffer: np.ndarray = field(default_factory=lambda: np.empty(0, dtype="<i2"), init=False)
    _img_chunks: list[np.ndarray] = field(default_factory=list, init=False)
    _img_samples: int = field(default=0, init=False)
    _frame_completed: bool = field(default=False, init=False)
    _completed_sample_mark: int = field(default=0, init=False)
    _samples_since_decode: int = field(default=0, init=False)
    _last_window_text: str = field(default="", init=False)
    _emitted_history: str = field(default="", init=False)
    _seen_packets: set[str] = field(default_factory=set, init=False)
    _total_samples: int = field(default=0, init=False)

    def reset(self) -> None:
        self._buffer = np.empty(0, dtype="<i2")
        self._img_chunks = []
        self._img_samples = 0
        self._frame_completed = False
        self._completed_sample_mark = 0
        self._samples_since_decode = 0
        self._last_window_text = ""
        self._emitted_history = ""
        self._seen_packets.clear()
        self._total_samples = 0

    def reconfigure(
        self,
        *,
        mode: str | None = None,
        sample_rate: int | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        mode_or_sr_changed = False
        if mode is not None and mode.strip().lower() != self.mode:
            self.mode = mode.strip().lower()
            mode_or_sr_changed = True
        if sample_rate is not None and int(sample_rate) != self.sample_rate:
            self.sample_rate = max(4000, int(sample_rate))
            mode_or_sr_changed = True
        params_changed = False
        if params is not None:
            self.params = dict(params)
            params_changed = True
        # Preserve accumulated satellite imagery pass when only live tuning params (slant_ppm/false_color/sstv_mode) change
        if mode_or_sr_changed:
            self.reset()
        elif params_changed and self.mode not in PROGRESSIVE_IMAGE_MODES:
            self.reset()

    def _compute_incremental_delta(self, window_text: str) -> str:
        """Compute clean newly decoded suffix relative to previous rolling-window decode."""
        cur = window_text.strip()
        if not cur:
            return ""
        prev = self._last_window_text
        if not prev:
            self._last_window_text = cur
            self._emitted_history = (self._emitted_history + "\n" + cur).strip() if self._emitted_history else cur
            return cur
        if cur == prev:
            return ""
        if cur.startswith(prev):
            delta = cur[len(prev) :]
            self._last_window_text = cur
            if delta:
                self._emitted_history += delta
            return delta

        # Find longest overlap between suffix of `prev` and prefix of `cur` (when ring buffer slid!)
        max_ov = min(len(prev), len(cur))
        best_ov = 0
        for ov in range(max_ov, 1, -1):
            if prev.endswith(cur[:ov]):
                best_ov = ov
                break
        if best_ov > 0:
            delta = cur[best_ov:]
            self._last_window_text = cur
            if delta:
                self._emitted_history += delta
            return delta

        # Disjoint new window content (e.g., after buffer rollover)
        self._last_window_text = cur
        if not self._emitted_history.endswith(cur):
            sep = " " if (self._emitted_history and not self._emitted_history.endswith((" ", "\n"))) else ""
            self._emitted_history += sep + cur
            return cur
        return ""

    def _coalesce_img_buffer(self) -> np.ndarray:
        if not self._img_chunks:
            return np.empty(0, dtype=np.float32)
        if len(self._img_chunks) == 1:
            buf = self._img_chunks[0]
        else:
            buf = np.concatenate(self._img_chunks)
        max_samples = int(round(self.max_image_buffer_seconds * self.sample_rate))
        if buf.size > max_samples:
            drop = buf.size - max_samples
            buf = buf[drop:].copy()
            self._completed_sample_mark = max(0, self._completed_sample_mark - drop)
        self._img_chunks = [buf]
        self._img_samples = int(buf.size)
        return buf

    def _maybe_roll_sstv_new_vis(self, img_buf: np.ndarray) -> np.ndarray:
        """If previous SSTV frame completed and a fresh VIS header arrived in the tail, start a clean new frame."""
        if not self._frame_completed or self.mode != "sstv":
            return img_buf
        overlap = int(round(1.1 * self.sample_rate))
        tail_start = max(0, self._completed_sample_mark - overlap)
        tail = img_buf[tail_start:]
        if tail.size < int(1.0 * self.sample_rate):
            return img_buf
        from .advanced_decoders import SSTV_VIS_MODES, _detect_sstv_vis, _fm_instantaneous_freq, _resample_for_sstv

        t_work, work_sr = _resample_for_sstv(tail.astype(np.float64), self.sample_rate)
        inst_f, _ = _fm_instantaneous_freq(t_work, work_sr, 950.0, 2550.0, smooth_samples=5)
        vis_code, parity_ok, img_start_work = _detect_sstv_vis(inst_f, work_sr)
        if vis_code is not None and parity_ok and vis_code in SSTV_VIS_MODES:
            img_start_orig = int(round(img_start_work * float(self.sample_rate) / float(work_sr)))
            # Keep ~0.95s before img_start so the full 1900 Hz leader + VIS header stays intact for the new frame
            new_frame_start = max(0, tail_start + img_start_orig - int(round(0.95 * self.sample_rate)))
            trimmed = img_buf[new_frame_start:].copy()
            self._img_chunks = [trimmed]
            self._img_samples = int(trimmed.size)
            self._frame_completed = False
            self._completed_sample_mark = 0
            return trimmed
        return img_buf

    def feed(self, pcm_chunk: np.ndarray | bytes | bytearray, force: bool = False) -> dict[str, Any] | None:
        """Append PCM int16/float32 audio chunk; returns incremental decode update when ready."""
        if isinstance(pcm_chunk, (bytes, bytearray, memoryview)):
            n_b = len(pcm_chunk) - (len(pcm_chunk) % 2)
            raw_i16 = np.frombuffer(pcm_chunk[:n_b], dtype="<i2").copy() if n_b > 0 else np.empty(0, dtype="<i2")
            chunk_f32 = (raw_i16.astype(np.float32) / 32768.0) if raw_i16.size else np.empty(0, dtype=np.float32)
        else:
            arr = np.asarray(pcm_chunk).reshape(-1)
            if arr.size == 0:
                raw_i16 = np.empty(0, dtype="<i2")
                chunk_f32 = np.empty(0, dtype=np.float32)
            elif np.issubdtype(arr.dtype, np.integer):
                raw_i16 = arr.astype("<i2", copy=False)
                chunk_f32 = arr.astype(np.float32) / 32768.0
            else:
                chunk_f32 = arr.astype(np.float32, copy=False)
                peak = float(np.max(np.abs(chunk_f32)))
                if peak > 2.0:
                    chunk_f32 = chunk_f32 / 32768.0
                raw_i16 = np.clip(np.round(chunk_f32 * 32767.0), -32767, 32767).astype("<i2")

        is_prog_image = self.mode in PROGRESSIVE_IMAGE_MODES

        if is_prog_image:
            if chunk_f32.size > 0:
                self._img_chunks.append(chunk_f32)
                self._img_samples += int(chunk_f32.size)
                self._samples_since_decode += int(chunk_f32.size)
                self._total_samples += int(chunk_f32.size)
                max_samples = int(round(self.max_image_buffer_seconds * self.sample_rate))
                if self._img_samples > max_samples + int(self.sample_rate * 4):
                    self._coalesce_img_buffer()

            eff_emit_s = (
                self.emit_interval_seconds
                if abs(self.emit_interval_seconds - 0.75) > 1e-6
                else self.image_emit_interval_seconds
            )
            emit_samples = max(512, int(round(eff_emit_s * self.sample_rate)))
            if not force and self._samples_since_decode < emit_samples:
                return None
            if self._img_samples < max(512, int(0.45 * self.sample_rate)):
                return None

            self._samples_since_decode = 0
            img_buf = self._coalesce_img_buffer()
            img_buf = self._maybe_roll_sstv_new_vis(img_buf)
            res = decode_audio(img_buf, sample_rate=self.sample_rate, mode=self.mode, params=self.params)
            resolved = res["mode"]
            if resolved == "sstv":
                meta = res.get("metadata") or {}
                prog = float(meta.get("progress_pct") or 0.0)
                if prog >= 98.0 and not self._frame_completed:
                    self._frame_completed = True
                    self._completed_sample_mark = int(img_buf.size)

            delta_text = res["decoded_text"] if res["decoded_text"] != self._last_window_text else ""
            self._last_window_text = res["decoded_text"]
            if delta_text:
                self._emitted_history = delta_text

            return {
                "mode": resolved,
                "requested_mode": self.mode,
                "delta_text": delta_text,
                "window_text": res["decoded_text"],
                "full_text": self._emitted_history,
                "image_b64": res.get("image_b64"),
                "image_mime": res.get("image_mime"),
                "image_width": res.get("image_width"),
                "image_height": res.get("image_height"),
                "metadata": res["metadata"],
                "classification": res["classification"],
                "buffered_seconds": round(self._img_samples / float(self.sample_rate), 2),
                "total_seconds": round(self._total_samples / float(self.sample_rate), 2),
            }

        # Standard rolling ring-buffer path for text/packet/tone modes
        if raw_i16.size > 0:
            self._buffer = np.concatenate((self._buffer, raw_i16)) if self._buffer.size else raw_i16
            self._samples_since_decode += int(raw_i16.size)
            self._total_samples += int(raw_i16.size)

            max_secs = (
                28.0
                if self.mode in ("wspr_ft8", "time_signal")
                else (3.0 if self.mode == "drone_acoustic" else self.max_buffer_seconds)
            )
            max_samples = int(round(max_secs * self.sample_rate))
            if self._buffer.size > max_samples:
                self._buffer = self._buffer[-max_samples:]

        eff_emit_s = (
            1.5
            if (self.mode == "drone_acoustic" and abs(self.emit_interval_seconds - 0.75) < 1e-6)
            else self.emit_interval_seconds
        )
        emit_samples = max(256, int(round(eff_emit_s * self.sample_rate)))
        if not force and self._samples_since_decode < emit_samples:
            return None
        if self._buffer.size < max(256, int(0.15 * self.sample_rate)):
            return None

        self._samples_since_decode = 0
        res = decode_audio(self._buffer, sample_rate=self.sample_rate, mode=self.mode, params=self.params)
        resolved = res["mode"]

        if resolved == "afsk1200":
            new_lines: list[str] = []
            for pkt in res["metadata"].get("packets", []):
                line = pkt["raw_tnc2"]
                if line not in self._seen_packets:
                    self._seen_packets.add(line)
                    new_lines.append(line)
            delta_text = "\n".join(new_lines)
            if delta_text:
                self._emitted_history = (
                    (self._emitted_history + "\n" + delta_text).strip()
                    if self._emitted_history
                    else delta_text
                )
        elif resolved in ("ctcss", "wefax", "sstv", "noaa_apt", "drone_acoustic", "time_signal", "wspr_ft8"):
            delta_text = res["decoded_text"] if res["decoded_text"] != self._last_window_text else ""
            self._last_window_text = res["decoded_text"]
            if delta_text:
                self._emitted_history = delta_text
        elif resolved == "classify":
            delta_text = res["decoded_text"]
            self._emitted_history = delta_text
        else:
            delta_text = self._compute_incremental_delta(res["decoded_text"])

        return {
            "mode": resolved,
            "requested_mode": self.mode,
            "delta_text": delta_text,
            "window_text": res["decoded_text"],
            "full_text": self._emitted_history,
            "image_b64": res.get("image_b64"),
            "image_mime": res.get("image_mime"),
            "image_width": res.get("image_width"),
            "image_height": res.get("image_height"),
            "metadata": res["metadata"],
            "classification": res["classification"],
            "buffered_seconds": round(self._buffer.size / float(self.sample_rate), 2),
            "total_seconds": round(self._total_samples / float(self.sample_rate), 2),
        }

    def flush(self) -> dict[str, Any] | None:
        """Force immediate decode on any remaining buffered audio."""
        return self.feed(np.empty(0, dtype="<i2"), force=True)
