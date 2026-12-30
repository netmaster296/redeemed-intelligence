"""Live Federated Global SDR, SatNOGS, and EiBi Intelligence Aggregator.

Fetches ONLY real live external directories with SQLite TTL caching and honest
source telemetry (never disguises synthetic/fake data as live nodes):
- KiwiSDR live directory + SNR map (rx.linkfanel.net/kiwisdr_com.js & snr.js)
- PhantomSDR / WebSDR / Static directories (sdrlist_xyz.js & static_rx.js)
- User-added custom_receivers from SQLite
- SatNOGS Ground Stations (network.satnogs.org/api/stations/)
- SatNOGS Active Orbital Transmitters (db.satnogs.org/api/transmitters/)
- EiBi Global Shortwave/VLF/LF/HF Broadcast & Utility Schedule (eibispace.de)
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import logging
import re
import weakref
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx

from backend.database import get_cache_entry, list_custom_receivers, set_cache
from backend.modules.rf.spectrum_db import get_itu_band_by_code

logger = logging.getLogger("redeemed_intelligence.rf.catalog")

# External live feed URLs (note: websdr.org ~~websdrlistk is explicitly NOT used)
KIWISDR_URL = "http://rx.linkfanel.net/kiwisdr_com.js"
KIWISDR_SNR_URL = "http://rx.linkfanel.net/snr.js"
WEB888_URL = "https://www.rx-888.com/api/devices"
SDRLIST_XYZ_URL = "http://rx.linkfanel.net/sdrlist_xyz.js"
STATIC_RX_URL = "http://rx.linkfanel.net/static_rx.js"

SATNOGS_STATIONS_URL = "https://network.satnogs.org/api/stations/?format=json"
SATNOGS_TRANSMITTERS_URL = "https://db.satnogs.org/api/transmitters/?format=json&status=active"

EIBI_URLS = [
    ("sked-b26.csv", "http://www.eibispace.de/dx/sked-b26.csv"),
    ("sked-a26.csv", "http://www.eibispace.de/dx/sked-a26.csv"),
]

# Cache keys & TTLs (seconds)
CACHE_KEY_SDR = "rf:sdr_directory:v2"
CACHE_KEY_SATNOGS_STATIONS = "rf:satnogs_stations:v1"
CACHE_KEY_SATNOGS_TRANSMITTERS = "rf:satnogs_transmitters:v1"
CACHE_KEY_EIBI = "rf:eibi_schedule:v1"

SDR_CACHE_TTL_SECONDS = 600.0  # 10 minutes
SATNOGS_CACHE_TTL_SECONDS = 3600.0  # 60 minutes
EIBI_CACHE_TTL_SECONDS = 3600.0  # 60 minutes

HTTP_HEADERS = {
    "User-Agent": "RedeemedIntelligence/0.1 (RF Intelligence Catalog; +https://redeemed-intelligence.local)",
    "Accept": "*/*",
}

_GPS_RE = re.compile(r"\(\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*\)")
_BAND_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")
_LINK_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"', re.IGNORECASE)
_TIME_RANGE_RE = re.compile(r"(\d{4})\s*-\s*(\d{4})")

_DAY_NAMES = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_DAY_NUMS = {"1": 0, "2": 1, "3": 2, "4": 3, "5": 4, "6": 5, "7": 6}

# Per-event-loop concurrency locks to avoid stampeding upstream APIs
_LOOP_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def _get_lock(name: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    bucket = _LOOP_LOCKS.get(loop)
    if bucket is None:
        bucket = {}
        _LOOP_LOCKS[loop] = bucket
    lock = bucket.get(name)
    if lock is None:
        lock = asyncio.Lock()
        bucket[name] = lock
    return lock


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Pure deterministic JS-literal / JSON / coordinate / schedule parsers
# ---------------------------------------------------------------------------


def _extract_js_assignment_body(text: str, var_name: str) -> str:
    """Locate `var <var_name> =` and return everything after `=`, stripped."""
    pattern = re.compile(rf"\bvar\s+{re.escape(var_name)}\s*=\s*", re.MULTILINE)
    match = pattern.search(text)
    if match:
        return text[match.end() :].strip()
    # Fallback: start at first '[' or '{'
    idx_arr = text.find("[")
    idx_obj = text.find("{")
    starts = [i for i in (idx_arr, idx_obj) if i != -1]
    if not starts:
        raise ValueError(f"Could not find JS assignment for '{var_name}'")
    return text[min(starts) :].strip()


def _js_literal_to_json(src: str) -> str:
    """Convert JS array/object literals (comments, trailing commas, single quotes,
    unquoted object keys) into strict RFC 8259 JSON without using eval().
    """
    out: list[str] = []
    n = len(src)
    i = 0

    while i < n:
        ch = src[i]

        # Line comment // ...
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            i += 2
            while i < n and src[i] not in ("\n", "\r"):
                i += 1
            continue

        # Block comment /* ... */
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                i += 1
            i += 2
            continue

        # Double-quoted string: copy verbatim (handling escapes)
        if ch == '"':
            out.append(ch)
            i += 1
            while i < n:
                c = src[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    i += 1
                    out.append(src[i])
                elif c == '"':
                    i += 1
                    break
                i += 1
            continue

        # Single-quoted string: convert safely to JSON double-quoted string
        if ch == "'":
            out.append('"')
            i += 1
            while i < n:
                c = src[i]
                if c == "\\" and i + 1 < n:
                    nxt = src[i + 1]
                    if nxt == "'":
                        out.append("'")
                    elif nxt == '"':
                        out.append('\\"')
                    else:
                        out.append("\\")
                        out.append(nxt)
                    i += 2
                    continue
                if c == '"':
                    out.append('\\"')
                    i += 1
                    continue
                if c == "'":
                    i += 1
                    break
                if c == "\n":
                    out.append("\\n")
                elif c == "\r":
                    out.append("\\r")
                elif c == "\t":
                    out.append("\\t")
                else:
                    out.append(c)
                i += 1
            out.append('"')
            continue

        # Unquoted JS identifier: if immediately followed by optional whitespace + ':', quote as key
        if ch.isalpha() or ch in ("_", "$"):
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] in ("_", "$")):
                j += 1
            ident = src[i:j]
            k = j
            while k < n and src[k] in (" ", "\t", "\r", "\n"):
                k += 1
            if k < n and src[k] == ":":
                out.append(f'"{ident}"')
                i = j
                continue
            out.append(ident)
            i = j
            continue

        # Trailing semicolon at top level
        if ch == ";":
            i += 1
            continue

        out.append(ch)
        i += 1

    # Second pass: remove trailing commas before ']' or '}' (respecting JSON strings)
    joined = "".join(out).strip()
    cleaned: list[str] = []
    m = len(joined)
    i = 0
    while i < m:
        ch = joined[i]
        if ch == '"':
            cleaned.append(ch)
            i += 1
            while i < m:
                c = joined[i]
                cleaned.append(c)
                if c == "\\" and i + 1 < m:
                    i += 1
                    cleaned.append(joined[i])
                elif c == '"':
                    i += 1
                    break
                i += 1
            continue
        if ch == ",":
            k = i + 1
            while k < m and joined[k] in (" ", "\t", "\r", "\n"):
                k += 1
            if k < m and joined[k] in ("]", "}"):
                i += 1
                continue
        cleaned.append(ch)
        i += 1

    return "".join(cleaned).strip()


def parse_js_data(text: str, var_name: str) -> Any:
    """Parse a JS variable assignment (`var foo = [...]` / `{...}`) cleanly without eval."""
    body = _extract_js_assignment_body(text, var_name)
    json_str = _js_literal_to_json(body)
    return json.loads(json_str)


def parse_gps_coords(gps_raw: Any) -> tuple[float | None, float | None]:
    """Parse '(lat, lon)' string into validated (lat, lon) tuple."""
    if not gps_raw or not isinstance(gps_raw, str):
        return None, None
    match = _GPS_RE.search(gps_raw)
    if not match:
        return None, None
    try:
        lat = float(match.group(1))
        lon = float(match.group(2))
    except ValueError:
        return None, None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None
    return round(lat, 6), round(lon, 6)


def parse_bands_string(bands_raw: Any) -> tuple[float, float, list[list[float]]]:
    """Parse KiwiSDR/static_rx bands string like '0-30000000' -> (min_hz, max_hz, ranges)."""
    if not bands_raw or not isinstance(bands_raw, str):
        return 0.0, 30_000_000.0, [[0.0, 30_000_000.0]]
    ranges: list[list[float]] = []
    for lo_s, hi_s in _BAND_RANGE_RE.findall(bands_raw):
        try:
            lo = float(lo_s)
            hi = float(hi_s)
            if hi < lo:
                lo, hi = hi, lo
            if hi > 0:
                ranges.append([lo, hi])
        except ValueError:
            continue
    if not ranges:
        return 0.0, 30_000_000.0, [[0.0, 30_000_000.0]]
    return min(r[0] for r in ranges), max(r[1] for r in ranges), ranges


def _safe_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(float(str(val).strip()))
    except (TypeError, ValueError):
        return None


def _safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(str(val).strip())
    except (TypeError, ValueError):
        return None


def _parse_kiwi_snr_field(snr_raw: Any) -> tuple[float | None, float | None]:
    """Parse KiwiSDR item's `snr` field formatted like '45,43' (all_band, hf_band)."""
    if snr_raw is None:
        return None, None
    if isinstance(snr_raw, (int, float)):
        return round(float(snr_raw), 2), None
    text = str(snr_raw).strip()
    if not text:
        return None, None
    parts = [p.strip() for p in text.split(",")]
    first = _safe_float(parts[0]) if len(parts) >= 1 else None
    second = _safe_float(parts[1]) if len(parts) >= 2 else None
    return (
        round(first, 2) if first is not None else None,
        round(second, 2) if second is not None else None,
    )


def _clean_text(val: Any) -> str:
    if val is None:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(val))
    return re.sub(r"\s+", " ", text.replace("\u2063", " ")).strip()


def _normalize_url_key(url: str) -> str:
    """Canonical lowercase key for deduplicating receivers across directories."""
    raw = url.strip().rstrip("/")
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "http").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    path = parsed.path.rstrip("/")
    netloc = f"{host}:{port}" if port else host
    return f"{scheme}://{netloc}{path}"


def _is_valid_public_http_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host:
        return False
    if host in ("localhost", "127.0.0.1", "0.0.0.0") or host.endswith(".example.com") or host == "example.com":
        return False
    return True


def _apply_freq_offset_and_sanitize_bands(
    freq_min: float,
    freq_max: float,
    band_ranges: list[list[float]],
    freq_offset_hz: float,
    *,
    sdr_hw: str = "",
    name: str = "",
) -> tuple[float, float, list[list[float]], str]:
    """Incorporate downconverter `freq_offset` cleanly without double-shifting.

    KiwiSDR listings sometimes already bake `freq_offset` into `bands` (e.g.
    `bands="110000000-142000000"`, `freq_offset="110000"` kHz), whereas other
    downconverted setups leave `bands="0-30000000"` and set `freq_offset="30000"`.
    """
    ranges = [[float(lo), float(hi)] for lo, hi in band_ranges]
    lo_min, hi_max = freq_min, freq_max

    # If a genuine downconverter/upconverter offset (>= 1 MHz) is set while bands
    # still describe baseband (<= 32.5 MHz and starting below offset), shift ranges.
    if freq_offset_hz >= 1_000_000.0 and hi_max <= 32_500_000.0 and lo_min < freq_offset_hz:
        ranges = [[lo + freq_offset_hz, hi + freq_offset_hz] for lo, hi in ranges]
        lo_min = min(r[0] for r in ranges)
        hi_max = max(r[1] for r in ranges)
    elif freq_offset_hz < 1_000_000.0 and hi_max >= 200_000_000.0:
        # Guard obvious single-zero typos like `0-300000000` on standard 0-30 MHz KiwiSDR 1/2
        hw_l = sdr_hw.lower()
        name_l = name.lower()
        if "kiwisdr" in hw_l and "888" not in hw_l and ("0-30" in name_l or "0-32" in name_l):
            ranges = [[lo, min(hi, 30_000_000.0)] for lo, hi in ranges]
            lo_min = min(r[0] for r in ranges)
            hi_max = max(r[1] for r in ranges)

    bands_str = " ".join(f"{int(round(lo))}-{int(round(hi))}" for lo, hi in ranges)
    return lo_min, hi_max, ranges, bands_str


def _stable_id(prefix: str, seed: str) -> str:
    digest = hashlib.sha1(seed.encode("utf-8", errors="ignore")).hexdigest()[:12]
    return f"{prefix}:{digest}"


# ---------------------------------------------------------------------------
# Feed Fetchers
# ---------------------------------------------------------------------------


async def _fetch_kiwisdr_nodes(client: httpx.AsyncClient) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch live KiwiSDR directory + SNR lookup map."""
    source_meta: dict[str, Any] = {
        "status": "error",
        "count": 0,
        "online": 0,
        "url": KIWISDR_URL,
        "snr_url": KIWISDR_SNR_URL,
        "snr_count": 0,
        "error": None,
        "fetched_at": _utc_now_iso(),
    }

    kiwi_resp, snr_resp = await asyncio.gather(
        client.get(KIWISDR_URL),
        client.get(KIWISDR_SNR_URL),
        return_exceptions=True,
    )

    if isinstance(kiwi_resp, Exception):
        source_meta["error"] = f"KiwiSDR fetch error: {kiwi_resp}"
        logger.warning(source_meta["error"])
        return [], source_meta

    if kiwi_resp.status_code != 200:
        source_meta["error"] = f"KiwiSDR HTTP {kiwi_resp.status_code}"
        logger.warning(source_meta["error"])
        return [], source_meta

    snr_map: dict[str, float] = {}
    if not isinstance(snr_resp, Exception) and snr_resp.status_code == 200:
        try:
            parsed_snr = parse_js_data(snr_resp.text, "snr")
            if isinstance(parsed_snr, dict):
                for k, v in parsed_snr.items():
                    fv = _safe_float(v)
                    if fv is not None:
                        snr_map[str(k)] = round(fv, 2)
                source_meta["snr_count"] = len(snr_map)
        except Exception as exc:
            logger.warning("Failed to parse snr.js (non-fatal): %s", exc)
            source_meta["snr_warning"] = str(exc)

    try:
        raw_nodes = parse_js_data(kiwi_resp.text, "kiwisdr_com")
        if not isinstance(raw_nodes, list):
            raise ValueError("kiwisdr_com payload is not a JSON array")
    except Exception as exc:
        source_meta["error"] = f"KiwiSDR parse error: {exc}"
        logger.warning(source_meta["error"])
        return [], source_meta

    receivers: list[dict[str, Any]] = []
    online_count = 0
    for item in raw_nodes:
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("id") or "").strip()
        url = str(item.get("url") or "").strip()
        if not raw_id:
            raw_id = _stable_id("kiwi", url or str(item.get("name", "")))

        lat, lon = parse_gps_coords(item.get("gps"))
        name_clean = _clean_text(item.get("name")) or _clean_text(item.get("loc")) or url
        sdr_hw_clean = _clean_text(item.get("sdr_hw"))
        raw_bands_str = str(item.get("bands") or "0-30000000").strip()
        raw_min, raw_max, raw_ranges = parse_bands_string(raw_bands_str)
        offset_khz = _safe_float(item.get("freq_offset")) or 0.0
        freq_offset_hz = round(offset_khz * 1_000.0, 2)
        freq_min, freq_max, band_ranges, bands_str = _apply_freq_offset_and_sanitize_bands(
            raw_min,
            raw_max,
            raw_ranges,
            freq_offset_hz,
            sdr_hw=sdr_hw_clean,
            name=name_clean,
        )

        offline_raw = str(item.get("offline", "no")).strip().lower()
        is_offline = offline_raw != "no"
        is_online = not is_offline
        if is_online:
            online_count += 1

        is_http = _is_valid_public_http_url(url)
        streamable = is_online and is_http

        kiwi_snr_all, kiwi_snr_hf = _parse_kiwi_snr_field(item.get("snr"))
        snr_lookup = snr_map.get(raw_id)
        snr_all = snr_lookup if snr_lookup is not None else kiwi_snr_all
        snr_hf = kiwi_snr_hf if kiwi_snr_hf is not None else snr_lookup

        receivers.append(
            {
                "id": raw_id,
                "name": name_clean,
                "type": "kiwisdr",
                "url": url,
                "lat": lat,
                "lon": lon,
                "grid": _clean_text(item.get("grid")) or None,
                "location": _clean_text(item.get("loc")) or None,
                "antenna": _clean_text(item.get("antenna")) or None,
                "sdr_hw": sdr_hw_clean or None,
                "bands": bands_str,
                "band_ranges": band_ranges,
                "freq_min_hz": freq_min,
                "freq_max_hz": freq_max,
                "freq_offset_hz": freq_offset_hz,
                "users": _safe_int(item.get("users")),
                "users_max": _safe_int(item.get("users_max")),
                "snr_all": snr_all,
                "snr_hf": snr_hf,
                "offline": is_offline,
                "online": is_online,
                "streamable": streamable,
                "source": "kiwisdr.com",
                "is_custom": False,
                "updated": _clean_text(item.get("updated")) or None,
            }
        )

    source_meta["status"] = "ok"
    source_meta["count"] = len(receivers)
    source_meta["online"] = online_count
    return receivers, source_meta


async def _fetch_web888_nodes(client: httpx.AsyncClient) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch live Web-888 SDR directory (KiwiSDR-protocol wideband 0–64 MHz & VHF nodes)."""
    source_meta: dict[str, Any] = {
        "status": "error",
        "count": 0,
        "online": 0,
        "url": WEB888_URL,
        "error": None,
        "fetched_at": _utc_now_iso(),
    }
    try:
        resp = await client.get(WEB888_URL)
        if resp.status_code != 200:
            source_meta["error"] = f"Web-888 HTTP {resp.status_code}"
            logger.warning(source_meta["error"])
            return [], source_meta
        payload = resp.json()
        raw_nodes = payload.get("devices") if isinstance(payload, dict) else payload
        if not isinstance(raw_nodes, list):
            raise ValueError("Web-888 payload missing devices list")
    except Exception as exc:
        source_meta["error"] = f"Web-888 fetch/parse error: {exc}"
        logger.warning(source_meta["error"])
        return [], source_meta

    by_url: dict[str, dict[str, Any]] = {}
    for item in raw_nodes:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip().rstrip("/")
        if not _is_valid_public_http_url(url):
            continue

        status_str = str(item.get("status") or "").strip().lower()
        is_online = status_str == "active"
        is_offline = not is_online

        lat, lon = parse_gps_coords(item.get("gps"))
        name_clean = _clean_text(item.get("name")) or url
        bands_raw = str(item.get("bands") or "0-61440000").strip()
        freq_min, freq_max, band_ranges = parse_bands_string(bands_raw)
        bands_str = " ".join(f"{int(round(lo))}-{int(round(hi))}" for lo, hi in band_ranges)

        snr_all, snr_hf = _parse_kiwi_snr_field(item.get("snr"))
        users = _safe_int(item.get("users"))
        users_max = _safe_int(item.get("max_users") if item.get("max_users") is not None else item.get("users_max"))
        uptime = _safe_int(item.get("uptime")) or 0

        node = {
            "id": _stable_id("web888", url),
            "name": name_clean,
            "type": "web888",
            "url": url,
            "lat": lat,
            "lon": lon,
            "grid": _clean_text(item.get("grid")) or None,
            "location": name_clean,
            "antenna": _clean_text(item.get("antenna")) or None,
            "sdr_hw": "Web-888 SDR (KiwiSDR-compatible)",
            "bands": bands_str,
            "band_ranges": band_ranges,
            "freq_min_hz": freq_min,
            "freq_max_hz": freq_max,
            "freq_offset_hz": 0.0,
            "users": users,
            "users_max": users_max,
            "snr_all": snr_all,
            "snr_hf": snr_hf,
            "offline": is_offline,
            "online": is_online,
            "streamable": is_online,
            "source": "rx-888.com",
            "is_custom": False,
            "_uptime": uptime,
        }

        url_key = _normalize_url_key(url)
        existing = by_url.get(url_key)
        if existing is None:
            by_url[url_key] = node
        else:
            # Prefer online over offline, then wider band, then longer uptime
            new_rank = (1 if node["online"] else 0, node["freq_max_hz"], node["_uptime"])
            old_rank = (1 if existing["online"] else 0, existing["freq_max_hz"], existing["_uptime"])
            if new_rank > old_rank:
                by_url[url_key] = node

    receivers: list[dict[str, Any]] = []
    online_count = 0
    for node in by_url.values():
        node.pop("_uptime", None)
        if node["online"]:
            online_count += 1
        receivers.append(node)

    source_meta["status"] = "ok"
    source_meta["count"] = len(receivers)
    source_meta["online"] = online_count
    return receivers, source_meta


async def _fetch_sdrlist_xyz(client: httpx.AsyncClient) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch PhantomSDR / WebSDR list from rx.linkfanel.net/sdrlist_xyz.js."""
    source_meta: dict[str, Any] = {
        "status": "error",
        "count": 0,
        "url": SDRLIST_XYZ_URL,
        "error": None,
        "fetched_at": _utc_now_iso(),
    }
    try:
        resp = await client.get(SDRLIST_XYZ_URL)
        if resp.status_code != 200:
            source_meta["error"] = f"sdrlist_xyz HTTP {resp.status_code}"
            return [], source_meta
        raw_nodes = parse_js_data(resp.text, "sdrlist_xyz")
        if not isinstance(raw_nodes, list):
            raise ValueError("sdrlist_xyz payload is not a JSON array")
    except Exception as exc:
        source_meta["error"] = f"sdrlist_xyz error: {exc}"
        logger.warning(source_meta["error"])
        return [], source_meta

    receivers: list[dict[str, Any]] = []
    for item in raw_nodes:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        name = _clean_text(item.get("name")) or url
        raw_id = str(item.get("id") or "").strip()
        rec_id = f"sdrlist:{raw_id}" if raw_id else _stable_id("sdrlist", url or name)

        lat, lon = parse_gps_coords(item.get("gps"))
        center = _safe_float(item.get("center_frequency"))
        bw = _safe_float(item.get("bandwidth"))
        if center is not None and bw is not None and bw > 0:
            freq_min = max(0.0, center - bw / 2.0)
            freq_max = center + bw / 2.0
            bands_str = f"{int(freq_min)}-{int(freq_max)}"
            band_ranges = [[freq_min, freq_max]]
        else:
            bands_str = str(item.get("bands") or "0-30000000")
            freq_min, freq_max, band_ranges = parse_bands_string(bands_str)

        lower_combo = f"{name} {url}".lower()
        rx_type = "websdr" if "websdr" in lower_combo else "phantomsdr"

        receivers.append(
            {
                "id": rec_id,
                "name": name,
                "type": rx_type,
                "url": url,
                "lat": lat,
                "lon": lon,
                "grid": _clean_text(item.get("grid_locator") or item.get("grid")) or None,
                "location": name,
                "antenna": _clean_text(item.get("antenna")) or None,
                "sdr_hw": "PhantomSDR / WebSDR",
                "bands": bands_str,
                "band_ranges": band_ranges,
                "freq_min_hz": freq_min,
                "freq_max_hz": freq_max,
                "users": _safe_int(item.get("users")),
                "users_max": _safe_int(item.get("users_max")),
                "snr_all": None,
                "snr_hf": None,
                "offline": False,
                "online": True,
                "streamable": False,
                "source": "sdrlist.xyz",
                "is_custom": False,
                "updated": _clean_text(item.get("last_update")) or None,
            }
        )

    source_meta["status"] = "ok"
    source_meta["count"] = len(receivers)
    return receivers, source_meta


async def _fetch_static_rx(client: httpx.AsyncClient) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch well-known static WebSDRs from rx.linkfanel.net/static_rx.js without eval."""
    source_meta: dict[str, Any] = {
        "status": "error",
        "count": 0,
        "url": STATIC_RX_URL,
        "error": None,
        "fetched_at": _utc_now_iso(),
    }
    try:
        resp = await client.get(STATIC_RX_URL)
        if resp.status_code != 200:
            source_meta["error"] = f"static_rx HTTP {resp.status_code}"
            return [], source_meta
        raw_nodes = parse_js_data(resp.text, "static_rx")
        if not isinstance(raw_nodes, list):
            raise ValueError("static_rx payload is not a JSON array")
    except Exception as exc:
        source_meta["error"] = f"static_rx error: {exc}"
        logger.warning(source_meta["error"])
        return [], source_meta

    receivers: list[dict[str, Any]] = []
    for item in raw_nodes:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        name = _clean_text(item.get("name")) or url
        lat, lon = parse_gps_coords(item.get("gps"))
        bands_str = str(item.get("bands") or "0-30000000").strip()
        freq_min, freq_max, band_ranges = parse_bands_string(bands_str)

        receivers.append(
            {
                "id": _stable_id("static", url or name),
                "name": name,
                "type": "websdr",
                "url": url,
                "lat": lat,
                "lon": lon,
                "grid": _clean_text(item.get("grid")) or None,
                "location": name,
                "antenna": _clean_text(item.get("antenna")) or None,
                "sdr_hw": _clean_text(item.get("sdr_hw")) or "WebSDR",
                "bands": bands_str,
                "band_ranges": band_ranges,
                "freq_min_hz": freq_min,
                "freq_max_hz": freq_max,
                "users": _safe_int(item.get("users")),
                "users_max": _safe_int(item.get("users_max")),
                "snr_all": None,
                "snr_hf": None,
                "offline": False,
                "online": True,
                "streamable": False,
                "source": "static_rx",
                "is_custom": False,
            }
        )

    source_meta["status"] = "ok"
    source_meta["count"] = len(receivers)
    return receivers, source_meta


def normalize_custom_receiver_row(row: dict[str, Any]) -> dict[str, Any]:
    """Convert a SQLite `custom_receivers` row into the unified SdrReceiver schema."""
    url = str(row.get("url") or "").strip()
    rx_type = str(row.get("type") or "kiwisdr").strip().lower()
    freq_min = float(row.get("freq_min_hz") or 0.0)
    freq_max = float(row.get("freq_max_hz") or 30_000_000.0)
    if freq_max < freq_min:
        freq_min, freq_max = freq_max, freq_min
    streamable = rx_type in ("kiwisdr", "kiwi") and url.lower().startswith(("http://", "https://"))
    return {
        "id": f"custom:{row['id']}",
        "db_id": row["id"],
        "name": row["name"],
        "type": rx_type,
        "url": url,
        "lat": float(row["lat"]) if row.get("lat") is not None else None,
        "lon": float(row["lon"]) if row.get("lon") is not None else None,
        "grid": row.get("grid") or None,
        "location": row.get("location") or None,
        "antenna": row.get("antenna") or None,
        "sdr_hw": row.get("sdr_hw") or f"Custom {rx_type}",
        "bands": f"{int(freq_min)}-{int(freq_max)}",
        "band_ranges": [[freq_min, freq_max]],
        "freq_min_hz": freq_min,
        "freq_max_hz": freq_max,
        "users": 0,
        "users_max": None,
        "snr_all": None,
        "snr_hf": None,
        "offline": False,
        "online": True,
        "streamable": streamable,
        "source": "custom",
        "is_custom": True,
        "created_at": row.get("created_at"),
    }


def receiver_covers_frequency(rx: dict[str, Any], freq_hz: float) -> bool:
    """Check whether receiver's tuning ranges cover freq_hz."""
    ranges = rx.get("band_ranges")
    if isinstance(ranges, list) and ranges:
        for pair in ranges:
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                if float(pair[0]) <= freq_hz <= float(pair[1]):
                    return True
        return False
    return float(rx.get("freq_min_hz", 0.0)) <= freq_hz <= float(rx.get("freq_max_hz", 0.0))


def receiver_overlaps_range(rx: dict[str, Any], low_hz: float, high_hz: float) -> bool:
    """Check whether receiver overlaps any part of [low_hz, high_hz]."""
    ranges = rx.get("band_ranges")
    if isinstance(ranges, list) and ranges:
        for pair in ranges:
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                if float(pair[0]) <= high_hz and float(pair[1]) >= low_hz:
                    return True
        return False
    return float(rx.get("freq_min_hz", 0.0)) <= high_hz and float(rx.get("freq_max_hz", 0.0)) >= low_hz


async def fetch_all_receivers(
    *,
    force_refresh: bool = False,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Fetch federated global SDR receivers with 10-min SQLite TTL cache + live custom merge."""
    cached_payload: dict[str, Any] | None = None
    updated_at: str | None = None

    if not force_refresh:
        entry = await get_cache_entry(CACHE_KEY_SDR, db_path=db_path)
        if entry and not entry["expired"]:
            cached_payload = entry["payload"]
            updated_at = cached_payload.get("updated_at") or entry["updated_at_iso"]

    if cached_payload is None:
        async with _get_lock("sdr"):
            if not force_refresh:
                entry = await get_cache_entry(CACHE_KEY_SDR, db_path=db_path)
                if entry and not entry["expired"]:
                    cached_payload = entry["payload"]
                    updated_at = cached_payload.get("updated_at") or entry["updated_at_iso"]

            if cached_payload is None:
                timeout = httpx.Timeout(25.0, connect=10.0)
                async with httpx.AsyncClient(
                    headers=HTTP_HEADERS,
                    timeout=timeout,
                    follow_redirects=True,
                ) as client:
                    (
                        (kiwi_rx, kiwi_meta),
                        (web888_rx, web888_meta),
                        (xyz_rx, xyz_meta),
                        (static_rx, static_meta),
                    ) = await asyncio.gather(
                        _fetch_kiwisdr_nodes(client),
                        _fetch_web888_nodes(client),
                        _fetch_sdrlist_xyz(client),
                        _fetch_static_rx(client),
                    )

                # Deduplicate Web-888 vs KiwiSDR by normalized URL (keeping wider band / richer metadata)
                kiwi_by_url: dict[str, dict[str, Any]] = {}
                for node in kiwi_rx:
                    uk = _normalize_url_key(node["url"])
                    kiwi_by_url[uk] = node

                unique_web888: list[dict[str, Any]] = []
                for wnode in web888_rx:
                    uk = _normalize_url_key(wnode["url"])
                    knode = kiwi_by_url.get(uk)
                    if knode is not None:
                        # Enrich KiwiSDR entry if Web-888 reports wider frequency span
                        if wnode["online"] and wnode["freq_max_hz"] > knode["freq_max_hz"]:
                            knode["freq_min_hz"] = wnode["freq_min_hz"]
                            knode["freq_max_hz"] = wnode["freq_max_hz"]
                            knode["band_ranges"] = wnode["band_ranges"]
                            knode["bands"] = wnode["bands"]
                            knode["sdr_hw"] = wnode["sdr_hw"]
                        continue
                    unique_web888.append(wnode)

                combined = kiwi_rx + unique_web888 + xyz_rx + static_rx
                sources: dict[str, Any] = {
                    "kiwisdr_com": kiwi_meta,
                    "web888": web888_meta,
                    "sdrlist_xyz": xyz_meta,
                    "static_rx": static_meta,
                }
                now_iso = _utc_now_iso()

                if combined:
                    cached_payload = {
                        "updated_at": now_iso,
                        "sources": sources,
                        "receivers": combined,
                    }
                    updated_at = now_iso
                    await set_cache(
                        CACHE_KEY_SDR,
                        cached_payload,
                        ttl_seconds=SDR_CACHE_TTL_SECONDS,
                        db_path=db_path,
                    )
                else:
                    # All upstream feeds failed: check for expired stale cache, report errors honestly
                    stale = await get_cache_entry(CACHE_KEY_SDR, db_path=db_path)
                    if stale and stale["payload"].get("receivers"):
                        cached_payload = {
                            "updated_at": stale["updated_at_iso"],
                            "sources": {
                                **sources,
                                "cache_fallback": {
                                    "status": "stale_cache",
                                    "age_seconds": round(stale["age_seconds"], 1),
                                },
                            },
                            "receivers": stale["payload"]["receivers"],
                        }
                        updated_at = stale["updated_at_iso"]
                    else:
                        cached_payload = {
                            "updated_at": now_iso,
                            "sources": sources,
                            "receivers": [],
                        }
                        updated_at = now_iso

    # Always merge live SQLite custom receivers on top of cached public directories
    custom_rows = await list_custom_receivers(db_path=db_path)
    custom_nodes = [normalize_custom_receiver_row(r) for r in custom_rows]

    all_receivers = custom_nodes + list(cached_payload.get("receivers") or [])
    sources_out = dict(cached_payload.get("sources") or {})
    sources_out["custom"] = {
        "status": "ok",
        "count": len(custom_nodes),
    }

    online_count = sum(1 for r in all_receivers if r.get("online"))
    streamable_count = sum(1 for r in all_receivers if r.get("streamable"))
    return {
        "total": len(all_receivers),
        "online": online_count,
        "streamable": streamable_count,
        "updated_at": updated_at or cached_payload.get("updated_at"),
        "sources": sources_out,
        "receivers": all_receivers,
    }


async def query_receivers(
    *,
    band: str | None = None,
    freq_hz: float | None = None,
    online_only: bool = False,
    streamable_only: bool = False,
    rx_type: str | None = None,
    q: str | None = None,
    limit: int | None = None,
    force_refresh: bool = False,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Return filtered receivers plus global totals and source telemetry."""
    data = await fetch_all_receivers(force_refresh=force_refresh, db_path=db_path)
    items = data["receivers"]

    if online_only:
        items = [r for r in items if r.get("online")]
    if streamable_only:
        items = [r for r in items if r.get("streamable")]
    if rx_type and rx_type.strip():
        target_type = rx_type.strip().lower()
        items = [r for r in items if str(r.get("type", "")).lower() == target_type]
    if band and band.strip():
        itu = get_itu_band_by_code(band)
        if itu:
            lo = float(itu["freq_min_hz"])
            hi = float(itu["freq_max_hz"])
            items = [r for r in items if receiver_overlaps_range(r, lo, hi)]
    if freq_hz is not None:
        items = [r for r in items if receiver_covers_frequency(r, freq_hz)]
    if q and q.strip():
        needle = q.strip().lower()
        items = [
            r
            for r in items
            if needle in str(r.get("name") or "").lower()
            or needle in str(r.get("location") or "").lower()
            or needle in str(r.get("grid") or "").lower()
            or needle in str(r.get("antenna") or "").lower()
            or needle in str(r.get("url") or "").lower()
            or needle in str(r.get("sdr_hw") or "").lower()
        ]

    # Sort: custom first, then streamable online, then highest SNR
    items.sort(
        key=lambda r: (
            0 if r.get("is_custom") else 1,
            0 if r.get("streamable") else 1,
            0 if r.get("online") else 1,
            -(float(r["snr_all"]) if r.get("snr_all") is not None else -999.0),
        )
    )

    filtered_total = len(items)
    filtered_online = sum(1 for r in items if r.get("online"))
    filtered_streamable = sum(1 for r in items if r.get("streamable"))

    if limit is not None and limit > 0:
        items = items[:limit]

    return {
        "total": filtered_total,
        "catalog_total": data["total"],
        "online": filtered_online,
        "streamable": filtered_streamable,
        "updated_at": data["updated_at"],
        "sources": data["sources"],
        "receivers": items,
    }


# ---------------------------------------------------------------------------
# SatNOGS Ground Stations & Active Orbital Transmitters
# ---------------------------------------------------------------------------


def _next_page_url(resp: httpx.Response, payload: Any) -> str | None:
    if isinstance(payload, dict) and payload.get("next"):
        return str(payload["next"])
    link_header = resp.headers.get("Link") or resp.headers.get("link")
    if link_header:
        match = _LINK_NEXT_RE.search(link_header)
        if match:
            return match.group(1)
    return None


async def fetch_satnogs_stations(
    *,
    force_refresh: bool = False,
    max_pages: int = 4,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Fetch live SatNOGS Ground Stations (up to 4 pages if paginated, 60-min SQLite cache)."""
    if not force_refresh:
        entry = await get_cache_entry(CACHE_KEY_SATNOGS_STATIONS, db_path=db_path)
        if entry and not entry["expired"]:
            return entry["payload"]

    async with _get_lock("satnogs_stations"):
        if not force_refresh:
            entry = await get_cache_entry(CACHE_KEY_SATNOGS_STATIONS, db_path=db_path)
            if entry and not entry["expired"]:
                return entry["payload"]

        raw_stations: list[dict[str, Any]] = []
        pages_fetched = 0
        error_msg: str | None = None
        next_url: str | None = SATNOGS_STATIONS_URL

        timeout = httpx.Timeout(25.0, connect=10.0)
        try:
            async with httpx.AsyncClient(
                headers=HTTP_HEADERS,
                timeout=timeout,
                follow_redirects=True,
            ) as client:
                while next_url and pages_fetched < max_pages:
                    resp = await client.get(next_url)
                    if resp.status_code != 200:
                        error_msg = f"SatNOGS stations HTTP {resp.status_code}"
                        break
                    data = resp.json()
                    page_items = data["results"] if isinstance(data, dict) else data
                    if isinstance(page_items, list):
                        raw_stations.extend(page_items)
                    pages_fetched += 1
                    next_url = _next_page_url(resp, data)
        except Exception as exc:
            error_msg = f"SatNOGS stations fetch error: {exc}"
            logger.warning(error_msg)

        if not raw_stations:
            stale = await get_cache_entry(CACHE_KEY_SATNOGS_STATIONS, db_path=db_path)
            if stale and stale["payload"].get("stations"):
                return {
                    **stale["payload"],
                    "source_status": {
                        "status": "stale_cache",
                        "error": error_msg,
                        "age_seconds": round(stale["age_seconds"], 1),
                    },
                }
            return {
                "total": 0,
                "total_all": 0,
                "online": 0,
                "testing": 0,
                "updated_at": _utc_now_iso(),
                "source_status": {"status": "error", "error": error_msg, "pages": pages_fetched},
                "stations": [],
            }

        stations: list[dict[str, Any]] = []
        online_count = 0
        testing_count = 0
        offline_count = 0

        for item in raw_stations:
            if not isinstance(item, dict):
                continue
            status_str = str(item.get("status") or "Offline")
            if status_str == "Online":
                online_count += 1
            elif status_str == "Testing":
                testing_count += 1
            else:
                offline_count += 1
                # Keep active (Online + Testing) stations in payload (~300-450 live nodes)
                continue

            lat = _safe_float(item.get("lat"))
            lon = _safe_float(item.get("lng") if item.get("lng") is not None else item.get("lon"))
            if lat is None or lon is None or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                continue

            antennas_out: list[dict[str, Any]] = []
            bands_set: set[str] = set()
            freqs: list[float] = []
            for ant in item.get("antenna") or []:
                if not isinstance(ant, dict):
                    continue
                f_min = _safe_float(ant.get("frequency"))
                f_max = _safe_float(ant.get("frequency_max"))
                band_name = _clean_text(ant.get("band"))
                if band_name:
                    bands_set.add(band_name)
                if f_min is not None and f_min > 0:
                    freqs.append(f_min)
                if f_max is not None and f_max > 0:
                    freqs.append(f_max)
                antennas_out.append(
                    {
                        "antenna_type": ant.get("antenna_type"),
                        "antenna_type_name": ant.get("antenna_type_name"),
                        "frequency": f_min,
                        "frequency_max": f_max,
                        "band": band_name or None,
                    }
                )

            stations.append(
                {
                    "id": item.get("id"),
                    "name": _clean_text(item.get("name")) or f"SatNOGS #{item.get('id')}",
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "altitude": _safe_float(item.get("altitude")),
                    "status": status_str,
                    "qthlocator": _clean_text(item.get("qthlocator")) or None,
                    "description": _clean_text(item.get("description"))[:300] or None,
                    "observations": _safe_int(item.get("observations")) or 0,
                    "antenna": antennas_out,
                    "bands": sorted(bands_set),
                    "min_freq_hz": min(freqs) if freqs else None,
                    "max_freq_hz": max(freqs) if freqs else None,
                }
            )

        stations.sort(key=lambda s: (0 if s["status"] == "Online" else 1, -int(s["observations"] or 0)))

        payload = {
            "total": len(stations),
            "total_all": len(raw_stations),
            "online": online_count,
            "testing": testing_count,
            "offline_omitted": offline_count,
            "updated_at": _utc_now_iso(),
            "source_status": {
                "status": "ok",
                "url": SATNOGS_STATIONS_URL,
                "pages": pages_fetched,
                "error": error_msg,
            },
            "stations": stations,
        }
        await set_cache(
            CACHE_KEY_SATNOGS_STATIONS,
            payload,
            ttl_seconds=SATNOGS_CACHE_TTL_SECONDS,
            db_path=db_path,
        )
        return payload


async def fetch_satnogs_transmitters(
    *,
    force_refresh: bool = False,
    max_pages: int = 4,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Fetch live active SatNOGS orbital transmitters (60-min SQLite cache)."""
    if not force_refresh:
        entry = await get_cache_entry(CACHE_KEY_SATNOGS_TRANSMITTERS, db_path=db_path)
        if entry and not entry["expired"]:
            return entry["payload"]

    async with _get_lock("satnogs_transmitters"):
        if not force_refresh:
            entry = await get_cache_entry(CACHE_KEY_SATNOGS_TRANSMITTERS, db_path=db_path)
            if entry and not entry["expired"]:
                return entry["payload"]

        raw_tx: list[dict[str, Any]] = []
        pages_fetched = 0
        error_msg: str | None = None
        next_url: str | None = SATNOGS_TRANSMITTERS_URL

        timeout = httpx.Timeout(25.0, connect=10.0)
        try:
            async with httpx.AsyncClient(
                headers=HTTP_HEADERS,
                timeout=timeout,
                follow_redirects=True,
            ) as client:
                while next_url and pages_fetched < max_pages:
                    resp = await client.get(next_url)
                    if resp.status_code != 200:
                        error_msg = f"SatNOGS transmitters HTTP {resp.status_code}"
                        break
                    data = resp.json()
                    page_items = data["results"] if isinstance(data, dict) else data
                    if isinstance(page_items, list):
                        raw_tx.extend(page_items)
                    pages_fetched += 1
                    next_url = _next_page_url(resp, data)
        except Exception as exc:
            error_msg = f"SatNOGS transmitters fetch error: {exc}"
            logger.warning(error_msg)

        if not raw_tx:
            stale = await get_cache_entry(CACHE_KEY_SATNOGS_TRANSMITTERS, db_path=db_path)
            if stale and stale["payload"].get("transmitters"):
                return {
                    **stale["payload"],
                    "source_status": {
                        "status": "stale_cache",
                        "error": error_msg,
                        "age_seconds": round(stale["age_seconds"], 1),
                    },
                }
            return {
                "total": 0,
                "updated_at": _utc_now_iso(),
                "source_status": {"status": "error", "error": error_msg, "pages": pages_fetched},
                "transmitters": [],
            }

        transmitters: list[dict[str, Any]] = []
        for item in raw_tx:
            if not isinstance(item, dict):
                continue
            dl_low = _safe_float(item.get("downlink_low"))
            dl_high = _safe_float(item.get("downlink_high")) or dl_low
            ul_low = _safe_float(item.get("uplink_low"))
            ul_high = _safe_float(item.get("uplink_high")) or ul_low
            if dl_low is None and ul_low is None:
                continue
            transmitters.append(
                {
                    "uuid": str(item.get("uuid") or ""),
                    "description": _clean_text(item.get("description")),
                    "alive": bool(item.get("alive", True)),
                    "status": str(item.get("status") or "active"),
                    "type": _clean_text(item.get("type")) or "Transmitter",
                    "downlink_low": dl_low,
                    "downlink_high": dl_high,
                    "uplink_low": ul_low,
                    "uplink_high": ul_high,
                    "mode": _clean_text(item.get("mode")) or None,
                    "baud": _safe_float(item.get("baud")),
                    "norad_cat_id": _safe_int(item.get("norad_cat_id")),
                    "sat_id": _clean_text(item.get("sat_id")) or None,
                    "service": _clean_text(item.get("service")) or None,
                    "updated": item.get("updated"),
                }
            )

        payload = {
            "total": len(transmitters),
            "updated_at": _utc_now_iso(),
            "source_status": {
                "status": "ok",
                "url": SATNOGS_TRANSMITTERS_URL,
                "pages": pages_fetched,
                "error": error_msg,
            },
            "transmitters": transmitters,
        }
        await set_cache(
            CACHE_KEY_SATNOGS_TRANSMITTERS,
            payload,
            ttl_seconds=SATNOGS_CACHE_TTL_SECONDS,
            db_path=db_path,
        )
        return payload


def filter_satnogs_transmitters(
    transmitters: list[dict[str, Any]],
    *,
    freq_hz: float | None = None,
    tolerance_hz: float = 50_000.0,
    mode: str | None = None,
    q: str | None = None,
    limit: int = 250,
) -> list[dict[str, Any]]:
    items = transmitters
    if freq_hz is not None:
        tol = max(1_000.0, float(tolerance_hz))
        matched = []
        for tx in items:
            dl_lo = tx.get("downlink_low")
            dl_hi = tx.get("downlink_high") or dl_lo
            ul_lo = tx.get("uplink_low")
            ul_hi = tx.get("uplink_high") or ul_lo
            hit = False
            if dl_lo is not None and (dl_lo - tol) <= freq_hz <= ((dl_hi or dl_lo) + tol):
                hit = True
            elif ul_lo is not None and (ul_lo - tol) <= freq_hz <= ((ul_hi or ul_lo) + tol):
                hit = True
            if hit:
                matched.append(tx)
        items = matched
    if mode and mode.strip():
        target_mode = mode.strip().lower()
        items = [t for t in items if target_mode in str(t.get("mode") or "").lower()]
    if q and q.strip():
        needle = q.strip().lower()
        items = [
            t
            for t in items
            if needle in str(t.get("description") or "").lower()
            or needle in str(t.get("service") or "").lower()
            or needle in str(t.get("mode") or "").lower()
            or needle in str(t.get("norad_cat_id") or "").lower()
            or needle in str(t.get("sat_id") or "").lower()
        ]
    return items[:limit] if limit > 0 else items


# ---------------------------------------------------------------------------
# EiBi Shortwave / VLF / LF / HF Global Schedule
# ---------------------------------------------------------------------------


def _day_matches_utc(days_field: str, utc_dt: datetime) -> bool:
    """Evaluate EiBi `Days` column against current UTC weekday (conservative if complex)."""
    raw = days_field.strip()
    if not raw:
        return True
    upper = raw.upper()
    weekday = utc_dt.weekday()  # Monday=0 .. Sunday=6

    # Handle range syntax like "Mo-Fr" or "1-5" or "Sa,Su" or "Mo,We,Fr"
    # Ignore month/date codes like "24Dec" or "Irr" conservatively unless recognizable
    tokens = [t.strip() for t in re.split(r"[,;\s]+", upper) if t.strip()]
    matched_days: set[int] = set()
    recognized_any = False

    for tok in tokens:
        if "-" in tok:
            parts = tok.split("-", 1)
            a, b = parts[0][:2], parts[1][:2]
            if a in _DAY_NAMES and b in _DAY_NAMES:
                recognized_any = True
                start_d, end_d = _DAY_NAMES[a], _DAY_NAMES[b]
                if start_d <= end_d:
                    matched_days.update(range(start_d, end_d + 1))
                else:
                    matched_days.update(range(start_d, 7))
                    matched_days.update(range(0, end_d + 1))
                continue
            if parts[0] in _DAY_NUMS and parts[1] in _DAY_NUMS:
                recognized_any = True
                start_d, end_d = _DAY_NUMS[parts[0]], _DAY_NUMS[parts[1]]
                if start_d <= end_d:
                    matched_days.update(range(start_d, end_d + 1))
                else:
                    matched_days.update(range(start_d, 7))
                    matched_days.update(range(0, end_d + 1))
                continue
        if tok[:2] in _DAY_NAMES and len(tok) <= 3:
            recognized_any = True
            matched_days.add(_DAY_NAMES[tok[:2]])
        elif all(ch in _DAY_NUMS for ch in tok):
            recognized_any = True
            for ch in tok:
                matched_days.add(_DAY_NUMS[ch])

    if not recognized_any:
        return True
    return weekday in matched_days


def is_eibi_on_air(
    time_utc: str,
    days: str = "",
    now_utc: datetime | None = None,
) -> bool:
    """Compute whether an EiBi schedule entry is currently on-air at `now_utc`.

    Properly handles 24h windows (`0000-2400`), standard daytime windows (`0730-0830`),
    and midnight wraparounds (`2200-0400`).
    """
    if not time_utc:
        return False
    dt = now_utc or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)

    now_hhmm = dt.hour * 100 + dt.minute
    ranges = _TIME_RANGE_RE.findall(time_utc)
    if not ranges:
        return False

    time_hit = False
    for start_s, end_s in ranges:
        start_hhmm = int(start_s)
        end_hhmm = int(end_s)
        if start_hhmm == 0 and end_hhmm == 2400:
            time_hit = True
            break
        if start_hhmm <= end_hhmm:
            if start_hhmm <= now_hhmm < end_hhmm or (end_hhmm == 2400 and now_hhmm >= start_hhmm):
                time_hit = True
                break
        else:
            # Midnight wraparound (e.g. 2200-0400)
            if now_hhmm >= start_hhmm or now_hhmm < end_hhmm:
                time_hit = True
                break

    if not time_hit:
        return False
    return _day_matches_utc(days, dt)


def parse_eibi_csv(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Parse EiBi semicolon-separated CSV (stripping `:width` suffixes from headers)."""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1", errors="replace")

    reader = csv.reader(io.StringIO(text), delimiter=";")
    try:
        raw_header = next(reader)
    except StopIteration:
        return []

    headers = [col.split(":", 1)[0].strip().lower() for col in raw_header]
    col_idx = {name: idx for idx, name in enumerate(headers) if name}

    idx_khz = col_idx.get("khz", 0)
    idx_time = col_idx.get("time(utc)", 1)
    idx_days = col_idx.get("days", 2)
    idx_itu = col_idx.get("itu", 3)
    idx_station = col_idx.get("station", 4)
    idx_lng = col_idx.get("lng", 5)
    idx_target = col_idx.get("target", 6)
    idx_remarks = col_idx.get("remarks", 7)

    entries: list[dict[str, Any]] = []
    for row in reader:
        if not row or len(row) <= idx_station:
            continue
        khz_val = _safe_float(row[idx_khz])
        if khz_val is None or khz_val <= 0:
            continue
        station = row[idx_station].strip()
        if not station:
            continue
        entries.append(
            {
                "freq_khz": round(khz_val, 3),
                "freq_hz": int(round(khz_val * 1_000.0)),
                "time_utc": row[idx_time].strip() if idx_time < len(row) else "",
                "days": row[idx_days].strip() if idx_days < len(row) else "",
                "itu": row[idx_itu].strip() if idx_itu < len(row) else "",
                "station": station,
                "language": row[idx_lng].strip() if idx_lng < len(row) else "",
                "target": row[idx_target].strip() if idx_target < len(row) else "",
                "remarks": row[idx_remarks].strip() if idx_remarks < len(row) else "",
            }
        )
    return entries


async def fetch_eibi_schedule(
    *,
    force_refresh: bool = False,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Fetch live EiBi global shortwave schedule (sked-b26.csv -> sked-a26.csv fallback, 60-min cache)."""
    if not force_refresh:
        entry = await get_cache_entry(CACHE_KEY_EIBI, db_path=db_path)
        if entry and not entry["expired"]:
            return entry["payload"]

    async with _get_lock("eibi"):
        if not force_refresh:
            entry = await get_cache_entry(CACHE_KEY_EIBI, db_path=db_path)
            if entry and not entry["expired"]:
                return entry["payload"]

        errors: list[str] = []
        entries: list[dict[str, Any]] = []
        used_schedule = ""
        used_url = ""

        timeout = httpx.Timeout(25.0, connect=10.0)
        async with httpx.AsyncClient(
            headers=HTTP_HEADERS,
            timeout=timeout,
            follow_redirects=True,
        ) as client:
            for name, url in EIBI_URLS:
                try:
                    resp = await client.get(url)
                    if resp.status_code == 200 and len(resp.content) > 1000:
                        parsed = parse_eibi_csv(resp.content)
                        if parsed:
                            entries = parsed
                            used_schedule = name
                            used_url = url
                            break
                        errors.append(f"{name}: parsed 0 rows")
                    else:
                        errors.append(f"{name}: HTTP {resp.status_code}")
                except Exception as exc:
                    errors.append(f"{name}: {exc}")

        if not entries:
            stale = await get_cache_entry(CACHE_KEY_EIBI, db_path=db_path)
            if stale and stale["payload"].get("entries"):
                return {
                    **stale["payload"],
                    "source_status": {
                        "status": "stale_cache",
                        "errors": errors,
                        "age_seconds": round(stale["age_seconds"], 1),
                    },
                }
            return {
                "total": 0,
                "schedule": "",
                "updated_at": _utc_now_iso(),
                "source_status": {"status": "error", "errors": errors},
                "entries": [],
            }

        payload = {
            "total": len(entries),
            "schedule": used_schedule,
            "updated_at": _utc_now_iso(),
            "source_status": {
                "status": "ok",
                "schedule": used_schedule,
                "url": used_url,
                "fallback_errors": errors or None,
            },
            "entries": entries,
        }
        await set_cache(
            CACHE_KEY_EIBI,
            payload,
            ttl_seconds=EIBI_CACHE_TTL_SECONDS,
            db_path=db_path,
        )
        return payload


async def query_eibi(
    *,
    freq_khz: float | None = None,
    tolerance_khz: float = 15.0,
    on_air_only: bool = False,
    q: str | None = None,
    limit: int = 200,
    force_refresh: bool = False,
    now_utc: datetime | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Query EiBi entries and compute live `on_air_now` dynamically against current UTC."""
    data = await fetch_eibi_schedule(force_refresh=force_refresh, db_path=db_path)
    dt = now_utc or datetime.now(timezone.utc)
    tol = max(0.0, float(tolerance_khz))
    needle = q.strip().lower() if q and q.strip() else None

    matched: list[dict[str, Any]] = []
    on_air_total = 0

    for item in data.get("entries") or []:
        if freq_khz is not None:
            if abs(float(item["freq_khz"]) - freq_khz) > tol:
                continue
        if needle:
            if not (
                needle in item["station"].lower()
                or needle in item["itu"].lower()
                or needle in item["language"].lower()
                or needle in item["target"].lower()
                or needle in item["remarks"].lower()
            ):
                continue

        on_air = is_eibi_on_air(item.get("time_utc", ""), item.get("days", ""), now_utc=dt)
        if on_air:
            on_air_total += 1
        if on_air_only and not on_air:
            continue

        matched.append({**item, "on_air_now": on_air})

    if freq_khz is not None:
        matched.sort(key=lambda e: (0 if e["on_air_now"] else 1, abs(e["freq_khz"] - freq_khz)))
    else:
        matched.sort(key=lambda e: (0 if e["on_air_now"] else 1, e["freq_khz"]))

    total_matched = len(matched)
    if limit > 0:
        matched = matched[:limit]

    return {
        "total": total_matched,
        "catalog_total": data.get("total", 0),
        "on_air_count": on_air_total,
        "schedule": data.get("schedule", ""),
        "utc": dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "updated_at": data.get("updated_at"),
        "source_status": data.get("source_status"),
        "entries": matched,
    }
