"""Live Orbital Satellites Overlay Feed (CelesTrak GP OMM + SGP4 Propagation)."""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sgp4 import omm
from sgp4.api import Satrec, jday

from backend.core.geo import destination_point
from backend.database import get_cache, set_cache
from backend.modules.osint import (
    DEFAULT_HTTP_HEADERS,
    is_valid_coord,
    safe_int,
    utc_now_iso,
)

logger = logging.getLogger("redeemed.osint.satellites")

CELESTRAK_GP_URL = "https://celestrak.org/NORAD/elements/gp.php"
SATNOGS_TRANSMITTERS_URL = "https://db.satnogs.org/api/transmitters/"
CELESTRAK_CACHE_TTL_SECONDS = 7200.0  # 2 hours — polite to CelesTrak
SATNOGS_TX_CACHE_TTL_SECONDS = 21600.0  # 6 hours

SATELLITE_GROUPS: tuple[str, ...] = ("stations", "military", "weather", "amateur")

# WGS-84 ellipsoid constants (km)
_WGS84_A = 6378.137
_WGS84_F = 1.0 / 298.257223563
_WGS84_E2 = _WGS84_F * (2.0 - _WGS84_F)
_EARTH_MEAN_RADIUS_KM = 6371.0088

# Verified real-world satellite RF profiles keyed by NORAD ID
_NORAD_RF_PROFILES: dict[int, dict[str, Any]] = {
    25544: {
        "suggested_rf_hz": 145_800_000,
        "suggested_rf_mode": "fm",
        "rf_band": "VHF 2m / UHF 70cm",
        "rf_frequencies": [
            {"label": "ISS FM Voice / SSTV Downlink", "freq_hz": 145_800_000, "mode": "fm"},
            {"label": "ISS APRS Packet (1200bd AFSK)", "freq_hz": 145_825_000, "mode": "fm"},
            {"label": "ISS Cross-Band Repeater Downlink", "freq_hz": 437_800_000, "mode": "fm"},
        ],
    },
    48274: {
        "suggested_rf_hz": 145_800_000,
        "suggested_rf_mode": "fm",
        "rf_band": "VHF / UHF / S-Band",
        "rf_frequencies": [
            {"label": "Tiangong / CSS Amateur Downlink", "freq_hz": 435_725_000, "mode": "fm"},
            {"label": "Tiangong VHF Voice", "freq_hz": 145_800_000, "mode": "fm"},
        ],
    },
    25338: {
        "suggested_rf_hz": 137_620_000,
        "suggested_rf_mode": "fm",
        "rf_band": "VHF APT (137 MHz)",
        "rf_frequencies": [
            {"label": "NOAA-15 APT Weather Imagery", "freq_hz": 137_620_000, "mode": "fm"},
            {"label": "NOAA-15 HRPT L-Band", "freq_hz": 1_702_500_000, "mode": "pm"},
        ],
    },
    28654: {
        "suggested_rf_hz": 137_912_500,
        "suggested_rf_mode": "fm",
        "rf_band": "VHF APT (137 MHz)",
        "rf_frequencies": [
            {"label": "NOAA-18 APT Weather Imagery", "freq_hz": 137_912_500, "mode": "fm"},
            {"label": "NOAA-18 HRPT L-Band", "freq_hz": 1_707_000_000, "mode": "pm"},
        ],
    },
    33591: {
        "suggested_rf_hz": 137_100_000,
        "suggested_rf_mode": "fm",
        "rf_band": "VHF APT (137 MHz)",
        "rf_frequencies": [
            {"label": "NOAA-19 APT Weather Imagery", "freq_hz": 137_100_000, "mode": "fm"},
            {"label": "NOAA-19 HRPT L-Band", "freq_hz": 1_698_000_000, "mode": "pm"},
        ],
    },
    57166: {
        "suggested_rf_hz": 137_900_000,
        "suggested_rf_mode": "fm",
        "rf_band": "VHF LRPT (137 MHz)",
        "rf_frequencies": [
            {"label": "METEOR-M2-3 LRPT Digital Imagery", "freq_hz": 137_900_000, "mode": "qpsk"},
            {"label": "METEOR-M2-3 HRPT L-Band", "freq_hz": 1_700_000_000, "mode": "qpsk"},
        ],
    },
    59051: {
        "suggested_rf_hz": 137_100_000,
        "suggested_rf_mode": "fm",
        "rf_band": "VHF LRPT (137 MHz)",
        "rf_frequencies": [
            {"label": "METEOR-M2-4 LRPT Digital Imagery", "freq_hz": 137_100_000, "mode": "qpsk"},
            {"label": "METEOR-M2-4 HRPT L-Band", "freq_hz": 1_700_000_000, "mode": "qpsk"},
        ],
    },
    7530: {
        "suggested_rf_hz": 145_977_500,
        "suggested_rf_mode": "cw",
        "rf_band": "VHF/UHF Amateur Linear",
        "rf_frequencies": [
            {"label": "AO-7 Mode A/B Beacon", "freq_hz": 145_977_500, "mode": "cw"},
            {"label": "AO-7 Mode A 10m Downlink", "freq_hz": 29_502_000, "mode": "usb"},
        ],
    },
    27607: {
        "suggested_rf_hz": 436_795_000,
        "suggested_rf_mode": "fm",
        "rf_band": "UHF 70cm Amateur FM",
        "rf_frequencies": [
            {"label": "SO-50 FM Repeater Downlink", "freq_hz": 436_795_000, "mode": "fm"},
        ],
    },
}


def _rf_profile_for_satellite(norad_id: int, name: str, primary_group: str) -> dict[str, Any]:
    if norad_id in _NORAD_RF_PROFILES:
        return _NORAD_RF_PROFILES[norad_id]

    upper = (name or "").upper()
    if any(k in upper for k in ("FLTSATCOM", "UFO ", "MUOS", "MILSTAR", "AEHF", "SKYNET", "SICRAL", "SYRACUSE", "WGS")):
        return {
            "suggested_rf_hz": 255_550_000,
            "suggested_rf_mode": "fm",
            "rf_band": "UHF MILSATCOM (240–270 MHz)",
            "rf_frequencies": [
                {"label": "UHF MILSATCOM Downlink Band", "freq_hz": 255_550_000, "mode": "fm"},
                {"label": "UHF Fleet Satellite Beacon", "freq_hz": 250_550_000, "mode": "cw"},
            ],
        }
    if any(k in upper for k in ("NOAA", "METEOR")):
        return {
            "suggested_rf_hz": 137_100_000,
            "suggested_rf_mode": "fm",
            "rf_band": "VHF Weather (137 MHz)",
            "rf_frequencies": [
                {"label": "Weather APT/LRPT Band", "freq_hz": 137_100_000, "mode": "fm"},
                {"label": "HRPT L-Band Downlink", "freq_hz": 1_700_000_000, "mode": "pm"},
            ],
        }
    if any(k in upper for k in ("GOES", "METEOSAT", "HIMAWARI", "ELEKTRO", "FENGYUN")):
        return {
            "suggested_rf_hz": 1_694_100_000,
            "suggested_rf_mode": "pm",
            "rf_band": "L-Band HRIT/LRIT (1.69 GHz)",
            "rf_frequencies": [
                {"label": "GEO Weather HRIT Downlink", "freq_hz": 1_694_100_000, "mode": "pm"},
            ],
        }
    if primary_group == "stations":
        return {
            "suggested_rf_hz": 145_800_000,
            "suggested_rf_mode": "fm",
            "rf_band": "VHF / S-Band Crew Comms",
            "rf_frequencies": [
                {"label": "Crew Station VHF Downlink", "freq_hz": 145_800_000, "mode": "fm"},
                {"label": "S-Band Telemetry", "freq_hz": 2_217_500_000, "mode": "pm"},
            ],
        }
    if primary_group == "military":
        return {
            "suggested_rf_hz": 255_550_000,
            "suggested_rf_mode": "fm",
            "rf_band": "UHF / X-Band Military SATCOM",
            "rf_frequencies": [
                {"label": "UHF MILSATCOM Downlink", "freq_hz": 255_550_000, "mode": "fm"},
                {"label": "S-Band TT&C Telemetry", "freq_hz": 2_250_000_000, "mode": "pm"},
            ],
        }
    if primary_group == "weather":
        return {
            "suggested_rf_hz": 1_700_000_000,
            "suggested_rf_mode": "pm",
            "rf_band": "L-Band Meteorological",
            "rf_frequencies": [
                {"label": "Meteorological L-Band HRPT", "freq_hz": 1_700_000_000, "mode": "pm"},
            ],
        }
    return {
        "suggested_rf_hz": 435_300_000,
        "suggested_rf_mode": "usb",
        "rf_band": "UHF 70cm / VHF 2m Amateur",
        "rf_frequencies": [
            {"label": "70cm Amateur Satellite Band", "freq_hz": 435_300_000, "mode": "usb"},
            {"label": "2m Amateur Satellite Band", "freq_hz": 145_850_000, "mode": "usb"},
        ],
    }


def _gmst_rad(jd_ut1: float) -> float:
    """IAU-1982 Greenwich Mean Sidereal Time (Vallado) in radians [0, 2*pi)."""
    tut1 = (jd_ut1 - 2451545.0) / 36525.0
    temp_sec = (
        -6.2e-6 * (tut1 ** 3)
        + 0.093104 * (tut1 ** 2)
        + (876600.0 * 3600.0 + 8640184.812866) * tut1
        + 67310.54841
    )
    rad = math.fmod(temp_sec * math.pi / 43200.0, 2.0 * math.pi)
    return rad + 2.0 * math.pi if rad < 0.0 else rad


def _teme_to_geodetic_wgs84(
    r_teme_km: tuple[float, float, float],
    jd: float,
    fr: float,
) -> tuple[float, float, float]:
    """Convert TEME Cartesian vector (km) at (jd, fr) to WGS-84 (lat_deg, lon_deg, alt_km)."""
    theta = _gmst_rad(jd + fr)
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)

    x_t, y_t, z_t = r_teme_km
    x_e = x_t * cos_t + y_t * sin_t
    y_e = -x_t * sin_t + y_t * cos_t
    z_e = z_t

    lon_rad = math.atan2(y_e, x_e)
    p = math.hypot(x_e, y_e)

    # Iterative Bowring / WGS-84 geodetic latitude
    lat_rad = math.atan2(z_e, p * (1.0 - _WGS84_E2))
    for _ in range(5):
        sin_lat = math.sin(lat_rad)
        n_curv = _WGS84_A / math.sqrt(1.0 - _WGS84_E2 * sin_lat * sin_lat)
        lat_rad = math.atan2(z_e + _WGS84_E2 * n_curv * sin_lat, p)

    sin_lat = math.sin(lat_rad)
    cos_lat = math.cos(lat_rad)
    n_curv = _WGS84_A / math.sqrt(1.0 - _WGS84_E2 * sin_lat * sin_lat)
    if abs(cos_lat) > 1e-6:
        alt_km = p / cos_lat - n_curv
    else:
        alt_km = abs(z_e) / max(abs(sin_lat), 1e-9) - n_curv * (1.0 - _WGS84_E2)

    lat_deg = max(-90.0, min(90.0, math.degrees(lat_rad)))
    lon_deg = ((math.degrees(lon_rad) + 180.0) % 360.0) - 180.0
    return lat_deg, lon_deg, alt_km


def _propagate_omm_at(sat: Satrec, dt_utc: datetime) -> dict[str, float] | None:
    """Propagate SGP4 Satrec at UTC datetime; returns geodetic lat/lon/alt/velocity/footprint."""
    jd, fr = jday(
        dt_utc.year,
        dt_utc.month,
        dt_utc.day,
        dt_utc.hour,
        dt_utc.minute,
        dt_utc.second + dt_utc.microsecond / 1_000_000.0,
    )
    err, r_km, v_kms = sat.sgp4(jd, fr)
    if err != 0:
        return None
    if not all(math.isfinite(c) for c in (*r_km, *v_kms)):
        return None

    lat_deg, lon_deg, alt_km = _teme_to_geodetic_wgs84(r_km, jd, fr)
    if not is_valid_coord(lat_deg, lon_deg, reject_null_island=False):
        return None
    if alt_km < -100.0 or alt_km > 500_000.0:
        return None

    vel_kms = math.sqrt(v_kms[0] ** 2 + v_kms[1] ** 2 + v_kms[2] ** 2)
    eff_alt = max(1.0, alt_km)
    ratio = _EARTH_MEAN_RADIUS_KM / (_EARTH_MEAN_RADIUS_KM + eff_alt)
    footprint_km = _EARTH_MEAN_RADIUS_KM * math.acos(max(-1.0, min(1.0, ratio)))

    return {
        "lat": round(lat_deg, 5),
        "lon": round(lon_deg, 5),
        "altitude_km": round(alt_km, 2),
        "velocity_kms": round(vel_kms, 3),
        "footprint_radius_km": round(footprint_km, 1),
    }


def _classify_orbit(alt_km: float, ecc: float) -> str:
    if ecc >= 0.25:
        return "HEO"
    if alt_km < 2000.0:
        return "LEO"
    if 34_000.0 <= alt_km <= 37_500.0:
        return "GEO"
    return "MEO"


async def _fetch_celestrak_group(
    group: str,
    *,
    force_refresh: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    cache_key = f"osint:celestrak:gp:{group}"
    url = f"{CELESTRAK_GP_URL}?GROUP={group}&FORMAT=json"

    if not force_refresh:
        cached = await get_cache(cache_key)
        if isinstance(cached, list) and cached:
            return cached, {"ok": True, "count": len(cached), "cached": True, "url": url}

    try:
        async with httpx.AsyncClient(
            timeout=25.0,
            follow_redirects=True,
            headers=DEFAULT_HTTP_HEADERS,
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            rows = resp.json()
            if not isinstance(rows, list):
                raise ValueError(f"Expected JSON list from CelesTrak group={group}")
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        logger.warning("CelesTrak fetch failed for group=%s: %s", group, err)
        stale = await get_cache(cache_key, allow_expired=True)
        if isinstance(stale, list) and stale:
            return stale, {
                "ok": False,
                "stale_fallback": True,
                "count": len(stale),
                "cached": True,
                "url": url,
                "error": err,
            }
        return [], {"ok": False, "count": 0, "cached": False, "url": url, "error": err}

    if rows:
        await set_cache(cache_key, rows, ttl_seconds=CELESTRAK_CACHE_TTL_SECONDS)
    return rows, {"ok": True, "count": len(rows), "cached": False, "url": url}


def _build_sat_feature(
    omm_row: dict[str, Any],
    groups: list[str],
    now_dt: datetime,
) -> dict[str, Any] | None:
    norad_id = safe_int(omm_row.get("NORAD_CAT_ID"))
    if norad_id is None:
        return None
    try:
        sat = Satrec()
        omm.initialize(sat, omm_row)
    except Exception:
        return None

    pos = _propagate_omm_at(sat, now_dt)
    if pos is None:
        return None

    name = str(omm_row.get("OBJECT_NAME") or f"NORAD {norad_id}").strip()
    object_id = str(omm_row.get("OBJECT_ID") or "").strip()
    mean_motion = float(omm_row.get("MEAN_MOTION") or 0.0)
    period_min = round(1440.0 / mean_motion, 2) if mean_motion > 0 else None
    inclination = round(float(omm_row.get("INCLINATION") or 0.0), 3)
    ecc = float(omm_row.get("ECCENTRICITY") or 0.0)

    primary_group = groups[0] if groups else "stations"
    rf_profile = _rf_profile_for_satellite(norad_id, name, primary_group)

    return {
        "type": "Feature",
        "id": str(norad_id),
        "geometry": {
            "type": "Point",
            "coordinates": [pos["lon"], pos["lat"]],
        },
        "properties": {
            "norad_id": norad_id,
            "name": name,
            "object_id": object_id,
            "group": primary_group,
            "groups": groups,
            "orbit_regime": _classify_orbit(pos["altitude_km"], ecc),
            "lat": pos["lat"],
            "lon": pos["lon"],
            "altitude_km": pos["altitude_km"],
            "velocity_kms": pos["velocity_kms"],
            "footprint_radius_km": pos["footprint_radius_km"],
            "inclination_deg": inclination,
            "period_min": period_min,
            "epoch": str(omm_row.get("EPOCH") or ""),
            "timestamp": now_dt.isoformat().replace("+00:00", "Z"),
            "suggested_rf_hz": rf_profile["suggested_rf_hz"],
            "suggested_rf_mode": rf_profile["suggested_rf_mode"],
            "rf_band": rf_profile["rf_band"],
            "rf_frequencies": rf_profile["rf_frequencies"],
            "satnogs_db_url": f"https://db.satnogs.org/satellite/{norad_id}",
            "satnogs_transmitters_url": f"{SATNOGS_TRANSMITTERS_URL}?satellite__norad_cat_id={norad_id}&format=json",
            "track_endpoint": f"/api/osint/satellites/{norad_id}/track",
            "source": "celestrak_sgp4",
        },
    }


async def fetch_satellites(
    *,
    group: str = "all",
    limit: int = 350,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """
    Fetch live CelesTrak OMM GP elements (cached 2h) and propagate real-time
    sub-satellite coordinates using full SGP4.
    group: 'all' | 'stations' | 'military' | 'weather' | 'amateur'
    """
    norm_group = (group or "all").strip().lower()
    if norm_group != "all" and norm_group not in SATELLITE_GROUPS:
        raise ValueError(
            f"Unsupported satellite group '{group}'. Expected all|stations|military|weather|amateur."
        )

    clamped_limit = max(1, min(1000, int(limit)))
    target_groups = SATELLITE_GROUPS if norm_group == "all" else (norm_group,)

    results = await asyncio.gather(
        *(_fetch_celestrak_group(g, force_refresh=force_refresh) for g in target_groups)
    )

    merged_omm: dict[int, tuple[dict[str, Any], list[str]]] = {}
    sources: dict[str, Any] = {}
    by_group: dict[str, int] = {}

    for grp, (rows, src_info) in zip(target_groups, results):
        sources[f"celestrak_{grp}"] = src_info
        by_group[grp] = 0
        for row in rows:
            nid = safe_int(row.get("NORAD_CAT_ID"))
            if nid is None:
                continue
            by_group[grp] += 1
            if nid in merged_omm:
                if grp not in merged_omm[nid][1]:
                    merged_omm[nid][1].append(grp)
            else:
                merged_omm[nid] = (row, [grp])

    now_dt = datetime.now(timezone.utc)
    features: list[dict[str, Any]] = []
    # Preserve priority order: stations -> military -> weather -> amateur (ISS always near top)
    group_rank = {g: idx for idx, g in enumerate(SATELLITE_GROUPS)}
    ordered_entries = sorted(
        merged_omm.values(),
        key=lambda item: (
            0 if safe_int(item[0].get("NORAD_CAT_ID")) == 25544 else 1,
            group_rank.get(item[1][0], 99),
            str(item[0].get("OBJECT_NAME") or ""),
        ),
    )

    for omm_row, grp_list in ordered_entries:
        feat = _build_sat_feature(omm_row, grp_list, now_dt)
        if feat is not None:
            features.append(feat)
            if len(features) >= clamped_limit:
                break

    all_cached = all(bool(s.get("cached")) for s in sources.values()) if sources else False
    any_stale = any(bool(s.get("stale_fallback")) for s in sources.values())

    return {
        "type": "FeatureCollection",
        "metadata": {
            "domain": "satellites",
            "group": norm_group,
            "count": len(features),
            "total_catalog": len(merged_omm),
            "by_group": by_group,
            "propagated_at": now_dt.isoformat().replace("+00:00", "Z"),
            "updated_at": utc_now_iso(),
            "propagator": "SGP4 (OMM GP + WGS-84)",
            "cached": all_cached,
            "stale": any_stale,
            "ttl_seconds": int(CELESTRAK_CACHE_TTL_SECONDS),
            "sources": sources,
        },
        "features": features,
    }


def _split_antimeridian_track(
    points: list[tuple[float, float]],
) -> list[list[list[float]]]:
    """
    Split a list of (lon, lat) track points into continuous LineString segments
    strictly inside [-180, 180] whenever the ground track crosses the antimeridian.
    """
    if not points:
        return []
    segments: list[list[list[float]]] = []
    current: list[list[float]] = [[round(points[0][0], 5), round(points[0][1], 5)]]

    for i in range(1, len(points)):
        lon1, lat1 = points[i - 1]
        lon2, lat2 = points[i]
        dlon = lon2 - lon1
        if abs(dlon) > 180.0:
            # Interpolate exact latitude at +-180 deg meridian
            if dlon > 0:
                # Crossed westward from ~-179 to ~+179
                span = (lon1 + 180.0) + (180.0 - lon2)
                frac = (lon1 + 180.0) / span if span > 1e-9 else 0.5
                lat_cross = lat1 + frac * (lat2 - lat1)
                current.append([-180.0, round(lat_cross, 5)])
                if len(current) >= 2:
                    segments.append(current)
                current = [[180.0, round(lat_cross, 5)], [round(lon2, 5), round(lat2, 5)]]
            else:
                # Crossed eastward from ~+179 to ~-179
                span = (180.0 - lon1) + (lon2 + 180.0)
                frac = (180.0 - lon1) / span if span > 1e-9 else 0.5
                lat_cross = lat1 + frac * (lat2 - lat1)
                current.append([180.0, round(lat_cross, 5)])
                if len(current) >= 2:
                    segments.append(current)
                current = [[-180.0, round(lat_cross, 5)], [round(lon2, 5), round(lat2, 5)]]
        else:
            current.append([round(lon2, 5), round(lat2, 5)])

    if len(current) >= 2:
        segments.append(current)
    return segments


def _horizon_footprint_ring(
    lat: float,
    lon: float,
    radius_km: float,
    num_points: int = 72,
) -> list[list[float]] | None:
    """
    Build a strictly [-180, 180] closed geodesic horizon footprint Polygon ring.
    Returns None if the ring wraps across the antimeridian (to avoid map artifacts
    or out-of-range longitudes; callers can omit or render point/track cleanly).
    """
    # Cap radius to avoid antipodal degeneracy for GEO/HEO
    eff_radius = min(radius_km, 9500.0)
    raw: list[tuple[float, float]] = []
    for i in range(num_points):
        bearing = 360.0 - (360.0 * i / num_points)
        pt_lat, pt_lon = destination_point(lat, lon, bearing, eff_radius)
        pt_lat = max(-85.0, min(85.0, pt_lat))
        raw.append((pt_lon, pt_lat))

    for i in range(len(raw)):
        lon_a = raw[i][0]
        lon_b = raw[(i + 1) % len(raw)][0]
        if abs(lon_b - lon_a) > 180.0:
            return None

    ring = [[round(lo, 5), round(la, 5)] for lo, la in raw]
    ring.append(list(ring[0]))
    return ring


async def _find_omm_by_norad(norad_id: int) -> tuple[dict[str, Any] | None, list[str]]:
    """Locate OMM record across cached CelesTrak groups, or fetch single CATNR on demand."""
    found_row: dict[str, Any] | None = None
    found_groups: list[str] = []

    # Check cached groups first without hitting CelesTrak unnecessarily
    for grp in SATELLITE_GROUPS:
        rows = await get_cache(f"osint:celestrak:gp:{grp}")
        if isinstance(rows, list):
            for row in rows:
                if safe_int(row.get("NORAD_CAT_ID")) == norad_id:
                    found_row = row
                    found_groups.append(grp)
                    break

    if found_row is not None:
        return found_row, found_groups

    # Check single-object cache or query CelesTrak CATNR directly
    single_key = f"osint:celestrak:catnr:{norad_id}"
    cached_single = await get_cache(single_key)
    if isinstance(cached_single, dict):
        return cached_single, ["catalog"]

    url = f"{CELESTRAK_GP_URL}?CATNR={norad_id}&FORMAT=json"
    try:
        async with httpx.AsyncClient(
            timeout=15.0,
            follow_redirects=True,
            headers=DEFAULT_HTTP_HEADERS,
        ) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list) and data:
                    await set_cache(single_key, data[0], ttl_seconds=CELESTRAK_CACHE_TTL_SECONDS)
                    return data[0], ["catalog"]
    except Exception as exc:
        logger.warning("CelesTrak CATNR=%s lookup failed: %s", norad_id, exc)

    return None, []


async def _fetch_satnogs_transmitters(norad_id: int) -> list[dict[str, Any]]:
    cache_key = f"osint:satnogs:tx:{norad_id}"
    cached = await get_cache(cache_key)
    if isinstance(cached, list):
        return cached

    url = f"{SATNOGS_TRANSMITTERS_URL}?satellite__norad_cat_id={norad_id}&format=json"
    try:
        async with httpx.AsyncClient(
            timeout=5.0,
            follow_redirects=True,
            headers=DEFAULT_HTTP_HEADERS,
        ) as client:
            resp = await client.get(url)
            if resp.status_code != 200:
                return []
            raw = resp.json()
            if not isinstance(raw, list):
                return []
    except Exception:
        return []

    cleaned: list[dict[str, Any]] = []
    for tx in raw:
        if not isinstance(tx, dict):
            continue
        if not tx.get("alive", True):
            continue
        dl = tx.get("downlink_low")
        if dl is None:
            continue
        cleaned.append(
            {
                "uuid": tx.get("uuid"),
                "description": tx.get("description") or "",
                "downlink_hz": dl,
                "uplink_hz": tx.get("uplink_low"),
                "mode": tx.get("mode") or "",
                "baud": tx.get("baud"),
                "status": tx.get("status") or "active",
            }
        )
    await set_cache(cache_key, cleaned[:25], ttl_seconds=SATNOGS_TX_CACHE_TTL_SECONDS)
    return cleaned[:25]


async def fetch_satellite_track(
    norad_id: int,
    *,
    minutes: int = 90,
    step_sec: int = 60,
    include_footprint: bool = True,
    include_satnogs: bool = True,
) -> dict[str, Any] | None:
    """
    Propagate a predicted orbital ground track (default 90 min) for a NORAD ID
    and return a GeoJSON FeatureCollection containing:
    - LineString ground-track segment(s) (antimeridian-safe, strictly [-180, 180])
    - Point feature for current live sub-satellite position
    - Optional Polygon visibility horizon footprint
    - Optional live SatNOGS active transmitters in metadata
    """
    omm_row, groups = await _find_omm_by_norad(norad_id)
    if omm_row is None:
        return None

    sat = Satrec()
    omm.initialize(sat, omm_row)

    clamped_min = max(10, min(360, int(minutes)))
    clamped_step = max(15, min(300, int(step_sec)))
    now_dt = datetime.now(timezone.utc)

    current_feat = _build_sat_feature(omm_row, groups, now_dt)
    if current_feat is None:
        return None
    current_feat["properties"]["kind"] = "current_position"

    total_sec = clamped_min * 60
    sample_points: list[tuple[float, float]] = []
    timestamps: list[str] = []
    for offset in range(0, total_sec + 1, clamped_step):
        t = now_dt + timedelta(seconds=offset)
        pos = _propagate_omm_at(sat, t)
        if pos is not None:
            sample_points.append((pos["lon"], pos["lat"]))
            timestamps.append(t.isoformat().replace("+00:00", "Z"))

    segments = _split_antimeridian_track(sample_points)
    features: list[dict[str, Any]] = []
    sat_name = current_feat["properties"]["name"]

    for idx, seg in enumerate(segments):
        features.append(
            {
                "type": "Feature",
                "id": f"sat-{norad_id}-track-{idx}",
                "geometry": {
                    "type": "LineString",
                    "coordinates": seg,
                },
                "properties": {
                    "kind": "ground_track",
                    "norad_id": norad_id,
                    "name": sat_name,
                    "segment_index": idx,
                    "segment_count": len(segments),
                    "duration_min": clamped_min,
                    "step_sec": clamped_step,
                    "start_utc": timestamps[0] if timestamps else utc_now_iso(),
                    "end_utc": timestamps[-1] if timestamps else utc_now_iso(),
                    "suggested_rf_hz": current_feat["properties"]["suggested_rf_hz"],
                },
            }
        )

    features.append(current_feat)

    if include_footprint:
        ring = _horizon_footprint_ring(
            current_feat["properties"]["lat"],
            current_feat["properties"]["lon"],
            current_feat["properties"]["footprint_radius_km"],
        )
        if ring is not None:
            features.append(
                {
                    "type": "Feature",
                    "id": f"sat-{norad_id}-footprint",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [ring],
                    },
                    "properties": {
                        "kind": "footprint",
                        "norad_id": norad_id,
                        "name": f"{sat_name} Visibility Horizon",
                        "footprint_radius_km": current_feat["properties"]["footprint_radius_km"],
                    },
                }
            )

    satnogs_txs = await _fetch_satnogs_transmitters(norad_id) if include_satnogs else []

    return {
        "type": "FeatureCollection",
        "metadata": {
            "domain": "satellites",
            "norad_id": norad_id,
            "name": sat_name,
            "groups": groups,
            "duration_min": clamped_min,
            "step_sec": clamped_step,
            "sample_count": len(sample_points),
            "segment_count": len(segments),
            "propagated_at": now_dt.isoformat().replace("+00:00", "Z"),
            "satnogs_db_url": f"https://db.satnogs.org/satellite/{norad_id}",
            "satnogs_transmitters": satnogs_txs,
            "satellite": current_feat["properties"],
        },
        "features": features,
    }
