"""Shared Pydantic models for Redeemed Intelligence platform APIs."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class RouterMountStatus(BaseModel):
    rf_http: bool
    rf_ws: bool
    osint_http: bool = False
    intel_http: bool = False
    decoders_http: bool = False


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    service: str
    version: str
    utc: str
    uptime_seconds: float
    db_path: str
    modules: list[str] = Field(default_factory=list)
    routers: RouterMountStatus


class OsintModuleOut(BaseModel):
    id: str
    name: str
    status: Literal["active", "planned", "beta"]
    description: str
    icon: str
    color: str
    api_prefix: str | None = None
    ws_endpoint: str | None = None
    active_feeds: list[str] = Field(default_factory=list)
    planned_feeds: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)


class PlatformServiceOut(BaseModel):
    id: str
    name: str
    status: Literal["active", "planned", "beta"]
    endpoints: list[str] = Field(default_factory=list)
    ws_endpoint: str | None = None
    capabilities: list[str] = Field(default_factory=list)


class PlatformModulesResponse(BaseModel):
    total: int
    active: int
    planned: int
    modules: list[OsintModuleOut]
    services: list[PlatformServiceOut] = Field(default_factory=list)


class BookmarkCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=256)
    freq_hz: float = Field(..., ge=0.0)
    mode: str = Field(default="am", min_length=1, max_length=32)
    receiver_id: str | None = None
    receiver_name: str | None = None
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lon: float | None = Field(default=None, ge=-180.0, le=180.0)
    smeter_dbm: float | None = None
    tags: list[str] | None = Field(default_factory=list)
    notes: str | None = ""


class BookmarkOut(BaseModel):
    id: int
    title: str
    freq_hz: float
    mode: str
    receiver_id: str | None = None
    receiver_name: str | None = None
    lat: float | None = None
    lon: float | None = None
    smeter_dbm: float | None = None
    tags: list[str] = Field(default_factory=list)
    notes: str = ""
    created_at: str


class BookmarkListResponse(BaseModel):
    total: int
    bookmarks: list[BookmarkOut]


class CustomReceiverCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    type: str = Field(default="kiwisdr", max_length=64)
    url: str = Field(..., min_length=4, max_length=512)
    lat: float = Field(default=0.0, ge=-90.0, le=90.0)
    lon: float = Field(default=0.0, ge=-180.0, le=180.0)
    grid: str | None = ""
    location: str | None = ""
    antenna: str | None = ""
    sdr_hw: str | None = ""
    freq_min_hz: float = Field(default=0.0, ge=0.0)
    freq_max_hz: float = Field(default=30_000_000.0, ge=0.0)


class CustomReceiverOut(CustomReceiverCreate):
    id: int
    created_at: str


class CustomRepeaterCreate(BaseModel):
    callsign: str | None = ""
    name: str | None = ""
    freq_hz: float = Field(..., ge=0.0)
    offset_hz: float | None = 0.0
    tone: str | None = ""
    mode: str | None = "FM"
    lat: float | None = Field(default=0.0, ge=-90.0, le=90.0)
    lon: float | None = Field(default=0.0, ge=-180.0, le=180.0)
    location: str | None = ""
    country: str | None = ""
    source: str | None = "custom"
    notes: str | None = ""


class CustomRepeaterOut(CustomRepeaterCreate):
    id: int
    created_at: str


class SettingsSchemaHint(BaseModel):
    key: str
    label: str
    description: str
    secret: bool = False


class SettingsResponse(BaseModel):
    settings: dict[str, str]
    known_keys: list[SettingsSchemaHint] = Field(default_factory=list)
