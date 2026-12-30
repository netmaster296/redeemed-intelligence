"""FastAPI REST router for Redeemed Intelligence Public Releases & Origin-to-Theater Geolocation."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, status

from backend.modules.intel.releases import (
    SOURCE_SPECS,
    VALID_CATEGORIES,
    get_intel_sources_status,
    query_intel_releases,
)

intel_router = APIRouter(prefix="/api/intel", tags=["intel"])


@intel_router.get("/releases")
async def get_intel_releases(
    source: str | None = Query(
        default=None,
        description=(
            "Optional source ID or comma-separated IDs "
            f"({', '.join(SOURCE_SPECS.keys())})."
        ),
    ),
    category: str | None = Query(
        default=None,
        description=(
            "Optional intelligence category or comma-separated categories: "
            "defense, sanctions, cyber, advisory, crisis, declassified, geoint."
        ),
    ),
    country: str | None = Query(
        default=None,
        description="Optional ISO-2/ISO-3 country code or country/region name (e.g., IR, UA, Cuba, Middle East).",
    ),
    q: str | None = Query(
        default=None,
        description="Optional case-insensitive full-text search across title, summary, agency, target, and tags.",
    ),
    limit: int = Query(
        default=150,
        ge=1,
        le=1000,
        description="Maximum number of geolocated intelligence features to return.",
    ),
    arcs_only: bool = Query(
        default=False,
        description="When true, return only releases with distinct Origin -> Theater geolocation arcs (> 100 km).",
    ),
) -> dict[str, Any]:
    """
    Fetch real, live publicly released intelligence from official government,
    defense, sanctions, cyber, UN, IAEA, and GDELT sources with Origin -> Theater
    GeoJSON point features and great-circle arc LineStrings.
    """
    try:
        return await query_intel_releases(
            source=source,
            category=category,
            country=country,
            q=q,
            limit=limit,
            arcs_only=arcs_only,
            force_refresh=False,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@intel_router.get("/sources")
async def get_intel_sources(
    live: bool = Query(
        default=False,
        description="When true and caches are cold, probe live feeds before reporting health.",
    ),
) -> dict[str, Any]:
    """Summary of all configured public intelligence feeds and their live/cached health."""
    return await get_intel_sources_status(probe_if_empty=live)


@intel_router.post("/refresh")
async def refresh_intel_releases(
    source: str | None = Query(
        default=None,
        description="Optional single or comma-separated source ID(s) to force refresh.",
    ),
    category: str | None = Query(
        default=None,
        description="Optional category filter for the returned refreshed GeoJSON payload.",
    ),
    limit: int = Query(
        default=150,
        ge=1,
        le=1000,
        description="Maximum number of refreshed geolocated intelligence features to return.",
    ),
) -> dict[str, Any]:
    """Force-refresh SQLite-cached public intelligence feeds directly from live official APIs."""
    try:
        payload = await query_intel_releases(
            source=source,
            category=category,
            limit=limit,
            force_refresh=True,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return {
        "refreshed": True,
        "categories": sorted(VALID_CATEGORIES),
        **payload,
    }
