"""Live Global Military & Civil Aviation ADS-B Overlay Feed (adsb.lol v2)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from backend.database import get_cache, set_cache
from backend.modules.osint import (
    DEFAULT_HTTP_HEADERS,
    is_valid_coord,
    safe_float,
    safe_int,
    utc_now_iso,
)

logger = logging.getLogger("redeemed.osint.aviation")

ADSB_BASE_URL = "https://api.adsb.lol/v2"
AVIATION_CACHE_TTL_SECONDS = 15.0
EMERGENCY_SQUAWKS = {
    "7700": "General Emergency (7700)",
    "7600": "Radio Communication Failure (7600)",
    "7500": "Unlawful Interference / Hijack (7500)",
}

# Concise ICAO aircraft type descriptions (factual lookup only when upstream omits `desc`)
_ICAO_TYPE_DESC: dict[str, str] = {
    "A10": "Fairchild Republic A-10 Thunderbolt II",
    "A319": "Airbus A319",
    "A320": "Airbus A320",
    "A321": "Airbus A321",
    "A20N": "Airbus A320neo",
    "A21N": "Airbus A321neo",
    "A330": "Airbus A330",
    "A332": "Airbus A330-200",
    "A333": "Airbus A330-300",
    "A359": "Airbus A350-900",
    "A388": "Airbus A380-800",
    "A400": "Airbus A400M Atlas",
    "B1": "Rockwell B-1B Lancer",
    "B2": "Northrop B-2 Spirit",
    "B52": "Boeing B-52 Stratofortress",
    "B38M": "Boeing 737 MAX 8",
    "B39M": "Boeing 737 MAX 9",
    "B737": "Boeing 737-700",
    "B738": "Boeing 737-800",
    "B739": "Boeing 737-900",
    "B744": "Boeing 747-400",
    "B748": "Boeing 747-8",
    "B752": "Boeing 757-200",
    "B763": "Boeing 767-300",
    "B772": "Boeing 777-200",
    "B77W": "Boeing 777-300ER",
    "B788": "Boeing 787-8 Dreamliner",
    "B789": "Boeing 787-9 Dreamliner",
    "BE20": "Beechcraft Super King Air 200",
    "C130": "Lockheed C-130 Hercules",
    "C30J": "Lockheed Martin C-130J Super Hercules",
    "C17": "Boeing C-17 Globemaster III",
    "C5M": "Lockheed C-5M Super Galaxy",
    "C2": "Grumman C-2 Greyhound",
    "C27J": "Alenia C-27J Spartan",
    "C295": "Airbus C295",
    "CRJ7": "Bombardier CRJ-700",
    "CRJ9": "Bombardier CRJ-900",
    "E170": "Embraer E170",
    "E75L": "Embraer E175",
    "E190": "Embraer E190",
    "E2": "Northrop Grumman E-2 Hawkeye",
    "E3CF": "Boeing E-3 Sentry AWACS",
    "E3TF": "Boeing E-3 Sentry AWACS",
    "E6": "Boeing E-6B Mercury TACAMO",
    "E8": "Northrop Grumman E-8C JSTARS",
    "EUFI": "Eurofighter Typhoon",
    "F15": "McDonnell Douglas F-15 Eagle",
    "F16": "General Dynamics F-16 Fighting Falcon",
    "F18": "Boeing F/A-18 Hornet / Super Hornet",
    "F22": "Lockheed Martin F-22 Raptor",
    "F35": "Lockheed Martin F-35 Lightning II",
    "GLEX": "Bombardier Global Express",
    "GLF5": "Gulfstream V",
    "GLF6": "Gulfstream G650",
    "H47": "Boeing CH-47 Chinook",
    "H53": "Sikorsky CH-53 Stallion",
    "H60": "Sikorsky UH-60 / MH-60 Black Hawk",
    "H64": "Boeing AH-64 Apache",
    "K35R": "Boeing KC-135R Stratotanker",
    "KC10": "McDonnell Douglas KC-10 Extender",
    "KC46": "Boeing KC-46A Pegasus",
    "P3": "Lockheed P-3 Orion",
    "P8": "Boeing P-8A Poseidon",
    "Q4": "Northrop Grumman RQ-4 Global Hawk",
    "Q9": "General Atomics MQ-9 Reaper",
    "R135": "Boeing RC-135 Rivet Joint",
    "T38": "Northrop T-38 Talon",
    "T6": "Beechcraft T-6 Texan II",
    "TEX2": "Beechcraft T-6 Texan II",
    "U2": "Lockheed U-2 Dragon Lady",
    "V22": "Bell Boeing V-22 Osprey",
}

_ADSB_CATEGORY_DESC: dict[str, str] = {
    "A1": "Light Aircraft",
    "A2": "Small Aircraft",
    "A3": "Large Aircraft",
    "A4": "High Vortex Large Aircraft",
    "A5": "Heavy Aircraft",
    "A6": "High Performance Aircraft",
    "A7": "Rotorcraft / Helicopter",
    "B1": "Glider / Sailplane",
    "B2": "Lighter-than-Air",
    "B4": "Ultralight",
    "B6": "Unmanned Aerial Vehicle (UAV)",
    "C1": "Surface Emergency Vehicle",
    "C2": "Surface Service Vehicle",
}


def _extract_aircraft_coords(ac: dict[str, Any]) -> tuple[float, float] | None:
    lat = safe_float(ac.get("lat"))
    lon = safe_float(ac.get("lon"))
    if lat is not None and lon is not None and is_valid_coord(lat, lon):
        return lat, lon
    last_pos = ac.get("lastPosition")
    if isinstance(last_pos, dict):
        lat = safe_float(last_pos.get("lat"))
        lon = safe_float(last_pos.get("lon"))
        if lat is not None and lon is not None and is_valid_coord(lat, lon):
            return lat, lon
    return None


def _suggest_rf(
    is_military: bool,
    squawk: str,
    altitude_ft: int | None,
) -> tuple[int, str, str, list[dict[str, Any]]]:
    if squawk in EMERGENCY_SQUAWKS:
        if is_military:
            return (
                243_000_000,
                "am",
                "UHF Military Guard (243.0 MHz)",
                [
                    {"label": "UHF Military Guard", "freq_hz": 243_000_000, "mode": "am"},
                    {"label": "VHF Aviation Guard", "freq_hz": 121_500_000, "mode": "am"},
                    {"label": "USAF HFGCS Primary", "freq_hz": 11_175_000, "mode": "usb"},
                ],
            )
        return (
            121_500_000,
            "am",
            "VHF Aviation Emergency Guard (121.5 MHz)",
            [
                {"label": "VHF Aviation Guard", "freq_hz": 121_500_000, "mode": "am"},
                {"label": "ADS-B 1090ES", "freq_hz": 1_090_000_000, "mode": "adsb"},
            ],
        )

    if is_military:
        return (
            11_175_000,
            "usb",
            "USAF HFGCS Primary (11.175 MHz USB)",
            [
                {"label": "USAF HFGCS Primary", "freq_hz": 11_175_000, "mode": "usb"},
                {"label": "USAF HFGCS Night/Alt", "freq_hz": 8_992_000, "mode": "usb"},
                {"label": "USAF HFGCS Mid-Band", "freq_hz": 6_739_000, "mode": "usb"},
                {"label": "UHF Military Guard", "freq_hz": 243_000_000, "mode": "am"},
                {"label": "VHF Aviation Guard", "freq_hz": 121_500_000, "mode": "am"},
                {"label": "ADS-B 1090ES", "freq_hz": 1_090_000_000, "mode": "adsb"},
            ],
        )

    if altitude_ft is not None and altitude_ft >= 18_000:
        return (
            121_500_000,
            "am",
            "VHF Aviation Guard (121.5 MHz AM)",
            [
                {"label": "VHF Aviation Guard", "freq_hz": 121_500_000, "mode": "am"},
                {"label": "NAT HF Airband (East)", "freq_hz": 8_906_000, "mode": "usb"},
                {"label": "ADS-B 1090ES", "freq_hz": 1_090_000_000, "mode": "adsb"},
            ],
        )

    return (
        1_090_000_000,
        "adsb",
        "Mode-S / ADS-B 1090ES (1090 MHz)",
        [
            {"label": "ADS-B 1090ES", "freq_hz": 1_090_000_000, "mode": "adsb"},
            {"label": "VHF Aviation Guard", "freq_hz": 121_500_000, "mode": "am"},
            {"label": "ACARS VHF Primary", "freq_hz": 131_550_000, "mode": "am"},
        ],
    )


def _normalize_aircraft_feature(ac: dict[str, Any], mode: str) -> dict[str, Any] | None:
    coords = _extract_aircraft_coords(ac)
    if coords is None:
        return None
    lat, lon = coords

    icao_hex = str(ac.get("hex") or "").strip().lower()
    if not icao_hex:
        return None

    registration = str(ac.get("r") or "").strip()
    raw_flight = str(ac.get("flight") or "").strip()
    callsign = raw_flight or registration or icao_hex.upper()
    aircraft_type = str(ac.get("t") or "").strip().upper()
    category = str(ac.get("category") or "").strip().upper()

    raw_desc = str(ac.get("desc") or "").strip()
    if not raw_desc:
        raw_desc = _ICAO_TYPE_DESC.get(aircraft_type) or _ADSB_CATEGORY_DESC.get(category, "")

    raw_alt = ac.get("alt_baro")
    on_ground = isinstance(raw_alt, str) and raw_alt.strip().lower() == "ground"
    if on_ground:
        altitude_ft: int | None = 0
    else:
        altitude_ft = safe_int(raw_alt)
        if altitude_ft is None:
            altitude_ft = safe_int(ac.get("alt_geom"))

    speed_kt = safe_float(ac.get("gs"))
    if speed_kt is not None:
        speed_kt = round(speed_kt, 1)

    heading = safe_float(ac.get("track"))
    if heading is None:
        heading = safe_float(ac.get("true_heading"))
    if heading is None:
        heading = safe_float(ac.get("mag_heading"))
    heading_deg = round(heading % 360.0, 1) if heading is not None else None

    vrate = safe_int(ac.get("baro_rate"))
    if vrate is None:
        vrate = safe_int(ac.get("geom_rate"))

    squawk = str(ac.get("squawk") or "").strip()
    db_flags = safe_int(ac.get("dbFlags")) or 0
    is_military = (mode == "mil") or bool(db_flags & 1)

    emergency_raw = str(ac.get("emergency") or "none").strip()
    if squawk in EMERGENCY_SQUAWKS:
        emergency_label = EMERGENCY_SQUAWKS[squawk]
    else:
        emergency_label = emergency_raw

    rf_hz, rf_mode, rf_label, rf_presets = _suggest_rf(is_military, squawk, altitude_ft)

    seen_pos = safe_float(ac.get("seen_pos"))
    if seen_pos is None:
        seen_pos = safe_float(ac.get("seen"))

    return {
        "type": "Feature",
        "id": icao_hex,
        "geometry": {
            "type": "Point",
            "coordinates": [round(lon, 6), round(lat, 6)],
        },
        "properties": {
            "hex": icao_hex,
            "callsign": callsign,
            "registration": registration,
            "aircraft_type": aircraft_type,
            "desc": raw_desc,
            "category": category,
            "altitude_ft": altitude_ft,
            "on_ground": on_ground,
            "speed_kt": speed_kt,
            "heading_deg": heading_deg,
            "vertical_rate_fpm": vrate,
            "squawk": squawk,
            "emergency": emergency_label,
            "is_military": is_military,
            "db_flags": db_flags,
            "seen_pos_sec": round(seen_pos, 1) if seen_pos is not None else None,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "suggested_rf_hz": rf_hz,
            "suggested_rf_mode": rf_mode,
            "suggested_rf_label": rf_label,
            "rf_presets": rf_presets,
            "source": "adsb.lol",
        },
    }


async def _fetch_adsb_json(client: httpx.AsyncClient, url: str) -> list[dict[str, Any]]:
    resp = await client.get(url)
    resp.raise_for_status()
    data = resp.json()
    ac_list = data.get("ac")
    return ac_list if isinstance(ac_list, list) else []


async def fetch_aircraft(
    *,
    mode: str = "mil",
    lat: float | None = None,
    lon: float | None = None,
    dist_nm: float = 250.0,
    limit: int = 500,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """
    Fetch live aircraft from adsb.lol v2 and return a normalized GeoJSON FeatureCollection.
    Modes: 'mil' (global military), 'area' (regional lat/lon/dist_nm), 'ladd', 'pia', 'emergency'.
    """
    norm_mode = (mode or "mil").strip().lower()
    if norm_mode not in {"mil", "area", "ladd", "pia", "emergency"}:
        raise ValueError(f"Unsupported aviation mode '{mode}'. Expected mil|area|ladd|pia|emergency.")

    clamped_limit = max(1, min(2000, int(limit)))
    clamped_dist = max(1.0, min(250.0, float(dist_nm)))

    if norm_mode == "area":
        if lat is None or lon is None or not is_valid_coord(lat, lon, reject_null_island=False):
            raise ValueError("Mode 'area' requires valid 'lat' [-90, 90] and 'lon' [-180, 180].")
        cache_key = f"osint:aviation:area:{round(lat, 1)}:{round(lon, 1)}:{int(round(clamped_dist))}"
        urls = [f"{ADSB_BASE_URL}/lat/{lat:.4f}/lon/{lon:.4f}/dist/{int(round(clamped_dist))}"]
    elif norm_mode == "emergency":
        cache_key = "osint:aviation:emergency"
        urls = [f"{ADSB_BASE_URL}/sqk/{sqk}" for sqk in ("7700", "7600", "7500")]
    else:
        cache_key = f"osint:aviation:{norm_mode}"
        urls = [f"{ADSB_BASE_URL}/{norm_mode}"]

    if not force_refresh:
        cached = await get_cache(cache_key)
        if cached is not None:
            features = cached.get("features", [])[:clamped_limit]
            meta = dict(cached.get("metadata", {}))
            meta["cached"] = True
            meta["stale"] = False
            meta["count"] = len(features)
            return {"type": "FeatureCollection", "metadata": meta, "features": features}

    error_msg: str | None = None
    raw_aircraft: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(
            timeout=15.0,
            follow_redirects=True,
            headers=DEFAULT_HTTP_HEADERS,
        ) as client:
            if len(urls) == 1:
                raw_aircraft = await _fetch_adsb_json(client, urls[0])
            else:
                results = await asyncio.gather(
                    *(_fetch_adsb_json(client, u) for u in urls),
                    return_exceptions=True,
                )
                seen_hex: set[str] = set()
                errs: list[str] = []
                for res in results:
                    if isinstance(res, Exception):
                        errs.append(f"{type(res).__name__}: {res}")
                        continue
                    for item in res:
                        hx = str(item.get("hex") or "").strip().lower()
                        if hx and hx not in seen_hex:
                            seen_hex.add(hx)
                            raw_aircraft.append(item)
                if errs and not raw_aircraft and len(errs) == len(urls):
                    raise RuntimeError("; ".join(errs))
    except Exception as exc:
        error_msg = f"{type(exc).__name__}: {exc}"
        logger.warning("adsb.lol fetch failed (%s): %s", norm_mode, error_msg)
        stale = await get_cache(cache_key, allow_expired=True)
        if stale is not None:
            features = stale.get("features", [])[:clamped_limit]
            meta = dict(stale.get("metadata", {}))
            meta["cached"] = True
            meta["stale"] = True
            meta["count"] = len(features)
            meta["sources"] = {
                "adsb_lol": {
                    "ok": False,
                    "stale_fallback": True,
                    "count": len(features),
                    "urls": urls,
                    "error": error_msg,
                }
            }
            return {"type": "FeatureCollection", "metadata": meta, "features": features}

        return {
            "type": "FeatureCollection",
            "metadata": {
                "domain": "aviation",
                "mode": norm_mode,
                "count": 0,
                "total_available": 0,
                "updated_at": utc_now_iso(),
                "cached": False,
                "stale": False,
                "ttl_seconds": int(AVIATION_CACHE_TTL_SECONDS),
                "sources": {
                    "adsb_lol": {
                        "ok": False,
                        "count": 0,
                        "urls": urls,
                        "error": error_msg,
                    }
                },
            },
            "features": [],
        }

    features: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for ac in raw_aircraft:
        feat = _normalize_aircraft_feature(ac, norm_mode)
        if feat is None:
            continue
        fid = feat["id"]
        if fid in seen_ids:
            continue
        seen_ids.add(fid)
        features.append(feat)

    # Sort airborne high-speed / military aircraft first for crisp map display
    features.sort(
        key=lambda f: (
            1 if f["properties"]["is_military"] else 0,
            0 if f["properties"]["on_ground"] else 1,
            f["properties"]["altitude_ft"] or 0,
            f["properties"]["speed_kt"] or 0.0,
        ),
        reverse=True,
    )

    payload = {
        "type": "FeatureCollection",
        "metadata": {
            "domain": "aviation",
            "mode": norm_mode,
            "count": len(features),
            "total_available": len(features),
            "military_count": sum(1 for f in features if f["properties"]["is_military"]),
            "airborne_count": sum(1 for f in features if not f["properties"]["on_ground"]),
            "updated_at": utc_now_iso(),
            "cached": False,
            "stale": False,
            "ttl_seconds": int(AVIATION_CACHE_TTL_SECONDS),
            "sources": {
                "adsb_lol": {
                    "ok": True,
                    "count": len(features),
                    "raw_count": len(raw_aircraft),
                    "urls": urls,
                }
            },
        },
        "features": features,
    }
    await set_cache(cache_key, payload, ttl_seconds=AVIATION_CACHE_TTL_SECONDS)

    if len(features) > clamped_limit:
        trimmed = dict(payload)
        trimmed["features"] = features[:clamped_limit]
        trimmed["metadata"] = dict(payload["metadata"], count=clamped_limit)
        return trimmed
    return payload
