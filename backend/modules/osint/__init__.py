"""Multi-Domain Live OSINT Map Overlay Feeds package for Redeemed Intelligence."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from backend.config import USER_AGENT

DEFAULT_HTTP_HEADERS: dict[str, str] = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json, text/plain, */*",
}


def utc_now_iso() -> str:
    """Return current UTC time as RFC-3339 / ISO-8601 Z string."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def epoch_ms_to_iso(ts_ms: float | int | None) -> str | None:
    """Convert Unix epoch milliseconds to ISO-8601 UTC string."""
    if ts_ms is None:
        return None
    try:
        sec = float(ts_ms) / 1000.0
        if not math.isfinite(sec) or sec <= 0:
            return None
        return datetime.fromtimestamp(sec, tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, OSError, OverflowError):
        return None


def is_valid_coord(lat: Any, lon: Any, *, reject_null_island: bool = True) -> bool:
    """Validate WGS-84 geographic coordinates strictly within [-90, 90] and [-180, 180]."""
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
        return False
    if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0):
        return False
    if reject_null_island and abs(lat_f) < 1e-6 and abs(lon_f) < 1e-6:
        return False
    return True


def safe_float(val: Any) -> float | None:
    """Convert value to finite float or None."""
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def safe_int(val: Any) -> int | None:
    """Convert value to int or None."""
    f = safe_float(val)
    return int(round(f)) if f is not None else None
