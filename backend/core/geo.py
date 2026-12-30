"""Astronomical and spherical geospatial computations for Redeemed Intelligence."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

EARTH_RADIUS_KM = 6371.0088
_MERCATOR_MAX_LAT = 85.0
_POLE_CLOSE_LAT = 85.05


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two WGS-84 points in kilometers."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)

    a = (
        math.sin(dphi * 0.5) ** 2
        + math.cos(phi1) * math.cos(phi2) * (math.sin(dlam * 0.5) ** 2)
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_KM * c


def initial_bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial forward azimuth from (lat1, lon1) to (lat2, lon2) in degrees [0, 360)."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlam = math.radians(lon2 - lon1)

    y = math.sin(dlam) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlam)
    bearing = math.degrees(math.atan2(y, x))
    return (bearing + 360.0) % 360.0


def destination_point(
    lat: float,
    lon: float,
    bearing_deg: float,
    distance_km: float,
) -> tuple[float, float]:
    """Compute spherical destination (lat, lon) given origin, bearing, and great-circle distance."""
    ang_dist = distance_km / EARTH_RADIUS_KM
    bearing = math.radians(bearing_deg)
    phi1 = math.radians(lat)
    lam1 = math.radians(lon)

    sin_phi2 = (
        math.sin(phi1) * math.cos(ang_dist)
        + math.cos(phi1) * math.sin(ang_dist) * math.cos(bearing)
    )
    sin_phi2 = max(-1.0, min(1.0, sin_phi2))
    phi2 = math.asin(sin_phi2)

    y = math.sin(bearing) * math.sin(ang_dist) * math.cos(phi1)
    x = math.cos(ang_dist) - math.sin(phi1) * sin_phi2
    lam2 = lam1 + math.atan2(y, x)

    dest_lat = math.degrees(phi2)
    dest_lon = ((math.degrees(lam2) + 540.0) % 360.0) - 180.0
    return dest_lat, dest_lon


def solar_position(utc_dt: datetime | None = None) -> dict[str, float | str]:
    """
    Compute the subsolar point (latitude/declination and longitude) using the
    Astronomical Almanac low-precision solar coordinates (accurate to ~0.01 deg).
    """
    if utc_dt is None:
        dt = datetime.now(timezone.utc)
    elif utc_dt.tzinfo is None:
        dt = utc_dt.replace(tzinfo=timezone.utc)
    else:
        dt = utc_dt.astimezone(timezone.utc)

    jd = dt.timestamp() / 86400.0 + 2440587.5
    n = jd - 2451545.0  # Days since J2000.0

    mean_lon_deg = (280.460 + 0.9856474 * n) % 360.0
    mean_anom_rad = math.radians((357.528 + 0.9856003 * n) % 360.0)

    ecliptic_lon_rad = math.radians(
        mean_lon_deg
        + 1.915 * math.sin(mean_anom_rad)
        + 0.020 * math.sin(2.0 * mean_anom_rad)
    )
    obliquity_rad = math.radians(23.439 - 0.0000004 * n)

    sin_dec = math.sin(obliquity_rad) * math.sin(ecliptic_lon_rad)
    declination_rad = math.asin(max(-1.0, min(1.0, sin_dec)))

    right_ascension_rad = math.atan2(
        math.cos(obliquity_rad) * math.sin(ecliptic_lon_rad),
        math.cos(ecliptic_lon_rad),
    )

    # Greenwich Mean Sidereal Time (deg)
    gmst_deg = (280.46061837 + 360.98564736629 * n) % 360.0
    # Subsolar longitude has Local Hour Angle = 0 => GHA + lon = 0
    subsolar_lon_deg = ((math.degrees(right_ascension_rad) - gmst_deg + 540.0) % 360.0) - 180.0
    subsolar_lat_deg = math.degrees(declination_rad)

    return {
        "utc": dt.isoformat().replace("+00:00", "Z"),
        "julian_date": jd,
        "declination_deg": subsolar_lat_deg,
        "subsolar_lat": subsolar_lat_deg,
        "subsolar_lon": subsolar_lon_deg,
    }


def solar_terminator_geojson(
    utc_dt: datetime | None = None,
    step_deg: float = 2.0,
) -> dict[str, Any]:
    """
    Compute real-time astronomical solar terminator and return a valid closed
    RFC 7946 GeoJSON FeatureCollection covering the night hemisphere (Polygon)
    plus the exact day/night greyline curve (LineString).
    """
    pos = solar_position(utc_dt)
    declination_deg = float(pos["declination_deg"])
    subsolar_lon = float(pos["subsolar_lon"])
    utc_iso = str(pos["utc"])

    dec_rad = math.radians(declination_deg)
    # Guard exact equinox (declination == 0) so tan(dec) never divides by zero
    if abs(dec_rad) < 1e-5:
        dec_rad = 1e-5 if dec_rad >= 0.0 else -1e-5
    tan_dec = math.tan(dec_rad)

    step = max(0.5, min(10.0, float(step_deg)))
    n_steps = int(round(360.0 / step))
    lons = [-180.0 + (360.0 * i / n_steps) for i in range(n_steps + 1)]

    curve_points: list[list[float]] = []
    for lon in lons:
        ha_rad = math.radians(lon - subsolar_lon)
        lat_rad = math.atan(-math.cos(ha_rad) / tan_dec)
        lat_deg = math.degrees(lat_rad)
        lat_clamped = max(-_MERCATOR_MAX_LAT, min(_MERCATOR_MAX_LAT, lat_deg))
        curve_points.append([round(lon, 4), round(lat_clamped, 4)])

    # Determine which pole lies in darkness and build a strictly CCW exterior ring:
    # - declination >= 0 (northern summer): South Pole is in darkness (-85.05)
    # - declination < 0 (southern summer): North Pole is in darkness (+85.05)
    if dec_rad >= 0.0:
        night_pole = "south"
        pole_lat = -_POLE_CLOSE_LAT
        # Walk terminator east->west, then down to (-180, pole_lat), east to (+180, pole_lat), close
        ring: list[list[float]] = list(reversed(curve_points))
        ring.append([-180.0, pole_lat])
        ring.append([180.0, pole_lat])
        ring.append(list(ring[0]))
    else:
        night_pole = "north"
        pole_lat = _POLE_CLOSE_LAT
        # Walk terminator west->east, then up to (+180, pole_lat), west to (-180, pole_lat), close
        ring = list(curve_points)
        ring.append([180.0, pole_lat])
        ring.append([-180.0, pole_lat])
        ring.append(list(ring[0]))

    shared_meta = {
        "utc": utc_iso,
        "subsolar_lat": round(float(pos["subsolar_lat"]), 4),
        "subsolar_lon": round(subsolar_lon, 4),
        "solar_declination_deg": round(declination_deg, 4),
        "night_pole": night_pole,
    }

    return {
        "type": "FeatureCollection",
        "properties": shared_meta,
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "kind": "night_hemisphere",
                    "name": "Solar Night Hemisphere",
                    **shared_meta,
                },
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [ring],
                },
            },
            {
                "type": "Feature",
                "properties": {
                    "kind": "terminator_line",
                    "name": "Solar Terminator Greyline",
                    **shared_meta,
                },
                "geometry": {
                    "type": "LineString",
                    "coordinates": curve_points,
                },
            },
        ],
    }


def _geodesic_circle_ring(
    lat: float,
    lon: float,
    radius_km: float,
    num_points: int = 96,
) -> list[list[float]]:
    """
    Generate a closed CCW geodesic circle ring around (lat, lon) with radius_km.
    Unwraps longitude continuously if the ring crosses the antimeridian so
    MapLibre GL renders smooth circles without world-spanning artifacts.
    """
    # Bearings descending from 360 -> 0 trace a counter-clockwise ring in (lon, lat)
    raw_pts: list[tuple[float, float]] = []
    for i in range(num_points):
        bearing = 360.0 - (360.0 * i / num_points)
        pt_lat, pt_lon = destination_point(lat, lon, bearing, radius_km)
        pt_lat = max(-_MERCATOR_MAX_LAT, min(_MERCATOR_MAX_LAT, pt_lat))
        raw_pts.append((pt_lon, pt_lat))

    # Detect antimeridian crossing and unwrap continuously around center lon
    crosses_dateline = False
    for idx in range(len(raw_pts)):
        lon_a = raw_pts[idx][0]
        lon_b = raw_pts[(idx + 1) % len(raw_pts)][0]
        if abs(lon_b - lon_a) > 180.0:
            crosses_dateline = True
            break

    ring: list[list[float]] = []
    for pt_lon, pt_lat in raw_pts:
        if crosses_dateline:
            delta = pt_lon - lon
            if delta > 180.0:
                pt_lon -= 360.0
            elif delta < -180.0:
                pt_lon += 360.0
        ring.append([round(pt_lon, 5), round(pt_lat, 5)])

    ring.append(list(ring[0]))
    return ring


def range_rings_geojson(
    lat: float,
    lon: float,
    freq_hz: float,
    num_points: int = 96,
) -> dict[str, Any]:
    """
    Return a GeoJSON FeatureCollection of geodesic propagation range rings:
    - <= 30 MHz (ELF/VLF/LF/MF/HF): 500 km groundwave/NVIS, 1500 km & 3500 km F2 single-hop skywave.
    - > 30 MHz (VHF/UHF/SHF/EHF): 50 km nominal & 120 km elevated line-of-sight horizon.
    """
    if freq_hz <= 30_000_000.0:
        propagation_mode = "skywave_hf"
        ring_specs = [
            (500.0, "groundwave", "Groundwave / NVIS (500 km)"),
            (1500.0, "f2_near", "F2-Layer Skywave Hop (1,500 km)"),
            (3500.0, "f2_far", "F2-Layer Single-Hop Max (3,500 km)"),
        ]
    else:
        propagation_mode = "line_of_sight"
        ring_specs = [
            (50.0, "los_nominal", "Line-of-Sight Horizon (50 km)"),
            (120.0, "los_extended", "Elevated / Tropo Horizon (120 km)"),
        ]

    features: list[dict[str, Any]] = []
    for radius_km, zone, label in ring_specs:
        ring = _geodesic_circle_ring(lat, lon, radius_km, num_points=num_points)
        features.append(
            {
                "type": "Feature",
                "properties": {
                    "radius_km": radius_km,
                    "zone": zone,
                    "label": label,
                    "propagation_mode": propagation_mode,
                    "center_lat": round(lat, 5),
                    "center_lon": round(lon, 5),
                    "freq_hz": freq_hz,
                },
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [ring],
                },
            }
        )

    return {
        "type": "FeatureCollection",
        "properties": {
            "center_lat": round(lat, 5),
            "center_lon": round(lon, 5),
            "freq_hz": freq_hz,
            "propagation_mode": propagation_mode,
            "ring_count": len(features),
        },
        "features": features,
    }
