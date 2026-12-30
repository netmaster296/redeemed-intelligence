"""Live Submarine Fiber-Optic Cables & Landing Points Overlay Feed (TeleGeography)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from backend.database import get_cache, set_cache
from backend.modules.osint import (
    DEFAULT_HTTP_HEADERS,
    is_valid_coord,
    safe_float,
    utc_now_iso,
)

logger = logging.getLogger("redeemed.osint.infra")

TELEGEOGRAPHY_CABLES_URL = "https://www.submarinecablemap.com/api/v3/cable/cable-geo.json"
TELEGEOGRAPHY_LANDING_POINTS_URL = (
    "https://www.submarinecablemap.com/api/v3/landing-point/landing-point-geo.json"
)
INFRA_CACHE_TTL_SECONDS = 86400.0  # 24 hours


def _sanitize_linestring(coords: list[Any]) -> list[list[float]]:
    clean: list[list[float]] = []
    for pt in coords:
        if not isinstance(pt, list) or len(pt) < 2:
            continue
        lon = safe_float(pt[0])
        lat = safe_float(pt[1])
        if lat is not None and lon is not None and is_valid_coord(lat, lon, reject_null_island=False):
            clean.append([round(lon, 5), round(lat, 5)])
    return clean


def _normalize_cable_feature(raw: dict[str, Any]) -> dict[str, Any] | None:
    geom = raw.get("geometry") or {}
    gtype = geom.get("type")
    raw_coords = geom.get("coordinates")

    if gtype == "MultiLineString" and isinstance(raw_coords, list):
        clean_lines = [
            line for line in (_sanitize_linestring(seg) for seg in raw_coords if isinstance(seg, list))
            if len(line) >= 2
        ]
        if not clean_lines:
            return None
        clean_geom = {"type": "MultiLineString", "coordinates": clean_lines}
    elif gtype == "LineString" and isinstance(raw_coords, list):
        clean_line = _sanitize_linestring(raw_coords)
        if len(clean_line) < 2:
            return None
        clean_geom = {"type": "LineString", "coordinates": clean_line}
    else:
        return None

    props = raw.get("properties") or {}
    cable_id = str(props.get("id") or props.get("feature_id") or "").strip()
    name = str(props.get("name") or cable_id or "Submarine Cable").strip()
    color = str(props.get("color") or "#10b981").strip()
    feature_id = str(props.get("feature_id") or cable_id or name).strip()

    return {
        "type": "Feature",
        "id": feature_id,
        "geometry": clean_geom,
        "properties": {
            "id": cable_id,
            "feature_id": feature_id,
            "name": name,
            "color": color,
            "kind": "submarine_cable",
            "category": "submarine_cable",
            "url": f"https://www.submarinecablemap.com/submarine-cable/{cable_id}" if cable_id else "",
            "suggested_rf_hz": 156_800_000,
            "suggested_rf_mode": "fm",
            "suggested_rf_label": "Maritime Cable-Protection Zone VHF Ch16 (156.8 MHz)",
            "source": "telegeography_submarinecablemap",
        },
    }


async def _fetch_landing_points(
    *,
    force_refresh: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    cache_key = "osint:infra:landing_points"
    if not force_refresh:
        cached = await get_cache(cache_key)
        if isinstance(cached, list) and cached:
            return cached, {"ok": True, "count": len(cached), "cached": True, "url": TELEGEOGRAPHY_LANDING_POINTS_URL}

    try:
        async with httpx.AsyncClient(
            timeout=25.0,
            follow_redirects=True,
            headers=DEFAULT_HTTP_HEADERS,
        ) as client:
            resp = await client.get(TELEGEOGRAPHY_LANDING_POINTS_URL)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        logger.warning("TeleGeography landing points fetch failed: %s", err)
        stale = await get_cache(cache_key, allow_expired=True)
        if isinstance(stale, list) and stale:
            return stale, {
                "ok": False,
                "stale_fallback": True,
                "count": len(stale),
                "url": TELEGEOGRAPHY_LANDING_POINTS_URL,
                "error": err,
            }
        return [], {"ok": False, "count": 0, "url": TELEGEOGRAPHY_LANDING_POINTS_URL, "error": err}

    features: list[dict[str, Any]] = []
    for raw in data.get("features", []):
        geom = raw.get("geometry") or {}
        coords = geom.get("coordinates")
        if geom.get("type") != "Point" or not isinstance(coords, list) or len(coords) < 2:
            continue
        lon = safe_float(coords[0])
        lat = safe_float(coords[1])
        if lat is None or lon is None or not is_valid_coord(lat, lon):
            continue
        props = raw.get("properties") or {}
        lp_id = str(props.get("id") or f"lp-{len(features)}").strip()
        features.append(
            {
                "type": "Feature",
                "id": f"lp:{lp_id}",
                "geometry": {"type": "Point", "coordinates": [round(lon, 5), round(lat, 5)]},
                "properties": {
                    "id": lp_id,
                    "name": str(props.get("name") or lp_id).strip(),
                    "kind": "landing_point",
                    "category": "cable_landing_point",
                    "url": f"https://www.submarinecablemap.com/landing-point/{lp_id}",
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "source": "telegeography_submarinecablemap",
                },
            }
        )

    if features:
        await set_cache(cache_key, features, ttl_seconds=INFRA_CACHE_TTL_SECONDS)
    return features, {
        "ok": True,
        "count": len(features),
        "cached": False,
        "url": TELEGEOGRAPHY_LANDING_POINTS_URL,
    }


async def fetch_cables(
    *,
    q: str | None = None,
    limit: int = 1000,
    include_landing_points: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """
    Fetch global submarine fiber-optic cable routes from TeleGeography Submarine Cable Map
    (cached 24h) and return a clean GeoJSON FeatureCollection for MapLibre rendering.
    """
    clamped_limit = max(1, min(3000, int(limit)))
    cache_key = "osint:infra:cables_fc"

    cables_features: list[dict[str, Any]] | None = None
    cables_source: dict[str, Any] = {}
    cached_flag = False
    stale_flag = False

    if not force_refresh:
        cached = await get_cache(cache_key)
        if isinstance(cached, dict) and isinstance(cached.get("features"), list):
            cables_features = cached["features"]
            cables_source = dict(cached.get("source", {}))
            cables_source["cached"] = True
            cached_flag = True

    if cables_features is None:
        try:
            async with httpx.AsyncClient(
                timeout=30.0,
                follow_redirects=True,
                headers=DEFAULT_HTTP_HEADERS,
            ) as client:
                resp = await client.get(TELEGEOGRAPHY_CABLES_URL)
                resp.raise_for_status()
                raw_fc = resp.json()
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            logger.warning("TeleGeography submarine cables fetch failed: %s", err)
            stale = await get_cache(cache_key, allow_expired=True)
            if isinstance(stale, dict) and isinstance(stale.get("features"), list):
                cables_features = stale["features"]
                cables_source = dict(stale.get("source", {}))
                cables_source["ok"] = False
                cables_source["stale_fallback"] = True
                cables_source["error"] = err
                cached_flag = True
                stale_flag = True
            else:
                return {
                    "type": "FeatureCollection",
                    "metadata": {
                        "domain": "infra",
                        "count": 0,
                        "cable_count": 0,
                        "landing_point_count": 0,
                        "updated_at": utc_now_iso(),
                        "cached": False,
                        "stale": False,
                        "ttl_seconds": int(INFRA_CACHE_TTL_SECONDS),
                        "sources": {
                            "telegeography_cables": {
                                "ok": False,
                                "count": 0,
                                "url": TELEGEOGRAPHY_CABLES_URL,
                                "error": err,
                            }
                        },
                    },
                    "features": [],
                }
        else:
            raw_feats = raw_fc.get("features") if isinstance(raw_fc, dict) else []
            cables_features = []
            for raw in raw_feats:
                if isinstance(raw, dict):
                    norm = _normalize_cable_feature(raw)
                    if norm is not None:
                        cables_features.append(norm)
            cables_source = {
                "ok": True,
                "count": len(cables_features),
                "raw_count": len(raw_feats),
                "cached": False,
                "url": TELEGEOGRAPHY_CABLES_URL,
            }
            if cables_features:
                await set_cache(
                    cache_key,
                    {"features": cables_features, "source": cables_source},
                    ttl_seconds=INFRA_CACHE_TTL_SECONDS,
                )

    filtered_cables = cables_features
    if q and q.strip():
        needle = q.strip().lower()
        filtered_cables = [
            f
            for f in cables_features
            if needle in f["properties"].get("name", "").lower()
            or needle in f["properties"].get("id", "").lower()
        ]

    selected_cables = filtered_cables[:clamped_limit]
    sources: dict[str, Any] = {"telegeography_cables": cables_source}
    all_features = list(selected_cables)
    lp_count = 0

    if include_landing_points:
        lp_feats, lp_src = await _fetch_landing_points(force_refresh=force_refresh)
        sources["telegeography_landing_points"] = lp_src
        if q and q.strip():
            needle = q.strip().lower()
            lp_feats = [f for f in lp_feats if needle in f["properties"].get("name", "").lower()]
        all_features.extend(lp_feats)
        lp_count = len(lp_feats)

    return {
        "type": "FeatureCollection",
        "metadata": {
            "domain": "infra",
            "count": len(all_features),
            "cable_count": len(selected_cables),
            "total_cables": len(cables_features),
            "landing_point_count": lp_count,
            "updated_at": utc_now_iso(),
            "cached": cached_flag,
            "stale": stale_flag,
            "ttl_seconds": int(INFRA_CACHE_TTL_SECONDS),
            "sources": sources,
        },
        "features": all_features,
    }
