"""FastAPI HTTP & WebSocket Router for Redeemed Intelligence Multi-Mode Radio Decoders & Translator.

Exports:
  - `decoders_router` (`prefix="/api"`):
      - `GET  /api/decoders/modes`
      - `POST /api/decoders/decode`
      - `POST /api/decoders/decode-file`
      - `POST /api/decoders/test-signal`
      - `POST /api/translate`
      - `POST /api/translate/batch`
      - `GET  /api/translate/languages`
  - `decoders_ws_router` (mounted at root by `backend/main.py`):
      - `WebSocket /ws/decoders/live`
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
import struct
import time
import uuid
import wave
from datetime import datetime
from typing import Any

import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, Field
from scipy.io import wavfile as sp_wavfile

from backend.core.telemetry import telemetry

from .dsp_decoders import (
    DEFAULT_TEST_TEXTS,
    StreamingDecoderSession,
    classify_signal,
    decode_audio,
    generate_test_signal,
)
from .translator import get_languages_catalog, translate_batch, translate_text
from .voice_stt import get_stt_status, transcribe_audio

logger = logging.getLogger("redeemed.decoders.router")

decoders_router = APIRouter(prefix="/api", tags=["decoders"])
decoders_ws_router = APIRouter(tags=["decoders"])


# ===========================================================================
# Request / Response Schemas
# ===========================================================================


class DecodeRequest(BaseModel):
    audio_b64: str = Field(..., description="Base64-encoded little-endian int16 PCM (or RIFF WAV) audio.")
    sample_rate: int = Field(default=12000, ge=4000, le=96000)
    mode: str = Field(
        default="auto",
        description=(
            "Decoder mode: auto, classify, cw, rtty, navtex, psk31, afsk1200, dtmf, ctcss, "
            "ale, wefax, sstv, noaa_apt, drone_acoustic, time_signal, wspr_ft8, voice_stt."
        ),
    )
    params: dict[str, Any] = Field(default_factory=dict)
    auto_translate: bool = Field(default=False)
    target_lang: str = Field(default="en")
    source_lang: str = Field(default="auto")
    translate_provider: str = Field(default="auto")
    provider: str | None = Field(default=None, description="Optional alias for translate_provider.")
    freq_hz: float | None = Field(default=None, ge=0.0, description="Optional tuned RF frequency (Hz) for EiBi language hinting.")


class TestSignalRequest(BaseModel):
    mode: str = Field(
        default="cw",
        description=(
            "Modulation mode to synthesize & decode: cw, rtty, navtex, psk31, afsk1200, "
            "dtmf, ctcss, ale, wefax, sstv, noaa_apt, drone_acoustic, time_signal, wspr_ft8."
        ),
    )
    text: str | None = Field(default=None, max_length=256)
    sample_rate: int = Field(default=12000, ge=8000, le=48000)
    params: dict[str, Any] = Field(default_factory=dict)
    snr_db: float | None = Field(default=None, ge=-5.0, le=60.0)


class TranslateRequest(BaseModel):
    text: str = Field(..., max_length=20000)
    source_lang: str = Field(default="auto")
    target_lang: str = Field(default="en")
    provider: str = Field(default="auto")


class TranslateBatchRequest(BaseModel):
    texts: list[str] = Field(..., min_length=1, max_length=100)
    source_lang: str = Field(default="auto")
    target_lang: str = Field(default="en")
    provider: str = Field(default="auto")


# ===========================================================================
# Helpers
# ===========================================================================


def _decode_audio_b64(audio_b64: str, fallback_sr: int) -> tuple[np.ndarray, int]:
    """Decode base64 raw <i2 PCM (or embedded RIFF WAV) into `(pcm_int16, sample_rate)`."""
    try:
        raw = base64.b64decode(audio_b64, validate=False)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid base64 audio payload: {exc}",
        ) from exc

    if len(raw) < 4:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Audio payload is empty or too short.",
        )

    # Support optional RIFF WAV wrapper transparently
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        try:
            with wave.open(io.BytesIO(raw), "rb") as wf:
                sr = wf.getframerate()
                n_ch = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                frames = wf.readframes(wf.getnframes())
            if sampwidth != 2:
                raise ValueError(f"Only 16-bit PCM WAV supported (got {sampwidth * 8}-bit)")
            pcm = np.frombuffer(frames, dtype="<i2")
            if n_ch > 1:
                pcm = pcm.reshape(-1, n_ch).mean(axis=1).astype("<i2")
            return pcm, int(sr)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid WAV audio payload: {exc}",
            ) from exc

    n_bytes = len(raw) - (len(raw) % 2)
    pcm = np.frombuffer(raw[:n_bytes], dtype="<i2").copy()
    return pcm, int(fallback_sr)


def _decode_wav_bytes_to_float32(raw: bytes) -> tuple[np.ndarray, int]:
    """Decode 8/16/24/32-bit PCM or IEEE float mono/stereo RIFF WAV bytes into mono float32 [-1, 1]."""
    if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file must be a valid RIFF WAV audio file (.wav).",
        )

    try:
        sr, data = sp_wavfile.read(io.BytesIO(raw))
        arr = np.asarray(data)
        if arr.ndim > 1:
            arr = arr.astype(np.float64).mean(axis=1)
        if arr.dtype == np.uint8:
            f32 = ((arr.astype(np.float32) - 128.0) / 128.0).astype(np.float32)
        elif arr.dtype == np.int16:
            f32 = (arr.astype(np.float32) / 32768.0).astype(np.float32)
        elif arr.dtype == np.int32:
            f32 = (arr.astype(np.float32) / 2147483648.0).astype(np.float32)
        elif np.issubdtype(arr.dtype, np.floating):
            f32 = arr.astype(np.float32)
            pk = float(np.max(np.abs(f32))) if f32.size else 0.0
            if pk > 1.0:
                f32 = f32 / pk
        else:
            f32 = arr.astype(np.float32)
        if f32.size < 16 or int(sr) < 4000:
            raise ValueError("WAV audio is too short or has unsupported sample rate")
        return np.clip(f32, -1.0, 1.0), int(sr)
    except HTTPException:
        raise
    except Exception:
        # Fallback via stdlib `wave` for non-standard 24-bit PCM chunks
        try:
            with wave.open(io.BytesIO(raw), "rb") as wf:
                sr = wf.getframerate()
                n_ch = wf.getnchannels()
                sw = wf.getsampwidth()
                frames = wf.readframes(wf.getnframes())
            if sw == 1:
                arr = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
            elif sw == 2:
                arr = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
            elif sw == 3:
                b = np.frombuffer(frames, dtype=np.uint8).reshape(-1, 3)
                vals = (
                    b[:, 0].astype(np.int32)
                    | (b[:, 1].astype(np.int32) << 8)
                    | (b[:, 2].astype(np.int32) << 16)
                )
                vals = np.where(vals >= 0x800000, vals - 0x1000000, vals)
                arr = vals.astype(np.float32) / 8388608.0
            elif sw == 4:
                arr = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
            else:
                raise ValueError(f"Unsupported WAV sample width: {sw * 8}-bit")
            if n_ch > 1:
                arr = arr.reshape(-1, n_ch).mean(axis=1).astype(np.float32)
            if arr.size < 16 or int(sr) < 4000:
                raise ValueError("WAV audio is too short or has unsupported sample rate")
            return np.clip(arr, -1.0, 1.0), int(sr)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Failed to parse WAV audio file: {exc}",
            ) from exc


# ===========================================================================
# Interactive Decoder Catalog & Honest Reference Protocol Matrix
# ===========================================================================

BUILTIN_DECODER_MODES: list[dict[str, Any]] = [
    {
        "id": "auto",
        "name": "Auto-Classify & Decode",
        "category": "Analyzer",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "Runs Welch PSD, occupied bandwidth (-6/-20 dB), spectral flatness, twin-peak FSK "
            "shift detection & Hilbert envelope analysis, then dispatches to the matching live DSP decoder."
        ),
        "typical_bands": "All audio-demodulated HF / VHF / UHF bands",
        "default_params": {},
        "default_test_text": None,
        "test_signal_supported": False,
    },
    {
        "id": "cw",
        "name": "CW / Morse Code",
        "category": "Telegraphy",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "Hardened HF CW decoder: QRN static blanker, auto pitch tracker (300–1300 Hz), "
            "narrow +/-60 Hz adaptive bandpass, sliding QSB fading AGC, Otsu threshold, 2-means WPM "
            "estimator & full ITU Morse + prosigns (<AR>, <SK>, <BT>, <KN>)."
        ),
        "typical_bands": "HF Amateur CW sub-bands (3.5, 7.0, 10.1, 14.0 MHz), NDB aviation beacons (190–535 kHz)",
        "default_params": {"tone_hz": None, "wpm": 20},
        "default_test_text": DEFAULT_TEST_TEXTS["cw"],
        "test_signal_supported": True,
    },
    {
        "id": "ale",
        "name": "2G ALE (MIL-STD-188-141A)",
        "category": "Military / Diplomatic HF",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "8-ary FSK (750–2500 Hz, 125 sym/s = 375 bps), 3-bit Gray mapping, de-interleaving, "
            "Golay(24,12) 3-bit error correction & 3x triple-word voting -> TO/TIS/TWAS callsigns + AMD text."
        ),
        "typical_bands": "HF Military, HFGCS, Diplomatic, Coast Guard & NGO Networks (2–30 MHz USB)",
        "default_params": {},
        "default_test_text": DEFAULT_TEST_TEXTS["ale"],
        "test_signal_supported": True,
    },
    {
        "id": "rtty",
        "name": "RTTY / Baudot (ITA2)",
        "category": "FSK Teleprinter",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "Adaptive self-tuning dual mark/space matched quadrature discriminator supporting "
            "45.45 / 50 / 75 baud, 170 / 425 / 450 / 850 Hz shift, normal/inverted polarity -> "
            "UART start/stop framer -> 5-bit ITA2 LTRS/FIGS (plus synchronous/encrypted military FSK detection)."
        ),
        "typical_bands": "HF Weather (DWD 4583/7646/10100.8 kHz 50/450), Amateur RTTY (14.080 MHz 45.45/170), Military/Press",
        "default_params": {"baud": 45.45, "shift_hz": 170.0, "mark_hz": None, "inverted": False, "auto_tune": True},
        "default_test_text": DEFAULT_TEST_TEXTS["rtty"],
        "test_signal_supported": True,
    },
    {
        "id": "navtex",
        "name": "NAVTEX / SITOR-B (CCIR-476)",
        "category": "Maritime Safety",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "100-baud, 170-Hz shift FSK -> eye-opening clock recovery -> 7-bit constant-weight "
            "(3-mark/4-space) CCIR-476 error-checked symbol decoder with SITOR-B DX/RX FEC recovery."
        ),
        "typical_bands": "518 kHz (International English NAVTEX), 490 kHz (National/Local), 4209.5 kHz (Tropical)",
        "default_params": {"baud": 100.0, "shift_hz": 170.0, "mark_hz": None},
        "default_test_text": DEFAULT_TEST_TEXTS["navtex"],
        "test_signal_supported": True,
    },
    {
        "id": "psk31",
        "name": "BPSK31 / PSK31 (Varicode)",
        "category": "Narrowband Digital",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "31.25-baud squared-analytic carrier tracker + differential phase detector "
            "(conj(z[n-1]) * z[n]) -> full G3PLX ASCII Varicode bit-stream ('00' delimiter)."
        ),
        "typical_bands": "HF Amateur Digital (3.580, 7.070, 14.070, 21.070, 28.120 MHz USB)",
        "default_params": {"carrier_hz": None, "baud": 31.25},
        "default_test_text": DEFAULT_TEST_TEXTS["psk31"],
        "test_signal_supported": True,
    },
    {
        "id": "afsk1200",
        "name": "AFSK 1200 / APRS / AX.25",
        "category": "Packet Radio",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "Bell 202 (1200/2200 Hz) quadrature FSK discriminator + multi-slicer digital PLL -> "
            "NRZI -> HDLC 0x7E framing + bit unstuffing + CRC-16/X.25 FCS -> AX.25 callsigns & APRS payload."
        ),
        "typical_bands": "VHF APRS (144.390 MHz NA, 144.800 MHz EU), ISS Packet (145.825 MHz FM)",
        "default_params": {"mark_hz": 1200.0, "space_hz": 2200.0, "baud": 1200.0},
        "default_test_text": DEFAULT_TEST_TEXTS["afsk1200"],
        "test_signal_supported": True,
    },
    {
        "id": "wefax",
        "name": "WEFAX / HF Radiofax Image",
        "category": "Weather Fax Image",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": True,
        "description": (
            "120 LPM (2 lines/sec) 1500–2300 Hz Hilbert FM subcarrier discriminator with 300 Hz start, "
            "450 Hz stop & phasing-pulse sync -> live grayscale weather chart PNG (`image_b64`)."
        ),
        "typical_bands": "HF Maritime Weather Fax (DDH47 3855/7880 kHz, NMF 4235/6340.5/9110 kHz, JMH 3622.5/7795 kHz USB)",
        "default_params": {"lpm": 120.0, "width": 240},
        "default_test_text": DEFAULT_TEST_TEXTS["wefax"],
        "test_signal_supported": True,
    },
    {
        "id": "sstv",
        "name": "SSTV Slow-Scan Television",
        "category": "Color Radio Image",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": True,
        "description": (
            "Auto VIS header detector supporting ISS/CubeSat PD120 (VIS 95, 640x496), PD180 (VIS 96), "
            "PD240 (VIS 97), PD90 (VIS 99), Martin M1/M2 (VIS 44/40), Scottie S1/S2 (VIS 60/56) & "
            "Robot 36 (VIS 8) with 1200 Hz sync tracking, slant PPM correction & progressive live scanline PNGs."
        ),
        "typical_bands": "ISS ARISS Downlink (145.800 MHz FM PD120), HF SSTV (14.230, 7.171 MHz USB)",
        "default_params": {"sstv_mode": "auto", "slant_ppm": 0.0},
        "default_test_text": DEFAULT_TEST_TEXTS["sstv"],
        "test_signal_supported": True,
    },
    {
        "id": "noaa_apt",
        "name": "NOAA APT (Weather Sat)",
        "category": "Weather Satellite Image",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": True,
        "description": (
            "NOAA 15/18/19 APT (137.1–137.9 MHz) 2400 Hz AM subcarrier Hilbert envelope demodulator "
            "-> 4160 px/s dual-channel resampler -> official 1040 Hz Sync A / 832 Hz Sync B scanline "
            "alignment -> grayscale or false-color thermal Earth PNG (`image_b64`)."
        ),
        "typical_bands": "NOAA-15 (137.620 MHz), NOAA-18 (137.9125 MHz), NOAA-19 (137.100 MHz Wide FM)",
        "default_params": {"false_color": False},
        "default_test_text": DEFAULT_TEST_TEXTS["noaa_apt"],
        "test_signal_supported": True,
    },
    {
        "id": "drone_acoustic",
        "name": "Drone Motor (Acoustic)",
        "category": "Counter-UAS Acoustic",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "High-resolution Welch FFT multi-rotor blade-pass harmonic comb detector (75–520 Hz BPF, "
            "up to 8 harmonics, motor detune spread, RPM estimation & UAV class) with explicit 50/60 Hz "
            "AC mains hum, single-tone & noise rejection — works live on browser Mic, SDR audio & WAV uploads."
        ),
        "typical_bands": "Acoustic 50–4200 Hz (Live Browser Mic, SDR Audio, WAV Pass Recordings)",
        "default_params": {"drone_profile": "consumer_quad"},
        "default_test_text": DEFAULT_TEST_TEXTS["drone_acoustic"],
        "test_signal_supported": True,
    },
    {
        "id": "time_signal",
        "name": "Atomic Time Signals (CHU/DCF77/WWV)",
        "category": "Time & Frequency",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "CHU Canada 300-bd Bell 103 FSK (2025/2225 Hz) 10-byte BCD + DCF77 77.5 kHz AM pulse-width "
            "(100/200 ms) BCD + WWV/WWVH 100 Hz BCD subcarrier detector."
        ),
        "typical_bands": "CHU (3.330, 7.850, 14.670 MHz), DCF77 (77.5 kHz), WWV/WWVH (2.5, 5, 10, 15, 20 MHz)",
        "default_params": {"standard": "auto"},
        "default_test_text": DEFAULT_TEST_TEXTS["time_signal"],
        "test_signal_supported": True,
    },
    {
        "id": "wspr_ft8",
        "name": "WSPR / FT8 / JS8Call Sync & Tones",
        "category": "Weak-Signal Digital",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "FT8/JS8Call 8-FSK (6.25 Hz spacing) 2D Costas 7x7 array sync correlator `[3,1,4,0,6,5,2]` "
            "& WSPR 4-FSK (1.4648 Hz spacing) 162-bit sync detector with base frequency & SNR readout."
        ),
        "typical_bands": "FT8 (7.074, 14.074 MHz USB), JS8Call (7.078, 14.078 MHz), WSPR (7.0386, 14.0956 MHz)",
        "default_params": {"submode": "auto"},
        "default_test_text": DEFAULT_TEST_TEXTS["wspr_ft8"],
        "test_signal_supported": True,
    },
    {
        "id": "dtmf",
        "name": "DTMF Touch-Tone",
        "category": "Signaling",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "Exact 8-frequency Goertzel bank (697–1633 Hz) with 2nd-harmonic & Parseval energy-ratio "
            "talk-off rejection decoding 0-9, A-D, *, #."
        ),
        "typical_bands": "VHF/UHF Repeaters, Auto-Patch, Remote Telemetry & Linking Controllers",
        "default_params": {},
        "default_test_text": DEFAULT_TEST_TEXTS["dtmf"],
        "test_signal_supported": True,
    },
    {
        "id": "ctcss",
        "name": "CTCSS / PL Repeater Tone",
        "category": "Signaling",
        "tier": "builtin_dsp",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "Exact sub-audible Goertzel bank across all 50 standard EIA/TIA-603 PL tones "
            "(67.0–254.1 Hz) with voice rejection bandpass and SNR threshold."
        ),
        "typical_bands": "VHF/UHF Amateur, GMRS, Public Safety & Commercial FM Repeaters",
        "default_params": {"snr_threshold_db": 10.0},
        "default_test_text": DEFAULT_TEST_TEXTS["ctcss"],
        "test_signal_supported": True,
    },
    {
        "id": "voice_stt",
        "name": "Voice Speech-to-Text (Whisper)",
        "category": "Analog Voice",
        "tier": "voice_ai",
        "realtime_supported": True,
        "outputs_image": False,
        "description": (
            "Local offline faster-whisper (multilingual `small` int8 CPU, beam=3, 250–3600 Hz radio "
            "bandpass + AGC pre-conditioning, EiBi-assisted language hint, sticky language lock & "
            "mixed-script anti-hallucination filter) for live AM/SSB/FM radio voice transcription + translation."
        ),
        "typical_bands": "HF Shortwave Broadcast, HF/VHF Airband, Maritime VHF, Amateur SSB/FM",
        "default_params": {"language": "auto", "model": "small"},
        "default_test_text": None,
        "test_signal_supported": False,
    },
]

PROTOCOL_REFERENCE_MATRIX: list[dict[str, Any]] = [
    {
        "protocol": "CW / Morse (ITU-R M.1677)",
        "modulation": "OOK Narrowband (100–250 Hz)",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "LF/MF Beacons, HF Amateur (1.8–30 MHz)",
        "tool_or_note": "Decoded live inside Redeemed Intelligence (`decode_cw`).",
    },
    {
        "protocol": "RTTY / Baudot (ITA2)",
        "modulation": "2-FSK 45.45/50/75 baud (170/425/850 Hz)",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "HF Weather (DWD), Amateur, Diplomatic/Utility",
        "tool_or_note": "Decoded live inside Redeemed Intelligence (`decode_rtty`).",
    },
    {
        "protocol": "NAVTEX / SITOR-B (CCIR-476)",
        "modulation": "2-FSK 100 baud / 170 Hz + FEC",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "518 kHz, 490 kHz, 4209.5 kHz Maritime Safety",
        "tool_or_note": "Decoded live inside Redeemed Intelligence with constant-weight FEC (`decode_navtex`).",
    },
    {
        "protocol": "BPSK31 / PSK31",
        "modulation": "DBPSK 31.25 baud + Varicode",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "HF Amateur Digital (7.070 / 14.070 MHz USB)",
        "tool_or_note": "Decoded live inside Redeemed Intelligence (`decode_psk31`).",
    },
    {
        "protocol": "AFSK 1200 / APRS / AX.25",
        "modulation": "Bell 202 1200/2200 Hz + HDLC CRC-16",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "144.390 / 144.800 / 145.825 MHz VHF FM",
        "tool_or_note": "Decoded live inside Redeemed Intelligence (`decode_afsk1200`).",
    },
    {
        "protocol": "DTMF & CTCSS / PL Tones",
        "modulation": "Dual-Tone Q.23 / Sub-Audible 67–254.1 Hz",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "VHF/UHF Repeaters, Telemetry, Land Mobile",
        "tool_or_note": "Exact Goertzel banks live inside Redeemed Intelligence (`decode_dtmf`, `decode_ctcss`).",
    },
    {
        "protocol": "ALE (MIL-STD-188-141A / 2G)",
        "modulation": "8-FSK 125 baud (750–2500 Hz) + Golay(24,12) FEC",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "HF Government, Military, HFGCS & NGO Networks",
        "tool_or_note": "Decoded live inside Redeemed Intelligence (`decode_ale`: TO/TIS/TWAS callsigns + AMD text).",
    },
    {
        "protocol": "WEFAX / HF Weather Radiofax",
        "modulation": "120 LPM FM Subcarrier (1500–2300 Hz, 300/450 Hz tones)",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP (Image)",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "HF Maritime Weather Fax (3.8–17.1 MHz USB)",
        "tool_or_note": "Decoded live inside Redeemed Intelligence into grayscale PNG charts (`decode_wefax`).",
    },
    {
        "protocol": "SSTV (PD120 / PD180 / PD240 / PD90 / Martin / Scottie / Robot 36)",
        "modulation": "FM Subcarrier (1500–2300 Hz) + 1200 Hz Sync + VIS",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP (Image)",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "145.800 MHz ISS ARISS Downlink (PD120), 14.230 MHz HF SSTV",
        "tool_or_note": "Decoded live (progressive streaming + WAV upload) inside Redeemed Intelligence into full-color RGB PNGs (`decode_sstv`).",
    },
    {
        "protocol": "CHU / DCF77 / WWV Atomic Time Signals",
        "modulation": "300bd Bell 103 FSK / AM Pulse BCD / 100 Hz BCD",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "77.5 kHz DCF77, 3.33/7.85/14.67 MHz CHU, 2.5–20 MHz WWV",
        "tool_or_note": "Decoded live inside Redeemed Intelligence (`decode_time_signal`) with BCD parity verification.",
    },
    {
        "protocol": "FT8 / JS8Call / WSPR Weak-Signal",
        "modulation": "8-FSK 6.25 Hz Costas / 4-FSK 1.4648 Hz Sync",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In Sync & Tone Extractor",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "HF/VHF Weak-Signal Sub-Bands (7.074, 14.074, 14.0956 MHz USB)",
        "tool_or_note": (
            "Live Costas/WSPR sync detection, base Hz, SNR & symbol extraction inside Redeemed Intelligence (`decode_wspr_ft8`); "
            "full UTC-slotted LDPC/Fano payload decoding via WSJT-X."
        ),
    },
    {
        "protocol": "HFDL (ARINC 635)",
        "modulation": "M-PSK 300–1800 bps Aviation HF Data Link",
        "tier": "iq_external",
        "tier_label": "External Audio / IQ Decoder",
        "realtime_supported": False,
        "encrypted": False,
        "typical_bands": "HF Aeronautical Bands (3–22 MHz USB)",
        "tool_or_note": "Complex equalizer + Viterbi decoder — use `dumphfdl` or MultiPSK.",
    },
    {
        "protocol": "NOAA APT / LRPT Weather Satellites",
        "modulation": "AM 2400 Hz Subcarrier (4160 px/s, Sync A 1040 Hz / Sync B 832 Hz)",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP (Image)",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "137.100 / 137.620 / 137.9125 MHz VHF Weather Satellites",
        "tool_or_note": "Live AM 2400 Hz subcarrier decoder (`decode_noaa_apt`); works on wide-FM audio streams & uploaded satellite WAV recordings.",
    },
    {
        "protocol": "UAV / Drone Motor Acoustic Harmonics",
        "modulation": "Multi-Rotor Blade-Pass Harmonic Comb (75–520 Hz BPF + Motor Spread)",
        "tier": "builtin_dsp",
        "tier_label": "Live Built-In DSP (Counter-UAS)",
        "realtime_supported": True,
        "encrypted": False,
        "typical_bands": "50–4200 Hz Acoustic (Live Browser Mic, SDR Audio, WAV Recordings)",
        "tool_or_note": "Decoded live inside Redeemed Intelligence (`decode_drone_acoustic`) with 50/60 Hz AC mains hum & single-tone rejection.",
    },
    {
        "protocol": "ADS-B 1090ES",
        "modulation": "1 Mbps PPM Pulse Position Modulation (2 MHz IQ)",
        "tier": "iq_external",
        "tier_label": "Live via OSINT Feed / 2 MHz IQ",
        "realtime_supported": False,
        "encrypted": False,
        "typical_bands": "1090 MHz UHF Aeronautical Transponder",
        "tool_or_note": "Integrated live via Redeemed Intelligence Aviation OSINT feed (`/api/osint/aircraft`); local IQ uses `readsb`/`dump1090`.",
    },
    {
        "protocol": "STANAG 4285 / MIL-STD-188-110",
        "modulation": "8-PSK 2400 Hz Single-Tone HF Modem (600–2400 bps)",
        "tier": "encrypted_traffic_analysis",
        "tier_label": "Traffic Analysis / Commonly Encrypted",
        "realtime_supported": False,
        "encrypted": True,
        "typical_bands": "HF NATO / Allied Military Broadcasts (3–25 MHz)",
        "tool_or_note": (
            "Redeemed Intelligence Signal Classifier detects STANAG-like flat 2.4 kHz wideband spectrum honestly. "
            "Payload traffic is typically NATO KG-84 / AES encrypted and cannot be decrypted without authorized keys."
        ),
    },
    {
        "protocol": "DMR / P25 / TETRA",
        "modulation": "4-FSK / C4FM / π/4-DQPSK Trunked Digital Voice",
        "tier": "encrypted_traffic_analysis",
        "tier_label": "IQ/Discriminator + Often Encrypted",
        "realtime_supported": False,
        "encrypted": True,
        "typical_bands": "VHF/UHF/700–800 MHz Public Safety, Commercial & Government",
        "tool_or_note": (
            "Unencrypted talkgroups require raw FM discriminator/IQ + AMBE/ACELP vocoder (`DSD+`, `OP25`, `SDRTrunk`). "
            "AES-256 / TEA2 / RC4 encrypted talkgroups cannot be broken and are honestly flagged as encrypted."
        ),
    },
]


# ===========================================================================
# HTTP Endpoints
# ===========================================================================


@decoders_router.get("/decoders/modes")
async def api_decoder_modes() -> dict[str, Any]:
    """Return full interactive catalog of built-in DSP decoders + honest reference protocol matrix."""
    stt = get_stt_status()
    modes = []
    for item in BUILTIN_DECODER_MODES:
        entry = dict(item)
        if entry["id"] == "voice_stt":
            entry["available"] = stt["available"]
            entry["engine"] = stt["engine"]
            entry["status_note"] = stt["note"]
        else:
            entry["available"] = True
            entry["engine"] = "redeemed-dsp (numpy/scipy)"
        modes.append(entry)

    return {
        "total_builtin": len(modes),
        "voice_stt": stt,
        "builtin_decoders": modes,
        "protocol_matrix": PROTOCOL_REFERENCE_MATRIX,
    }


# EiBi shortwave schedule language codes -> Whisper ISO-639-1 language codes
EIBI_TO_WHISPER_LANG: dict[str, str] = {
    "M": "zh",   # Mandarin
    "C": "zh",   # Chinese
    "CA": "zh",  # Cantonese
    "CC": "zh",  # Chinese
    "CH": "zh",  # Chinese
    "MO": "mn",  # Mongolian
    "S": "es",   # Spanish
    "R": "ru",   # Russian
    "K": "ko",   # Korean
    "J": "ja",   # Japanese
    "A": "ar",   # Arabic
    "F": "fr",   # French
    "G": "de",   # German
    "P": "pt",   # Portuguese
    "I": "it",   # Italian
    "E": "en",   # English
    "HI": "hi",  # Hindi
    "UR": "ur",  # Urdu
    "TA": "ta",  # Tamil
    "BN": "bn",  # Bengali
    "VN": "vi",  # Vietnamese
    "TH": "th",  # Thai
    "IN": "id",  # Indonesian
    "FA": "fa",  # Persian / Farsi
    "PE": "fa",  # Persian
    "TU": "tr",  # Turkish
    "UK": "uk",  # Ukrainian
    "PL": "pl",  # Polish
    "HE": "he",  # Hebrew
    "ML": "ml",  # Malayalam
    "SW": "sw",  # Swahili
    "AM": "am",  # Amharic
    "SO": "so",  # Somali
    "RO": "ro",  # Romanian
    "BG": "bg",  # Bulgarian
    "GR": "el",  # Greek
    "DU": "nl",  # Dutch
    "CZ": "cs",  # Czech
    "HU": "hu",  # Hungarian
    "FI": "fi",  # Finnish
    "MY": "ms",  # Malay
    "BR": "my",  # Burmese
    "KH": "km",  # Khmer
    "NE": "ne",  # Nepali
    "PA": "ps",  # Pashto
    "TI": "bo",  # Tibetan
    "UZ": "uz",  # Uzbek
    "KA": "kk",  # Kazakh
    "AZ": "az",  # Azerbaijani
}

_EIBI_NON_SPEECH_CODES: frozenset[str] = frozenset({"CW", "TS", "TY", "FAX", "MX", "DG", "UT", "DRM", "VOL"})


def map_eibi_lang_code(eibi_code: str | None) -> str | None:
    """Map an EiBi schedule language code (e.g. 'M', 'MO', '-S') to a Whisper ISO-639-1 code."""
    if not eibi_code:
        return None
    cleaned = re.sub(r"[^A-Za-z]+", "", eibi_code.strip()).upper()
    if not cleaned or cleaned in _EIBI_NON_SPEECH_CODES:
        return None
    return EIBI_TO_WHISPER_LANG.get(cleaned)


async def resolve_eibi_language_hint(
    freq_hz: float | None,
    *,
    tolerance_khz: float = 2.0,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Query cached EiBi shortwave schedule for ON AIR broadcasts within +/- `tolerance_khz`.

    Returns `{lang, station, eibi_code, freq_khz, unanimous}` where `lang` is set ONLY when
    all matching ON AIR speech broadcasts agree on a single Whisper-supported language.
    """
    empty = {"lang": None, "station": None, "eibi_code": None, "freq_khz": None, "unanimous": False}
    if freq_hz is None or freq_hz < 100_000.0 or freq_hz > 31_000_000.0:
        return empty
    try:
        from backend.modules.rf.catalog import query_eibi

        res = await query_eibi(
            freq_khz=float(freq_hz) / 1000.0,
            tolerance_khz=tolerance_khz,
            on_air_only=True,
            limit=20,
            now_utc=now_utc,
        )
    except Exception as exc:
        logger.debug("EiBi language hint lookup skipped: %s", exc)
        return empty

    entries = res.get("entries") or []
    if not entries:
        return empty

    speech_entries: list[tuple[dict[str, Any], str]] = []
    for item in entries:
        mapped = map_eibi_lang_code(item.get("language"))
        if mapped:
            speech_entries.append((item, mapped))

    if not speech_entries:
        return empty

    unique_langs = {lang for _, lang in speech_entries}
    closest_item, closest_lang = speech_entries[0]
    if len(unique_langs) == 1:
        return {
            "lang": closest_lang,
            "station": str(closest_item.get("station") or "").strip() or None,
            "eibi_code": str(closest_item.get("language") or "").strip() or None,
            "freq_khz": closest_item.get("freq_khz"),
            "unanimous": True,
        }
    return {
        "lang": None,
        "station": str(closest_item.get("station") or "").strip() or None,
        "eibi_code": None,
        "freq_khz": closest_item.get("freq_khz"),
        "unanimous": False,
    }


def _resolve_effective_freq_hz(explicit_freq_hz: float | None) -> float | None:
    if explicit_freq_hz is not None and explicit_freq_hz > 0:
        return float(explicit_freq_hz)
    try:
        snap = telemetry.get_snapshot()
        pf = (snap.get("summary") or {}).get("primary_freq_hz")
        if isinstance(pf, (int, float)) and pf > 0:
            return float(pf)
    except Exception:
        pass
    return None


def _resolve_explicit_lang(params: dict[str, Any], source_lang: str) -> str:
    """Resolve user-requested language giving priority to explicit `params.language` then `source_lang`."""
    p_lang = str(params.get("language") or "").strip()
    if p_lang and p_lang.lower() != "auto":
        return p_lang
    s_lang = str(source_lang or "").strip()
    if s_lang and s_lang.lower() != "auto":
        return s_lang
    return "auto"


def _compact_telemetry_classification(cls: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(cls, dict):
        return None
    return {
        "family": cls.get("family") or cls.get("classification"),
        "occupied_bw_hz": cls.get("bw_20db_hz") or cls.get("bandwidth_hz"),
        "peak_tones_hz": cls.get("peak_tones_hz") or [],
        "fsk_shift_hz": cls.get("fsk_shift_hz"),
        "snr_db": cls.get("snr_db"),
    }


def _compact_telemetry_meta(meta: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(meta, dict):
        return None
    # Keep concise scalar telemetry metrics without large blobs
    return {
        k: v
        for k, v in meta.items()
        if k not in ("image_b64", "audio_b64", "packets", "words", "top_candidates", "events")
    }


def _dedupe_transcript_overlap(prev_text: str, new_text: str, max_words: int = 8) -> str:
    """Strip overlapping boundary words between consecutive 1.0s-overlapped live STT chunks."""
    cur = new_text.strip()
    prev = prev_text.strip()
    if not cur or not prev:
        return cur
    import re

    def _norm_w(w: str) -> str:
        return re.sub(r"[^\w]+", "", w.lower())

    prev_words = prev.split()
    cur_words = cur.split()
    prev_norm = [_norm_w(w) for w in prev_words]
    cur_norm = [_norm_w(w) for w in cur_words]

    max_k = min(max_words, len(prev_norm), len(cur_norm))
    best_k = 0
    for k in range(max_k, 0, -1):
        if prev_norm[-k:] == cur_norm[:k] and any(prev_norm[-k:]):
            best_k = k
            break
    if best_k > 0:
        return " ".join(cur_words[best_k:]).strip()
    return cur


@decoders_router.post("/decoders/decode")
async def api_decode_audio(payload: DecodeRequest) -> dict[str, Any]:
    """Decode base64 int16 PCM (or WAV) audio using real DSP demodulators + optional translation."""
    pcm, sr = _decode_audio_b64(payload.audio_b64, payload.sample_rate)
    mode = (payload.mode or "auto").strip().lower()
    if mode == "stt":
        mode = "voice_stt"
    tr_provider = payload.provider or payload.translate_provider or "auto"

    image_b64: str | None = None
    image_mime: str | None = None
    image_width: int | None = None
    image_height: int | None = None

    async def _run_voice_decode(cls_info: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        explicit_lang = _resolve_explicit_lang(payload.params, payload.source_lang)
        eibi_hint = {"lang": None, "station": None, "eibi_code": None, "freq_khz": None, "unanimous": False}
        if explicit_lang == "auto":
            eff_freq = _resolve_effective_freq_hz(payload.freq_hz or payload.params.get("freq_hz"))
            eibi_hint = await resolve_eibi_language_hint(eff_freq)
        stt_lang = explicit_lang if explicit_lang != "auto" else (eibi_hint["lang"] or "auto")
        stt_model = str(payload.params.get("model") or "").strip() or None
        stt_task = (
            "translate"
            if (
                payload.auto_translate
                and payload.target_lang.lower() == "en"
                and payload.params.get("whisper_native_translate")
            )
            else "transcribe"
        )
        stt_res = await transcribe_audio(
            pcm,
            sample_rate=sr,
            language=stt_lang,
            task=stt_task,
            model=stt_model,
        )
        if eibi_hint.get("station"):
            stt_res["eibi_station"] = eibi_hint["station"]
        if eibi_hint.get("lang"):
            stt_res["eibi_lang_hint"] = eibi_hint["lang"]
        return "voice_stt", stt_res.get("text", ""), stt_res

    if mode == "voice_stt":
        classification = await asyncio.to_thread(classify_signal, pcm, sr)
        resolved_mode, decoded_text, metadata = await _run_voice_decode(classification)
    else:
        try:
            res = await asyncio.to_thread(decode_audio, pcm, sr, mode, payload.params)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        resolved_mode = res["mode"]
        decoded_text = res["decoded_text"]
        metadata = res["metadata"]
        classification = res["classification"]
        image_b64 = res.get("image_b64")
        image_mime = res.get("image_mime")
        image_width = res.get("image_width")
        image_height = res.get("image_height")

        # AUTO mode: dispatch AM / SSB Voice cleanly to voice_stt!
        if (
            mode == "auto"
            and resolved_mode == "classify"
            and classification.get("recommended_mode") == "voice_stt"
            and pcm.size >= int(sr * 0.8)
        ):
            resolved_mode, decoded_text, metadata = await _run_voice_decode(classification)

    translated_text: str | None = None
    detected_lang: str | None = metadata.get("detected_language") if isinstance(metadata, dict) else None
    translation_provider: str | None = None
    translation_cached = False

    if (
        payload.auto_translate
        and decoded_text.strip()
        and resolved_mode not in ("classify", "ctcss", "dtmf", "wefax", "sstv", "noaa_apt", "drone_acoustic", "time_signal", "wspr_ft8")
    ):
        tr_src = detected_lang or _resolve_explicit_lang(payload.params, payload.source_lang)
        # Skip redundant web translate if detected language already matches target_lang
        tgt_base = payload.target_lang.strip().lower().split("-")[0]
        src_base = (tr_src or "auto").strip().lower().split("-")[0]
        if src_base != "auto" and src_base == tgt_base:
            translated_text = None
        else:
            try:
                tr = await translate_text(
                    decoded_text,
                    source_lang=tr_src or "auto",
                    target_lang=payload.target_lang,
                    provider=tr_provider,
                )
                translated_text = tr["translated_text"]
                detected_lang = detected_lang or tr["detected_lang"]
                translation_provider = tr["provider"]
                translation_cached = bool(tr["cached"])
            except Exception as exc:
                logger.warning("Auto-translation failed after decode: %s", exc)
                metadata = {**metadata, "translation_error": str(exc)}

    try:
        telemetry.record_decoder_event(
            "http-decode",
            mode=resolved_mode,
            source_lang=payload.source_lang,
            target_lang=payload.target_lang,
            auto_translate=payload.auto_translate,
            classification=_compact_telemetry_classification(classification),
            decoded_text=decoded_text,
            translated_text=translated_text,
            detected_lang=detected_lang,
            metadata=_compact_telemetry_meta(metadata),
        )
        telemetry.remove_decoder("http-decode")
    except Exception:
        pass

    return {
        "mode": resolved_mode,
        "requested_mode": mode,
        "sample_rate": sr,
        "duration_s": round(pcm.size / float(sr), 3),
        "decoded_text": decoded_text,
        "translated_text": translated_text,
        "detected_lang": detected_lang,
        "translation_provider": translation_provider,
        "translation_cached": translation_cached,
        "image_b64": image_b64,
        "image_mime": image_mime,
        "image_width": image_width,
        "image_height": image_height,
        "metadata": metadata,
        "classification": classification,
    }


@decoders_router.post("/decoders/decode-file")
async def api_decode_file(
    file: UploadFile = File(...),
    mode: str = Form("sstv"),
    params_json: str | None = Form(None),
) -> dict[str, Any]:
    """Decode an uploaded satellite/radio WAV file (8/16/24/32-bit PCM or float, mono/stereo) into PNG or text."""
    max_bytes = 64 * 1024 * 1024  # 64 MB cap (handles full 5-min 48 kHz satellite passes)
    raw = await file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Uploaded WAV file exceeds 64 MB limit.",
        )

    params: dict[str, Any] = {}
    if params_json and params_json.strip():
        try:
            parsed = json.loads(params_json)
            if not isinstance(parsed, dict):
                raise ValueError("params_json must decode to a JSON object")
            params = parsed
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid params_json: {exc}",
            ) from exc

    pcm_f32, sr = await asyncio.to_thread(_decode_wav_bytes_to_float32, raw)
    req_mode = (mode or "sstv").strip().lower()
    if req_mode == "stt":
        req_mode = "voice_stt"

    image_b64: str | None = None
    image_mime: str | None = None
    image_width: int | None = None
    image_height: int | None = None

    if req_mode == "voice_stt":
        pcm_i16 = np.clip(np.round(pcm_f32 * 32767.0), -32767, 32767).astype("<i2")
        classification = await asyncio.to_thread(classify_signal, pcm_i16[: min(pcm_i16.size, sr * 4)], sr)
        stt_res = await transcribe_audio(
            pcm_i16,
            sample_rate=sr,
            language=str(params.get("language") or "auto"),
            model=(str(params.get("model") or "").strip() or None),
        )
        resolved_mode = "voice_stt"
        decoded_text = stt_res.get("text") or ""
        metadata: dict[str, Any] = stt_res
    else:
        try:
            res = await asyncio.to_thread(decode_audio, pcm_f32, sr, req_mode, params)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        resolved_mode = res["mode"]
        decoded_text = res["decoded_text"]
        metadata = res["metadata"]
        classification = res["classification"]
        image_b64 = res.get("image_b64")
        image_mime = res.get("image_mime")
        image_width = res.get("image_width")
        image_height = res.get("image_height")

    return {
        "mode": resolved_mode,
        "requested_mode": req_mode,
        "filename": file.filename or "upload.wav",
        "sample_rate": sr,
        "duration_s": round(pcm_f32.size / float(sr), 3),
        "decoded_text": decoded_text,
        "image_b64": image_b64,
        "image_mime": image_mime,
        "image_width": image_width,
        "image_height": image_height,
        "metadata": metadata,
        "classification": classification,
    }


@decoders_router.post("/decoders/test-signal")
async def api_test_signal(payload: TestSignalRequest) -> dict[str, Any]:
    """Synthesize a real modulated PCM test waveform, demodulate it live, and return proof + audio/image."""
    mode = (payload.mode or "cw").strip().lower()
    try:
        encoded_text, pcm = await asyncio.to_thread(
            generate_test_signal,
            mode,
            payload.text,
            payload.sample_rate,
            payload.params,
            payload.snr_db,
        )
        res = await asyncio.to_thread(decode_audio, pcm, payload.sample_rate, mode, payload.params)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    decoded_text = res["decoded_text"]
    meta = res["metadata"]
    if res["mode"] == "ctcss":
        expected_hz = float(payload.params.get("tone_hz") or (payload.text or "100.0"))
        exact_match = (
            bool(meta.get("detected"))
            and meta.get("tone_hz") is not None
            and abs(float(meta["tone_hz"]) - expected_hz) < 0.2
        )
    elif res["mode"] == "wefax":
        exact_match = bool(res.get("image_b64")) and bool(meta.get("phasing_locked")) and int(meta.get("line_count") or 0) >= 16
    elif res["mode"] == "sstv":
        exact_match = bool(res.get("image_b64")) and bool(meta.get("vis_parity_ok")) and int(meta.get("height") or 0) >= 12
    elif res["mode"] == "noaa_apt":
        exact_match = bool(res.get("image_b64")) and bool(meta.get("sync_a_locked")) and int(meta.get("height") or 0) >= 12
    elif res["mode"] == "drone_acoustic":
        exact_match = (
            bool(meta.get("detected"))
            and meta.get("alert_level") == "DETECTED"
            and int(meta.get("harmonics_count") or 0) >= 4
        )
    elif res["mode"] == "time_signal":
        exact_match = bool(meta.get("detected"))
    elif res["mode"] == "wspr_ft8":
        exact_match = bool(meta.get("detected"))
    else:
        exact_match = decoded_text.strip() == encoded_text.strip()

    audio_b64 = base64.b64encode(pcm.astype("<i2").tobytes()).decode("ascii")
    return {
        "mode": res["mode"],
        "encoded_text": encoded_text,
        "decoded_text": decoded_text,
        "exact_match": exact_match,
        "sample_rate": payload.sample_rate,
        "duration_s": round(pcm.size / float(payload.sample_rate), 3),
        "image_b64": res.get("image_b64"),
        "image_mime": res.get("image_mime"),
        "image_width": res.get("image_width"),
        "image_height": res.get("image_height"),
        "metadata": meta,
        "classification": res["classification"],
        "audio_b64": audio_b64,
    }


@decoders_router.post("/translate")
async def api_translate(payload: TranslateRequest) -> dict[str, Any]:
    """Translate text into `target_lang` via real zero-key web cascade or local Ollama."""
    try:
        return await translate_text(
            payload.text,
            source_lang=payload.source_lang,
            target_lang=payload.target_lang,
            provider=payload.provider,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Translation failed: {exc}",
        ) from exc


@decoders_router.post("/translate/batch")
async def api_translate_batch(payload: TranslateBatchRequest) -> dict[str, Any]:
    """Translate multiple foreign OSINT or radio text snippets concurrently."""
    try:
        return await translate_batch(
            payload.texts,
            source_lang=payload.source_lang,
            target_lang=payload.target_lang,
            provider=payload.provider,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Batch translation failed: {exc}",
        ) from exc


@decoders_router.get("/translate/languages")
async def api_translate_languages() -> dict[str, Any]:
    """List all 55+ supported translation languages and live provider status (incl. Ollama)."""
    return await get_languages_catalog()


# ===========================================================================
# Stateful Continuous Live Audio Decoder + Auto-Translator WebSocket
# ===========================================================================


@decoders_ws_router.websocket("/ws/decoders/live")
async def ws_live_decoder(websocket: WebSocket) -> None:
    """Stateful live audio decoder + optional auto-translator WebSocket.

    Client -> Server:
      - JSON `{"type":"config","mode":"cw|rtty|navtex|psk31|afsk1200|dtmf|ctcss|auto|classify|voice_stt",
               "sample_rate":12000,"params":{},"auto_translate":false,"target_lang":"en",
               "source_lang":"auto","translate_provider":"auto","binary_format":"pcm16|ri_audio"}`
      - JSON `{"type":"audio","audio_b64":"...","sample_rate":12000}`
      - JSON `{"type":"flush"}` | `{"type":"reset"}`
      - Binary frames: raw `<i2` int16 PCM bytes (or 12-byte Redeemed Intelligence 0x02 audio frame if `binary_format="ri_audio"`).

    Server -> Client:
      - JSON `{"type":"status","state":"ready|configured|reset","mode":...,"sample_rate":...}`
      - JSON `{"type":"decode","mode":...,"delta_text":...,"full_text":...,"translated_text":...,
               "detected_lang":...,"metadata":...,"classification":...}`
    """
    await websocket.accept()
    session_id = f"dec-{uuid.uuid4().hex[:8]}"
    session = StreamingDecoderSession(mode="cw", sample_rate=12000)
    auto_translate = False
    target_lang = "en"
    source_lang = "auto"
    translate_provider = "auto"
    binary_format = "pcm16"
    ws_freq_hz: float | None = None
    stt_buf: list[np.ndarray] = []
    stt_samples = 0
    stt_full_text = ""
    sticky_lang: str | None = None
    sticky_empty_streak = 0
    voice_window_s = 5.5
    voice_overlap_s = 1.0
    auto_voice_window_s = 5.0
    voice_cap_s = 6.5

    send_lock = asyncio.Lock()
    ws_closed = False
    epoch = 0
    stt_task: asyncio.Task[None] | None = None
    background_tasks: set[asyncio.Task[None]] = set()
    pending_flush = False
    # AUTO voice hysteresis state (prevents brief voice-pause hum from falsely flipping into PSK31/CW)
    last_voice_mono: float = 0.0
    auto_nonvoice_streak: int = 0
    cached_eibi_freq: float | None = None
    cached_eibi_hint: dict[str, Any] = {"lang": None, "station": None, "eibi_code": None, "freq_khz": None, "unanimous": False}

    async def _get_cached_eibi_hint(eff_freq: float | None) -> dict[str, Any]:
        nonlocal cached_eibi_freq, cached_eibi_hint
        if eff_freq is None:
            return {"lang": None, "station": None, "eibi_code": None, "freq_khz": None, "unanimous": False}
        if cached_eibi_freq is not None and abs(cached_eibi_freq - eff_freq) < 250.0:
            return cached_eibi_hint
        hint = await resolve_eibi_language_hint(eff_freq)
        cached_eibi_freq = eff_freq
        cached_eibi_hint = hint
        return hint

    def _is_confident_auto_digital(mode_name: str, delta: str, meta: dict[str, Any], cls: dict[str, Any]) -> bool:
        """Require genuine digital signal confidence before breaking out of an active AUTO voice lock."""
        if mode_name == "afsk1200":
            return int(meta.get("crc_valid_count") or 0) >= 1
        if mode_name == "psk31":
            carrier = float(meta.get("carrier_hz") or cls.get("peak_tone_hz") or 0.0)
            phase_snr = float(meta.get("phase_snr_db") or 0.0)
            return carrier >= 500.0 and phase_snr >= 8.0 and len(delta.strip()) >= 2
        if mode_name == "cw":
            return float(meta.get("snr_db") or 0.0) >= 12.0 and int(meta.get("elements") or 0) >= 4 and len(delta.strip()) >= 2
        if mode_name in ("rtty", "navtex"):
            return float(meta.get("snr_db") or 0.0) >= 12.0 and (
                len(delta.strip()) >= 3 or bool(meta.get("likely_encrypted_or_sync"))
            )
        if mode_name == "dtmf":
            return int(meta.get("count") or 0) >= 2
        if mode_name == "ctcss":
            return bool(meta.get("detected")) and float(meta.get("snr_db") or 0.0) >= 14.0
        return False

    async def _safe_send(payload: dict[str, Any]) -> bool:
        nonlocal ws_closed
        async with send_lock:
            if ws_closed:
                return False
            try:
                await websocket.send_json(payload)
                return True
            except (WebSocketDisconnect, RuntimeError):
                ws_closed = True
                return False

    telemetry.record_decoder_event(
        session_id,
        mode=session.mode,
        source_lang=source_lang,
        target_lang=target_lang,
        auto_translate=auto_translate,
    )

    await _safe_send(
        {
            "type": "status",
            "state": "ready",
            "mode": session.mode,
            "sample_rate": session.sample_rate,
            "auto_translate": auto_translate,
            "target_lang": target_lang,
            "source_lang": source_lang,
        }
    )

    async def _maybe_translate(
        text: str,
        detected_hint: str | None = None,
        *,
        cfg_auto_translate: bool | None = None,
        cfg_source_lang: str | None = None,
        cfg_target_lang: str | None = None,
        cfg_provider: str | None = None,
        cfg_params: dict[str, Any] | None = None,
    ) -> tuple[str | None, str | None, str | None]:
        use_auto = auto_translate if cfg_auto_translate is None else cfg_auto_translate
        if not use_auto or not text.strip():
            return None, detected_hint, None
        use_src = source_lang if cfg_source_lang is None else cfg_source_lang
        use_tgt = target_lang if cfg_target_lang is None else cfg_target_lang
        use_prov = translate_provider if cfg_provider is None else cfg_provider
        use_params = session.params if cfg_params is None else cfg_params

        effective_src = detected_hint or _resolve_explicit_lang(use_params, use_src)
        tgt_base = use_tgt.strip().lower().split("-")[0]
        src_base = (effective_src or "auto").strip().lower().split("-")[0]
        if src_base != "auto" and src_base == tgt_base:
            return None, detected_hint or effective_src, None
        try:
            tr = await translate_text(
                text,
                source_lang=effective_src or "auto",
                target_lang=use_tgt,
                provider=use_prov,
            )
            return tr["translated_text"], (detected_hint or tr["detected_lang"]), tr["provider"]
        except Exception as exc:
            logger.debug("Live WS translation error: %s", exc)
            return None, detected_hint, None

    def _trim_voice_buffer(cap_s: float = voice_cap_s) -> None:
        nonlocal stt_buf, stt_samples
        cap_samples = int(round(session.sample_rate * cap_s))
        if stt_samples > cap_samples and stt_buf:
            joined_trim = np.concatenate(stt_buf)[-cap_samples:]
            stt_buf = [joined_trim]
            stt_samples = int(joined_trim.size)

    def _retain_voice_tail(joined: np.ndarray, force: bool) -> None:
        nonlocal stt_buf, stt_samples
        if force:
            stt_buf = []
            stt_samples = 0
            return
        overlap_n = int(round(session.sample_rate * voice_overlap_s))
        if overlap_n > 0 and joined.size > overlap_n:
            tail = joined[-overlap_n:].copy()
            stt_buf = [tail]
            stt_samples = int(tail.size)
        else:
            stt_buf = []
            stt_samples = 0

    def _cancel_active_stt() -> None:
        nonlocal stt_task, pending_flush
        pending_flush = False
        old_task = stt_task
        stt_task = None
        if old_task is not None and not old_task.done():
            old_task.cancel()

    async def _run_stt_job(
        job_epoch: int,
        joined: np.ndarray,
        requested_mode: str,
        snap_sr: int,
        snap_params: dict[str, Any],
        snap_source_lang: str,
        snap_target_lang: str,
        snap_auto_translate: bool,
        snap_tr_provider: str,
        snap_freq_hz: float | None,
        classification: dict[str, Any] | None = None,
    ) -> None:
        nonlocal stt_full_text, sticky_lang, sticky_empty_streak, stt_task, pending_flush
        try:
            explicit_lang = _resolve_explicit_lang(snap_params, snap_source_lang)
            eibi_hint = {"lang": None, "station": None, "eibi_code": None, "freq_khz": None, "unanimous": False}
            if explicit_lang == "auto":
                eff_freq = _resolve_effective_freq_hz(snap_freq_hz)
                eibi_hint = await resolve_eibi_language_hint(eff_freq)
                if job_epoch != epoch or ws_closed:
                    return

            if explicit_lang != "auto":
                effective_lang = explicit_lang
            elif eibi_hint.get("lang"):
                effective_lang = str(eibi_hint["lang"])
            elif sticky_lang:
                effective_lang = sticky_lang
            else:
                effective_lang = "auto"

            stt_model = str(snap_params.get("model") or "").strip() or None
            stt_task_mode = (
                "translate"
                if (
                    snap_auto_translate
                    and snap_target_lang.lower() == "en"
                    and snap_params.get("whisper_native_translate")
                )
                else "transcribe"
            )

            stt_res = await transcribe_audio(
                joined,
                sample_rate=snap_sr,
                language=effective_lang,
                task=stt_task_mode,
                model=stt_model,
            )
            if job_epoch != epoch or ws_closed:
                return

            cls_out = classification or await asyncio.to_thread(classify_signal, joined, snap_sr)
            if job_epoch != epoch or ws_closed:
                return

            raw_delta = str(stt_res.get("text") or "").strip()
            det_lang = stt_res.get("detected_language")
            lang_prob = stt_res.get("language_probability")

            # Update sticky language lock when user left language on "auto" and no EiBi override active
            if explicit_lang == "auto" and not eibi_hint.get("lang"):
                if raw_delta and det_lang and isinstance(lang_prob, (int, float)) and lang_prob >= 0.75:
                    sticky_lang = str(det_lang)
                    sticky_empty_streak = 0
                elif not raw_delta:
                    sticky_empty_streak += 1
                    if sticky_empty_streak >= 3:
                        sticky_lang = None
                        sticky_empty_streak = 0
            elif explicit_lang != "auto":
                sticky_lang = None

            # Deduplicate 1.0s tail overlap at word boundaries cleanly
            delta = _dedupe_transcript_overlap(stt_full_text, raw_delta) if raw_delta else ""
            if delta:
                stt_full_text = f"{stt_full_text} {delta}".strip() if stt_full_text else delta

            tr_text, final_det_lang, tr_prov = await _maybe_translate(
                delta,
                detected_hint=det_lang,
                cfg_auto_translate=snap_auto_translate,
                cfg_source_lang=snap_source_lang,
                cfg_target_lang=snap_target_lang,
                cfg_provider=snap_tr_provider,
                cfg_params=snap_params,
            )
            if job_epoch != epoch or ws_closed:
                return

            meta_out = {
                **stt_res,
                "sticky_language": sticky_lang,
                "requested_language": explicit_lang,
                "eibi_station": eibi_hint.get("station"),
                "eibi_lang_hint": eibi_hint.get("lang"),
                "epoch": job_epoch,
            }
            telemetry.record_decoder_event(
                session_id,
                mode="voice_stt",
                source_lang=snap_source_lang,
                target_lang=snap_target_lang,
                auto_translate=snap_auto_translate,
                classification=_compact_telemetry_classification(cls_out),
                decoded_text=delta,
                translated_text=tr_text,
                detected_lang=final_det_lang or det_lang,
                metadata=_compact_telemetry_meta(meta_out),
            )
            await _safe_send(
                {
                    "type": "decode",
                    "mode": "voice_stt",
                    "requested_mode": requested_mode,
                    "decoded_text": delta,
                    "delta_text": delta,
                    "window_text": raw_delta,
                    "full_text": stt_full_text,
                    "translated_text": tr_text,
                    "detected_lang": final_det_lang or det_lang,
                    "translation_provider": tr_prov,
                    "image_b64": None,
                    "image_mime": None,
                    "image_width": None,
                    "image_height": None,
                    "metadata": meta_out,
                    "classification": cls_out,
                }
            )
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Background live STT job failed: %s", exc)
        finally:
            cur = asyncio.current_task()
            if stt_task is cur:
                stt_task = None
            if (
                pending_flush
                and not ws_closed
                and job_epoch == epoch
                and stt_samples >= int(round(session.sample_rate * 0.8))
            ):
                pending_flush = False
                rem = np.concatenate(stt_buf)
                _retain_voice_tail(rem, force=True)
                await _launch_stt_job(rem, requested_mode=session.mode, classification=None, force=True)

    async def _launch_stt_job(
        joined: np.ndarray,
        requested_mode: str,
        classification: dict[str, Any] | None = None,
        force: bool = False,
    ) -> None:
        nonlocal stt_task, pending_flush
        if stt_task is not None and not stt_task.done():
            # Inference already running — never block receive() or queue stale backlog!
            if force:
                pending_flush = True
            return

        job_epoch = epoch
        snap_sr = session.sample_rate
        snap_params = dict(session.params)
        snap_src = source_lang
        snap_tgt = target_lang
        snap_auto_tr = auto_translate
        snap_tr_prov = translate_provider
        snap_freq = ws_freq_hz
        model_hint = str(snap_params.get("model") or "").strip() or None

        await _safe_send(
            {
                "type": "status",
                "state": "transcribing",
                "mode": "voice_stt",
                "requested_mode": requested_mode,
                "model": model_hint or get_stt_status().get("model"),
                "epoch": job_epoch,
            }
        )
        task = asyncio.create_task(
            _run_stt_job(
                job_epoch=job_epoch,
                joined=joined,
                requested_mode=requested_mode,
                snap_sr=snap_sr,
                snap_params=snap_params,
                snap_source_lang=snap_src,
                snap_target_lang=snap_tgt,
                snap_auto_translate=snap_auto_tr,
                snap_tr_provider=snap_tr_prov,
                snap_freq_hz=snap_freq,
                classification=classification,
            )
        )
        stt_task = task
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)

    async def _process_pcm(chunk_bytes: bytes, force: bool = False) -> None:
        nonlocal stt_buf, stt_samples, last_voice_mono, auto_nonvoice_streak
        n_b = len(chunk_bytes) - (len(chunk_bytes) % 2)
        chunk_arr = np.frombuffer(chunk_bytes[:n_b], dtype="<i2").copy() if n_b > 0 else np.empty(0, dtype="<i2")

        if session.mode == "voice_stt":
            if chunk_arr.size > 0:
                stt_buf.append(chunk_arr)
                stt_samples += int(chunk_arr.size)
                _trim_voice_buffer(voice_cap_s)
            min_samples = int(round(session.sample_rate * (0.8 if force else voice_window_s)))
            if stt_samples < min_samples:
                return
            if stt_task is not None and not stt_task.done():
                # Keep trimming rolling buffer to freshest 6.5s while current Whisper job finishes!
                if force:
                    await _launch_stt_job(np.empty(0, dtype="<i2"), requested_mode="voice_stt", force=True)
                return
            joined = np.concatenate(stt_buf)
            # Snapshot freshest 5.5s window when over window size
            win_n = int(round(session.sample_rate * voice_window_s))
            if not force and joined.size > win_n:
                joined = joined[-win_n:]
            _retain_voice_tail(joined, force=force)
            await _launch_stt_job(joined, requested_mode="voice_stt", classification=None, force=force)
            return

        # In AUTO mode, also maintain a capped 6.5s voice PCM rolling buffer in parallel!
        if session.mode == "auto" and chunk_arr.size > 0:
            stt_buf.append(chunk_arr)
            stt_samples += int(chunk_arr.size)
            _trim_voice_buffer(voice_cap_s)

        cur_epoch = epoch
        update = await asyncio.to_thread(session.feed, chunk_bytes, force)
        if update is None or cur_epoch != epoch or ws_closed:
            return

        cls_info = update.get("classification") or {}
        if (
            session.mode == "auto"
            and update.get("mode") == "classify"
            and cls_info.get("recommended_mode") == "voice_stt"
        ):
            last_voice_mono = time.monotonic()
            auto_nonvoice_streak = 0
            min_auto_voice = int(round(session.sample_rate * (0.8 if force else auto_voice_window_s)))
            if stt_samples >= min_auto_voice:
                if stt_task is not None and not stt_task.done():
                    if force:
                        await _launch_stt_job(np.empty(0, dtype="<i2"), requested_mode="auto", force=True)
                    return
                joined = np.concatenate(stt_buf)
                win_n = int(round(session.sample_rate * voice_window_s))
                if not force and joined.size > win_n:
                    joined = joined[-win_n:]
                _retain_voice_tail(joined, force=force)
                await _launch_stt_job(joined, requested_mode="auto", classification=cls_info, force=force)
            else:
                telemetry.record_decoder_event(
                    session_id,
                    mode=session.mode,
                    source_lang=source_lang,
                    target_lang=target_lang,
                    auto_translate=auto_translate,
                    classification=_compact_telemetry_classification(cls_info),
                    detected_lang=sticky_lang,
                )
                # Emit classification telemetry while voice buffer fills, without fake transcript noise
                await _safe_send(
                    {
                        "type": "decode",
                        **update,
                        "decoded_text": "",
                        "delta_text": "",
                        "translated_text": None,
                        "detected_lang": sticky_lang,
                        "translation_provider": None,
                    }
                )
            return

        # AUTO voice hysteresis & low-freq hum PSK31 guard:
        # Never flip a live AM/SSB voice broadcast into PSK31/CW garbage during a brief speech pause!
        if session.mode == "auto" and update.get("mode") not in ("classify", "voice_stt"):
            upd_mode = str(update.get("mode") or "")
            upd_meta = update.get("metadata") or {}
            eff_freq = _resolve_effective_freq_hz(ws_freq_hz)
            eibi_h = await _get_cached_eibi_hint(eff_freq)
            if cur_epoch != epoch or ws_closed:
                return
            eibi_speech_active = bool(eibi_h.get("lang"))
            in_voice_lock = eibi_speech_active or (
                last_voice_mono > 0.0 and (time.monotonic() - last_voice_mono) <= 20.0
            )
            occ_bw = float(cls_info.get("bw_20db_hz") or cls_info.get("bandwidth_hz") or 0.0)
            peak_hz = float(cls_info.get("peak_tone_hz") or 0.0)
            carrier_hz = float(upd_meta.get("carrier_hz") or peak_hz)

            # Never emit PSK31 garbage on low-frequency broadcast/AC hum (<500 Hz, narrow <150 Hz BW)
            if upd_mode == "psk31" and (
                (occ_bw < 150.0 and min(carrier_hz, peak_hz) < 500.0)
                or (in_voice_lock and min(carrier_hz, peak_hz) < 500.0)
            ):
                auto_nonvoice_streak = 0
                return

            if in_voice_lock:
                confident = _is_confident_auto_digital(upd_mode, str(update.get("delta_text") or ""), upd_meta, cls_info)
                if confident:
                    auto_nonvoice_streak += 1
                else:
                    auto_nonvoice_streak = 0
                if auto_nonvoice_streak < 3:
                    # Stay in voice mode across brief pauses without wiping rolling voice buffer or emitting garbage!
                    return
                # 3 consecutive high-confidence digital frames -> genuinely switched to digital signal!
                last_voice_mono = 0.0
                auto_nonvoice_streak = 0

            # Confirmed non-voice digital mode in AUTO -> clear stale voice buffer
            stt_buf = []
            stt_samples = 0

        delta = update.get("delta_text", "")
        tr_text = None
        det_lang = None
        tr_prov = None
        if delta and update.get("mode") not in ("classify", "ctcss", "dtmf", "wefax", "sstv", "noaa_apt", "drone_acoustic", "time_signal", "wspr_ft8"):
            tr_text, det_lang, tr_prov = await _maybe_translate(delta)
            if cur_epoch != epoch or ws_closed:
                return

        telemetry.record_decoder_event(
            session_id,
            mode=update.get("mode") or session.mode,
            source_lang=source_lang,
            target_lang=target_lang,
            auto_translate=auto_translate,
            classification=_compact_telemetry_classification(cls_info),
            decoded_text=delta,
            translated_text=tr_text,
            detected_lang=det_lang,
            metadata=_compact_telemetry_meta(update.get("metadata")),
        )
        await _safe_send(
            {
                "type": "decode",
                **update,
                "decoded_text": (
                    delta
                    or (
                        update.get("window_text", "")
                        if update.get("mode") in ("classify", "ctcss", "wefax", "sstv", "noaa_apt", "drone_acoustic", "time_signal", "wspr_ft8")
                        else ""
                    )
                ),
                "translated_text": tr_text,
                "detected_lang": det_lang,
                "translation_provider": tr_prov,
            }
        )

    try:
        while True:
            event = await websocket.receive()
            if event.get("type") == "websocket.disconnect":
                break

            if event.get("bytes") is not None:
                raw: bytes = event["bytes"]
                if binary_format == "ri_audio" and len(raw) >= 12 and raw[0] == 2:
                    _, _, sr_hdr, _, _ = struct.unpack("<BBHfI", raw[:12])
                    if sr_hdr >= 4000 and sr_hdr != session.sample_rate:
                        session.reconfigure(sample_rate=int(sr_hdr))
                    raw = raw[12:]
                await _process_pcm(raw, force=False)
                continue

            text_frame = event.get("text")
            if text_frame is None:
                continue

            try:
                msg = json.loads(text_frame)
            except json.JSONDecodeError:
                await _safe_send({"type": "error", "message": "Invalid JSON control frame"})
                continue

            mtype = str(msg.get("type") or msg.get("cmd") or "").strip().lower()
            if mtype == "config":
                epoch += 1
                _cancel_active_stt()
                new_mode = msg.get("mode")
                if isinstance(new_mode, str) and new_mode.strip().lower() == "stt":
                    new_mode = "voice_stt"
                new_sr = msg.get("sample_rate")
                new_params = msg.get("params")
                if "auto_translate" in msg:
                    auto_translate = bool(msg["auto_translate"])
                if msg.get("target_lang"):
                    target_lang = str(msg["target_lang"])
                if msg.get("source_lang"):
                    source_lang = str(msg["source_lang"])
                if msg.get("translate_provider") or msg.get("provider"):
                    translate_provider = str(msg.get("translate_provider") or msg.get("provider"))
                if msg.get("binary_format") in ("pcm16", "ri_audio"):
                    binary_format = str(msg["binary_format"])
                if msg.get("freq_hz") is not None:
                    try:
                        val_f = float(msg["freq_hz"])
                        ws_freq_hz = val_f if val_f > 0 else None
                    except (TypeError, ValueError):
                        pass
                if "emit_interval_seconds" in msg:
                    session.emit_interval_seconds = max(0.2, min(5.0, float(msg["emit_interval_seconds"])))
                session.reconfigure(
                    mode=str(new_mode) if new_mode is not None else None,
                    sample_rate=int(new_sr) if new_sr is not None else None,
                    params=new_params if isinstance(new_params, dict) else None,
                )
                stt_buf = []
                stt_samples = 0
                stt_full_text = ""
                sticky_lang = None
                sticky_empty_streak = 0
                last_voice_mono = 0.0
                auto_nonvoice_streak = 0
                cached_eibi_freq = None
                cached_eibi_hint = {"lang": None, "station": None, "eibi_code": None, "freq_khz": None, "unanimous": False}
                telemetry.record_decoder_event(
                    session_id,
                    mode=session.mode,
                    source_lang=source_lang,
                    target_lang=target_lang,
                    auto_translate=auto_translate,
                )
                await _safe_send(
                    {
                        "type": "status",
                        "state": "configured",
                        "mode": session.mode,
                        "sample_rate": session.sample_rate,
                        "params": session.params,
                        "auto_translate": auto_translate,
                        "target_lang": target_lang,
                        "source_lang": source_lang,
                        "binary_format": binary_format,
                        "epoch": epoch,
                    }
                )
            elif mtype == "audio":
                b64 = msg.get("audio_b64")
                if isinstance(b64, str) and b64:
                    if msg.get("sample_rate") and int(msg["sample_rate"]) != session.sample_rate:
                        session.reconfigure(sample_rate=int(msg["sample_rate"]))
                    raw_pcm = base64.b64decode(b64, validate=False)
                    await _process_pcm(raw_pcm, force=bool(msg.get("force", False)))
            elif mtype == "flush":
                await _process_pcm(b"", force=True)
            elif mtype == "reset":
                epoch += 1
                _cancel_active_stt()
                session.reset()
                stt_buf = []
                stt_samples = 0
                stt_full_text = ""
                sticky_lang = None
                sticky_empty_streak = 0
                last_voice_mono = 0.0
                auto_nonvoice_streak = 0
                cached_eibi_freq = None
                cached_eibi_hint = {"lang": None, "station": None, "eibi_code": None, "freq_khz": None, "unanimous": False}
                telemetry.record_decoder_event(
                    session_id,
                    mode=session.mode,
                    source_lang=source_lang,
                    target_lang=target_lang,
                    auto_translate=auto_translate,
                )
                await _safe_send({"type": "status", "state": "reset", "mode": session.mode, "epoch": epoch})
            elif mtype == "ping":
                await _safe_send({"type": "pong"})
            else:
                await _safe_send({"type": "error", "message": f"Unknown message type: {mtype!r}"})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning("Live decoder WS session ended with error: %s", exc)
        await _safe_send({"type": "error", "message": str(exc)})
    finally:
        ws_closed = True
        epoch += 1
        _cancel_active_stt()
        for t_bg in list(background_tasks):
            if not t_bg.done():
                t_bg.cancel()
        if background_tasks:
            await asyncio.gather(*list(background_tasks), return_exceptions=True)
        telemetry.remove_decoder(session_id)
