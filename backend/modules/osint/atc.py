"""Dynamic Aircraft ATC Sector, OurAirports Global VHF, LOS SDR & Regional HF VOLMET Resolver."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import math
import weakref
from typing import Any

import httpx

from backend.core.geo import haversine_km, solar_position
from backend.database import get_cache, set_cache
from backend.modules.osint import DEFAULT_HTTP_HEADERS, is_valid_coord, safe_float, safe_int, utc_now_iso
from backend.modules.rf.catalog import fetch_all_receivers, receiver_covers_frequency

logger = logging.getLogger("redeemed.osint.atc")

OURAIRPORTS_AIRPORTS_URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"
OURAIRPORTS_FREQS_URL = "https://davidmegginson.github.io/ourairports-data/airport-frequencies.csv"

OURAIRPORTS_CACHE_KEY = "osint:atc:ourairports_v2"
OURAIRPORTS_CACHE_TTL_SECONDS = 86400.0  # 24 hours

_GRID_DEG = 2.0

# Process-local spatial index built from cached/fetched OurAirports catalog
_MEM_AIRPORTS: list[dict[str, Any]] | None = None
_MEM_GRID: dict[tuple[int, int], list[dict[str, Any]]] | None = None
_MEM_LOADED_AT: str | None = None
_MEM_SOURCE_INFO: dict[str, Any] = {}

_LOOP_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def _get_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _LOOP_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _LOOP_LOCKS[loop] = lock
    return lock


# Canonical frequency ordering & normalization
_KIND_PRIORITY: dict[str, int] = {
    "TWR": 1,
    "APP": 2,
    "DEP": 3,
    "CNTR": 4,
    "ATIS": 5,
    "GND": 6,
    "CLD": 7,
    "CTAF": 8,
    "UNIC": 9,
}

# Global En-Route ARTCC / FIR table (centroid lat/lon + real published primary en-route VHF sector freq)
_GLOBAL_ARTCCS: tuple[dict[str, Any], ...] = (
    # 20 CONUS FAA ARTCCs
    {"code": "ZAB", "name": "Albuquerque ARTCC", "region": "US", "lat": 35.17, "lon": -106.56, "freq_mhz": 132.450},
    {"code": "ZAU", "name": "Chicago ARTCC", "region": "US", "lat": 41.78, "lon": -88.33, "freq_mhz": 134.875},
    {"code": "ZBW", "name": "Boston ARTCC", "region": "US", "lat": 42.73, "lon": -71.48, "freq_mhz": 128.050},
    {"code": "ZDC", "name": "Washington ARTCC", "region": "US", "lat": 39.10, "lon": -77.54, "freq_mhz": 133.975},
    {"code": "ZDV", "name": "Denver ARTCC", "region": "US", "lat": 40.19, "lon": -105.13, "freq_mhz": 132.850},
    {"code": "ZFW", "name": "Fort Worth ARTCC", "region": "US", "lat": 32.83, "lon": -97.07, "freq_mhz": 132.975},
    {"code": "ZHU", "name": "Houston ARTCC", "region": "US", "lat": 29.96, "lon": -95.33, "freq_mhz": 128.075},
    {"code": "ZID", "name": "Indianapolis ARTCC", "region": "US", "lat": 39.74, "lon": -86.28, "freq_mhz": 128.375},
    {"code": "ZJX", "name": "Jacksonville ARTCC", "region": "US", "lat": 30.70, "lon": -81.91, "freq_mhz": 127.825},
    {"code": "ZKC", "name": "Kansas City ARTCC", "region": "US", "lat": 38.88, "lon": -94.79, "freq_mhz": 133.800},
    {"code": "ZLA", "name": "Los Angeles ARTCC", "region": "US", "lat": 34.60, "lon": -118.08, "freq_mhz": 135.500},
    {"code": "ZLC", "name": "Salt Lake City ARTCC", "region": "US", "lat": 40.79, "lon": -111.95, "freq_mhz": 132.450},
    {"code": "ZMA", "name": "Miami ARTCC", "region": "US", "lat": 25.82, "lon": -80.32, "freq_mhz": 132.250},
    {"code": "ZME", "name": "Memphis ARTCC", "region": "US", "lat": 35.07, "lon": -89.96, "freq_mhz": 132.425},
    {"code": "ZMP", "name": "Minneapolis ARTCC", "region": "US", "lat": 44.64, "lon": -93.15, "freq_mhz": 134.750},
    {"code": "ZNY", "name": "New York ARTCC", "region": "US", "lat": 40.79, "lon": -73.10, "freq_mhz": 132.150},
    {"code": "ZOA", "name": "Oakland ARTCC", "region": "US", "lat": 37.54, "lon": -122.02, "freq_mhz": 134.550},
    {"code": "ZOB", "name": "Cleveland ARTCC", "region": "US", "lat": 41.30, "lon": -82.21, "freq_mhz": 133.875},
    {"code": "ZSE", "name": "Seattle ARTCC", "region": "US", "lat": 47.29, "lon": -122.19, "freq_mhz": 134.250},
    {"code": "ZTL", "name": "Atlanta ARTCC", "region": "US", "lat": 33.38, "lon": -84.30, "freq_mhz": 132.975},
    # Alaska & Hawaii
    {"code": "ZAN", "name": "Anchorage ARTCC", "region": "US", "lat": 61.22, "lon": -149.78, "freq_mhz": 132.500},
    {"code": "ZHN", "name": "Honolulu Control Facility", "region": "US", "lat": 21.33, "lon": -157.92, "freq_mhz": 126.500},
    # Canada ACCs
    {"code": "CZUL", "name": "Montreal ACC", "region": "CA", "lat": 45.47, "lon": -73.74, "freq_mhz": 132.850},
    {"code": "CZYZ", "name": "Toronto ACC", "region": "CA", "lat": 43.68, "lon": -79.63, "freq_mhz": 132.800},
    {"code": "CZQM", "name": "Moncton ACC", "region": "CA", "lat": 46.11, "lon": -64.68, "freq_mhz": 132.200},
    {"code": "CZQX", "name": "Gander Domestic ACC", "region": "CA", "lat": 48.95, "lon": -54.57, "freq_mhz": 132.100},
    {"code": "CZVR", "name": "Vancouver ACC", "region": "CA", "lat": 49.19, "lon": -123.18, "freq_mhz": 133.800},
    {"code": "CZEG", "name": "Edmonton ACC", "region": "CA", "lat": 53.31, "lon": -113.58, "freq_mhz": 132.850},
    {"code": "CZWG", "name": "Winnipeg ACC", "region": "CA", "lat": 49.91, "lon": -97.24, "freq_mhz": 132.250},
    # Europe ACCs / UACs
    {"code": "EGTT", "name": "London ACC", "region": "EU", "lat": 50.87, "lon": -1.25, "freq_mhz": 132.605},
    {"code": "EGPX", "name": "Scottish ACC", "region": "EU", "lat": 55.51, "lon": -4.59, "freq_mhz": 133.800},
    {"code": "LFFF", "name": "Paris ACC", "region": "EU", "lat": 48.72, "lon": 2.38, "freq_mhz": 132.380},
    {"code": "EDGG", "name": "Langen Radar ACC", "region": "EU", "lat": 50.03, "lon": 8.66, "freq_mhz": 132.230},
    {"code": "EDYY", "name": "Maastricht UAC", "region": "EU", "lat": 50.91, "lon": 5.77, "freq_mhz": 132.855},
    {"code": "LSAS", "name": "Swiss Radar / Zurich ACC", "region": "EU", "lat": 47.45, "lon": 8.55, "freq_mhz": 133.900},
    {"code": "LIRR", "name": "Rome ACC", "region": "EU", "lat": 41.80, "lon": 12.59, "freq_mhz": 128.800},
    {"code": "LECM", "name": "Madrid ACC", "region": "EU", "lat": 40.46, "lon": -3.56, "freq_mhz": 133.750},
    {"code": "EPWW", "name": "Warsaw ACC", "region": "EU", "lat": 52.17, "lon": 20.97, "freq_mhz": 134.225},
    # Asia & Middle East ACCs
    {"code": "RJJJ", "name": "Tokyo ACC", "region": "APAC", "lat": 35.80, "lon": 139.42, "freq_mhz": 132.450},
    {"code": "RKRR", "name": "Incheon ACC", "region": "APAC", "lat": 37.46, "lon": 126.44, "freq_mhz": 132.300},
    {"code": "RCAA", "name": "Taipei ACC", "region": "APAC", "lat": 25.08, "lon": 121.23, "freq_mhz": 126.700},
    {"code": "ZSHA", "name": "Shanghai ACC", "region": "APAC", "lat": 31.14, "lon": 121.81, "freq_mhz": 132.650},
    {"code": "OMAE", "name": "Emirates ACC", "region": "ME", "lat": 24.43, "lon": 54.65, "freq_mhz": 132.150},
)


def _canonical_freq_kind(raw_type: str) -> str | None:
    t = (raw_type or "").strip().upper()
    if not t:
        return None
    if t.startswith(("TWR", "TOWER")):
        return "TWR"
    if t.startswith(("APP", "A/D", "ARR", "TMA", "RDR", "DIR")):
        return "APP"
    if t.startswith("DEP"):
        return "DEP"
    if t.startswith(("CNTR", "ACC", "ARTCC", "CTR")):
        return "CNTR"
    if t.startswith(("ATIS", "AWOS", "ASOS")):
        return "ATIS"
    if t.startswith(("GND", "RMP", "APRON")):
        return "GND"
    if t.startswith(("CLD", "CLNC", "DEL")):
        return "CLD"
    if t.startswith(("CTAF", "AFIS", "INFO", "FSS")):
        return "CTAF"
    if t.startswith("UNIC"):
        return "UNIC"
    return None


def _build_spatial_grid(airports: list[dict[str, Any]]) -> dict[tuple[int, int], list[dict[str, Any]]]:
    grid: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for ap in airports:
        cy = int(math.floor(ap["lat"] / _GRID_DEG))
        cx = int(math.floor(ap["lon"] / _GRID_DEG))
        grid.setdefault((cy, cx), []).append(ap)
    return grid


async def load_ourairports_catalog(*, force_refresh: bool = False) -> tuple[list[dict[str, Any]], dict[tuple[int, int], list[dict[str, Any]]], dict[str, Any]]:
    """Load & index OurAirports global controlled VHF airports (24h SQLite + in-memory spatial grid)."""
    global _MEM_AIRPORTS, _MEM_GRID, _MEM_LOADED_AT, _MEM_SOURCE_INFO

    if not force_refresh and _MEM_AIRPORTS is not None and _MEM_GRID is not None:
        return _MEM_AIRPORTS, _MEM_GRID, dict(_MEM_SOURCE_INFO, memory_hit=True)

    async with _get_lock():
        if not force_refresh and _MEM_AIRPORTS is not None and _MEM_GRID is not None:
            return _MEM_AIRPORTS, _MEM_GRID, dict(_MEM_SOURCE_INFO, memory_hit=True)

        if not force_refresh:
            cached = await get_cache(OURAIRPORTS_CACHE_KEY)
            if isinstance(cached, dict) and isinstance(cached.get("airports"), list) and cached["airports"]:
                _MEM_AIRPORTS = cached["airports"]
                _MEM_GRID = _build_spatial_grid(_MEM_AIRPORTS)
                _MEM_LOADED_AT = cached.get("updated_at") or utc_now_iso()
                _MEM_SOURCE_INFO = {
                    "ok": True,
                    "cached": True,
                    "airport_count": len(_MEM_AIRPORTS),
                    "updated_at": _MEM_LOADED_AT,
                    "urls": [OURAIRPORTS_AIRPORTS_URL, OURAIRPORTS_FREQS_URL],
                }
                return _MEM_AIRPORTS, _MEM_GRID, dict(_MEM_SOURCE_INFO)

        try:
            async with httpx.AsyncClient(
                timeout=35.0,
                follow_redirects=True,
                headers=DEFAULT_HTTP_HEADERS,
            ) as client:
                r_air, r_frq = await asyncio.gather(
                    client.get(OURAIRPORTS_AIRPORTS_URL),
                    client.get(OURAIRPORTS_FREQS_URL),
                )
                r_air.raise_for_status()
                r_frq.raise_for_status()
                air_text = r_air.text
                frq_text = r_frq.text
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            logger.warning("OurAirports CSV download failed: %s", err)
            stale = await get_cache(OURAIRPORTS_CACHE_KEY, allow_expired=True)
            if isinstance(stale, dict) and isinstance(stale.get("airports"), list) and stale["airports"]:
                _MEM_AIRPORTS = stale["airports"]
                _MEM_GRID = _build_spatial_grid(_MEM_AIRPORTS)
                _MEM_LOADED_AT = stale.get("updated_at") or utc_now_iso()
                _MEM_SOURCE_INFO = {
                    "ok": False,
                    "stale_fallback": True,
                    "airport_count": len(_MEM_AIRPORTS),
                    "updated_at": _MEM_LOADED_AT,
                    "error": err,
                }
                return _MEM_AIRPORTS, _MEM_GRID, dict(_MEM_SOURCE_INFO)
            return [], {}, {"ok": False, "airport_count": 0, "error": err}

        # Parse frequencies first so we only keep airports that have valid VHF airband ATC channels
        freqs_by_ident: dict[str, list[dict[str, Any]]] = {}
        seen_freq_keys: dict[str, set[tuple[str, int]]] = {}
        for row in csv.DictReader(io.StringIO(frq_text)):
            ident = (row.get("airport_ident") or "").strip().upper()
            if not ident:
                continue
            freq_mhz = safe_float(row.get("frequency_mhz"))
            if freq_mhz is None or not (108.0 <= freq_mhz <= 137.0):
                continue
            raw_type = (row.get("type") or "").strip().upper()
            kind = _canonical_freq_kind(raw_type)
            if kind is None:
                continue
            freq_hz = int(round(freq_mhz * 1_000_000.0))
            seen = seen_freq_keys.setdefault(ident, set())
            dedup_key = (kind, freq_hz)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            freqs_by_ident.setdefault(ident, []).append(
                {
                    "type": raw_type,
                    "kind": kind,
                    "description": (row.get("description") or raw_type).strip()[:64],
                    "freq_mhz": round(freq_mhz, 4),
                    "freq_hz": freq_hz,
                }
            )

        airports: list[dict[str, Any]] = []
        allowed_types = {"large_airport", "medium_airport", "small_airport"}
        for row in csv.DictReader(io.StringIO(air_text)):
            ident = (row.get("ident") or "").strip().upper()
            f_list = freqs_by_ident.get(ident)
            if not f_list:
                continue
            ap_type = (row.get("type") or "").strip().lower()
            if ap_type not in allowed_types:
                continue
            lat = safe_float(row.get("latitude_deg"))
            lon = safe_float(row.get("longitude_deg"))
            if lat is None or lon is None or not is_valid_coord(lat, lon):
                continue

            f_list.sort(key=lambda f: (_KIND_PRIORITY.get(f["kind"], 99), f["freq_hz"]))
            icao_code = (row.get("icao_code") or "").strip().upper() or ident
            airports.append(
                {
                    "ident": ident,
                    "icao": icao_code,
                    "name": (row.get("name") or ident).strip(),
                    "airport_type": ap_type,
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "elevation_ft": safe_int(row.get("elevation_ft")),
                    "municipality": (row.get("municipality") or "").strip(),
                    "country": (row.get("iso_country") or "").strip().upper(),
                    "frequencies": f_list[:14],
                }
            )

        updated_at = utc_now_iso()
        await set_cache(
            OURAIRPORTS_CACHE_KEY,
            {"updated_at": updated_at, "airports": airports},
            ttl_seconds=OURAIRPORTS_CACHE_TTL_SECONDS,
        )
        _MEM_AIRPORTS = airports
        _MEM_GRID = _build_spatial_grid(airports)
        _MEM_LOADED_AT = updated_at
        _MEM_SOURCE_INFO = {
            "ok": True,
            "cached": False,
            "airport_count": len(airports),
            "updated_at": updated_at,
            "urls": [OURAIRPORTS_AIRPORTS_URL, OURAIRPORTS_FREQS_URL],
        }
        logger.info("Indexed %d live OurAirports VHF-controlled airports.", len(airports))
        return _MEM_AIRPORTS, _MEM_GRID, dict(_MEM_SOURCE_INFO)


def _find_nearby_airports(
    grid: dict[tuple[int, int], list[dict[str, Any]]],
    lat: float,
    lon: float,
    radius_km: float,
) -> list[tuple[float, dict[str, Any]]]:
    """Fast spatial-grid lookup of all VHF-controlled airports within radius_km."""
    lat_span = int(math.ceil((radius_km / 111.0) / _GRID_DEG)) + 1
    cos_lat = max(0.15, math.cos(math.radians(lat)))
    lon_span = int(math.ceil((radius_km / (111.0 * cos_lat)) / _GRID_DEG)) + 1
    cy0 = int(math.floor(lat / _GRID_DEG))
    cx0 = int(math.floor(lon / _GRID_DEG))

    hits: list[tuple[float, dict[str, Any]]] = []
    # Wrap longitude grid cells across the antimeridian (-180 / +180)
    min_cx = int(math.floor(-180.0 / _GRID_DEG))
    max_cx = int(math.floor(179.9999 / _GRID_DEG))
    cx_width = max_cx - min_cx + 1

    for dy in range(-lat_span, lat_span + 1):
        cy = cy0 + dy
        for dx in range(-lon_span, lon_span + 1):
            cx = ((cx0 + dx - min_cx) % cx_width) + min_cx
            bucket = grid.get((cy, cx))
            if not bucket:
                continue
            for ap in bucket:
                d = haversine_km(lat, lon, ap["lat"], ap["lon"])
                if d <= radius_km:
                    hits.append((d, ap))

    hits.sort(key=lambda pair: pair[0])
    return hits


async def find_cached_nearest_airport(
    lat: float,
    lon: float,
    *,
    max_km: float = 15.0,
) -> dict[str, Any] | None:
    """Return nearest airport within max_km using in-memory or cached OurAirports grid without blocking on network."""
    global _MEM_AIRPORTS, _MEM_GRID, _MEM_LOADED_AT, _MEM_SOURCE_INFO

    grid = _MEM_GRID
    if grid is None:
        cached = await get_cache(OURAIRPORTS_CACHE_KEY, allow_expired=True)
        if not (isinstance(cached, dict) and isinstance(cached.get("airports"), list) and cached["airports"]):
            cached = await get_cache("osint:atc:ourairports_v1", allow_expired=True)
        if isinstance(cached, dict) and isinstance(cached.get("airports"), list) and cached["airports"]:
            _MEM_AIRPORTS = cached["airports"]
            _MEM_GRID = _build_spatial_grid(_MEM_AIRPORTS)
            _MEM_LOADED_AT = cached.get("updated_at") or utc_now_iso()
            grid = _MEM_GRID

    if not grid:
        return None

    hits = _find_nearby_airports(grid, lat, lon, max_km)
    if not hits:
        return None
    best = _select_best_airport(hits, preferred_kinds={"TWR", "APP", "CTAF"}, prefer_major=False)
    if best is None:
        return None
    dist_km, ap = best
    return {
        "icao": ap.get("icao") or ap["ident"],
        "ident": ap["ident"],
        "name": ap["name"],
        "distance_km": round(dist_km, 2),
        "elevation_ft": ap.get("elevation_ft"),
    }


def _select_best_airport(
    candidates: list[tuple[float, dict[str, Any]]],
    *,
    preferred_kinds: set[str],
    prefer_major: bool = True,
) -> tuple[float, dict[str, Any]] | None:
    if not candidates:
        return None
    best: tuple[float, float, dict[str, Any]] | None = None
    for dist_km, ap in candidates:
        kinds = {f["kind"] for f in ap["frequencies"]}
        has_pref = bool(kinds & preferred_kinds)
        ap_type = ap["airport_type"]
        if prefer_major:
            size_penalty = 0.0 if ap_type == "large_airport" else (8.0 if ap_type == "medium_airport" else 28.0)
        else:
            size_penalty = 0.0 if ap_type == "large_airport" else (4.0 if ap_type == "medium_airport" else 12.0)
        freq_penalty = 0.0 if has_pref else 18.0
        score = dist_km + size_penalty + freq_penalty
        if best is None or score < best[0]:
            best = (score, dist_km, ap)
    return (best[1], best[2]) if best is not None else None


def _pick_primary_freq(ap: dict[str, Any], order: tuple[str, ...]) -> dict[str, Any] | None:
    for wanted in order:
        for f in ap["frequencies"]:
            if f["kind"] == wanted:
                return f
    return ap["frequencies"][0] if ap["frequencies"] else None


def _nearest_artcc(lat: float, lon: float, max_km: float = 950.0) -> dict[str, Any] | None:
    best: tuple[float, dict[str, Any]] | None = None
    for center in _GLOBAL_ARTCCS:
        d = haversine_km(lat, lon, center["lat"], center["lon"])
        if d <= max_km and (best is None or d < best[0]):
            best = (d, center)
    if best is None:
        return None
    dist_km, c = best
    return {
        "code": c["code"],
        "name": c["name"],
        "region": c["region"],
        "freq_mhz": c["freq_mhz"],
        "freq_hz": int(round(c["freq_mhz"] * 1_000_000.0)),
        "distance_km": round(dist_km, 1),
    }


def _classify_oceanic_mwara(lat: float, lon: float) -> dict[str, str]:
    """Classify open-ocean position into ICAO MWARA Oceanic HF ATC region."""
    if lat >= 20.0 and -68.0 <= lon <= -8.0:
        return {
            "code": "NAT",
            "name": "NAT North Atlantic Oceanic (Gander / Shanwick)",
        }
    if 5.0 <= lat < 28.0 and -92.0 <= lon < -55.0:
        return {
            "code": "CAR",
            "name": "CAR Caribbean / West Atlantic Oceanic (New York / Piarco)",
        }
    if lat < 20.0 and -60.0 <= lon <= 18.0:
        return {
            "code": "SAT",
            "name": "SAT South Atlantic Oceanic (Recife / Dakar / Sal)",
        }
    if lat >= 15.0 and (lon < -115.0 or lon > 135.0):
        return {
            "code": "NP/CEP",
            "name": "NP / CEP North & Central East Pacific Oceanic (Oakland / Tokyo)",
        }
    if lat < 15.0 and (lon < -75.0 or lon > 135.0):
        return {
            "code": "SP",
            "name": "SP South Pacific Oceanic (Auckland / Nadi / Tahiti)",
        }
    if lat < 32.0 and -20.0 <= lon <= 65.0:
        return {
            "code": "AFI",
            "name": "AFI Africa / Indian Ocean Oceanic",
        }
    return {
        "code": "MID/SEA",
        "name": "MID / SEA Middle East & Southeast Asia Oceanic",
    }


def _local_solar_elevation_deg(lat: float, lon: float) -> float:
    pos = solar_position()
    dec_rad = math.radians(float(pos["declination_deg"]))
    sub_lon = float(pos["subsolar_lon"])
    phi = math.radians(lat)
    ha = math.radians(lon - sub_lon)
    sin_el = math.sin(phi) * math.sin(dec_rad) + math.cos(phi) * math.cos(dec_rad) * math.cos(ha)
    return round(math.degrees(math.asin(max(-1.0, min(1.0, sin_el)))), 2)


def _hf_channel(
    freq_khz: float,
    label: str,
    kind: str,
    note: str,
) -> dict[str, Any]:
    freq_hz = int(round(freq_khz * 1000.0))
    return {
        "freq_hz": freq_hz,
        "freq_khz": round(freq_khz, 1),
        "freq_mhz": round(freq_khz / 1000.0, 4),
        "mode": "usb",
        "passband": {"low": 150, "high": 2850},
        "label": label,
        "kind": kind,
        "note": note,
    }


def _build_regional_hf_channels(
    lat: float,
    lon: float,
    *,
    is_daylight: bool,
    is_military: bool,
    oceanic_code: str | None = None,
) -> list[dict[str, Any]]:
    """
    Build solar-propagation-aware list of ACTUALLY ACTIVE 24/7 Regional HF ATC,
    VOLMET weather, and Military aviation USB voice channels.
    """
    # North Atlantic oceanic corridor gets both Gander/NY + Shannon VOLMET + NAT MWARA
    if oceanic_code == "NAT":
        channels = [
            _hf_channel(
                10051.0 if is_daylight else 6604.0,
                "Gander / New York Atlantic VOLMET",
                "volmet",
                "24/7 continuous North Atlantic aviation weather broadcast (USB)",
            ),
            _hf_channel(
                8957.0 if is_daylight else 5505.0,
                "Shannon VOLMET",
                "volmet",
                "24/7 continuous European & East Atlantic aviation weather (USB)",
            ),
            _hf_channel(
                8906.0 if is_daylight else 5598.0,
                "NAT MWARA Oceanic HF ATC",
                "hf_atc",
                "Gander / Shanwick North Atlantic oceanic voice control (USB)",
            ),
        ]
        if is_military:
            channels.insert(
                0,
                _hf_channel(
                    11232.0 if is_daylight else 6754.0,
                    "Trenton Military (CHR)",
                    "mil_hf",
                    "24/7 continuous Canadian/NORAD military aviation voice & weather",
                ),
            )
        return channels[:3]

    # Americas & Western Atlantic (-140 <= lon < -30)
    if -140.0 <= lon < -30.0:
        if is_military:
            return [
                _hf_channel(
                    11232.0 if is_daylight else 6754.0,
                    "Trenton Military (CHR)",
                    "mil_hf",
                    "24/7 continuous Canadian/NORAD military aviation weather & voice",
                ),
                _hf_channel(
                    11175.0 if is_daylight else 8992.0,
                    "USAF HFGCS Global",
                    "mil_hf",
                    "USAF High Frequency Global Communications System (airborne command & EAM)",
                ),
                _hf_channel(
                    10051.0 if is_daylight else 6604.0,
                    "Gander / New York Atlantic VOLMET",
                    "volmet",
                    "24/7 continuous North Atlantic / Americas aviation weather",
                ),
            ]
        mwara_khz = (8846.0 if is_daylight else 5520.0) if lat < 28.0 else (8906.0 if is_daylight else 5598.0)
        mwara_lbl = "CAR MWARA Oceanic HF ATC" if lat < 28.0 else "NAT MWARA Oceanic HF ATC"
        return [
            _hf_channel(
                10051.0 if is_daylight else 6604.0,
                "Gander / New York Atlantic VOLMET",
                "volmet",
                "24/7 continuous North Atlantic & Eastern Americas aviation weather",
            ),
            _hf_channel(
                mwara_khz,
                mwara_lbl,
                "hf_atc",
                "Active ICAO regional HF en-route/oceanic air traffic control",
            ),
            _hf_channel(
                13270.0 if is_daylight else 3485.0,
                "New York / Gander VOLMET Alt",
                "volmet",
                "High-band daytime / low-band nighttime Atlantic VOLMET relay",
            ),
        ]

    # Europe / East Atlantic / Mediterranean / Africa (-30 <= lon < 60)
    if -30.0 <= lon < 60.0:
        if is_military:
            return [
                _hf_channel(
                    11253.0 if is_daylight else 5450.0,
                    "RAF Volmet Military",
                    "mil_hf",
                    "24/7 UK Royal Air Force continuous military aviation voice broadcast",
                ),
                _hf_channel(
                    8957.0 if is_daylight else 5505.0,
                    "Shannon VOLMET",
                    "volmet",
                    "24/7 continuous European & Atlantic aviation weather",
                ),
                _hf_channel(
                    11175.0 if is_daylight else 4724.0,
                    "USAF HFGCS Europe",
                    "mil_hf",
                    "USAF HFGCS European/Atlantic tactical command relay",
                ),
            ]
        return [
            _hf_channel(
                8957.0 if is_daylight else 5505.0,
                "Shannon VOLMET",
                "volmet",
                "24/7 continuous European & North Atlantic aviation weather",
            ),
            _hf_channel(
                8891.0 if is_daylight else 5616.0,
                "NAT East MWARA HF ATC",
                "hf_atc",
                "Shanwick / Santa Maria East Atlantic oceanic ATC",
            ),
            _hf_channel(
                13264.0 if is_daylight else 3413.0,
                "Shannon VOLMET Alt",
                "volmet",
                "High-band daytime / low-band nighttime European VOLMET relay",
            ),
        ]

    # Asia & Pacific (lon >= 60 or lon < -140)
    primary_volmet = "Tokyo VOLMET" if lon >= 60.0 else "Honolulu VOLMET"
    secondary_volmet = "Honolulu VOLMET" if lon >= 60.0 else "Tokyo VOLMET"
    channels = [
        _hf_channel(
            8828.0 if is_daylight else 6679.0,
            primary_volmet,
            "volmet",
            "24/7 continuous Asia-Pacific aviation weather broadcast",
        ),
        _hf_channel(
            8915.0 if is_daylight else 5628.0,
            "NP / CWP MWARA Pacific HF ATC",
            "hf_atc",
            "North & Central West Pacific ICAO oceanic HF ATC",
        ),
    ]
    if is_military:
        channels.append(
            _hf_channel(
                11175.0 if is_daylight else 8992.0,
                "USAF HFGCS Pacific",
                "mil_hf",
                "USAF HFGCS Pacific theater airborne command & EAM relay",
            )
        )
    else:
        channels.append(
            _hf_channel(
                13282.0 if is_daylight else 6679.0,
                f"{secondary_volmet} High/Alt",
                "volmet",
                "24/7 trans-Pacific high-band aviation weather relay",
            )
        )
    return channels


async def _find_live_vhf_sdrs_in_los(
    lat: float,
    lon: float,
    los_km: float,
    target_freq_hz: int | None,
) -> list[dict[str, Any]]:
    """
    Query live federated SDR catalog and return ONLY online, streamable
    KiwiSDR / Web-888 receivers that physically cover target_freq_hz AND sit
    strictly within the aircraft's computed radio Line-of-Sight horizon (los_km).
    """
    if target_freq_hz is None or not (108_000_000 <= target_freq_hz <= 137_000_000):
        return []

    try:
        catalog = await fetch_all_receivers(force_refresh=False)
        receivers = catalog.get("receivers") if isinstance(catalog, dict) else []
    except Exception as exc:
        logger.warning("Failed to query RF SDR catalog for VHF LOS check: %s", exc)
        return []

    matches: list[tuple[int, float, dict[str, Any]]] = []
    for rx in receivers:
        if not isinstance(rx, dict):
            continue
        if not rx.get("online") or not rx.get("streamable"):
            continue
        rx_type = str(rx.get("type") or "").lower()
        if rx_type not in {"kiwisdr", "web888"}:
            continue
        rx_lat = safe_float(rx.get("lat"))
        rx_lon = safe_float(rx.get("lon"))
        if rx_lat is None or rx_lon is None or not is_valid_coord(rx_lat, rx_lon):
            continue
        if not receiver_covers_frequency(rx, float(target_freq_hz)):
            continue
        dist_km = haversine_km(lat, lon, rx_lat, rx_lon)
        if dist_km > los_km:
            continue

        users = rx.get("users")
        users_max = rx.get("users_max")
        is_full = (
            isinstance(users, (int, float))
            and isinstance(users_max, (int, float))
            and users_max > 0
            and users >= users_max
        )
        matches.append(
            (
                1 if is_full else 0,
                dist_km,
                {
                    "receiver": rx,
                    "id": rx.get("id"),
                    "name": rx.get("name") or rx.get("location") or rx.get("id"),
                    "type": rx_type,
                    "distance_km": round(dist_km, 1),
                    "freq_hz": int(target_freq_hz),
                    "freq_mhz": round(target_freq_hz / 1_000_000.0, 4),
                    "mode": "am",
                    "passband": {"low": -4000, "high": 4000},
                },
            )
        )

    matches.sort(key=lambda item: (item[0], item[1]))
    return [entry for _, _, entry in matches[:5]]


async def resolve_aircraft_atc(
    *,
    lat: float,
    lon: float,
    altitude_ft: float | None = None,
    is_military: bool = False,
    callsign: str = "",
) -> dict[str, Any]:
    """
    Dynamically resolve an aircraft's active ATC flight phase, real OurAirports
    VHF Tower/Approach/Center frequencies, FAA/Eurocontrol ARTCC or ICAO MWARA
    oceanic sector, live VHF Airband SDR Line-of-Sight availability, direct
    LiveATC link, and solar-aware Regional HF ATC / VOLMET voice channels.
    """
    if not is_valid_coord(lat, lon, reject_null_island=False):
        raise ValueError("Valid 'lat' [-90, 90] and 'lon' [-180, 180] are required.")

    alt_ft_val = float(altitude_ft) if altitude_ft is not None else None
    alt_m = max(0.0, alt_ft_val * 0.3048) if alt_ft_val is not None else 9144.0
    los_km = round(min(460.0, max(55.0, 4.12 * (math.sqrt(alt_m) + math.sqrt(30.0)))), 1)

    solar_elev = _local_solar_elevation_deg(lat, lon)
    is_daylight = solar_elev > 0.0

    _, grid, catalog_info = await load_ourairports_catalog(force_refresh=False)

    # Search airports within 350 km (covers terminal 30km, approach 120km, en-route land check 350km)
    nearby_350 = _find_nearby_airports(grid, lat, lon, 350.0) if grid else []
    nearby_120 = [(d, ap) for d, ap in nearby_350 if d <= 120.0]
    nearby_30 = [(d, ap) for d, ap in nearby_120 if d <= 30.0]

    artcc = _nearest_artcc(lat, lon, max_km=950.0)
    artcc_within_350 = artcc is not None and artcc["distance_km"] <= 350.0

    phase: str
    phase_label: str
    facility: str
    oceanic_region: dict[str, str] | None = None
    selected_airport_pair: tuple[float, dict[str, Any]] | None = None
    primary_vhf: dict[str, Any] | None = None

    if alt_ft_val is not None and alt_ft_val < 3500.0 and nearby_30:
        phase = "terminal_tower"
        selected_airport_pair = _select_best_airport(
            nearby_30,
            preferred_kinds={"TWR", "GND", "CTAF"},
            prefer_major=False,
        )
        assert selected_airport_pair is not None
        ap_dist, ap = selected_airport_pair
        pf = _pick_primary_freq(ap, ("TWR", "GND", "CTAF", "APP", "UNIC", "ATIS"))
        facility = f"{ap['ident']} {ap['name']}"
        phase_label = f"TERMINAL TOWER · {ap['ident']} {ap['name']} ({ap_dist:.1f} km)"
        if pf:
            primary_vhf = {
                "freq_hz": pf["freq_hz"],
                "freq_mhz": pf["freq_mhz"],
                "type": pf["type"],
                "kind": pf["kind"],
                "description": pf["description"],
                "mode": "am",
            }
    elif alt_ft_val is not None and alt_ft_val < 18000.0 and nearby_120:
        phase = "terminal_approach"
        selected_airport_pair = _select_best_airport(
            nearby_120,
            preferred_kinds={"APP", "DEP", "TWR"},
            prefer_major=True,
        )
        assert selected_airport_pair is not None
        ap_dist, ap = selected_airport_pair
        pf = _pick_primary_freq(ap, ("APP", "DEP", "TWR", "CNTR", "ATIS", "CTAF"))
        facility = f"{ap['ident']} {ap['name']}"
        phase_label = f"TERMINAL APPROACH · {ap['ident']} {ap['name']} ({ap_dist:.1f} km)"
        if pf:
            primary_vhf = {
                "freq_hz": pf["freq_hz"],
                "freq_mhz": pf["freq_mhz"],
                "type": pf["type"],
                "kind": pf["kind"],
                "description": pf["description"],
                "mode": "am",
            }
    elif nearby_350 or artcc_within_350:
        phase = "enroute_artcc"
        selected_airport_pair = _select_best_airport(
            nearby_350,
            preferred_kinds={"CNTR", "APP", "TWR"},
            prefer_major=True,
        )
        fl_str = f"FL{int(round(alt_ft_val / 100.0))}" if (alt_ft_val is not None and alt_ft_val >= 18000) else "En-Route"
        if artcc is not None:
            facility = f"{artcc['code']} {artcc['name']}"
            phase_label = f"EN-ROUTE · {artcc['code']} {artcc['name']} ({fl_str})"
            primary_vhf = {
                "freq_hz": artcc["freq_hz"],
                "freq_mhz": artcc["freq_mhz"],
                "type": "CNTR",
                "kind": "CNTR",
                "description": f"{artcc['code']} {artcc['name']} En-Route Sector",
                "mode": "am",
            }
        elif selected_airport_pair is not None:
            ap_dist, ap = selected_airport_pair
            facility = f"{ap['ident']} {ap['name']} Control"
            phase_label = f"EN-ROUTE · {ap['ident']} Region ({fl_str})"
            pf = _pick_primary_freq(ap, ("CNTR", "APP", "DEP", "TWR"))
            if pf:
                primary_vhf = {
                    "freq_hz": pf["freq_hz"],
                    "freq_mhz": pf["freq_mhz"],
                    "type": pf["type"],
                    "kind": pf["kind"],
                    "description": pf["description"],
                    "mode": "am",
                }
        else:
            facility = "Continental En-Route Airspace"
            phase_label = f"EN-ROUTE · Continental ({fl_str})"
    else:
        phase = "oceanic_hf"
        oceanic_region = _classify_oceanic_mwara(lat, lon)
        facility = oceanic_region["name"]
        phase_label = f"OCEANIC · {oceanic_region['name']}"
        primary_vhf = None
        artcc = None

    nearest_airport_out: dict[str, Any] | None = None
    liveatc_url: str | None = None
    if selected_airport_pair is not None:
        ap_dist, ap = selected_airport_pair
        icao = ap.get("icao") or ap["ident"]
        liveatc_url = f"https://www.liveatc.net/search/?icao={icao}"
        nearest_airport_out = {
            "ident": ap["ident"],
            "icao": icao,
            "name": ap["name"],
            "airport_type": ap["airport_type"],
            "distance_km": round(ap_dist, 1),
            "municipality": ap["municipality"],
            "country": ap["country"],
            "lat": ap["lat"],
            "lon": ap["lon"],
            "frequencies": ap["frequencies"],
            "liveatc_url": liveatc_url,
        }

    # Check live VHF airband SDRs strictly within radio Line-of-Sight
    target_vhf_hz = primary_vhf["freq_hz"] if primary_vhf else None
    vhf_sdrs = await _find_live_vhf_sdrs_in_los(lat, lon, los_km, target_vhf_hz)
    vhf_sdr_in_range = len(vhf_sdrs) > 0

    if phase == "oceanic_hf":
        vhf_coverage_note = (
            f"Aircraft is in oceanic airspace ({facility}) beyond continental VHF coverage — "
            "tune active Regional HF ATC / VOLMET below."
        )
    elif vhf_sdr_in_range:
        nearest_sdr = vhf_sdrs[0]
        vhf_coverage_note = (
            f"{len(vhf_sdrs)} live VHF Airband SDR(s) within {los_km} km LOS "
            f"(nearest: {nearest_sdr['name']} at {nearest_sdr['distance_km']} km)."
        )
    else:
        vhf_coverage_note = (
            f"No live public VHF Airband SDR within {los_km} km LOS of {facility} — "
            "use LiveATC for exact VHF or tune active Regional HF ATC / VOLMET below."
        )

    hf_channels = _build_regional_hf_channels(
        lat,
        lon,
        is_daylight=is_daylight,
        is_military=is_military,
        oceanic_code=oceanic_region["code"] if oceanic_region else None,
    )

    if vhf_sdr_in_range:
        top_vhf = vhf_sdrs[0]
        best_live_action: dict[str, Any] = {
            "kind": "vhf_sdr",
            "freq_hz": top_vhf["freq_hz"],
            "freq_mhz": top_vhf["freq_mhz"],
            "mode": "am",
            "passband": top_vhf["passband"],
            "label": f"Tune Live VHF ATC ({top_vhf['freq_mhz']:.3f} MHz AM · {top_vhf['name']})",
            "receiver": top_vhf["receiver"],
            "distance_km": top_vhf["distance_km"],
        }
    else:
        top_hf = hf_channels[0]
        best_live_action = {
            "kind": "hf_atc",
            "freq_hz": top_hf["freq_hz"],
            "freq_mhz": top_hf["freq_mhz"],
            "mode": top_hf["mode"],
            "passband": top_hf["passband"],
            "label": f"{top_hf['label']} · {top_hf['freq_mhz']:.3f} MHz USB",
        }

    return {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "altitude_ft": int(round(alt_ft_val)) if alt_ft_val is not None else None,
        "is_military": bool(is_military),
        "callsign": (callsign or "").strip(),
        "phase": phase,
        "phase_label": phase_label,
        "los_km": los_km,
        "is_daylight": is_daylight,
        "solar_elevation_deg": solar_elev,
        "facility": facility,
        "oceanic_region": oceanic_region,
        "primary_vhf": primary_vhf,
        "nearest_airport": nearest_airport_out,
        "artcc": artcc,
        "liveatc_url": liveatc_url,
        "vhf_sdr_in_range": vhf_sdr_in_range,
        "vhf_sdrs": vhf_sdrs,
        "vhf_coverage_note": vhf_coverage_note,
        "hf_channels": hf_channels,
        "best_live_action": best_live_action,
        "catalog": catalog_info,
        "utc": utc_now_iso(),
    }
