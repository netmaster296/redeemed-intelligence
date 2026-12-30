"""Central configuration for the Redeemed Intelligence backend."""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "Redeemed Intelligence"
SERVICE_NAME = "redeemed-intelligence"
APP_VERSION = "0.1.0"

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent

LEGACY_DB_PATH = BACKEND_DIR / "argus.db"
DB_PATH = Path(
    os.environ.get("REDEEMED_DB_PATH")
    or os.environ.get("ARGUS_DB_PATH")
    or str(BACKEND_DIR / "redeemed_intelligence.db")
)
TELEMETRY_PATH = Path(
    os.environ.get("REDEEMED_TELEMETRY_PATH")
    or str(BACKEND_DIR / "live_telemetry.json")
)

DEFAULT_CORS_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

_extra_origins = (
    os.environ.get("REDEEMED_CORS_ORIGINS")
    or os.environ.get("ARGUS_CORS_ORIGINS")
    or ""
).strip()
CORS_ORIGINS: list[str] = (
    [o.strip() for o in _extra_origins.split(",") if o.strip()]
    if _extra_origins
    else DEFAULT_CORS_ORIGINS
)

USER_AGENT = f"RedeemedIntelligence/{APP_VERSION} (+https://localhost/redeemed-intelligence)"

# Cache TTL defaults (seconds)
SDR_CACHE_TTL_SECONDS = 600
SATNOGS_CACHE_TTL_SECONDS = 3600
EIBI_CACHE_TTL_SECONDS = 3600

# Documented platform setting keys with empty defaults for UI discovery
DEFAULT_SETTINGS: dict[str, str] = {
    "repeaterbook_token": "",
    "repeaterbook_email": "",
    "aisstream_api_key": "",
    "reliefweb_appname": "",
}
