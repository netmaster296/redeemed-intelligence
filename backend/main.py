"""FastAPI application entrypoint for Redeemed Intelligence."""

from __future__ import annotations

import asyncio
import csv
import importlib
import io
import json
import logging
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from fastapi import FastAPI, HTTPException, Query, Response, status
from fastapi.middleware.cors import CORSMiddleware

from backend.config import (
    APP_NAME,
    APP_VERSION,
    CORS_ORIGINS,
    DB_PATH,
    DEFAULT_SETTINGS,
    SERVICE_NAME,
)
from backend.core.geo import range_rings_geojson, solar_terminator_geojson
from backend.core.registry import (
    get_modules,
    get_services,
    set_decoders_mounted,
    set_intel_mounted,
    set_osint_mounted,
)
from backend.core.telemetry import build_human_summary, telemetry
from backend.database import (
    create_bookmark,
    delete_bookmark,
    get_all_settings,
    init_db,
    list_bookmarks,
    set_settings,
)
from backend.models.schemas import (
    BookmarkCreate,
    BookmarkListResponse,
    BookmarkOut,
    HealthResponse,
    OsintModuleOut,
    PlatformModulesResponse,
    PlatformServiceOut,
    RouterMountStatus,
    SettingsResponse,
    SettingsSchemaHint,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("redeemed.main")


KNOWN_SETTINGS_HINTS: list[SettingsSchemaHint] = [
    SettingsSchemaHint(
        key="repeaterbook_token",
        label="RepeaterBook API Token",
        description="Free API token from RepeaterBook for live repeater lookups.",
        secret=True,
    ),
    SettingsSchemaHint(
        key="repeaterbook_email",
        label="RepeaterBook Account Email",
        description="Contact email sent in the RepeaterBook User-Agent header.",
        secret=False,
    ),
    SettingsSchemaHint(
        key="aisstream_api_key",
        label="AISstream.io API Key",
        description="Optional API key for global AISstream.io maritime vessel tracking.",
        secret=True,
    ),
    SettingsSchemaHint(
        key="reliefweb_appname",
        label="UN OCHA ReliefWeb Appname",
        description="Optional approved appname for UN ReliefWeb API v2 crisis reports.",
        secret=False,
    ),
]


def _module_prefix_set(module_path: str) -> set[str]:
    parts = module_path.split(".")
    return {".".join(parts[:i]) for i in range(2, len(parts) + 1)}


def _mount_optional_router(
    app: FastAPI,
    module_path: str,
    attr_name: str,
) -> bool:
    """
    Mount a domain router module cleanly.
    Guards ONLY when the target module file does not exist yet during early
    parallel bootstrap — logs loudly as WARNING. Any syntax error, broken
    dependency, or missing router symbol is logged and re-raised immediately.
    """
    try:
        mod = importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        if exc.name in _module_prefix_set(module_path):
            logger.warning(
                "REDEEMED MODULE NOT PRESENT YET: '%s' (%s). "
                "Router '%s.%s' is NOT mounted.",
                module_path,
                exc,
                module_path,
                attr_name,
            )
            return False
        logger.exception(
            "REDEEMED MODULE IMPORT FAILED: missing dependency '%s' while importing '%s'",
            exc.name,
            module_path,
        )
        raise
    except Exception:
        logger.exception("REDEEMED MODULE IMPORT FAILED while importing '%s'", module_path)
        raise

    router = getattr(mod, attr_name, None)
    if router is None:
        msg = f"Module '{module_path}' does not export expected router attribute '{attr_name}'"
        logger.error(msg)
        raise ImportError(msg)

    app.include_router(router)
    logger.info("Mounted router %s.%s", module_path, attr_name)
    return True


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        db_file = await init_db()
        logger.info("Redeemed Intelligence SQLite initialized at %s", db_file)
        yield

    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    rf_http_mounted = _mount_optional_router(app, "backend.modules.rf.router", "rf_router")
    rf_ws_mounted = _mount_optional_router(app, "backend.modules.rf.kiwi_bridge", "ws_router")
    osint_http_mounted = _mount_optional_router(
        app, "backend.modules.osint.router", "osint_router"
    )
    intel_http_mounted = _mount_optional_router(
        app, "backend.modules.intel.router", "intel_router"
    )
    decoders_http_mounted = _mount_optional_router(
        app, "backend.modules.decoders.router", "decoders_router"
    )
    if decoders_http_mounted:
        decoders_mod = importlib.import_module("backend.modules.decoders.router")
        for extra_attr in ("decoders_ws_router", "ws_router"):
            extra_router = getattr(decoders_mod, extra_attr, None)
            if extra_router is not None:
                app.include_router(extra_router)
                logger.info("Mounted router backend.modules.decoders.router.%s", extra_attr)
                break

    set_osint_mounted(osint_http_mounted)
    set_intel_mounted(intel_http_mounted)
    set_decoders_mounted(decoders_http_mounted)

    app.state.started_at = time.monotonic()
    app.state.routers = RouterMountStatus(
        rf_http=rf_http_mounted,
        rf_ws=rf_ws_mounted,
        osint_http=osint_http_mounted,
        intel_http=intel_http_mounted,
        decoders_http=decoders_http_mounted,
    )

    @app.get("/api/health", response_model=HealthResponse, tags=["platform"])
    async def health() -> HealthResponse:
        active_mods = [m["id"] for m in get_modules() if m["status"] == "active"]
        return HealthResponse(
            status="ok",
            service=SERVICE_NAME,
            version=APP_VERSION,
            utc=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            uptime_seconds=round(max(0.0, time.monotonic() - app.state.started_at), 2),
            db_path=str(DB_PATH),
            modules=active_mods,
            routers=app.state.routers,
        )

    @app.get(
        "/api/platform/modules",
        response_model=PlatformModulesResponse,
        tags=["platform"],
    )
    async def platform_modules() -> PlatformModulesResponse:
        mods = [OsintModuleOut(**m) for m in get_modules()]
        svcs = [PlatformServiceOut(**s) for s in get_services()]
        active_count = sum(1 for m in mods if m.status == "active")
        planned_count = sum(1 for m in mods if m.status == "planned")
        return PlatformModulesResponse(
            total=len(mods),
            active=active_count,
            planned=planned_count,
            modules=mods,
            services=svcs,
        )

    @app.get("/api/geo/terminator", tags=["geo"])
    async def geo_terminator(
        utc: str | None = Query(
            default=None,
            description="Optional ISO-8601 UTC timestamp (defaults to current UTC time).",
        ),
    ) -> dict[str, Any]:
        dt: datetime | None = None
        if utc:
            try:
                dt = datetime.fromisoformat(utc.replace("Z", "+00:00"))
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid ISO-8601 UTC timestamp: {utc}",
                ) from exc
        return solar_terminator_geojson(dt)

    @app.get("/api/geo/range-rings", tags=["geo"])
    async def geo_range_rings(
        lat: float = Query(..., ge=-90.0, le=90.0, description="Latitude in decimal degrees"),
        lon: float = Query(..., ge=-180.0, le=180.0, description="Longitude in decimal degrees"),
        freq_hz: float = Query(..., ge=0.0, description="Operating frequency in Hz"),
    ) -> dict[str, Any]:
        return range_rings_geojson(lat=lat, lon=lon, freq_hz=freq_hz)

    @app.get("/api/bookmarks", response_model=BookmarkListResponse, tags=["bookmarks"])
    async def api_list_bookmarks(
        q: str | None = Query(default=None, description="Search query"),
        limit: int = Query(default=500, ge=1, le=5000),
    ) -> BookmarkListResponse:
        items = await list_bookmarks(q=q, limit=limit)
        return BookmarkListResponse(
            total=len(items),
            bookmarks=[BookmarkOut(**item) for item in items],
        )

    @app.post(
        "/api/bookmarks",
        response_model=BookmarkOut,
        status_code=status.HTTP_201_CREATED,
        tags=["bookmarks"],
    )
    async def api_create_bookmark(payload: BookmarkCreate) -> BookmarkOut:
        created = await create_bookmark(payload.model_dump())
        return BookmarkOut(**created)

    @app.get("/api/bookmarks/export", tags=["bookmarks"])
    async def api_export_bookmarks(
        format: str = Query(default="json", pattern="^(json|csv)$"),
    ) -> Response:
        items = await list_bookmarks(limit=5000)
        if format == "json":
            export_items = [BookmarkOut(**item).model_dump() for item in items]
            body = json.dumps(
                {
                    "exported_at": datetime.now(timezone.utc)
                    .isoformat()
                    .replace("+00:00", "Z"),
                    "total": len(export_items),
                    "bookmarks": export_items,
                },
                indent=2,
                ensure_ascii=False,
            )
            return Response(
                content=body,
                media_type="application/json; charset=utf-8",
                headers={
                    "Content-Disposition": 'attachment; filename="redeemed-intelligence-bookmarks.json"'
                },
            )

        # CSV export
        output = io.StringIO()
        fieldnames = [
            "id",
            "title",
            "freq_hz",
            "mode",
            "receiver_id",
            "receiver_name",
            "lat",
            "lon",
            "smeter_dbm",
            "tags",
            "notes",
            "created_at",
        ]
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        for item in items:
            writer.writerow(
                {
                    "id": item["id"],
                    "title": item["title"],
                    "freq_hz": item["freq_hz"],
                    "mode": item["mode"],
                    "receiver_id": item["receiver_id"] or "",
                    "receiver_name": item["receiver_name"] or "",
                    "lat": "" if item["lat"] is None else item["lat"],
                    "lon": "" if item["lon"] is None else item["lon"],
                    "smeter_dbm": "" if item["smeter_dbm"] is None else item["smeter_dbm"],
                    "tags": ";".join(item["tags"]),
                    "notes": item["notes"],
                    "created_at": item["created_at"],
                }
            )
        return Response(
            content=output.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="redeemed-intelligence-bookmarks.csv"'
            },
        )

    @app.delete("/api/bookmarks/{bookmark_id}", tags=["bookmarks"])
    async def api_delete_bookmark(bookmark_id: int) -> dict[str, Any]:
        deleted = await delete_bookmark(bookmark_id)
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Bookmark {bookmark_id} not found",
            )
        return {"deleted": True, "id": bookmark_id}

    @app.get("/api/settings", response_model=SettingsResponse, tags=["settings"])
    async def api_get_settings() -> SettingsResponse:
        stored = await get_all_settings()
        merged = {**DEFAULT_SETTINGS, **stored}
        return SettingsResponse(settings=merged, known_keys=KNOWN_SETTINGS_HINTS)

    @app.put("/api/settings", response_model=SettingsResponse, tags=["settings"])
    async def api_put_settings(payload: dict[str, Any]) -> SettingsResponse:
        raw = payload.get("settings") if (
            len(payload) == 1 and isinstance(payload.get("settings"), dict)
        ) else payload

        if not isinstance(raw, dict):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Settings payload must be a JSON object of string key/value pairs.",
            )

        clean: dict[str, str] = {}
        for k, v in raw.items():
            if not isinstance(k, str) or not k.strip():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Setting keys must be non-empty strings.",
                )
            if isinstance(v, (dict, list)):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Setting '{k}' value must be scalar, not nested object/array.",
                )
            clean[k.strip()] = "" if v is None else str(v)

        updated = await set_settings(clean)
        merged = {**DEFAULT_SETTINGS, **updated}
        return SettingsResponse(settings=merged, known_keys=KNOWN_SETTINGS_HINTS)

    # ------------------------------------------------------------------
    # Live Session Telemetry
    # ------------------------------------------------------------------

    @app.get("/api/telemetry/live", tags=["telemetry"])
    async def api_get_live_telemetry(
        include_identify: bool = Query(
            default=True,
            description="Enrich active frequency with ITU band, allocations, and live ON AIR EiBi stations.",
        ),
    ) -> dict[str, Any]:
        snapshot = telemetry.get_snapshot()
        identify_payload: dict[str, Any] | None = None

        freq_hz = snapshot.get("summary", {}).get("primary_freq_hz")
        if include_identify and isinstance(freq_hz, (int, float)) and freq_hz >= 3.0:
            try:
                spec_mod = importlib.import_module("backend.modules.rf.spectrum_db")
                base = spec_mod.classify_frequency(float(freq_hz))
                eibi_on_air: list[dict[str, Any]] = []
                if freq_hz <= 30_000_000.0:
                    try:
                        cat_mod = importlib.import_module("backend.modules.rf.catalog")
                        eibi_res = await asyncio.wait_for(
                            cat_mod.query_eibi(
                                freq_khz=float(freq_hz) / 1000.0,
                                tolerance_khz=10.0,
                                on_air_only=True,
                                limit=15,
                            ),
                            timeout=3.0,
                        )
                        eibi_on_air = list(eibi_res.get("entries") or [])
                    except Exception as exc:
                        logger.warning("Telemetry EiBi enrichment skipped: %s", exc)

                identify_payload = {
                    "freq_hz": float(freq_hz),
                    "itu_band": base.get("itu_band"),
                    "allocations": base.get("allocations") or [],
                    "suggested_modes": base.get("suggested_modes") or [],
                    "eibi_on_air": eibi_on_air,
                }
            except ModuleNotFoundError:
                logger.warning("RF spectrum_db unavailable for telemetry enrichment")
            except Exception as exc:
                logger.warning("Telemetry spectrum enrichment failed: %s", exc)

        if identify_payload is not None:
            snapshot["identify"] = identify_payload
        snapshot["human_summary"] = build_human_summary(snapshot, identify_payload)
        return snapshot

    @app.post("/api/telemetry/client", tags=["telemetry"])
    async def api_post_client_telemetry(payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Telemetry payload must be a JSON object.",
            )
        telemetry.update_client_state(payload)
        return {"ok": True}

    @app.post("/api/telemetry/clear", tags=["telemetry"])
    async def api_clear_telemetry(
        include_streams: bool = Query(default=False),
        include_decoders: bool = Query(default=False),
    ) -> dict[str, Any]:
        res = telemetry.clear(
            clear_streams=include_streams,
            clear_decoders=include_decoders,
        )
        return {"ok": True, **res}

    return app


app = create_app()
