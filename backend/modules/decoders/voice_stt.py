"""Hardened Radio-Voice Speech-to-Text (STT) Adapter for Redeemed Intelligence.

Engineered specifically for noisy off-the-air HF / VHF / UHF radio audio:
- NEVER downloads models or imports heavy ML runtimes during module import
  or FastAPI startup (strict lazy initialization).
- Pre-conditions raw SDR audio before Whisper:
    1. DC removal
    2. 4th-order zero-phase Butterworth speech-band bandpass (250–3600 Hz)
       stripping 50/60 Hz mains hum, CTCSS sub-audible tones & high-freq heterodynes
    3. Speech-band RMS quiet-static gate (suppresses dead-air hallucinations)
    4. Soft-knee dynamic range compression / RMS normalization to -16 dBFS
       with smooth tanh peak limiting at 0.95
    5. Exact rational polyphase resampling to 16 kHz float32
- Defaults to multilingual `faster-whisper` **`base`** int8 CPU model (configurable
  to `tiny`, `base`, `small` via `REDEEMED_WHISPER_MODEL` or `params.model`),
  using `beam_size=3`, `best_of=3`, temperature fallback `(0.0, 0.2, 0.4)`,
  `condition_on_previous_text=False`, radio-tuned Silero VAD (with harmonic-speech
  retry if HF hiss triggers aggressive VAD rejection), and noise-hallucination
  filtering.
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import logging
import math
import os
import re
import wave
from typing import Any

import httpx
import numpy as np
from scipy import signal as sp_signal

from backend.database import get_setting

logger = logging.getLogger("redeemed.decoders.voice_stt")

DEFAULT_WHISPER_MODEL = "small"
ALLOWED_WHISPER_MODELS = ("tiny", "base", "small", "medium", "large-v3")

_FASTER_WHISPER_MODELS: dict[str, Any] = {}
_OPENAI_WHISPER_MODELS: dict[str, Any] = {}

ENABLE_NOTE = (
    "Local Voice STT engine is not installed. Enable offline radio voice transcription "
    "with: `backend\\.venv\\Scripts\\pip install faster-whisper` (multilingual ~244 MB "
    "Whisper-small int8 CPU model), or point Settings `stt_endpoint` / env "
    "`REDEEMED_STT_ENDPOINT` to a local whisper.cpp or OpenAI-compatible Whisper server."
)

# Classic Whisper hallucination boilerplate frequently emitted on pure radio static/silence
_ALWAYS_DROP_HALLUCINATIONS: frozenset[str] = frozenset(
    {
        "thanks for watching",
        "thank you for watching",
        "thanks for listening",
        "subtitles by",
        "subtitles by the amara org community",
        "subtitulos por",
        "subtítulos por",
        "amara org",
        "mbc 뉴스",
        "mbc news",
        "sbs 뉴스",
        "kbs 뉴스",
        "suscribete",
        "suscríbete",
        "subscribe",
        "like and subscribe",
        "music",
        "applause",
        "silence",
    }
)

# Multilingual music-break / YouTube / broadcast subtitle-credit hallucination substrings
# (checked case-insensitively & whitespace-collapsed on short boilerplate segments <= 90 chars)
_HALLUCINATION_SUBSTRINGS: tuple[str, ...] = (
    # Chinese (Simplified & Traditional)
    "字幕by",
    "字幕由",
    "字幕提供",
    "字幕制作",
    "字幕製作",
    "字幕组",
    "字幕組",
    "中文字幕",
    "请不吝点赞",
    "請不吝點讚",
    "订阅",
    "訂閱",
    "感谢观看",
    "感謝觀看",
    "谢谢观看",
    "謝謝觀看",
    "谢谢收看",
    "感谢收看",
    "优优独播剧场",
    "明镜与点点",
    # Korean
    "mbc 뉴스",
    "sbs 뉴스",
    "kbs 뉴스",
    "구독과 좋아요",
    "시청해주셔서 감사합니다",
    # French / Spanish / Portuguese / Italian / German
    "sous-titres",
    "sous titres",
    "subtítulos por",
    "subtitulos por",
    "legendas por",
    "sottotitoli",
    "untertitel von",
    # Russian / Ukrainian
    "редактор субтитров",
    "субтитры",
    "продолжение следует",
    "подписывайтесь на канал",
    "спасибо за просмотр",
    # English / Global subtitle corpora
    "subtitles by",
    "captioned by",
    "amara.org",
    "amara org",
    "thanks for watching",
    "thank you for watching",
    "please subscribe",
)

_LOW_CONF_HALLUCINATIONS: frozenset[str] = frozenset(
    {
        "thank you",
        "thanks",
        "you",
        "bye",
        "goodbye",
        "okay",
        "ok",
        "yes",
        "no",
        "hmm",
        "uh",
        "um",
        "gracias",
        "muchas gracias",
        "gracias por ver",
        "merci",
        "danke",
        "спасибо",
    }
)


def _normalize_hallucination_key(text: str) -> str:
    cleaned = re.sub(r"[\[\]()♪♫•….,!?;:\"'`~*\-_]+", " ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _is_repetitive_loop(text: str) -> bool:
    """Detect degenerate Whisper hallucination loops (e.g., same word/phrase repeated >=4 times)."""
    words = [w for w in _normalize_hallucination_key(text).split() if w]
    if len(words) < 4:
        return False
    # Single-word loop (e.g. "la la la la" or "the the the the")
    unique_ratio = len(set(words)) / float(len(words))
    if len(words) >= 5 and unique_ratio <= 0.25:
        return True
    # 2-gram or 3-gram loop repeated 3+ consecutive times
    for n in (1, 2, 3):
        if len(words) >= n * 4:
            run = 1
            for i in range(n, len(words) - n + 1, n):
                if words[i : i + n] == words[i - n : i]:
                    run += 1
                    if run >= 4:
                        return True
                else:
                    run = 1
    return False


def _char_nonlatin_script(ch: str) -> str | None:
    """Return script family name for non-Latin alphabetic/syllabic Unicode characters."""
    cp = ord(ch)
    if 0x0400 <= cp <= 0x052F:
        return "CYRILLIC"
    if 0x0590 <= cp <= 0x05FF:
        return "HEBREW"
    if (0x0600 <= cp <= 0x06FF) or (0x0750 <= cp <= 0x077F) or (0x08A0 <= cp <= 0x08FF) or (0xFB50 <= cp <= 0xFDFF) or (0xFE70 <= cp <= 0xFEFF):
        return "ARABIC"
    if 0x0900 <= cp <= 0x097F:
        return "DEVANAGARI"
    if 0x0980 <= cp <= 0x09FF:
        return "BENGALI"
    if 0x0A00 <= cp <= 0x0A7F:
        return "GURMUKHI"
    if 0x0A80 <= cp <= 0x0AFF:
        return "GUJARATI"
    if 0x0B80 <= cp <= 0x0BFF:
        return "TAMIL"
    if 0x0C00 <= cp <= 0x0C7F:
        return "TELUGU"
    if 0x0C80 <= cp <= 0x0CFF:
        return "KANNADA"
    if 0x0D00 <= cp <= 0x0D7F:
        return "MALAYALAM"
    if 0x0E00 <= cp <= 0x0E7F:
        return "THAI"
    if 0x0F00 <= cp <= 0x0FFF:
        return "TIBETAN"
    if 0x1000 <= cp <= 0x109F:
        return "MYANMAR"
    if 0x1780 <= cp <= 0x17FF:
        return "KHMER"
    if 0x0370 <= cp <= 0x03FF:
        return "GREEK"
    if 0x0530 <= cp <= 0x058F:
        return "ARMENIAN"
    if 0x10A0 <= cp <= 0x10FF:
        return "GEORGIAN"
    if 0x1200 <= cp <= 0x137F:
        return "ETHIOPIC"
    if 0x1800 <= cp <= 0x18AF:
        return "MONGOLIAN"
    # CJK Unified Ideographs + Japanese Kana legitimately coexist
    if (0x3040 <= cp <= 0x30FF) or (0x4E00 <= cp <= 0x9FFF) or (0x3400 <= cp <= 0x4DBF):
        return "CJK"
    if (0xAC00 <= cp <= 0xD7AF) or (0x1100 <= cp <= 0x11FF):
        return "HANGUL"
    return None


def _is_gibberish_or_mixed_script(text: str) -> bool:
    """Detect classic Whisper static hallucinations featuring incompatible mixed non-Latin scripts."""
    if not text or not text.strip():
        return False
    if "\ufffd" in text:
        return True

    nonlatin_counts: dict[str, int] = {}
    for ch in text:
        sc = _char_nonlatin_script(ch)
        if sc is not None:
            nonlatin_counts[sc] = nonlatin_counts.get(sc, 0) + 1

    # Two or more mutually incompatible non-Latin scripts in a single short utterance
    # (e.g. Tamil + Arabic/Urdu, Malayalam + Devanagari, Arabic + CJK) = classic Whisper hallucination!
    # Allow CJK+HANGUL only if Hangul dominates and <=2 Hanja chars appear, otherwise reject all pairs.
    scripts = set(nonlatin_counts.keys())
    if len(scripts) >= 2:
        if scripts == {"CJK", "HANGUL"} and nonlatin_counts.get("CJK", 0) <= 2 and nonlatin_counts.get("HANGUL", 0) >= 6:
            return False
        return True
    return False


def _filter_whisper_segments(segments: list[dict[str, Any]]) -> tuple[str, float | None, int]:
    """Filter low-confidence static hallucinations, mixed-script gibberish & loops from Whisper segments.

    Each segment dict may contain: `text`, `avg_logprob`, `no_speech_prob`, `compression_ratio`.
    Returns `(cleaned_text, mean_avg_logprob, filtered_count)`.
    """
    kept_texts: list[str] = []
    kept_logprobs: list[float] = []
    filtered = 0

    for seg in segments:
        raw_text = str(seg.get("text") or "").strip()
        if not raw_text:
            continue
        avg_lp = seg.get("avg_logprob")
        no_sp = seg.get("no_speech_prob")
        comp_r = seg.get("compression_ratio")

        lp_val = float(avg_lp) if isinstance(avg_lp, (int, float)) else 0.0
        nsp_val = float(no_sp) if isinstance(no_sp, (int, float)) else 0.0
        cr_val = float(comp_r) if isinstance(comp_r, (int, float)) else 1.0

        norm = _normalize_hallucination_key(raw_text)
        # Pure punctuation / ellipsis / music notes
        if not norm:
            filtered += 1
            continue
        # Incompatible mixed non-Latin scripts (e.g. Tamil + Urdu/Arabic gibberish)
        if _is_gibberish_or_mixed_script(raw_text):
            filtered += 1
            continue
        # Always drop obvious YouTube / music-break / multilingual subtitle-credit hallucinations
        low_raw = raw_text.lower()
        compact_raw = re.sub(r"\s+", "", low_raw)
        is_short_boilerplate = len(raw_text) <= 90
        if (
            norm in _ALWAYS_DROP_HALLUCINATIONS
            or (
                is_short_boilerplate
                and any(
                    (marker in low_raw) or (marker in norm) or (marker.replace(" ", "") in compact_raw)
                    for marker in _HALLUCINATION_SUBSTRINGS
                )
            )
        ):
            filtered += 1
            continue
        # Drop pathological compression / repetition loops
        if cr_val > 2.3 or _is_repetitive_loop(raw_text):
            filtered += 1
            continue
        # Drop low-confidence speech / likely noise
        if lp_val < -1.05 or (nsp_val > 0.60 and lp_val < -0.75):
            filtered += 1
            continue
        # Drop common brief hallucination fillers when confidence is shaky
        if norm in _LOW_CONF_HALLUCINATIONS and (lp_val < -0.80 or nsp_val > 0.50):
            filtered += 1
            continue

        kept_texts.append(raw_text)
        if isinstance(avg_lp, (int, float)):
            kept_logprobs.append(float(avg_lp))

    merged = " ".join(kept_texts).strip()
    if merged and _is_gibberish_or_mixed_script(merged):
        return "", None, filtered + len(kept_texts)
    mean_lp = float(np.mean(kept_logprobs)) if kept_logprobs else None
    return merged, mean_lp, filtered


def _pcm_to_wav_bytes(pcm_int16: np.ndarray, sample_rate: int) -> bytes:
    """Encode mono little-endian int16 PCM samples into an in-memory RIFF WAV buffer."""
    arr = np.asarray(pcm_int16, dtype="<i2").reshape(-1)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(arr.tobytes())
    return buf.getvalue()


def _safe_sosfiltfilt(sos: np.ndarray, x: np.ndarray) -> np.ndarray:
    padlen = 3 * (2 * sos.shape[0] + 1)
    if x.size <= padlen + 2:
        return sp_signal.sosfilt(sos, x)
    return sp_signal.sosfiltfilt(sos, x)


def _resample_to_16k_float32(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    """Convert mono float/int PCM at arbitrary sample_rate to 16 kHz float32."""
    arr = np.asarray(samples)
    if arr.size == 0:
        return np.empty(0, dtype=np.float32)
    if np.issubdtype(arr.dtype, np.integer):
        x = arr.astype(np.float64).reshape(-1) / 32768.0
    else:
        x = arr.astype(np.float64).reshape(-1)
    sr = max(1000, int(sample_rate))
    if sr == 16000:
        return x.astype(np.float32)
    from math import gcd

    g = gcd(16000, sr)
    up = 16000 // g
    down = sr // g
    y = sp_signal.resample_poly(x, up, down)
    return np.asarray(y, dtype=np.float32)


def precondition_radio_voice(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    target_rms_dbfs: float = -16.0,
    peak_limit: float = 0.95,
    min_speech_rms_dbfs: float = -46.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Pre-condition noisy HF/VHF/UHF radio PCM audio into clean 16 kHz float32 for Whisper.

    Steps:
      1. Convert to float64 [-1, 1] and strip DC offset.
      2. 4th-order zero-phase Butterworth speech bandpass (250–3600 Hz) to remove
         50/60 Hz mains hum, CTCSS tones, and >4 kHz heterodyne carrier whistles.
      3. Measure speech-band RMS & Wiener spectral flatness to gate quiet static
         and distinguish broadband hiss from harmonic speech.
      4. Soft dynamic range compression + RMS normalization to `-16 dBFS` with
         smooth `tanh` peak limiting at `0.95`.
      5. Rational polyphase resampling to 16 kHz float32.
    """
    arr = np.asarray(pcm_int16)
    if arr.size == 0:
        return np.empty(0, dtype=np.float32), {
            "raw_rms_db": -96.0,
            "rms_db": -96.0,
            "speech_band_ratio": 0.0,
            "occupied_bw_hz": 0.0,
            "spectral_flatness": 1.0,
            "speech_active": False,
        }

    if np.issubdtype(arr.dtype, np.integer):
        x = arr.astype(np.float64).reshape(-1) / 32768.0
    else:
        x = arr.astype(np.float64).reshape(-1)
        if float(np.max(np.abs(x))) > 2.0:
            x = x / 32768.0

    # 1. DC removal
    x = x - float(np.mean(x))
    raw_rms = float(np.sqrt(np.mean(x * x)))
    raw_rms_db = 20.0 * math.log10(max(raw_rms, 1e-6))

    # 2. Speech-band zero-phase Butterworth bandpass (250–3600 Hz)
    sr = max(4000, int(sample_rate))
    nyq = 0.5 * sr
    lo_hz = min(250.0, nyq * 0.4)
    hi_hz = min(3600.0, nyq * 0.92)
    if hi_hz > lo_hz + 50.0:
        sos = sp_signal.butter(4, [lo_hz / nyq, hi_hz / nyq], btype="bandpass", output="sos")
        x_bp = _safe_sosfiltfilt(sos, x)
    else:
        x_bp = x

    speech_rms = float(np.sqrt(np.mean(x_bp * x_bp)))
    speech_rms_db = 20.0 * math.log10(max(speech_rms, 1e-6))
    speech_band_ratio = (speech_rms * speech_rms) / max(raw_rms * raw_rms, 1e-12)

    # 3. Speech-band spectral flatness & -20 dB occupied BW (catches hum/off-carrier heterodynes)
    nperseg = min(x_bp.size, 1024)
    occupied_bw_hz = 0.0
    if nperseg >= 64:
        freqs, psd = sp_signal.welch(x_bp, fs=sr, window="hann", nperseg=nperseg)
        fmask = (freqs >= 250.0) & (freqs <= min(3400.0, nyq * 0.85))
        bf = freqs[fmask] if np.any(fmask) else freqs
        bp = np.maximum(psd[fmask], 1e-24) if np.any(fmask) else np.maximum(psd, 1e-24)
        flatness = float(np.exp(np.mean(np.log(bp))) / max(float(np.mean(bp)), 1e-24))
        bp_db = 10.0 * np.log10(bp)
        pk_db = float(np.max(bp_db))
        nf_db = float(np.percentile(bp_db, 20.0))
        above20 = bf[bp_db >= max(nf_db + 3.0, pk_db - 20.0)]
        df = float(bf[1] - bf[0]) if bf.size > 1 else 1.0
        occupied_bw_hz = float(above20[-1] - above20[0] + df) if above20.size else 0.0
    else:
        flatness = 1.0

    speech_active = speech_rms_db >= float(min_speech_rms_dbfs)

    # 4. Soft dynamic range compression + RMS normalization to -16 dBFS, peak-limited to 0.95
    if speech_active:
        target_rms = 10.0 ** (float(target_rms_dbfs) / 20.0)
        gain = min(25.0, target_rms / max(speech_rms, 1e-5))
        y = x_bp * gain
        lim = max(0.5, min(0.99, float(peak_limit)))
        y = lim * np.tanh(y / lim)
        # Re-check post-compression RMS once for consistent -16 dBFS loudness
        post_rms = float(np.sqrt(np.mean(y * y)))
        if post_rms > 1e-5 and post_rms < target_rms * 0.85:
            y = lim * np.tanh((y * min(2.0, target_rms / post_rms)) / lim)
    else:
        y = np.zeros_like(x_bp)

    # 5. Rational resample to 16 kHz float32
    audio_16k = _resample_to_16k_float32(y, sr)
    audio_16k = np.clip(audio_16k, -float(peak_limit), float(peak_limit)).astype(np.float32)

    stats = {
        "raw_rms_db": round(raw_rms_db, 1),
        "rms_db": round(speech_rms_db, 1),
        "speech_band_ratio": round(min(1.0, speech_band_ratio), 3),
        "occupied_bw_hz": round(occupied_bw_hz, 1),
        "spectral_flatness": round(max(0.0, min(1.0, flatness)), 3),
        "speech_active": speech_active,
    }
    return audio_16k, stats


def _resolve_whisper_model(requested_model: str | None = None) -> str:
    cand = (
        requested_model
        or os.environ.get("REDEEMED_WHISPER_MODEL", DEFAULT_WHISPER_MODEL)
        or DEFAULT_WHISPER_MODEL
    ).strip().lower()
    if cand in ALLOWED_WHISPER_MODELS:
        return cand
    # Allow custom local path or HuggingFace repo id if explicitly passed, else default base
    if "/" in cand or "\\" in cand:
        return cand
    return DEFAULT_WHISPER_MODEL


def get_stt_status(configured_endpoint: str | None = None) -> dict[str, Any]:
    """Check installed/configured STT engines quickly with zero heavy imports."""
    endpoint = (configured_endpoint or os.environ.get("REDEEMED_STT_ENDPOINT", "")).strip()
    if endpoint:
        return {
            "available": True,
            "engine": "http-whisper",
            "endpoint": endpoint,
            "note": f"Configured external/local Whisper HTTP endpoint: {endpoint}",
        }
    if importlib.util.find_spec("faster_whisper") is not None:
        model_name = _resolve_whisper_model()
        return {
            "available": True,
            "engine": "faster-whisper",
            "model": model_name,
            "supported_models": list(ALLOWED_WHISPER_MODELS[:3]),
            "endpoint": None,
            "note": (
                f"Local faster-whisper ready (multilingual '{model_name}' int8 CPU, "
                "speech-band 250–3600 Hz pre-conditioning, beam=3, radio VAD)."
            ),
        }
    if importlib.util.find_spec("whisper") is not None:
        model_name = _resolve_whisper_model()
        return {
            "available": True,
            "engine": f"openai-whisper ({model_name})",
            "model": model_name,
            "endpoint": None,
            "note": f"Local openai-whisper ready (lazy-loads '{model_name}' model on first transcription).",
        }
    return {
        "available": False,
        "engine": "none",
        "model": None,
        "endpoint": None,
        "note": ENABLE_NOTE,
    }


def _normalize_whisper_lang(language: str | None) -> str | None:
    if not language:
        return None
    raw = language.strip().lower().replace("_", "-")
    if raw in ("auto", "autodetect", "detect", ""):
        return None
    # Whisper uses 2-letter ISO-639-1 codes (e.g. "zh-cn" -> "zh")
    if "-" in raw:
        raw = raw.split("-", 1)[0]
    return raw


def _run_faster_whisper_sync(
    audio_16k: np.ndarray,
    stats: dict[str, Any],
    language: str,
    task: str = "transcribe",
    model_name: str | None = None,
) -> dict[str, Any]:
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    from faster_whisper import WhisperModel  # type: ignore[import-not-found]

    resolved_model = _resolve_whisper_model(model_name)
    model = _FASTER_WHISPER_MODELS.get(resolved_model)
    if model is None:
        logger.info("Lazy-loading faster-whisper model '%s' (cpu/int8)", resolved_model)
        model = WhisperModel(resolved_model, device="cpu", compute_type="int8")
        _FASTER_WHISPER_MODELS[resolved_model] = model

    lang_arg = _normalize_whisper_lang(language)
    whisper_task = "translate" if task == "translate" else "transcribe"

    # Gate pure quiet static / dead air BEFORE running neural inference
    flatness = float(stats.get("spectral_flatness", 0.0))
    if not stats.get("speech_active", False):
        return {
            "available": True,
            "text": "",
            "detected_language": lang_arg,
            "language_probability": None,
            "engine": "faster-whisper",
            "model": resolved_model,
            "task": whisper_task,
            "avg_logprob": None,
            "rms_db": stats.get("rms_db", -96.0),
            "vad_fallback_used": False,
            "hallucinations_filtered": 0,
            "note": f"Quiet audio ({stats.get('rms_db', -96.0):.1f} dBFS) below speech gate — skipped to prevent static hallucinations.",
        }

    # Gate off-carrier hum / narrowband heterodyne bleed (e.g. 120 Hz + 240 Hz hum at 9614.9 kHz)
    speech_ratio = float(stats.get("speech_band_ratio", 1.0))
    occ_bw = float(stats.get("occupied_bw_hz", 2000.0))
    if speech_ratio < 0.28 and occ_bw < 700.0:
        return {
            "available": True,
            "text": "",
            "detected_language": lang_arg,
            "language_probability": None,
            "engine": "faster-whisper",
            "model": resolved_model,
            "task": whisper_task,
            "avg_logprob": None,
            "rms_db": stats.get("rms_db", -96.0),
            "speech_band_ratio": speech_ratio,
            "occupied_bw_hz": occ_bw,
            "spectral_flatness": flatness,
            "vad_fallback_used": False,
            "hallucinations_filtered": 0,
            "note": "Carrier/hum detected — snap to exact broadcast carrier (e.g. .0/.5 kHz)",
        }

    # Gate pure broadband white/pink static (spectral flatness >= 0.65)
    if flatness >= 0.65:
        return {
            "available": True,
            "text": "",
            "detected_language": lang_arg,
            "language_probability": None,
            "engine": "faster-whisper",
            "model": resolved_model,
            "task": whisper_task,
            "avg_logprob": None,
            "rms_db": stats.get("rms_db", -96.0),
            "vad_fallback_used": False,
            "hallucinations_filtered": 0,
            "note": f"Broadband radio static detected (spectral flatness {flatness:.2f}) — suppressed.",
        }

    common_kwargs: dict[str, Any] = {
        "language": lang_arg,
        "task": whisper_task,
        "beam_size": 3,
        "best_of": 3,
        "temperature": (0.0, 0.2, 0.4),
        "condition_on_previous_text": False,
        "no_speech_threshold": 0.55,
        "log_prob_threshold": -1.0,
        "compression_ratio_threshold": 2.2,
    }

    def _collect(seg_iter: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for s in seg_iter:
            out.append(
                {
                    "text": getattr(s, "text", ""),
                    "avg_logprob": getattr(s, "avg_logprob", None),
                    "no_speech_prob": getattr(s, "no_speech_prob", None),
                    "compression_ratio": getattr(s, "compression_ratio", None),
                }
            )
        return out

    # Pass 1: Radio-tuned Silero VAD (gentle 0.35 threshold & 350ms min silence for HF/SSB speech)
    seg_iter, info = model.transcribe(
        audio_16k,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 350, "threshold": 0.35},
        **common_kwargs,
    )
    raw_segs = _collect(seg_iter)
    vad_fallback_used = False

    # Pass 2 Fallback: If Silero VAD dropped everything due to continuous HF background hiss,
    # retry with vad_filter=False ONLY when audio has clear voice-like harmonic energy!
    if not raw_segs and float(stats.get("rms_db", -96.0)) > -34.0 and flatness < 0.55:
        seg_iter2, info2 = model.transcribe(
            audio_16k,
            vad_filter=False,
            **common_kwargs,
        )
        raw_segs = _collect(seg_iter2)
        info = info2
        vad_fallback_used = True

    text, mean_logprob, filtered_cnt = _filter_whisper_segments(raw_segs)
    detected = getattr(info, "language", None) or lang_arg
    prob_raw = getattr(info, "language_probability", None)
    lang_prob = round(float(prob_raw), 3) if isinstance(prob_raw, (int, float)) else None

    # Strict anti-hallucination guard on blind auto-detect (no explicit lock & no EiBi hint):
    # reject low-confidence language guesses (<45%) or low logprob (<-0.85) instead of emitting gibberish!
    low_conf_note: str | None = None
    if lang_arg is None and text:
        low_lang_prob = lang_prob is not None and lang_prob < 0.45
        low_lp = mean_logprob is not None and mean_logprob < -0.85
        if low_lang_prob or low_lp:
            filtered_cnt += 1
            text = ""
            pct = int(round((lang_prob or 0.0) * 100))
            low_conf_note = (
                f"Low speech confidence ({pct}%) — check tuning / carrier alignment or lock language"
            )

    if not text and lang_arg is None and (lang_prob is None or lang_prob < 0.5):
        detected = None

    return {
        "available": True,
        "text": text,
        "detected_language": detected,
        "language_probability": lang_prob,
        "engine": "faster-whisper",
        "model": resolved_model,
        "task": whisper_task,
        "avg_logprob": round(mean_logprob, 3) if mean_logprob is not None else None,
        "rms_db": stats.get("rms_db", -96.0),
        "speech_band_ratio": stats.get("speech_band_ratio"),
        "occupied_bw_hz": stats.get("occupied_bw_hz"),
        "spectral_flatness": flatness,
        "vad_fallback_used": vad_fallback_used,
        "hallucinations_filtered": filtered_cnt,
        "note": low_conf_note or (
            f"faster-whisper ({resolved_model}, int8 CPU, beam=3, task={whisper_task}), "
            f"lang={detected or 'unknown'}"
            + (f" ({lang_prob * 100:.0f}%)" if lang_prob is not None else "")
            + (f", RMS {stats.get('rms_db', 0.0):.1f} dBFS" if stats else "")
            + (" [VAD-fallback]" if vad_fallback_used else "")
        ),
    }


def _run_openai_whisper_sync(
    audio_16k: np.ndarray,
    stats: dict[str, Any],
    language: str,
    model_name: str | None = None,
) -> dict[str, Any]:
    import whisper  # type: ignore[import-not-found]

    resolved_model = _resolve_whisper_model(model_name)
    model = _OPENAI_WHISPER_MODELS.get(resolved_model)
    if model is None:
        logger.info("Lazy-loading openai-whisper model '%s'", resolved_model)
        model = whisper.load_model(resolved_model)
        _OPENAI_WHISPER_MODELS[resolved_model] = model

    if not stats.get("speech_active", False) or float(stats.get("spectral_flatness", 1.0)) >= 0.65:
        return {
            "available": True,
            "text": "",
            "detected_language": _normalize_whisper_lang(language),
            "language_probability": None,
            "engine": f"openai-whisper ({resolved_model})",
            "model": resolved_model,
            "avg_logprob": None,
            "rms_db": stats.get("rms_db", -96.0),
            "note": "Quiet/static audio gated before transcription.",
        }

    opts: dict[str, Any] = {
        "fp16": False,
        "beam_size": 3,
        "condition_on_previous_text": False,
    }
    lang_arg = _normalize_whisper_lang(language)
    if lang_arg:
        opts["language"] = lang_arg
    result = model.transcribe(audio_16k, **opts)
    segs = result.get("segments") or [{"text": result.get("text") or ""}]
    text, mean_lp, filtered_cnt = _filter_whisper_segments(segs)
    detected = result.get("language") or lang_arg
    return {
        "available": True,
        "text": text,
        "detected_language": detected,
        "language_probability": None,
        "engine": f"openai-whisper ({resolved_model})",
        "model": resolved_model,
        "avg_logprob": round(mean_lp, 3) if mean_lp is not None else None,
        "rms_db": stats.get("rms_db", -96.0),
        "hallucinations_filtered": filtered_cnt,
        "note": f"Transcribed locally via openai-whisper ({resolved_model}).",
    }


async def _run_http_whisper(
    endpoint: str,
    audio_16k: np.ndarray,
    stats: dict[str, Any],
    language: str,
    model_name: str | None = None,
) -> dict[str, Any]:
    pcm_clean = np.clip(np.round(audio_16k * 32767.0), -32767, 32767).astype("<i2")
    wav_bytes = _pcm_to_wav_bytes(pcm_clean, 16000)
    data: dict[str, str] = {"response_format": "verbose_json"}
    lang_arg = _normalize_whisper_lang(language)
    if lang_arg:
        data["language"] = lang_arg
    data["model"] = model_name or os.environ.get("REDEEMED_WHISPER_MODEL", "whisper-1").strip() or "whisper-1"

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            endpoint,
            files={"file": ("radio_audio.wav", wav_bytes, "audio/wav")},
            data=data,
        )
        resp.raise_for_status()
        payload = resp.json()
    raw_segs = payload.get("segments") or [{"text": payload.get("text") or ""}]
    text, mean_lp, filtered_cnt = _filter_whisper_segments(raw_segs)
    detected = payload.get("language") or lang_arg
    return {
        "available": True,
        "text": text,
        "detected_language": detected,
        "language_probability": None,
        "engine": "http-whisper",
        "model": data["model"],
        "avg_logprob": round(mean_lp, 3) if mean_lp is not None else None,
        "rms_db": stats.get("rms_db", -96.0),
        "hallucinations_filtered": filtered_cnt,
        "note": f"Transcribed via configured Whisper HTTP server ({endpoint}).",
    }


async def transcribe_audio(
    pcm_int16: np.ndarray,
    sample_rate: int = 12000,
    language: str = "auto",
    task: str = "transcribe",
    model: str | None = None,
) -> dict[str, Any]:
    """Pre-condition noisy radio PCM audio and transcribe via local Whisper or HTTP endpoint.

    Always returns `{available, text, detected_language, language_probability, engine, model,
    avg_logprob, rms_db, note}`.
    """
    arr = np.asarray(pcm_int16)
    if arr.size < max(160, int(0.1 * sample_rate)):
        status = get_stt_status()
        return {
            "available": bool(status["available"]),
            "text": "",
            "detected_language": None,
            "language_probability": None,
            "engine": status["engine"],
            "model": status.get("model"),
            "avg_logprob": None,
            "rms_db": -96.0,
            "note": "Audio buffer too short for speech transcription." if status["available"] else status["note"],
        }

    # Check DB setting or env var for external/local Whisper HTTP endpoint
    db_endpoint: str | None = None
    try:
        db_endpoint = await get_setting("stt_endpoint")
    except Exception:
        db_endpoint = None
    endpoint = (db_endpoint or os.environ.get("REDEEMED_STT_ENDPOINT", "")).strip()

    audio_16k, stats = await asyncio.to_thread(precondition_radio_voice, arr, sample_rate)

    if endpoint:
        try:
            return await _run_http_whisper(endpoint, audio_16k, stats, language, model_name=model)
        except Exception as exc:
            logger.warning("Configured Whisper HTTP endpoint failed (%s): %s", endpoint, exc)
            return {
                "available": False,
                "text": "",
                "detected_language": None,
                "language_probability": None,
                "engine": "http-whisper",
                "model": model,
                "avg_logprob": None,
                "rms_db": stats.get("rms_db", -96.0),
                "note": f"Whisper HTTP endpoint {endpoint} unreachable: {exc}",
            }

    if importlib.util.find_spec("faster_whisper") is not None:
        try:
            return await asyncio.to_thread(
                _run_faster_whisper_sync,
                audio_16k,
                stats,
                language,
                task,
                model,
            )
        except Exception as exc:
            logger.warning("faster-whisper transcription failed: %s", exc)
            return {
                "available": False,
                "text": "",
                "detected_language": None,
                "language_probability": None,
                "engine": "faster-whisper",
                "model": _resolve_whisper_model(model),
                "avg_logprob": None,
                "rms_db": stats.get("rms_db", -96.0),
                "note": f"faster-whisper error: {exc}",
            }

    if importlib.util.find_spec("whisper") is not None:
        try:
            return await asyncio.to_thread(
                _run_openai_whisper_sync,
                audio_16k,
                stats,
                language,
                model,
            )
        except Exception as exc:
            logger.warning("openai-whisper transcription failed: %s", exc)
            return {
                "available": False,
                "text": "",
                "detected_language": None,
                "language_probability": None,
                "engine": "openai-whisper",
                "model": _resolve_whisper_model(model),
                "avg_logprob": None,
                "rms_db": stats.get("rms_db", -96.0),
                "note": f"openai-whisper error: {exc}",
            }

    return {
        "available": False,
        "text": "",
        "detected_language": None,
        "language_probability": None,
        "engine": "none",
        "model": None,
        "avg_logprob": None,
        "rms_db": stats.get("rms_db", -96.0),
        "note": ENABLE_NOTE,
    }
