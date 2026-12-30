"""FastAPI router for Redeemed Intelligence Multi-Domain Live OSINT Map Overlay Feeds."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status

from backend.modules.osint import utc_now_iso
from backend.modules.osint.atc import resolve_aircraft_atc
from backend.modules.osint.aviation import fetch_aircraft
from backend.modules.osint.conflicts import fetch_events
from backend.modules.osint.infra import fetch_cables
from backend.modules.osint.maritime import fetch_vessels
from backend.modules.osint.satellites import fetch_satellite_track, fetch_satellites
from backend.modules.osint.streetview import fetch_streetview

osint_router = APIRouter(prefix="/api/osint", tags=["osint"])


@osint_router.get("/summary")
async def osint_summary(
    force_refresh: bool = Query(default=False, description="Bypass SQLite TTL cache and re-fetch live feeds."),
) -> dict[str, Any]:
    """Return live health, feature counts, cache telemetry, and endpoint paths across all 5 OSINT overlay domains."""
    t0 = time.monotonic()

    async def _timed(name: str, coro: Any) -> tuple[str, dict[str, Any]]:
        s0 = time.monotonic()
        try:
            res = await coro
            meta = res.get("metadata", {})
            sources = meta.get("sources", {})
            any_ok = any(bool(v.get("ok")) for v in sources.values() if isinstance(v, dict)) if sources else False
            return name, {
                "ok": any_ok or len(res.get("features", [])) > 0,
                "count": meta.get("count", len(res.get("features", []))),
                "total_available": meta.get("total_available", meta.get("total_cables", meta.get("total_catalog", meta.get("count", 0)))),
                "cached": bool(meta.get("cached", False)),
                "stale": bool(meta.get("stale", False)),
                "updated_at": meta.get("updated_at"),
                "latency_ms": round((time.monotonic() - s0) * 1000.0, 1),
                "sources": sources,
            }
        except Exception as exc:
            return name, {
                "ok": False,
                "count": 0,
                "error": f"{type(exc).__name__}: {exc}",
                "latency_ms": round((time.monotonic() - s0) * 1000.0, 1),
            }

    results = await asyncio.gather(
        _timed("aviation", fetch_aircraft(mode="mil", force_refresh=force_refresh)),
        _timed("maritime", fetch_vessels(limit=500, force_refresh=force_refresh)),
        _timed("events", fetch_events(category="all", force_refresh=force_refresh)),
        _timed("satellites", fetch_satellites(group="all", force_refresh=force_refresh)),
        _timed("cables", fetch_cables(force_refresh=force_refresh)),
    )

    domains = {name: info for name, info in results}
    active_domains = sum(1 for info in domains.values() if info.get("ok"))
    total_entities = sum(int(info.get("count") or 0) for info in domains.values())

    return {
        "status": "ok" if active_domains > 0 else "degraded",
        "utc": utc_now_iso(),
        "domains_total": len(domains),
        "domains_healthy": active_domains,
        "total_live_entities": total_entities,
        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        "endpoints": {
            "aircraft": "/api/osint/aircraft",
            "aircraft_atc": "/api/osint/aircraft/atc",
            "streetview": "/api/osint/streetview",
            "vessels": "/api/osint/vessels",
            "events": "/api/osint/events",
            "satellites": "/api/osint/satellites",
            "satellite_track": "/api/osint/satellites/{norad_id}/track",
            "cables": "/api/osint/cables",
        },
        "domains": domains,
    }


@osint_router.get("/aircraft")
async def osint_aircraft(
    mode: str = Query(
        default="mil",
        pattern="^(mil|area|ladd|pia|emergency)$",
        description="Feed mode: mil (global military), area (lat/lon/dist_nm), ladd, pia, or emergency (7700/7600/7500).",
    ),
    lat: float | None = Query(default=None, ge=-90.0, le=90.0, description="Center latitude for mode=area"),
    lon: float | None = Query(default=None, ge=-180.0, le=180.0, description="Center longitude for mode=area"),
    dist_nm: float = Query(default=250.0, ge=1.0, le=250.0, description="Radius in nautical miles for mode=area (max 250)"),
    limit: int = Query(default=500, ge=1, le=2000),
    force_refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """Live ADS-B military & civil aircraft GeoJSON FeatureCollection (adsb.lol v2)."""
    try:
        return await fetch_aircraft(
            mode=mode,
            lat=lat,
            lon=lon,
            dist_nm=dist_nm,
            limit=limit,
            force_refresh=force_refresh,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@osint_router.get("/aircraft/atc")
async def osint_aircraft_atc(
    lat: float = Query(..., ge=-90.0, le=90.0, description="Aircraft latitude in decimal degrees."),
    lon: float = Query(..., ge=-180.0, le=180.0, description="Aircraft longitude in decimal degrees."),
    altitude_ft: float | None = Query(default=None, ge=-2000.0, le=120000.0, description="Aircraft barometric/geometric altitude in feet."),
    is_military: bool = Query(default=False, description="Whether aircraft is military (adds Trenton Military / RAF Volmet / USAF HFGCS channels)."),
    callsign: str = Query(default="", max_length=32, description="Optional aircraft callsign."),
) -> dict[str, Any]:
    """Dynamically resolve an aircraft's active ATC sector, real OurAirports VHF frequencies, live VHF SDR LOS coverage, LiveATC link, and solar-aware regional HF ATC/VOLMET channels."""
    try:
        return await resolve_aircraft_atc(
            lat=lat,
            lon=lon,
            altitude_ft=altitude_ft,
            is_military=is_military,
            callsign=callsign,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@osint_router.get("/vessels")
async def osint_vessels(
    limit: int = Query(default=500, ge=1, le=1500, description="Max vessel features to return (default 500 for 60fps map)."),
    moving_only: bool = Query(default=False, description="Return only vessels underway (SOG >= 0.5 kt)."),
    min_sog_kt: float | None = Query(default=None, ge=0.0, le=100.0, description="Minimum speed over ground in knots."),
    ship_category: str | None = Query(
        default=None,
        description="Optional ship category filter: cargo|tanker|passenger|military|sar|fishing|tug_service|pleasure|other",
    ),
    force_refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """Live AIS maritime vessels GeoJSON FeatureCollection (Digitraffic Fintraffic Live AIS)."""
    return await fetch_vessels(
        limit=limit,
        moving_only=moving_only,
        min_sog_kt=min_sog_kt,
        ship_category=ship_category,
        force_refresh=force_refresh,
    )


@osint_router.get("/events")
async def osint_events(
    category: str = Query(
        default="all",
        pattern="^(all|military|thermal|seismic)$",
        description="Event domain filter: all, military (GDELT 2.0), thermal (NASA EONET), seismic (USGS).",
    ),
    limit: int = Query(default=300, ge=1, le=1000),
    force_refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """Live military engagements, conflict reports, thermal hazards, and seismic events GeoJSON FeatureCollection."""
    try:
        return await fetch_events(
            category=category,
            limit=limit,
            force_refresh=force_refresh,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@osint_router.get("/satellites")
async def osint_satellites(
    group: str = Query(
        default="all",
        pattern="^(all|stations|military|weather|amateur)$",
        description="CelesTrak orbital group: all, stations, military, weather, amateur.",
    ),
    limit: int = Query(default=350, ge=1, le=1000),
    force_refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """Live SGP4-propagated orbital satellites GeoJSON FeatureCollection (CelesTrak GP OMM)."""
    try:
        return await fetch_satellites(
            group=group,
            limit=limit,
            force_refresh=force_refresh,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@osint_router.get("/satellites/{norad_id}/track")
async def osint_satellite_track(
    norad_id: int,
    minutes: int = Query(default=90, ge=10, le=360, description="Forward orbital ground-track horizon in minutes."),
    step_sec: int = Query(default=60, ge=15, le=300, description="Propagation step interval in seconds."),
    include_footprint: bool = Query(default=True, description="Include visibility horizon footprint Polygon."),
    include_satnogs: bool = Query(default=True, description="Include live SatNOGS active transmitters metadata."),
) -> dict[str, Any]:
    """Real-time SGP4 predicted orbital ground-track LineString(s) + visibility footprint for a NORAD ID."""
    if norad_id <= 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="norad_id must be a positive integer.")
    track = await fetch_satellite_track(
        norad_id,
        minutes=minutes,
        step_sec=step_sec,
        include_footprint=include_footprint,
        include_satnogs=include_satnogs,
    )
    if track is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Satellite NORAD {norad_id} not found in CelesTrak orbital catalogs.",
        )
    return track


@osint_router.get("/cables")
async def osint_cables(
    q: str | None = Query(default=None, description="Optional substring filter on submarine cable name or ID."),
    limit: int = Query(default=1000, ge=1, le=3000),
    include_landing_points: bool = Query(default=False, description="Also include submarine cable landing point markers."),
    force_refresh: bool = Query(default=False),
) -> dict[str, Any]:
    """Live global submarine fiber-optic cables GeoJSON FeatureCollection (TeleGeography Submarine Cable Map)."""
    return await fetch_cables(
        q=q,
        limit=limit,
        include_landing_points=include_landing_points,
        force_refresh=force_refresh,
    )


@osint_router.get("/streetview")
async def osint_streetview(
    lat: float = Query(..., ge=-90.0, le=90.0, description="Target latitude in decimal degrees."),
    lon: float = Query(..., ge=-180.0, le=180.0, description="Target longitude in decimal degrees."),
    heading: float | None = Query(default=None, description="Optional viewing compass heading in degrees (0-360)."),
    radius_m: int = Query(default=1500, ge=100, le=10000, description="Search radius in meters (100-10000)."),
    limit: int = Query(default=12, ge=1, le=30, description="Maximum number of ground photos to return."),
    force_refresh: bool = Query(default=False, description="Bypass 5-minute in-memory cache."),
) -> dict[str, Any]:
    """Live zero-key 360° & ground-level Street View imagery aggregator (Panoramax, Wikimedia Commons, optional Mapillary)."""
    try:
        return await fetch_streetview(
            lat=lat,
            lon=lon,
            heading=heading,
            radius_m=radius_m,
            limit=limit,
            force_refresh=force_refresh,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
