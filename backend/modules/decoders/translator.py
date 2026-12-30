"""Built-In Multi-Language OSINT & Radio Communications Translator.

Real zero-key live translation with SQLite caching (`translate:<sha256>`, 7-day TTL):
  1. Primary: Google Translate public endpoints
     (`translate.googleapis.com/translate_a/single?client=gtx` with automatic
     seamless fallback to `clients5.google.com/translate_a/t?client=dict-chrome-ex`
     when `gtx` rate-limits with HTTP 429).
  2. Automatic Fallback: MyMemory public translation API
     (`api.mymemory.translated.net/get`).
  3. Optional Local Private Mode (`provider="ollama"`): Offline local LLM
     translation via `http://127.0.0.1:11434/api/generate`.

Supports 55+ global languages, automatic language detection, single and batch
translation for foreign OSINT cards and live radio transcripts.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from backend.database import get_cache, get_setting, set_cache

logger = logging.getLogger("redeemed.decoders.translator")

TRANSLATE_CACHE_TTL_SECONDS = 7 * 24 * 3600  # 7 days
_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

# Cooldown tracker if translate.googleapis.com/gtx returns 429 so we jump straight to clients5
_GTX_COOLDOWN_UNTIL: float = 0.0

# 55+ supported languages covering major SIGINT / maritime / aviation / OSINT regions
SUPPORTED_LANGUAGES: list[dict[str, str]] = [
    {"code": "en", "name": "English", "native": "English", "region": "Global"},
    {"code": "ru", "name": "Russian", "native": "Русский", "region": "Eurasia"},
    {"code": "uk", "name": "Ukrainian", "native": "Українська", "region": "Europe"},
    {"code": "zh-CN", "name": "Chinese (Simplified)", "native": "简体中文", "region": "East Asia"},
    {"code": "zh-TW", "name": "Chinese (Traditional)", "native": "繁體中文", "region": "East Asia"},
    {"code": "ar", "name": "Arabic", "native": "العربية", "region": "MENA"},
    {"code": "fa", "name": "Persian (Farsi)", "native": "فارسی", "region": "MENA"},
    {"code": "he", "name": "Hebrew", "native": "עברית", "region": "MENA"},
    {"code": "ko", "name": "Korean", "native": "한국어", "region": "East Asia"},
    {"code": "ja", "name": "Japanese", "native": "日本語", "region": "East Asia"},
    {"code": "es", "name": "Spanish", "native": "Español", "region": "Global"},
    {"code": "fr", "name": "French", "native": "Français", "region": "Global"},
    {"code": "de", "name": "German", "native": "Deutsch", "region": "Europe"},
    {"code": "tr", "name": "Turkish", "native": "Türkçe", "region": "MENA / Europe"},
    {"code": "pl", "name": "Polish", "native": "Polski", "region": "Europe"},
    {"code": "hi", "name": "Hindi", "native": "हिन्दी", "region": "South Asia"},
    {"code": "ur", "name": "Urdu", "native": "اردو", "region": "South Asia"},
    {"code": "pt", "name": "Portuguese", "native": "Português", "region": "Global"},
    {"code": "it", "name": "Italian", "native": "Italiano", "region": "Europe"},
    {"code": "nl", "name": "Dutch", "native": "Nederlands", "region": "Europe"},
    {"code": "sv", "name": "Swedish", "native": "Svenska", "region": "Europe"},
    {"code": "no", "name": "Norwegian", "native": "Norsk", "region": "Europe"},
    {"code": "da", "name": "Danish", "native": "Dansk", "region": "Europe"},
    {"code": "fi", "name": "Finnish", "native": "Suomi", "region": "Europe"},
    {"code": "cs", "name": "Czech", "native": "Čeština", "region": "Europe"},
    {"code": "sk", "name": "Slovak", "native": "Slovenčina", "region": "Europe"},
    {"code": "hu", "name": "Hungarian", "native": "Magyar", "region": "Europe"},
    {"code": "ro", "name": "Romanian", "native": "Română", "region": "Europe"},
    {"code": "bg", "name": "Bulgarian", "native": "Български", "region": "Europe"},
    {"code": "sr", "name": "Serbian", "native": "Српски", "region": "Europe"},
    {"code": "hr", "name": "Croatian", "native": "Hrvatski", "region": "Europe"},
    {"code": "sl", "name": "Slovenian", "native": "Slovenščina", "region": "Europe"},
    {"code": "el", "name": "Greek", "native": "Ελληνικά", "region": "Europe"},
    {"code": "vi", "name": "Vietnamese", "native": "Tiếng Việt", "region": "SE Asia"},
    {"code": "th", "name": "Thai", "native": "ไทย", "region": "SE Asia"},
    {"code": "id", "name": "Indonesian", "native": "Bahasa Indonesia", "region": "SE Asia"},
    {"code": "ms", "name": "Malay", "native": "Bahasa Melayu", "region": "SE Asia"},
    {"code": "tl", "name": "Filipino (Tagalog)", "native": "Tagalog", "region": "SE Asia"},
    {"code": "bn", "name": "Bengali", "native": "বাংলা", "region": "South Asia"},
    {"code": "ta", "name": "Tamil", "native": "தமிழ்", "region": "South Asia"},
    {"code": "te", "name": "Telugu", "native": "తెలుగు", "region": "South Asia"},
    {"code": "sw", "name": "Swahili", "native": "Kiswahili", "region": "Africa"},
    {"code": "af", "name": "Afrikaans", "native": "Afrikaans", "region": "Africa"},
    {"code": "am", "name": "Amharic", "native": "አማርኛ", "region": "Africa"},
    {"code": "so", "name": "Somali", "native": "Soomaali", "region": "Africa"},
    {"code": "ca", "name": "Catalan", "native": "Català", "region": "Europe"},
    {"code": "lt", "name": "Lithuanian", "native": "Lietuvių", "region": "Europe"},
    {"code": "lv", "name": "Latvian", "native": "Latviešu", "region": "Europe"},
    {"code": "et", "name": "Estonian", "native": "Eesti", "region": "Europe"},
    {"code": "ka", "name": "Georgian", "native": "ქართული", "region": "Caucasus"},
    {"code": "hy", "name": "Armenian", "native": "Հայերեն", "region": "Caucasus"},
    {"code": "az", "name": "Azerbaijani", "native": "Azərbaycanca", "region": "Caucasus"},
    {"code": "kk", "name": "Kazakh", "native": "Қазақша", "region": "Central Asia"},
    {"code": "uz", "name": "Uzbek", "native": "Oʻzbek", "region": "Central Asia"},
    {"code": "ps", "name": "Pashto", "native": "پښتو", "region": "South/Central Asia"},
    {"code": "ku", "name": "Kurdish", "native": "Kurdî", "region": "MENA"},
    {"code": "my", "name": "Burmese", "native": "မြန်မာ", "region": "SE Asia"},
    {"code": "km", "name": "Khmer", "native": "ខ្មែរ", "region": "SE Asia"},
]

LANGUAGE_BY_CODE: dict[str, dict[str, str]] = {lang["code"].lower(): lang for lang in SUPPORTED_LANGUAGES}


def _normalize_lang_code(code: str | None, default: str = "en") -> str:
    if not code:
        return default
    raw = code.strip().replace("_", "-")
    low = raw.lower()
    if low in ("auto", "autodetect", "detect"):
        return "auto"
    if low in ("zh", "zh-cn", "zh-hans", "chs"):
        return "zh-CN"
    if low in ("zh-tw", "zh-hant", "cht", "zh-hk"):
        return "zh-TW"
    if low in ("iw", "he"):
        return "he"
    if low in ("fil", "tl"):
        return "tl"
    if low in LANGUAGE_BY_CODE:
        return LANGUAGE_BY_CODE[low]["code"]
    # Keep 2-letter base ISO code if regional variant like "ru-RU" or "es-MX"
    if "-" in low:
        base = low.split("-", 1)[0]
        if base in LANGUAGE_BY_CODE:
            return LANGUAGE_BY_CODE[base]["code"]
    return low


def _detect_script_fallback(text: str) -> str:
    """Lightweight Unicode script heuristic used ONLY when an upstream omits detectedLanguage."""
    if not text:
        return "en"
    if re.search(r"[\u3040-\u30FF]", text):
        return "ja"
    if re.search(r"[\uAC00-\uD7AF]", text):
        return "ko"
    if re.search(r"[\u4E00-\u9FFF]", text):
        return "zh-CN"
    if re.search(r"[\u0600-\u06FF]", text):
        if re.search(r"[پچژگ]", text):
            return "fa"
        return "ar"
    if re.search(r"[\u0590-\u05FF]", text):
        return "he"
    if re.search(r"[\u0400-\u04FF]", text):
        if re.search(r"[іїєґІЇЄҐ]", text):
            return "uk"
        return "ru"
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    if re.search(r"[\u0370-\u03FF]", text):
        return "el"
    if re.search(r"[\u0E00-\u0E7F]", text):
        return "th"
    return "en"


def _cache_key(text: str, source_lang: str, target_lang: str, provider_scope: str) -> str:
    digest = hashlib.sha256(
        f"{provider_scope}|{source_lang}|{target_lang}|{text}".encode("utf-8")
    ).hexdigest()
    return f"translate:{digest}"


def _chunk_text(text: str, max_chars: int = 1600) -> list[str]:
    """Split long texts cleanly on paragraph/sentence boundaries for upstream API limits."""
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    cur = ""
    parts = re.split(r"(\n+|(?<=[.!?。！？])\s+)", text)
    for part in parts:
        if len(cur) + len(part) <= max_chars:
            cur += part
        else:
            if cur:
                chunks.append(cur)
            if len(part) > max_chars:
                for i in range(0, len(part), max_chars):
                    chunks.append(part[i : i + max_chars])
                cur = ""
            else:
                cur = part
    if cur:
        chunks.append(cur)
    return chunks or [text]


async def _translate_google_gtx(
    client: httpx.AsyncClient,
    text: str,
    source_lang: str,
    target_lang: str,
) -> tuple[str, str]:
    global _GTX_COOLDOWN_UNTIL
    now = time.monotonic()
    if now < _GTX_COOLDOWN_UNTIL:
        raise RuntimeError("google-gtx rate-limit cooldown active")

    resp = await client.get(
        "https://translate.googleapis.com/translate_a/single",
        params={
            "client": "gtx",
            "sl": source_lang,
            "tl": target_lang,
            "dt": "t",
            "q": text,
        },
        headers=_HTTP_HEADERS,
    )
    if resp.status_code == 429:
        _GTX_COOLDOWN_UNTIL = now + 300.0
        raise RuntimeError("google-gtx returned HTTP 429")
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        raise RuntimeError("Unexpected google-gtx JSON structure")
    segments = [str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0] is not None]
    translated = "".join(segments).strip()
    detected = data[2] if len(data) > 2 and isinstance(data[2], str) else source_lang
    detected = _normalize_lang_code(detected, default=_detect_script_fallback(text))
    if not translated:
        raise RuntimeError("google-gtx returned empty translation")
    return translated, detected


async def _translate_google_clients5(
    client: httpx.AsyncClient,
    text: str,
    source_lang: str,
    target_lang: str,
) -> tuple[str, str]:
    resp = await client.get(
        "https://clients5.google.com/translate_a/t",
        params={
            "client": "dict-chrome-ex",
            "sl": source_lang,
            "tl": target_lang,
            "q": text,
        },
        headers=_HTTP_HEADERS,
    )
    resp.raise_for_status()
    data = resp.json()
    translated = ""
    detected = source_lang

    # Shape 1 (sl=auto): [["Translated text", "ru"]] or multiple items
    # Shape 2 (explicit sl): ["Translated text"]
    if isinstance(data, list) and data:
        if isinstance(data[0], list):
            translated = "".join(str(item[0]) for item in data if isinstance(item, list) and item).strip()
            if len(data[0]) > 1 and isinstance(data[0][1], str):
                detected = data[0][1]
        elif isinstance(data[0], str):
            translated = "".join(str(item) for item in data if isinstance(item, str)).strip()
    elif isinstance(data, dict) and "sentences" in data:
        translated = "".join(
            str(s.get("trans", "")) for s in data["sentences"] if isinstance(s, dict)
        ).strip()
        if isinstance(data.get("src"), str):
            detected = data["src"]

    if not translated:
        raise RuntimeError(f"google-clients5 returned unexpected payload: {str(data)[:160]}")

    detected_norm = _normalize_lang_code(
        detected if detected != "auto" else None,
        default=_detect_script_fallback(text),
    )
    return translated, detected_norm


async def _translate_mymemory(
    client: httpx.AsyncClient,
    text: str,
    source_lang: str,
    target_lang: str,
) -> tuple[str, str]:
    mm_src = "autodetect" if source_lang == "auto" else source_lang.split("-")[0]
    mm_tgt = "zh-CN" if target_lang == "zh-CN" else target_lang
    resp = await client.get(
        "https://api.mymemory.translated.net/get",
        params={"q": text, "langpair": f"{mm_src}|{mm_tgt}"},
        headers=_HTTP_HEADERS,
    )
    resp.raise_for_status()
    data = resp.json()
    status_code = int(data.get("responseStatus") or 0)
    if status_code != 200:
        raise RuntimeError(f"MyMemory status {status_code}: {data.get('responseDetails')}")
    resp_data = data.get("responseData") or {}
    translated = str(resp_data.get("translatedText") or "").strip()
    if not translated:
        raise RuntimeError("MyMemory returned empty translation")

    raw_det = resp_data.get("detectedLanguage") or (None if source_lang == "auto" else source_lang)
    detected = _normalize_lang_code(raw_det, default=_detect_script_fallback(text))
    return translated, detected


async def _resolve_ollama_config() -> tuple[str, str | None, list[str]]:
    """Return `(base_url, chosen_model, all_models)` from settings/env + live Ollama tags."""
    try:
        db_url = await get_setting("ollama_url")
        db_model = await get_setting("ollama_model")
    except Exception:
        db_url = None
        db_model = None

    base_url = (db_url or os.environ.get("REDEEMED_OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
    configured_model = (db_model or os.environ.get("REDEEMED_OLLAMA_MODEL") or "").strip() or None

    models: list[str] = []
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            r = await client.get(f"{base_url}/api/tags")
            if r.status_code == 200:
                models = [
                    str(m.get("name"))
                    for m in (r.json().get("models") or [])
                    if isinstance(m, dict) and m.get("name")
                ]
    except Exception:
        return base_url, configured_model, []

    if configured_model:
        return base_url, configured_model, models

    # Pick best general-purpose multilingual LLM, avoiding TTS-only models (e.g., orpheus)
    non_tts = [m for m in models if "orpheus" not in m.lower() and "whisper" not in m.lower() and "embed" not in m.lower()]
    preferred_prefixes = ("qwen", "llama", "mistral", "gemma", "deepseek", "phi", "aya")
    for pref in preferred_prefixes:
        for m in non_tts:
            if pref in m.lower():
                return base_url, m, models
    return base_url, (non_tts[0] if non_tts else (models[0] if models else None)), models


async def probe_ollama_status() -> dict[str, Any]:
    """Quick non-blocking probe of local Ollama availability for offline translation mode."""
    base_url, chosen, models = await _resolve_ollama_config()
    return {
        "available": bool(models),
        "url": base_url,
        "selected_model": chosen,
        "models": models,
    }


async def _translate_ollama(
    text: str,
    source_lang: str,
    target_lang: str,
) -> tuple[str, str, str]:
    base_url, model, models = await _resolve_ollama_config()
    if not model:
        raise RuntimeError(
            f"Local Ollama server at {base_url} has no available text LLM models. "
            "Run `ollama pull qwen2.5:7b` or switch provider to 'auto'."
        )
    target_meta = LANGUAGE_BY_CODE.get(target_lang.lower(), {"name": target_lang})
    target_name = target_meta["name"]
    src_hint = "the detected source language" if source_lang == "auto" else source_lang

    prompt = (
        f"You are a precise intelligence & radio communications translator.\n"
        f"Translate the following text from {src_hint} into {target_name} ({target_lang}).\n"
        "Respond ONLY with valid JSON of the form "
        '{"detected_lang":"<iso-code>","translated_text":"<translation>"} '
        "with no markdown fences or extra commentary.\n\n"
        f"TEXT:\n{text}"
    )

    async with httpx.AsyncClient(timeout=45.0) as client:
        resp = await client.post(
            f"{base_url}/api/generate",
            json={
                "model": model,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": 0.1},
            },
        )
        resp.raise_for_status()
        body = resp.json()

    raw_out = str(body.get("response") or "").strip()
    # Try strict JSON extraction first
    json_match = re.search(r"\{.*\}", raw_out, flags=re.DOTALL)
    translated = raw_out
    detected = source_lang
    if json_match:
        try:
            parsed = json.loads(json_match.group(0))
            if isinstance(parsed, dict) and parsed.get("translated_text"):
                translated = str(parsed["translated_text"]).strip()
                if parsed.get("detected_lang"):
                    detected = str(parsed["detected_lang"]).strip()
        except json.JSONDecodeError:
            pass

    detected_norm = _normalize_lang_code(
        detected if detected != "auto" else None,
        default=_detect_script_fallback(text),
    )
    return translated, detected_norm, f"ollama:{model}"


async def translate_text(
    text: str,
    source_lang: str = "auto",
    target_lang: str = "en",
    provider: str = "auto",
    *,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Translate text into `target_lang` using SQLite cache + real zero-key or local Ollama backend."""
    original = str(text or "")
    src = _normalize_lang_code(source_lang, default="auto")
    tgt = _normalize_lang_code(target_lang, default="en")
    prov = (provider or "auto").strip().lower()

    if not original.strip():
        return {
            "text": original,
            "translated_text": original,
            "source_lang": src,
            "detected_lang": src if src != "auto" else tgt,
            "target_lang": tgt,
            "provider": "noop",
            "cached": False,
            "char_count": len(original),
        }

    # Check SQLite cache (separate scope for local ollama vs web auto)
    cache_scope = "ollama" if prov == "ollama" else "web"
    key = _cache_key(original, src, tgt, cache_scope)
    try:
        cached_val = await get_cache(key, db_path=db_path)
    except Exception as exc:
        logger.debug("Translation cache read skipped: %s", exc)
        cached_val = None

    if isinstance(cached_val, dict) and cached_val.get("translated_text"):
        return {
            **cached_val,
            "text": original,
            "cached": True,
            "char_count": len(original),
        }

    chunks = _chunk_text(original, max_chars=1500)
    translated_chunks: list[str] = []
    detected_langs: list[str] = []
    used_provider = ""
    errors: list[str] = []

    if prov == "ollama":
        for ch in chunks:
            t_ch, det_ch, used_provider = await _translate_ollama(ch, src, tgt)
            translated_chunks.append(t_ch)
            detected_langs.append(det_ch)
    else:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            for ch in chunks:
                ch_translated: str | None = None
                ch_detected: str = src

                if prov in ("auto", "google"):
                    # 1a. Google Translate public `gtx` endpoint
                    try:
                        ch_translated, ch_detected = await _translate_google_gtx(client, ch, src, tgt)
                        used_provider = "google-translate"
                    except Exception as exc_gtx:
                        errors.append(f"google-gtx: {exc_gtx}")
                        # 1b. Seamless Google Translate `clients5` fallback
                        try:
                            ch_translated, ch_detected = await _translate_google_clients5(client, ch, src, tgt)
                            used_provider = "google-translate"
                        except Exception as exc_c5:
                            errors.append(f"google-clients5: {exc_c5}")

                if ch_translated is None and prov in ("auto", "mymemory"):
                    # 2. Automatic fallback to MyMemory public API
                    try:
                        ch_translated, ch_detected = await _translate_mymemory(client, ch, src, tgt)
                        used_provider = "mymemory"
                    except Exception as exc_mm:
                        errors.append(f"mymemory: {exc_mm}")

                if ch_translated is None:
                    raise RuntimeError(
                        f"All translation providers failed for provider={prov!r}: {'; '.join(errors)}"
                    )

                translated_chunks.append(ch_translated)
                detected_langs.append(ch_detected)

    final_translated = "".join(translated_chunks).strip()
    final_detected = detected_langs[0] if detected_langs else _detect_script_fallback(original)

    result = {
        "text": original,
        "translated_text": final_translated,
        "source_lang": src,
        "detected_lang": final_detected,
        "target_lang": tgt,
        "provider": used_provider or prov,
        "cached": False,
        "char_count": len(original),
    }

    try:
        await set_cache(
            key,
            {
                "translated_text": final_translated,
                "source_lang": src,
                "detected_lang": final_detected,
                "target_lang": tgt,
                "provider": result["provider"],
            },
            ttl_seconds=TRANSLATE_CACHE_TTL_SECONDS,
            db_path=db_path,
        )
    except Exception as exc:
        logger.debug("Translation cache write skipped: %s", exc)

    return result


async def translate_batch(
    texts: list[str],
    source_lang: str = "auto",
    target_lang: str = "en",
    provider: str = "auto",
    *,
    concurrency: int = 4,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Translate a list of foreign OSINT / radio text snippets concurrently with bounded concurrency."""
    sem = asyncio.Semaphore(max(1, int(concurrency)))

    async def _one(item: str) -> dict[str, Any]:
        async with sem:
            return await translate_text(
                item,
                source_lang=source_lang,
                target_lang=target_lang,
                provider=provider,
                db_path=db_path,
            )

    results = await asyncio.gather(*(_one(t) for t in texts))
    cached_count = sum(1 for r in results if r.get("cached"))
    return {
        "total": len(results),
        "cached_count": cached_count,
        "target_lang": _normalize_lang_code(target_lang, default="en"),
        "source_lang": _normalize_lang_code(source_lang, default="auto"),
        "provider": provider,
        "results": list(results),
    }


async def get_languages_catalog() -> dict[str, Any]:
    """Return full 55+ language catalog and live provider capabilities."""
    ollama = await probe_ollama_status()
    return {
        "total": len(SUPPORTED_LANGUAGES),
        "languages": SUPPORTED_LANGUAGES,
        "providers": [
            {
                "id": "auto",
                "name": "Auto (Google Translate + MyMemory Fallback)",
                "requires_key": False,
                "available": True,
                "offline": False,
            },
            {
                "id": "google",
                "name": "Google Translate (Zero-Key Public)",
                "requires_key": False,
                "available": True,
                "offline": False,
            },
            {
                "id": "mymemory",
                "name": "MyMemory Public Translation API",
                "requires_key": False,
                "available": True,
                "offline": False,
            },
            {
                "id": "ollama",
                "name": "Local Private Ollama LLM",
                "requires_key": False,
                "available": ollama["available"],
                "offline": True,
                "url": ollama["url"],
                "selected_model": ollama["selected_model"],
                "models": ollama["models"],
            },
        ],
    }
