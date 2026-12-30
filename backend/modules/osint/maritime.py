"""Live Maritime AIS Vessel Tracking Overlay Feed (Digitraffic Fintraffic Live AIS)."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from backend.database import get_cache, get_setting, set_cache
from backend.modules.osint import (
    DEFAULT_HTTP_HEADERS,
    epoch_ms_to_iso,
    is_valid_coord,
    safe_float,
    safe_int,
    utc_now_iso,
)

logger = logging.getLogger("redeemed.osint.maritime")

DIGITRAFFIC_LOCATIONS_URL = "https://meri.digitraffic.fi/api/ais/v1/locations"
DIGITRAFFIC_VESSELS_URL = "https://meri.digitraffic.fi/api/ais/v1/vessels"

AIS_LOCATIONS_TTL_SECONDS = 30.0
AIS_METADATA_TTL_SECONDS = 3600.0  # 1 hour cache for vessel static registry

_NAV_STATUS_LABELS: dict[int, str] = {
    0: "Under way using engine",
    1: "At anchor",
    2: "Not under command",
    3: "Restricted manoeuvrability",
    4: "Constrained by draught",
    5: "Moored",
    6: "Aground",
    7: "Engaged in fishing",
    8: "Under way sailing",
    11: "Power-driven vessel towing astern",
    12: "Power-driven vessel pushing ahead",
    14: "AIS-SART / MOB / EPIRB active",
    15: "Not defined",
}


def decode_ais_ship_type(code: int | None) -> tuple[str, str]:
    """Decode ITU-R M.1371 AIS numeric ship type into (human_label, category_slug)."""
    if code is None or code <= 0:
        return "Vessel (Unspecified)", "other"
    if code == 30:
        return "Fishing Vessel", "fishing"
    if code in (31, 32):
        return "Towing Vessel", "tug_service"
    if code == 33:
        return "Dredging / Underwater Ops", "tug_service"
    if code == 34:
        return "Diving Operations", "tug_service"
    if code == 35:
        return "Military Operations", "military"
    if code == 36:
        return "Sailing Vessel", "pleasure"
    if code == 37:
        return "Pleasure Craft", "pleasure"
    if 40 <= code <= 49:
        return "High-Speed Craft", "passenger"
    if code == 50:
        return "Pilot Vessel", "tug_service"
    if code == 51:
        return "Search & Rescue Vessel", "sar"
    if code == 52:
        return "Tug", "tug_service"
    if code == 53:
        return "Port Tender", "tug_service"
    if code == 54:
        return "Anti-Pollution Vessel", "tug_service"
    if code == 55:
        return "Law Enforcement / Coast Guard", "military"
    if code == 58:
        return "Medical Transport", "sar"
    if 60 <= code <= 69:
        return "Passenger / Ferry", "passenger"
    if 70 <= code <= 79:
        return "Cargo Vessel", "cargo"
    if 80 <= code <= 89:
        return "Tanker", "tanker"
    if 90 <= code <= 99:
        return "Other Vessel", "other"
    return f"AIS Type {code}", "other"


async def _get_vessel_metadata_index(
    client: httpx.AsyncClient,
    *,
    force_refresh: bool = False,
) -> tuple[dict[str, dict[str, Any]], bool, str | None]:
    """Fetch & cache (1h) Digitraffic static vessel metadata indexed by str(mmsi)."""
    cache_key = "osint:ais:digitraffic_vessels_meta"
    if not force_refresh:
        cached = await get_cache(cache_key)
        if isinstance(cached, dict) and cached:
            return cached, True, None

    try:
        resp = await client.get(DIGITRAFFIC_VESSELS_URL)
        resp.raise_for_status()
        rows = resp.json()
        index: dict[str, dict[str, Any]] = {}
        if isinstance(rows, list):
            for v in rows:
                mmsi = safe_int(v.get("mmsi"))
                if mmsi is None:
                    continue
                index[str(mmsi)] = {
                    "name": str(v.get("name") or "").strip(),
                    "callsign": str(v.get("callSign") or "").strip(),
                    "destination": str(v.get("destination") or "").strip(),
                    "ship_type_code": safe_int(v.get("shipType")),
                    "imo": safe_int(v.get("imo")),
                    "draught_dm": safe_int(v.get("draught")),
                }
        if index:
            await set_cache(cache_key, index, ttl_seconds=AIS_METADATA_TTL_SECONDS)
        return index, False, None
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        logger.warning("Digitraffic vessel metadata fetch failed: %s", err)
        stale = await get_cache(cache_key, allow_expired=True)
        if isinstance(stale, dict):
            return stale, True, err
        return {}, False, err


def _suggest_maritime_rf(
    ship_category: str,
    sog_kt: float,
) -> tuple[int, str, str, list[dict[str, Any]]]:
    presets = [
        {"label": "Marine VHF Ch 16 Distress/Calling", "freq_hz": 156_800_000, "mode": "fm"},
        {"label": "MF/HF GMDSS Distress (2182 kHz)", "freq_hz": 2_182_000, "mode": "usb"},
        {"label": "NAVTEX International (518 kHz)", "freq_hz": 518_000, "mode": "usb"},
        {"label": "AIS Channel 1 (161.975 MHz)", "freq_hz": 161_975_000, "mode": "fm"},
        {"label": "AIS Channel 2 (162.025 MHz)", "freq_hz": 162_025_000, "mode": "fm"},
    ]
    if ship_category in {"military", "sar"} or sog_kt >= 10.0:
        return (
            2_182_000,
            "usb",
            "MF/HF GMDSS Distress & Maritime (2182 kHz USB)",
            presets,
        )
    return (
        156_800_000,
        "fm",
        "Marine VHF Channel 16 (156.800 MHz FM)",
        presets,
    )


async def fetch_vessels(
    *,
    limit: int = 500,
    moving_only: bool = False,
    min_sog_kt: float | None = None,
    ship_category: str | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """
    Fetch live AIS vessel positions from Digitraffic Fintraffic, enrich with
    1h-cached static vessel metadata, and return a crisp GeoJSON FeatureCollection.
    """
    clamped_limit = max(1, min(1500, int(limit)))
    aisstream_key = (await get_setting("aisstream_api_key") or "").strip()
    aisstream_telemetry = {
        "configured": bool(aisstream_key),
        "status": "key_configured_websocket_ready" if aisstream_key else "unconfigured",
        "note": (
            "AISstream.io API key configured in settings; global WebSocket boost available."
            if aisstream_key
            else "Optional: configure 'aisstream_api_key' in Settings for global AISstream.io WebSocket coverage beyond Nordic/Baltic waters."
        ),
    }

    cache_key = "osint:ais:digitraffic_locations_fc"
    base_payload: dict[str, Any] | None = None

    if not force_refresh:
        cached = await get_cache(cache_key)
        if isinstance(cached, dict) and isinstance(cached.get("features"), list):
            base_payload = cached
            base_meta = dict(cached.get("metadata", {}))
            base_meta["cached"] = True
            base_meta["stale"] = False
            sources = dict(base_meta.get("sources", {}))
            sources["aisstream"] = aisstream_telemetry
            base_meta["sources"] = sources
            base_payload = {
                "type": "FeatureCollection",
                "metadata": base_meta,
                "features": cached["features"],
            }

    if base_payload is None:
        try:
            async with httpx.AsyncClient(
                timeout=20.0,
                follow_redirects=True,
                headers=DEFAULT_HTTP_HEADERS,
            ) as client:
                loc_resp = await client.get(DIGITRAFFIC_LOCATIONS_URL)
                loc_resp.raise_for_status()
                loc_data = loc_resp.json()
                meta_index, meta_cached, meta_err = await _get_vessel_metadata_index(
                    client, force_refresh=force_refresh
                )
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            logger.warning("Digitraffic AIS locations fetch failed: %s", err)
            stale = await get_cache(cache_key, allow_expired=True)
            if isinstance(stale, dict) and isinstance(stale.get("features"), list):
                meta = dict(stale.get("metadata", {}))
                meta["cached"] = True
                meta["stale"] = True
                sources = dict(meta.get("sources", {}))
                sources["digitraffic_live"] = {
                    "ok": False,
                    "stale_fallback": True,
                    "coverage": "Baltic Sea, Gulf of Finland, Gulf of Bothnia & Nordic/North Sea",
                    "url": DIGITRAFFIC_LOCATIONS_URL,
                    "error": err,
                }
                sources["aisstream"] = aisstream_telemetry
                meta["sources"] = sources
                base_payload = {
                    "type": "FeatureCollection",
                    "metadata": meta,
                    "features": stale["features"],
                }
            else:
                return {
                    "type": "FeatureCollection",
                    "metadata": {
                        "domain": "maritime",
                        "count": 0,
                        "total_available": 0,
                        "updated_at": utc_now_iso(),
                        "cached": False,
                        "stale": False,
                        "ttl_seconds": int(AIS_LOCATIONS_TTL_SECONDS),
                        "sources": {
                            "digitraffic_live": {
                                "ok": False,
                                "count": 0,
                                "coverage": "Baltic Sea, Gulf of Finland, Gulf of Bothnia & Nordic/North Sea",
                                "url": DIGITRAFFIC_LOCATIONS_URL,
                                "error": err,
                            },
                            "aisstream": aisstream_telemetry,
                        },
                    },
                    "features": [],
                }
        else:
            raw_features = loc_data.get("features") if isinstance(loc_data, dict) else []
            if not isinstance(raw_features, list):
                raw_features = []

            now_ms = time.time() * 1000.0
            cutoff_ms = now_ms - 86_400_000.0  # Keep vessels heard within last 24h
            enriched_count = 0
            normalized: list[tuple[tuple[int, float, float], dict[str, Any]]] = []
            seen_mmsi: set[int] = set()

            for item in raw_features:
                if not isinstance(item, dict):
                    continue
                geom = item.get("geometry") or {}
                coords = geom.get("coordinates")
                if not isinstance(coords, list) or len(coords) < 2:
                    continue
                lon = safe_float(coords[0])
                lat = safe_float(coords[1])
                if lat is None or lon is None or not is_valid_coord(lat, lon):
                    continue

                props = item.get("properties") or {}
                mmsi = safe_int(item.get("mmsi") or props.get("mmsi"))
                if mmsi is None or mmsi in seen_mmsi:
                    continue
                seen_mmsi.add(mmsi)

                ts_ms = safe_float(props.get("timestampExternal")) or 0.0
                # Some providers may have slightly ahead/fresh clocks; only drop truly ancient >24h
                if ts_ms > 0 and ts_ms < cutoff_ms:
                    continue

                sog = safe_float(props.get("sog"))
                # ITU-R M.1371-5 AIS: 102.2/102.3 knots are sentinel "not available / >=102.2" values
                sog_kt = round(sog, 1) if (sog is not None and 0.0 <= sog < 102.0) else 0.0
                cog = safe_float(props.get("cog"))
                cog_deg = round(cog % 360.0, 1) if cog is not None and cog < 360.0 else None

                raw_hdg = safe_int(props.get("heading"))
                # ITU AIS spec: 511 = heading not available
                true_hdg = raw_hdg if (raw_hdg is not None and 0 <= raw_hdg < 360) else None
                heading_deg = float(true_hdg) if true_hdg is not None else cog_deg

                nav_stat = safe_int(props.get("navStat"))
                if nav_stat is None:
                    nav_stat = 15
                nav_text = _NAV_STATUS_LABELS.get(nav_stat, f"Status {nav_stat}")
                # Guard obvious transponder glitch on moored/anchored/aground vessels
                if nav_stat in (1, 5, 6) and sog_kt >= 40.0:
                    sog_kt = 0.0

                meta_row = meta_index.get(str(mmsi))
                has_meta = meta_row is not None
                if has_meta:
                    enriched_count += 1
                vessel_name = (meta_row.get("name") if meta_row else "") or f"MMSI {mmsi}"
                destination = (meta_row.get("destination") if meta_row else "") or ""
                callsign = (meta_row.get("callsign") if meta_row else "") or ""
                imo = meta_row.get("imo") if meta_row else None
                ship_type_code = meta_row.get("ship_type_code") if meta_row else None
                draught_dm = meta_row.get("draught_dm") if meta_row else None
                draught_m = round(draught_dm / 10.0, 1) if draught_dm and draught_dm > 0 else None

                ship_type_label, ship_cat = decode_ais_ship_type(ship_type_code)
                rf_hz, rf_mode, rf_label, rf_presets = _suggest_maritime_rf(ship_cat, sog_kt)

                feat = {
                    "type": "Feature",
                    "id": str(mmsi),
                    "geometry": {
                        "type": "Point",
                        "coordinates": [round(lon, 6), round(lat, 6)],
                    },
                    "properties": {
                        "mmsi": mmsi,
                        "name": vessel_name,
                        "callsign": callsign,
                        "imo": imo,
                        "ship_type": ship_type_label,
                        "ship_type_code": ship_type_code,
                        "ship_category": ship_cat,
                        "destination": destination,
                        "draught_m": draught_m,
                        "sog_kt": sog_kt,
                        "cog_deg": cog_deg,
                        "heading_deg": heading_deg,
                        "true_heading_deg": true_hdg,
                        "nav_stat": nav_stat,
                        "nav_status_text": nav_text,
                        "has_metadata": has_meta,
                        "timestamp": epoch_ms_to_iso(ts_ms) or utc_now_iso(),
                        "lat": round(lat, 6),
                        "lon": round(lon, 6),
                        "suggested_rf_hz": rf_hz,
                        "suggested_rf_mode": rf_mode,
                        "suggested_rf_label": rf_label,
                        "rf_presets": rf_presets,
                        "source": "digitraffic_live",
                    },
                }
                # Freshness bucket (10 min windows) -> underway moving vessels -> exact timestamp
                freshness_bucket = int(ts_ms // 600_000) if ts_ms > 0 else 0
                sort_key = (freshness_bucket, sog_kt, ts_ms)
                normalized.append((sort_key, feat))

            normalized.sort(key=lambda pair: pair[0], reverse=True)
            all_features = [f for _, f in normalized]

            base_payload = {
                "type": "FeatureCollection",
                "metadata": {
                    "domain": "maritime",
                    "count": len(all_features),
                    "total_available": len(all_features),
                    "moving_count": sum(1 for f in all_features if f["properties"]["sog_kt"] >= 0.5),
                    "enriched_count": enriched_count,
                    "updated_at": loc_data.get("dataUpdatedTime") or utc_now_iso(),
                    "cached": False,
                    "stale": False,
                    "ttl_seconds": int(AIS_LOCATIONS_TTL_SECONDS),
                    "sources": {
                        "digitraffic_live": {
                            "ok": True,
                            "count": len(all_features),
                            "raw_count": len(raw_features),
                            "metadata_enriched": enriched_count,
                            "metadata_cached": meta_cached,
                            "metadata_error": meta_err,
                            "coverage": "Baltic Sea, Gulf of Finland, Gulf of Bothnia & Nordic/North Sea (Fintraffic Digitraffic Live AIS)",
                            "url": DIGITRAFFIC_LOCATIONS_URL,
                        },
                        "aisstream": aisstream_telemetry,
                    },
                },
                "features": all_features,
            }
            await set_cache(cache_key, base_payload, ttl_seconds=AIS_LOCATIONS_TTL_SECONDS)

    # Apply query filters without mutating cached feature list
    filtered = base_payload["features"]
    if moving_only:
        filtered = [f for f in filtered if (f["properties"].get("sog_kt") or 0.0) >= 0.5]
    if min_sog_kt is not None:
        filtered = [f for f in filtered if (f["properties"].get("sog_kt") or 0.0) >= float(min_sog_kt)]
    if ship_category and ship_category.strip().lower() != "all":
        cat_target = ship_category.strip().lower()
        filtered = [f for f in filtered if f["properties"].get("ship_category") == cat_target]

    total_matched = len(filtered)
    sliced = filtered[:clamped_limit]
    out_meta = dict(base_payload["metadata"])
    out_meta["count"] = len(sliced)
    out_meta["total_matched"] = total_matched
    return {
        "type": "FeatureCollection",
        "metadata": out_meta,
        "features": sliced,
    }
