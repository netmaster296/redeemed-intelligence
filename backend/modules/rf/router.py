"""FastAPI HTTP router for Redeemed Intelligence RF Spectrum, Receiver Federation & SIGINT."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, File, HTTPException, Query, UploadFile, status

from backend.database import create_custom_receiver, delete_custom_receiver
from backend.models.schemas import CustomReceiverCreate, CustomRepeaterCreate
from backend.modules.rf.catalog import (
    fetch_satnogs_stations,
    fetch_satnogs_transmitters,
    filter_satnogs_transmitters,
    normalize_custom_receiver_row,
    query_eibi,
    query_receivers,
)
from backend.modules.rf.repeater_service import (
    add_repeater,
    import_repeaters_from_csv,
    list_all_repeaters,
    match_receivers,
    query_repeaterbook_live,
    remove_repeater,
)
from backend.modules.rf.spectrum_db import (
    classify_frequency,
    get_full_spectrum_catalog,
)

rf_router = APIRouter(prefix="/api/rf", tags=["rf"])


# ---------------------------------------------------------------------------
# Federated Global SDR Receiver Directory
# ---------------------------------------------------------------------------


@rf_router.get("/receivers")
async def api_get_receivers(
    band: str | None = Query(default=None, description="ITU band code (e.g. VLF, HF, VHF, UHF)"),
    freq_hz: float | None = Query(default=None, ge=0.0, description="Filter receivers covering this exact frequency (Hz)"),
    online_only: bool = Query(default=False, description="Only return online receivers"),
    streamable_only: bool = Query(default=False, description="Only return live-streamable KiwiSDR receivers"),
    type: str | None = Query(default=None, description="Filter by receiver type (kiwisdr, phantomsdr, websdr)"),
    q: str | None = Query(default=None, description="Search query (name, location, grid, antenna, url)"),
    limit: int | None = Query(default=None, ge=1, le=5000),
) -> dict[str, Any]:
    return await query_receivers(
        band=band,
        freq_hz=freq_hz,
        online_only=online_only,
        streamable_only=streamable_only,
        rx_type=type,
        q=q,
        limit=limit,
    )


@rf_router.post("/receivers/custom", status_code=status.HTTP_201_CREATED)
async def api_create_custom_receiver(payload: CustomReceiverCreate) -> dict[str, Any]:
    row = await create_custom_receiver(payload.model_dump())
    return normalize_custom_receiver_row(row)


@rf_router.delete("/receivers/custom/{receiver_id}")
async def api_delete_custom_receiver(receiver_id: str) -> dict[str, Any]:
    clean = receiver_id.strip()
    if clean.startswith("custom:"):
        clean = clean[len("custom:") :]
    try:
        numeric_id = int(clean)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid custom receiver id: {receiver_id}",
        ) from exc

    deleted = await delete_custom_receiver(numeric_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Custom receiver {receiver_id} not found",
        )
    return {"deleted": True, "id": f"custom:{numeric_id}", "db_id": numeric_id}


@rf_router.post("/receivers/refresh")
async def api_refresh_receivers() -> dict[str, Any]:
    return await query_receivers(force_refresh=True)


# ---------------------------------------------------------------------------
# SatNOGS Ground Stations & Active Orbital Transmitters
# ---------------------------------------------------------------------------


@rf_router.get("/satnogs/stations")
async def api_get_satnogs_stations(
    q: str | None = Query(default=None, description="Search station name, QTH locator, band, description"),
    band: str | None = Query(default=None, description="Filter by antenna band (VHF, UHF, L, S, etc.)"),
    online_only: bool = Query(default=False, description="Only include Online stations (exclude Testing)"),
    force_refresh: bool = Query(default=False),
    limit: int = Query(default=500, ge=1, le=2000),
) -> dict[str, Any]:
    data = await fetch_satnogs_stations(force_refresh=force_refresh)
    stations = list(data.get("stations") or [])

    if online_only:
        stations = [s for s in stations if s.get("status") == "Online"]
    if band and band.strip():
        b_target = band.strip().upper()
        stations = [
            s
            for s in stations
            if any(b_target in str(b).upper() for b in (s.get("bands") or []))
        ]
    if q and q.strip():
        needle = q.strip().lower()
        stations = [
            s
            for s in stations
            if needle in str(s.get("name") or "").lower()
            or needle in str(s.get("qthlocator") or "").lower()
            or needle in str(s.get("description") or "").lower()
            or any(needle in str(b).lower() for b in (s.get("bands") or []))
        ]

    total_matched = len(stations)
    return {
        "total": total_matched,
        "online": data.get("online", 0),
        "testing": data.get("testing", 0),
        "total_all": data.get("total_all", total_matched),
        "updated_at": data.get("updated_at"),
        "source_status": data.get("source_status"),
        "stations": stations[:limit],
    }


@rf_router.get("/satnogs/transmitters")
async def api_get_satnogs_transmitters(
    freq_hz: float | None = Query(default=None, ge=0.0, description="Filter transmitters near frequency (Hz)"),
    tolerance_hz: float = Query(default=100_000.0, ge=1_000.0, le=50_000_000.0),
    mode: str | None = Query(default=None, description="Filter by modulation mode (FM, BPSK, FSK, CW, etc.)"),
    q: str | None = Query(default=None, description="Search description, NORAD ID, sat_id, service"),
    force_refresh: bool = Query(default=False),
    limit: int = Query(default=250, ge=1, le=2000),
) -> dict[str, Any]:
    data = await fetch_satnogs_transmitters(force_refresh=force_refresh)
    all_tx = list(data.get("transmitters") or [])
    filtered = filter_satnogs_transmitters(
        all_tx,
        freq_hz=freq_hz,
        tolerance_hz=tolerance_hz,
        mode=mode,
        q=q,
        limit=limit,
    )
    return {
        "total": len(filtered),
        "catalog_total": data.get("total", len(all_tx)),
        "updated_at": data.get("updated_at"),
        "source_status": data.get("source_status"),
        "transmitters": filtered,
    }


# ---------------------------------------------------------------------------
# EiBi Global Shortwave / VLF / LF / HF Broadcast & Utility Schedule
# ---------------------------------------------------------------------------


@rf_router.get("/eibi")
async def api_get_eibi(
    freq_khz: float | None = Query(default=None, ge=0.0, description="Center frequency in kHz"),
    tolerance_khz: float = Query(default=15.0, ge=0.0, le=5000.0),
    on_air_only: bool = Query(default=False, description="Only return stations currently on-air in UTC"),
    q: str | None = Query(default=None, description="Search station, ITU code, language, target, remarks"),
    force_refresh: bool = Query(default=False),
    limit: int = Query(default=200, ge=1, le=2000),
) -> dict[str, Any]:
    return await query_eibi(
        freq_khz=freq_khz,
        tolerance_khz=tolerance_khz,
        on_air_only=on_air_only,
        q=q,
        limit=limit,
        force_refresh=force_refresh,
    )


# ---------------------------------------------------------------------------
# Full Electromagnetic Spectrum Database (3 Hz – 300 GHz) & Signal Identifier
# ---------------------------------------------------------------------------


@rf_router.get("/spectrum/bands")
async def api_get_spectrum_bands() -> dict[str, Any]:
    return get_full_spectrum_catalog()


@rf_router.get("/spectrum/identify")
async def api_identify_spectrum(
    freq_hz: float = Query(..., ge=3.0, le=300_000_000_000.0, description="Frequency in Hz (3 Hz – 300 GHz)"),
    lat: float | None = Query(default=None, ge=-90.0, le=90.0),
    lon: float | None = Query(default=None, ge=-180.0, le=180.0),
) -> dict[str, Any]:
    base = classify_frequency(freq_hz)
    freq_khz = freq_hz / 1_000.0

    # Dynamic tolerances tuned to the frequency regime
    eibi_tol_khz = 10.0 if freq_hz <= 30_000_000.0 else 0.0
    sat_tol_hz = 100_000.0 if freq_hz < 1_000_000_000.0 else 1_000_000.0
    rep_tol_hz = 25_000.0 if freq_hz <= 30_000_000.0 else 250_000.0

    async def _empty_eibi() -> dict[str, Any]:
        return {"entries": []}

    eibi_coro = (
        query_eibi(freq_khz=freq_khz, tolerance_khz=eibi_tol_khz, limit=25)
        if freq_hz <= 30_000_000.0
        else _empty_eibi()
    )
    sat_coro = (
        fetch_satnogs_transmitters()
        if freq_hz >= 20_000_000.0
        else asyncio.sleep(0, result={"transmitters": []})
    )
    rep_coro = list_all_repeaters(
        freq_hz=freq_hz,
        tolerance_hz=rep_tol_hz,
        lat=lat,
        lon=lon,
        limit=25,
    )
    match_coro = (
        match_receivers(freq_hz=freq_hz, lat=lat, lon=lon, limit=10)
        if (lat is not None and lon is not None)
        else asyncio.sleep(0, result={"matches": []})
    )

    eibi_res, sat_res, repeaters_res, match_res = await asyncio.gather(
        eibi_coro,
        sat_coro,
        rep_coro,
        match_coro,
    )

    sat_matches = (
        filter_satnogs_transmitters(
            sat_res.get("transmitters") or [],
            freq_hz=freq_hz,
            tolerance_hz=sat_tol_hz,
            limit=25,
        )
        if freq_hz >= 20_000_000.0
        else []
    )

    return {
        **base,
        "eibi_matches": eibi_res.get("entries") or [],
        "satnogs_transmitters": sat_matches,
        "repeaters": repeaters_res,
        "nearest_receivers": match_res.get("matches") or [],
    }


# ---------------------------------------------------------------------------
# Repeaters, Reference Transmitters, CSV Import & RepeaterBook API
# ---------------------------------------------------------------------------


@rf_router.get("/repeaters")
async def api_get_repeaters(
    band: str | None = Query(default=None, description="ITU band code (VLF, LF, MF, HF, VHF, UHF, SHF)"),
    freq_hz: float | None = Query(default=None, ge=0.0),
    tolerance_hz: float = Query(default=100_000.0, ge=1_000.0, le=50_000_000.0),
    q: str | None = Query(default=None, description="Search callsign, name, location, country, notes"),
    lat: float | None = Query(default=None, ge=-90.0, le=90.0),
    lon: float | None = Query(default=None, ge=-180.0, le=180.0),
    limit: int = Query(default=250, ge=1, le=2000),
) -> dict[str, Any]:
    items = await list_all_repeaters(
        band=band,
        freq_hz=freq_hz,
        tolerance_hz=tolerance_hz,
        q=q,
        lat=lat,
        lon=lon,
        limit=limit,
    )
    return {
        "total": len(items),
        "repeaters": items,
    }


@rf_router.post("/repeaters", status_code=status.HTTP_201_CREATED)
async def api_create_repeater(payload: CustomRepeaterCreate) -> dict[str, Any]:
    return await add_repeater(payload.model_dump())


@rf_router.delete("/repeaters/{repeater_id}")
async def api_delete_repeater(repeater_id: str) -> dict[str, Any]:
    deleted = await remove_repeater(repeater_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Custom repeater {repeater_id} not found",
        )
    return {"deleted": True, "id": repeater_id}


@rf_router.post("/repeaters/import-csv")
async def api_import_repeaters_csv(file: UploadFile = File(...)) -> dict[str, Any]:
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded CSV file is empty.",
        )
    try:
        csv_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        csv_text = raw_bytes.decode("latin-1", errors="replace")

    result = await import_repeaters_from_csv(csv_text)
    if result["imported"] == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No valid repeater rows found in CSV. Ensure a Frequency/freq_hz column is present.",
        )
    return result


@rf_router.get("/repeaters/repeaterbook")
async def api_query_repeaterbook(
    country: str | None = Query(default=None, description="Country name (e.g. 'United States', 'Germany')"),
    state: str | None = Query(default=None, description="State/province (for North America)"),
    band: str | None = Query(default=None, description="Optional band filter (VHF, UHF)"),
    lat: float | None = Query(default=None, ge=-90.0, le=90.0),
    lon: float | None = Query(default=None, ge=-180.0, le=180.0),
    force_refresh: bool = Query(default=False),
) -> dict[str, Any]:
    return await query_repeaterbook_live(
        country=country,
        state=state,
        band=band,
        lat=lat,
        lon=lon,
        force_refresh=force_refresh,
    )


# ---------------------------------------------------------------------------
# Spatial Nearest-SDR Matcher
# ---------------------------------------------------------------------------


@rf_router.get("/match")
async def api_match_receivers(
    freq_hz: float = Query(..., ge=3.0, le=300_000_000_000.0, description="Target frequency in Hz"),
    lat: float = Query(..., ge=-90.0, le=90.0, description="Target latitude"),
    lon: float = Query(..., ge=-180.0, le=180.0, description="Target longitude"),
    limit: int = Query(default=15, ge=1, le=100),
    in_band_only: bool = Query(default=False, description="Only return receivers covering freq_hz"),
) -> dict[str, Any]:
    return await match_receivers(
        freq_hz=freq_hz,
        lat=lat,
        lon=lon,
        limit=limit,
        in_band_only=in_band_only,
    )
