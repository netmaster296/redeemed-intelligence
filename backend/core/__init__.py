"""Core domain registry and geospatial utilities for Redeemed Intelligence."""

from backend.core.geo import (
    EARTH_RADIUS_KM,
    destination_point,
    haversine_km,
    initial_bearing_deg,
    range_rings_geojson,
    solar_position,
    solar_terminator_geojson,
)
from backend.core.registry import (
    ModuleRegistry,
    OsintModuleDefinition,
    get_module,
    get_modules,
    get_services,
    registry,
    set_decoders_mounted,
    set_intel_mounted,
    set_osint_mounted,
)
from backend.core.telemetry import (
    LiveTelemetryHub,
    build_human_summary,
    telemetry,
)

__all__ = [
    "EARTH_RADIUS_KM",
    "LiveTelemetryHub",
    "ModuleRegistry",
    "OsintModuleDefinition",
    "build_human_summary",
    "destination_point",
    "get_module",
    "get_modules",
    "get_services",
    "haversine_km",
    "initial_bearing_deg",
    "range_rings_geojson",
    "registry",
    "set_decoders_mounted",
    "set_intel_mounted",
    "set_osint_mounted",
    "solar_position",
    "solar_terminator_geojson",
    "telemetry",
]
