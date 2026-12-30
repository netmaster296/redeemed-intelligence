"""Live Military Engagements, Conflict Reports, Thermal Hazards & Seismic Events."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import zipfile
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from backend.database import get_cache, set_cache
from backend.modules.osint import (
    DEFAULT_HTTP_HEADERS,
    epoch_ms_to_iso,
    is_valid_coord,
    safe_float,
    safe_int,
    utc_now_iso,
)

logger = logging.getLogger("redeemed.osint.conflicts")

EVENTS_CACHE_TTL_SECONDS = 600.0  # 10 minutes

GDELT_LASTUPDATE_URL = "https://data.gdeltproject.org/gdeltv2/lastupdate.txt"
EONET_OPEN_EVENTS_URL = "https://eonet.gsfc.nasa.gov/api/v3/events?status=open&limit=80"
USGS_EARTHQUAKES_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson"

# CAMEO conflict/military event code descriptions
_CAMEO_LABELS: dict[str, str] = {
    "150": "Military Force Posture / Alert",
    "151": "Increase Police / Security Alert",
    "152": "Increase Military Alert Status",
    "153": "Mobilize or Increase Armed Forces",
    "154": "Mobilize / Deploy Armed Forces",
    "155": "Mobilize Cyber / Special Forces",
    "170": "Coerce / Security Operations",
    "172": "Impose Administrative / Martial Restrictions",
    "173": "Arrest / Detain",
    "175": "Use Violent Crowd Suppression",
    "180": "Unconventional Violence / Attack",
    "181": "Abduct / Hostage Taking",
    "182": "Physical Assault",
    "1821": "Sexual Assault",
    "1822": "Torture",
    "1823": "Kill by Physical Assault",
    "183": "Bombing / Explosive / Remote Violence",
    "1831": "Suicide / Car Bombing",
    "1832": "Roadside / IED Bombing",
    "1833": "IED / Mine Detonation",
    "184": "Human Shield Use",
    "185": "Attempted Assassination",
    "186": "Assassination / Targeted Killing",
    "190": "Conventional Military Force",
    "191": "Impose Blockade / Restrict Movement",
    "192": "Occupy Territory",
    "193": "Armed Clash / Small Arms Fight",
    "194": "Artillery / Tank / Heavy Weapons Fire",
    "195": "Aerial Strike / Missile / Drone Attack",
    "1951": "Precision Airstrike / Guided Munition",
    "1952": "Remote Drone / Aerial Strike",
    "196": "Ceasefire Violation",
    "200": "Mass Violence / Unconventional Attack",
    "201": "Mass Expulsion",
    "202": "Mass Killings",
    "203": "Ethnic Cleansing",
    "204": "Use of Weapons of Mass Destruction",
}

_MILITARY_ACTOR_TYPES = {"MIL", "REB", "INS", "SPY"}
_SEVERITY_ORDER = {"critical": 4, "high": 3, "medium": 2, "low": 1}


def _parse_gdelt_dateadded(raw: str) -> str:
    raw = (raw or "").strip()
    if len(raw) >= 14 and raw[:14].isdigit():
        try:
            dt = datetime.strptime(raw[:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            return dt.isoformat().replace("+00:00", "Z")
        except ValueError:
            pass
    return utc_now_iso()


async def _fetch_gdelt_slice(client: httpx.AsyncClient, zip_url: str) -> list[list[str]]:
    resp = await client.get(zip_url)
    if resp.status_code != 200:
        return []
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        names = zf.namelist()
        if not names:
            return []
        text = zf.read(names[0]).decode("utf-8", errors="replace")
    return list(csv.reader(io.StringIO(text), delimiter="\t"))


async def _fetch_gdelt_military_events(
    *,
    force_refresh: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Fetch live geolocated military & armed-conflict events from the official
    GDELT 2.0 15-minute global events export stream (latest 4 slices = 1 hour).
    (Note: legacy api.gdeltproject.org/api/v2/geo/geo returns HTTP 404 upstream.)
    """
    cache_key = "osint:events:gdelt_military"
    if not force_refresh:
        cached = await get_cache(cache_key)
        if isinstance(cached, dict) and isinstance(cached.get("features"), list):
            src = dict(cached.get("source", {}))
            src["cached"] = True
            return cached["features"], src

    try:
        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=True,
            headers=DEFAULT_HTTP_HEADERS,
        ) as client:
            lu = await client.get(GDELT_LASTUPDATE_URL)
            lu.raise_for_status()
            export_url = ""
            for line in lu.text.splitlines():
                parts = line.strip().split()
                if len(parts) >= 3 and parts[2].endswith(".export.CSV.zip"):
                    export_url = parts[2].replace("http://", "https://")
                    break
            if not export_url:
                raise RuntimeError("No .export.CSV.zip entry found in GDELT lastupdate.txt")

            # Fetch latest 4 consecutive 15-minute global slices (1 full hour) in parallel
            ts_token = export_url.rsplit("/", 1)[-1].split(".")[0]
            base_dt = datetime.strptime(ts_token, "%Y%m%d%H%M%S")
            slice_urls = [
                f"https://data.gdeltproject.org/gdeltv2/{(base_dt - timedelta(minutes=15 * i)).strftime('%Y%m%d%H%M%S')}.export.CSV.zip"
                for i in range(4)
            ]
            slice_results = await asyncio.gather(
                *(_fetch_gdelt_slice(client, u) for u in slice_urls),
                return_exceptions=True,
            )
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        logger.warning("GDELT v2 events stream failed: %s", err)
        stale = await get_cache(cache_key, allow_expired=True)
        if isinstance(stale, dict) and isinstance(stale.get("features"), list):
            src = dict(stale.get("source", {}))
            src["ok"] = False
            src["stale_fallback"] = True
            src["error"] = err
            return stale["features"], src
        return [], {
            "ok": False,
            "count": 0,
            "url": GDELT_LASTUPDATE_URL,
            "error": err,
            "note": "Legacy api.gdeltproject.org/api/v2/geo/geo returns HTTP 404; uses live GDELT 2.0 15-min export stream.",
        }

    # Aggregate geolocated CAMEO military/conflict rows by rounded location + base event code
    buckets: dict[tuple[float, float, str], dict[str, Any]] = {}
    total_rows_scanned = 0
    slices_loaded = 0

    for res in slice_results:
        if isinstance(res, Exception) or not res:
            continue
        slices_loaded += 1
        for row in res:
            total_rows_scanned += 1
            if len(row) < 61:
                continue
            lat = safe_float(row[56])
            lon = safe_float(row[57])
            if lat is None or lon is None or not is_valid_coord(lat, lon):
                continue

            event_code = row[26].strip()
            event_base = row[27].strip()
            event_root = row[28].strip()
            quad_class = row[29].strip()
            a1_type = row[12].strip().upper()
            a2_type = row[22].strip().upper()

            is_conflict = (
                event_root in {"18", "19", "20"}
                or event_root == "15"
                or (quad_class == "4" and (a1_type in _MILITARY_ACTOR_TYPES or a2_type in _MILITARY_ACTOR_TYPES))
            )
            if not is_conflict:
                continue

            goldstein = safe_float(row[30])
            if goldstein is None:
                goldstein = -5.0
            mentions = safe_int(row[31]) or 1
            articles = safe_int(row[33]) or 1
            actor1 = row[6].strip()
            actor2 = row[16].strip()
            place = row[52].strip() or row[53].strip() or f"{lat:.2f}, {lon:.2f}"
            source_url = row[60].strip()
            timestamp = _parse_gdelt_dateadded(row[59])
            event_id = row[0].strip()

            cameo_label = (
                _CAMEO_LABELS.get(event_code)
                or _CAMEO_LABELS.get(event_base)
                or _CAMEO_LABELS.get(f"{event_root}0")
                or "Military / Armed Conflict Event"
            )

            if event_root == "20" or event_base in {"195", "194", "183", "186"} or goldstein <= -9.5:
                severity = "critical"
            elif event_root in {"18", "19"} or goldstein <= -7.0:
                severity = "high"
            else:
                severity = "medium"

            actor_pair = " vs ".join(a for a in (actor1, actor2) if a)
            title = f"{cameo_label}: {place}"
            if actor_pair:
                title = f"{cameo_label} ({actor_pair}) — {place}"

            key = (round(lat, 2), round(lon, 2), event_base or event_root)
            existing = buckets.get(key)
            if existing is None:
                buckets[key] = {
                    "id": f"gdelt-{event_id}",
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "title": title,
                    "place": place,
                    "cameo_code": event_code,
                    "cameo_label": cameo_label,
                    "severity": severity,
                    "goldstein_scale": round(goldstein, 2),
                    "actors": [a for a in (actor1, actor2) if a],
                    "url": source_url,
                    "timestamp": timestamp,
                    "count": mentions,
                    "articles": articles,
                    "event_count": 1,
                }
            else:
                existing["count"] += mentions
                existing["articles"] += articles
                existing["event_count"] += 1
                if _SEVERITY_ORDER[severity] > _SEVERITY_ORDER[existing["severity"]]:
                    existing["severity"] = severity
                if goldstein < existing["goldstein_scale"]:
                    existing["goldstein_scale"] = round(goldstein, 2)
                if timestamp > existing["timestamp"]:
                    existing["timestamp"] = timestamp
                    if source_url:
                        existing["url"] = source_url

    # Sort highest severity + mention count first, cap at 160 clustered hotspots
    sorted_items = sorted(
        buckets.values(),
        key=lambda x: (_SEVERITY_ORDER[x["severity"]], x["count"], x["event_count"]),
        reverse=True,
    )[:160]

    features: list[dict[str, Any]] = []
    for item in sorted_items:
        features.append(
            {
                "type": "Feature",
                "id": item["id"],
                "geometry": {
                    "type": "Point",
                    "coordinates": [item["lon"], item["lat"]],
                },
                "properties": {
                    "id": item["id"],
                    "title": item["title"],
                    "category": "military",
                    "subcategory": f"cameo_{item['cameo_code']}",
                    "severity": item["severity"],
                    "source": "GDELT 2.0 Global Events",
                    "url": item["url"],
                    "timestamp": item["timestamp"],
                    "count": item["count"],
                    "event_count": item["event_count"],
                    "place": item["place"],
                    "cameo_code": item["cameo_code"],
                    "cameo_label": item["cameo_label"],
                    "goldstein_scale": item["goldstein_scale"],
                    "actors": item["actors"],
                    "lat": item["lat"],
                    "lon": item["lon"],
                    "suggested_rf_hz": 11_175_000,
                    "suggested_rf_mode": "usb",
                    "suggested_rf_label": "HF Military / HFGCS (11.175 MHz USB)",
                },
            }
        )

    source_info = {
        "ok": True,
        "count": len(features),
        "slices_loaded": slices_loaded,
        "rows_scanned": total_rows_scanned,
        "url": GDELT_LASTUPDATE_URL,
        "cached": False,
        "note": "Live GDELT 2.0 15-min CAMEO global conflict stream (replaces decommissioned 404 v2/geo/geo endpoint).",
    }
    await set_cache(
        cache_key,
        {"features": features, "source": source_info},
        ttl_seconds=EVENTS_CACHE_TTL_SECONDS,
    )
    return features, source_info


def _eonet_point_from_geometry(geom: dict[str, Any]) -> tuple[float, float] | None:
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Point" and isinstance(coords, list) and len(coords) >= 2:
        lon = safe_float(coords[0])
        lat = safe_float(coords[1])
        if lat is not None and lon is not None and is_valid_coord(lat, lon):
            return lat, lon
    elif gtype == "Polygon" and isinstance(coords, list) and coords and isinstance(coords[0], list):
        ring = coords[0]
        lons: list[float] = []
        lats: list[float] = []
        for pt in ring:
            if isinstance(pt, list) and len(pt) >= 2:
                lo, la = safe_float(pt[0]), safe_float(pt[1])
                if la is not None and lo is not None and is_valid_coord(la, lo, reject_null_island=False):
                    lons.append(lo)
                    lats.append(la)
        if lons and lats:
            c_lat = sum(lats) / len(lats)
            c_lon = sum(lons) / len(lons)
            if is_valid_coord(c_lat, c_lon):
                return c_lat, c_lon
    return None


async def _fetch_eonet_thermal_events(
    *,
    force_refresh: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch live global open wildfires, volcanoes, storms & thermal hazards from NASA EONET v3."""
    cache_key = "osint:events:nasa_eonet"
    if not force_refresh:
        cached = await get_cache(cache_key)
        if isinstance(cached, dict) and isinstance(cached.get("features"), list):
            src = dict(cached.get("source", {}))
            src["cached"] = True
            return cached["features"], src

    try:
        async with httpx.AsyncClient(
            timeout=20.0,
            follow_redirects=True,
            headers=DEFAULT_HTTP_HEADERS,
        ) as client:
            resp = await client.get(EONET_OPEN_EVENTS_URL)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        logger.warning("NASA EONET fetch failed: %s", err)
        stale = await get_cache(cache_key, allow_expired=True)
        if isinstance(stale, dict) and isinstance(stale.get("features"), list):
            src = dict(stale.get("source", {}))
            src["ok"] = False
            src["stale_fallback"] = True
            src["error"] = err
            return stale["features"], src
        return [], {"ok": False, "count": 0, "url": EONET_OPEN_EVENTS_URL, "error": err}

    events = data.get("events") if isinstance(data, dict) else []
    if not isinstance(events, list):
        events = []

    features: list[dict[str, Any]] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        geoms = ev.get("geometry")
        if not isinstance(geoms, list) or not geoms:
            continue
        # Latest observation is last element in EONET geometry array
        latest_geom = geoms[-1]
        pt = _eonet_point_from_geometry(latest_geom)
        if pt is None:
            continue
        lat, lon = pt

        cats = ev.get("categories") or []
        cat_id = str(cats[0].get("id") or "natural") if cats else "natural"
        cat_title = str(cats[0].get("title") or "Thermal / Natural Event") if cats else "Thermal / Natural Event"

        mag_val = safe_float(latest_geom.get("magnitudeValue"))
        mag_unit = str(latest_geom.get("magnitudeUnit") or "").strip()

        if cat_id == "volcanoes":
            severity = "high"
            rf_hz, rf_mode, rf_label = 121_500_000, "am", "Aviation Volcanic Ash / Guard (121.5 MHz AM)"
        elif cat_id == "wildfires":
            severity = "critical" if (mag_val is not None and mag_val >= 10_000) else "high"
            rf_hz, rf_mode, rf_label = 137_100_000, "fm", "NOAA Weather Sat APT (137.1 MHz)"
        elif cat_id == "severeStorms":
            severity = "critical" if (mag_val is not None and mag_val >= 85) else ("high" if (mag_val is not None and mag_val >= 64) else "medium")
            rf_hz, rf_mode, rf_label = 518_000, "usb", "NAVTEX Maritime Storm Warning (518 kHz)"
        else:
            severity = "medium"
            rf_hz, rf_mode, rf_label = 137_900_000, "fm", "Meteorological Sat Downlink (137.9 MHz)"

        sources_list = ev.get("sources") or []
        ext_url = ""
        if sources_list and isinstance(sources_list[0], dict):
            ext_url = str(sources_list[0].get("url") or "")
        if not ext_url:
            ext_url = str(ev.get("link") or "")

        ev_id = str(ev.get("id") or f"eonet-{len(features)}")
        features.append(
            {
                "type": "Feature",
                "id": ev_id,
                "geometry": {
                    "type": "Point",
                    "coordinates": [round(lon, 5), round(lat, 5)],
                },
                "properties": {
                    "id": ev_id,
                    "title": str(ev.get("title") or "NASA EONET Event").strip(),
                    "category": "thermal",
                    "subcategory": cat_id,
                    "eonet_category": cat_title,
                    "severity": severity,
                    "source": "NASA EONET v3",
                    "url": ext_url,
                    "timestamp": str(latest_geom.get("date") or utc_now_iso()),
                    "count": len(geoms),
                    "magnitude": mag_val,
                    "magnitude_unit": mag_unit,
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "suggested_rf_hz": rf_hz,
                    "suggested_rf_mode": rf_mode,
                    "suggested_rf_label": rf_label,
                },
            }
        )

    source_info = {
        "ok": True,
        "count": len(features),
        "url": EONET_OPEN_EVENTS_URL,
        "cached": False,
    }
    await set_cache(
        cache_key,
        {"features": features, "source": source_info},
        ttl_seconds=EVENTS_CACHE_TTL_SECONDS,
    )
    return features, source_info


async def _fetch_usgs_seismic_events(
    *,
    force_refresh: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch live M2.5+ past-24h global earthquakes from USGS."""
    cache_key = "osint:events:usgs_seismic"
    if not force_refresh:
        cached = await get_cache(cache_key)
        if isinstance(cached, dict) and isinstance(cached.get("features"), list):
            src = dict(cached.get("source", {}))
            src["cached"] = True
            return cached["features"], src

    try:
        async with httpx.AsyncClient(
            timeout=15.0,
            follow_redirects=True,
            headers=DEFAULT_HTTP_HEADERS,
        ) as client:
            resp = await client.get(USGS_EARTHQUAKES_URL)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        logger.warning("USGS seismic fetch failed: %s", err)
        stale = await get_cache(cache_key, allow_expired=True)
        if isinstance(stale, dict) and isinstance(stale.get("features"), list):
            src = dict(stale.get("source", {}))
            src["ok"] = False
            src["stale_fallback"] = True
            src["error"] = err
            return stale["features"], src
        return [], {"ok": False, "count": 0, "url": USGS_EARTHQUAKES_URL, "error": err}

    raw_feats = data.get("features") if isinstance(data, dict) else []
    if not isinstance(raw_feats, list):
        raw_feats = []

    features: list[dict[str, Any]] = []
    for item in raw_feats:
        if not isinstance(item, dict):
            continue
        geom = item.get("geometry") or {}
        coords = geom.get("coordinates")
        if not isinstance(coords, list) or len(coords) < 2:
            continue
        lon = safe_float(coords[0])
        lat = safe_float(coords[1])
        depth_km = safe_float(coords[2]) if len(coords) >= 3 else None
        if lat is None or lon is None or not is_valid_coord(lat, lon):
            continue

        props = item.get("properties") or {}
        mag = safe_float(props.get("mag"))
        place = str(props.get("place") or f"{lat:.2f}, {lon:.2f}").strip()
        if mag is not None and mag >= 6.0:
            severity = "critical"
        elif mag is not None and mag >= 5.0:
            severity = "high"
        elif mag is not None and mag >= 4.0:
            severity = "medium"
        else:
            severity = "low"

        mag_str = f"M{mag:.1f}" if mag is not None else "Seismic"
        ev_id = str(item.get("id") or f"usgs-{len(features)}")
        felt = safe_int(props.get("felt"))
        features.append(
            {
                "type": "Feature",
                "id": ev_id,
                "geometry": {
                    "type": "Point",
                    "coordinates": [round(lon, 5), round(lat, 5)],
                },
                "properties": {
                    "id": ev_id,
                    "title": f"{mag_str} Earthquake — {place}",
                    "category": "seismic",
                    "subcategory": str(props.get("type") or "earthquake"),
                    "severity": severity,
                    "source": "USGS Earthquake Hazards",
                    "url": str(props.get("url") or ""),
                    "timestamp": epoch_ms_to_iso(props.get("time")) or utc_now_iso(),
                    "count": max(1, felt) if felt is not None else 1,
                    "magnitude": round(mag, 2) if mag is not None else None,
                    "depth_km": round(depth_km, 1) if depth_km is not None else None,
                    "tsunami": bool(props.get("tsunami")),
                    "place": place,
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "suggested_rf_hz": 10_000_000,
                    "suggested_rf_mode": "am",
                    "suggested_rf_label": "WWV HF Ionospheric / Time Beacon (10.000 MHz)",
                },
            }
        )

    source_info = {
        "ok": True,
        "count": len(features),
        "url": USGS_EARTHQUAKES_URL,
        "cached": False,
    }
    await set_cache(
        cache_key,
        {"features": features, "source": source_info},
        ttl_seconds=EVENTS_CACHE_TTL_SECONDS,
    )
    return features, source_info


async def fetch_events(
    *,
    category: str = "all",
    limit: int = 300,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """
    Fetch normalized live global conflict, thermal/hazard, and seismic events.
    category: 'all' | 'military' | 'thermal' | 'seismic'
    """
    norm_cat = (category or "all").strip().lower()
    if norm_cat not in {"all", "military", "thermal", "seismic"}:
        raise ValueError(f"Unsupported events category '{category}'. Expected all|military|thermal|seismic.")

    clamped_limit = max(1, min(1000, int(limit)))

    tasks: dict[str, Any] = {}
    if norm_cat in {"all", "military"}:
        tasks["gdelt_v2_events"] = _fetch_gdelt_military_events(force_refresh=force_refresh)
    if norm_cat in {"all", "thermal"}:
        tasks["nasa_eonet"] = _fetch_eonet_thermal_events(force_refresh=force_refresh)
    if norm_cat in {"all", "seismic"}:
        tasks["usgs_seismic"] = _fetch_usgs_seismic_events(force_refresh=force_refresh)

    keys = list(tasks.keys())
    results = await asyncio.gather(*(tasks[k] for k in keys))

    all_features: list[dict[str, Any]] = []
    sources: dict[str, Any] = {}
    by_category: dict[str, int] = {"military": 0, "thermal": 0, "seismic": 0}

    for k, (feats, src_info) in zip(keys, results):
        sources[k] = src_info
        all_features.extend(feats)
        for f in feats:
            c = f["properties"]["category"]
            by_category[c] = by_category.get(c, 0) + 1

    # Sort by severity descending, then timestamp descending
    all_features.sort(
        key=lambda f: (
            _SEVERITY_ORDER.get(f["properties"].get("severity", "low"), 1),
            f["properties"].get("timestamp") or "",
        ),
        reverse=True,
    )

    sliced = all_features[:clamped_limit]
    any_cached = all(bool(s.get("cached")) for s in sources.values()) if sources else False
    any_stale = any(bool(s.get("stale_fallback")) for s in sources.values())

    return {
        "type": "FeatureCollection",
        "metadata": {
            "domain": "events",
            "category": norm_cat,
            "count": len(sliced),
            "total_available": len(all_features),
            "by_category": by_category,
            "updated_at": utc_now_iso(),
            "cached": any_cached,
            "stale": any_stale,
            "ttl_seconds": int(EVENTS_CACHE_TTL_SECONDS),
            "sources": sources,
        },
        "features": sliced,
    }
