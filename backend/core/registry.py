"""Extensible OSINT domain module registry for Redeemed Intelligence."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal


@dataclass(frozen=True)
class OsintModuleDefinition:
    id: str
    name: str
    status: Literal["active", "planned", "beta"]
    description: str
    icon: str
    color: str
    api_prefix: str | None = None
    ws_endpoint: str | None = None
    active_feeds: list[str] = field(default_factory=list)
    planned_feeds: list[str] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ModuleRegistry:
    """Ordered registry of Redeemed Intelligence domain modules with dynamic mount-state sync."""

    def __init__(self) -> None:
        self._modules: dict[str, OsintModuleDefinition] = {}

    def register(self, module: OsintModuleDefinition) -> None:
        self._modules[module.id] = module

    def get(self, module_id: str) -> OsintModuleDefinition | None:
        return self._modules.get(module_id)

    def update(self, module_id: str, **changes: Any) -> OsintModuleDefinition | None:
        existing = self._modules.get(module_id)
        if existing is None:
            return None
        updated = replace(existing, **changes)
        self._modules[module_id] = updated
        return updated

    def set_osint_mounted(self, mounted: bool) -> None:
        """
        Flip multi-domain OSINT modules (aviation, maritime, satellites, events, cyber)
        to 'active' with live /api/osint/* endpoints when osint_router is mounted, or
        keep them 'planned' when unmounted.
        """
        osint_live_specs: dict[str, dict[str, Any]] = {
            "aviation": {
                "api_prefix": "/api/osint/aircraft",
                "active_feeds": ["adsb.lol Military & Regional ADS-B"],
                "planned_feeds": ["OpenSky Network"],
            },
            "maritime": {
                "api_prefix": "/api/osint/vessels",
                "active_feeds": ["Digitraffic Live AIS", "AISstream.io (Optional Key)"],
                "planned_feeds": ["Global Fishing Watch"],
            },
            "satellites": {
                "api_prefix": "/api/osint/satellites",
                "active_feeds": ["CelesTrak SGP4 TLE & Ground Tracks", "SatNOGS Active Transmitters"],
                "planned_feeds": ["SatNOGS Live Pass"],
            },
            "events": {
                "api_prefix": "/api/osint/events",
                "active_feeds": ["GDELT 2.0 Conflict Geo", "NASA EONET Thermal", "USGS Seismic"],
                "planned_feeds": ["NASA FIRMS", "ACLED", "GPSJam"],
            },
            "cyber": {
                "api_prefix": "/api/osint/cables",
                "active_feeds": ["TeleGeography Submarine Cables"],
                "planned_feeds": ["PeeringDB IXPs", "BGP/RIPE RIS"],
            },
        }
        osint_planned_specs: dict[str, dict[str, Any]] = {
            "aviation": {
                "api_prefix": "/api/osint/aircraft",
                "active_feeds": [],
                "planned_feeds": ["adsb.lol", "OpenSky Network"],
            },
            "maritime": {
                "api_prefix": "/api/osint/vessels",
                "active_feeds": [],
                "planned_feeds": ["AISstream.io", "Global Fishing Watch"],
            },
            "satellites": {
                "api_prefix": "/api/osint/satellites",
                "active_feeds": [],
                "planned_feeds": ["CelesTrak SGP4 TLE", "SatNOGS Live Pass"],
            },
            "events": {
                "api_prefix": "/api/osint/events",
                "active_feeds": [],
                "planned_feeds": ["NASA FIRMS", "GDELT", "ACLED", "GPSJam"],
            },
            "cyber": {
                "api_prefix": "/api/osint/cables",
                "active_feeds": [],
                "planned_feeds": ["Submarine Cables", "PeeringDB IXPs", "BGP/RIPE RIS"],
            },
        }
        specs = osint_live_specs if mounted else osint_planned_specs
        new_status: Literal["active", "planned"] = "active" if mounted else "planned"
        for mod_id, cfg in specs.items():
            self.update(
                mod_id,
                status=new_status,
                api_prefix=cfg["api_prefix"],
                active_feeds=list(cfg["active_feeds"]),
                planned_feeds=list(cfg["planned_feeds"]),
            )

    def set_intel_mounted(self, mounted: bool) -> None:
        """
        Flip the 'intel' (Public Intelligence & Releases) module to 'active'
        when intel_router is mounted, or 'planned' when unmounted.
        """
        if mounted:
            self.update(
                "intel",
                status="active",
                api_prefix="/api/intel/releases",
                active_feeds=[
                    "Federal Register (DoD / State / OFAC / BIS / CISA)",
                    "CISA Known Exploited Vulnerabilities (KEV)",
                    "U.S. State Dept Travel & Security Advisories",
                    "GDELT 2.0 Intelligence Dispatches",
                    "UN OCHA ReliefWeb Crisis Reports",
                ],
                planned_feeds=["National Archives Declassified Catalog"],
            )
        else:
            self.update(
                "intel",
                status="planned",
                api_prefix="/api/intel/releases",
                active_feeds=[],
                planned_feeds=[
                    "Federal Register (DoD / OFAC / State)",
                    "CISA KEV",
                    "State Dept Advisories",
                    "UN ReliefWeb",
                    "GDELT Intel Dispatches",
                ],
            )

    def set_decoders_mounted(self, mounted: bool) -> None:
        """Record live mount status for the DSP decoders & multilingual translator suite."""
        self._decoders_mounted = bool(mounted)
        rf_mod = self._modules.get("rf")
        if rf_mod is not None:
            base_caps = [
                "live_waterfall_fft",
                "live_audio_demod",
                "full_spectrum_identification",
                "spatial_sdr_matching",
                "intercept_logging",
            ]
            if mounted:
                base_caps.extend(
                    [
                        "decoders",
                        "translator",
                        "cw_morse",
                        "rtty_baudot",
                        "navtex_sitor_b",
                        "psk31",
                        "afsk1200_aprs",
                        "dtmf_ctcss",
                        "signal_classifier",
                        "voice_stt",
                    ]
                )
            self.update("rf", capabilities=base_caps)

    def get_services(self) -> list[dict[str, Any]]:
        status_val: Literal["active", "planned"] = (
            "active" if getattr(self, "_decoders_mounted", False) else "planned"
        )
        return [
            {
                "id": "decoders",
                "name": "Multi-Mode RF DSP Decoders & Signal Classifier",
                "status": status_val,
                "endpoints": [
                    "/api/decoders/modes",
                    "/api/decoders/decode",
                    "/api/decoders/test-signal",
                ],
                "ws_endpoint": "/ws/decoders/live",
                "capabilities": [
                    "cw_morse",
                    "rtty_baudot",
                    "navtex_sitor_b",
                    "psk31",
                    "afsk1200_aprs",
                    "dtmf_ctcss",
                    "signal_classifier",
                    "voice_stt",
                ],
            },
            {
                "id": "translator",
                "name": "Built-In Multi-Language OSINT & Radio Translator",
                "status": status_val,
                "endpoints": [
                    "/api/translate",
                    "/api/translate/batch",
                    "/api/translate/languages",
                ],
                "ws_endpoint": None,
                "capabilities": [
                    "auto_language_detection",
                    "50_plus_languages",
                    "batch_translation",
                    "sqlite_translation_cache",
                    "local_ollama_optional",
                ],
            },
        ]

    def list_modules(self) -> list[OsintModuleDefinition]:
        return list(self._modules.values())

    def to_dict_list(self) -> list[dict[str, Any]]:
        return [m.to_dict() for m in self._modules.values()]


def build_default_registry() -> ModuleRegistry:
    reg = ModuleRegistry()

    reg.register(
        OsintModuleDefinition(
            id="rf",
            name="RF Spectrum & SIGINT",
            status="active",
            description=(
                "Live global federated SDR receivers, real-time FFT waterfall & audio "
                "demodulation, full 3 Hz–300 GHz allocation intelligence, SatNOGS ground "
                "stations & transponders, EiBi shortwave schedules, and spatial SDR matching."
            ),
            icon="radio",
            color="#22d3ee",
            api_prefix="/api/rf",
            ws_endpoint="/ws/rf/stream",
            active_feeds=[
                "KiwiSDR Global Network",
                "PhantomSDR / WebSDR Federation",
                "SatNOGS Ground Stations & Transmitters",
                "EiBi Shortwave Broadcast & Utility Schedule",
                "RepeaterBook Connector",
            ],
            planned_feeds=[],
            capabilities=[
                "live_waterfall_fft",
                "live_audio_demod",
                "full_spectrum_identification",
                "spatial_sdr_matching",
                "intercept_logging",
            ],
        )
    )

    reg.register(
        OsintModuleDefinition(
            id="aviation",
            name="Aviation / ADS-B",
            status="planned",
            description=(
                "Real-time global transponder tracking, military callsign alerts, "
                "squawk anomaly detection, and VHF/HF airband frequency correlation."
            ),
            icon="plane",
            color="#38bdf8",
            api_prefix="/api/osint/aircraft",
            ws_endpoint=None,
            active_feeds=[],
            planned_feeds=["adsb.lol", "OpenSky Network"],
            capabilities=[
                "live_aircraft_tracks",
                "military_icao_watch",
                "airband_frequency_correlation",
            ],
        )
    )

    reg.register(
        OsintModuleDefinition(
            id="maritime",
            name="Maritime / AIS",
            status="planned",
            description=(
                "Global vessel positions, dark-ship AIS gap detection, maritime GMDSS "
                "coastal monitoring, and chokepoint traffic analytics."
            ),
            icon="ship",
            color="#0ea5e9",
            api_prefix="/api/osint/vessels",
            ws_endpoint=None,
            active_feeds=[],
            planned_feeds=["AISstream.io", "Global Fishing Watch"],
            capabilities=[
                "live_vessel_ais",
                "dark_vessel_detection",
                "marine_vhf_correlation",
            ],
        )
    )

    reg.register(
        OsintModuleDefinition(
            id="satellites",
            name="Orbital / Satellites",
            status="planned",
            description=(
                "Real-time SGP4 orbital propagation, ground-track footprints, Doppler "
                "pass prediction, and live SatNOGS downlink observation scheduling."
            ),
            icon="satellite",
            color="#a855f7",
            api_prefix="/api/osint/satellites",
            ws_endpoint=None,
            active_feeds=[],
            planned_feeds=["CelesTrak SGP4 TLE", "SatNOGS Live Pass"],
            capabilities=[
                "sgp4_ground_tracks",
                "pass_doppler_prediction",
                "transponder_downlink_sync",
            ],
        )
    )

    reg.register(
        OsintModuleDefinition(
            id="events",
            name="Conflict & Thermal Events",
            status="planned",
            description=(
                "Near-real-time thermal hotspot detection, armed conflict reporting, "
                "GNSS/GPS jamming polygons, and correlated SIGINT alerting."
            ),
            icon="flame",
            color="#f97316",
            api_prefix="/api/osint/events",
            ws_endpoint=None,
            active_feeds=[],
            planned_feeds=["NASA FIRMS", "GDELT", "ACLED", "GPSJam"],
            capabilities=[
                "thermal_anomaly_layer",
                "geopolitical_event_stream",
                "gnss_jamming_heatmap",
            ],
        )
    )

    reg.register(
        OsintModuleDefinition(
            id="cyber",
            name="Cyber & Infrastructure",
            status="planned",
            description=(
                "Submarine cable landing maps, internet exchange points, BGP route "
                "hijack telemetry, and critical infrastructure outage correlation."
            ),
            icon="network",
            color="#10b981",
            api_prefix="/api/osint/cables",
            ws_endpoint=None,
            active_feeds=[],
            planned_feeds=["Submarine Cables", "PeeringDB IXPs", "BGP/RIPE RIS"],
            capabilities=[
                "submarine_cable_topology",
                "ixp_peering_overlay",
                "bgp_anomaly_alerts",
            ],
        )
    )

    reg.register(
        OsintModuleDefinition(
            id="intel",
            name="Public Intelligence & Releases",
            status="planned",
            description=(
                "Official publicly released defense, foreign policy, OFAC sanctions, "
                "CISA KEV cyber advisories, security alerts, and crisis intelligence "
                "with origin-to-theater geolocation arcs."
            ),
            icon="file-text",
            color="#f59e0b",
            api_prefix="/api/intel/releases",
            ws_endpoint=None,
            active_feeds=[],
            planned_feeds=[
                "Federal Register (DoD / OFAC / State)",
                "CISA KEV",
                "State Dept Advisories",
                "UN ReliefWeb",
                "GDELT Intel Dispatches",
            ],
            capabilities=[
                "official_public_releases",
                "origin_to_theater_arcs",
                "sanctions_and_advisory_mapping",
                "kev_cyber_intelligence",
            ],
        )
    )

    return reg


registry = build_default_registry()


def get_modules() -> list[dict[str, Any]]:
    return registry.to_dict_list()


def get_module(module_id: str) -> dict[str, Any] | None:
    mod = registry.get(module_id)
    return mod.to_dict() if mod else None


def set_osint_mounted(mounted: bool) -> None:
    registry.set_osint_mounted(mounted)


def set_intel_mounted(mounted: bool) -> None:
    registry.set_intel_mounted(mounted)


def set_decoders_mounted(mounted: bool) -> None:
    registry.set_decoders_mounted(mounted)


def get_services() -> list[dict[str, Any]]:
    return registry.get_services()
