"""Live integration & contract tests for Redeemed Intelligence Multi-Domain OSINT Map Overlay Feeds.

Proves EVERY live overlay feed (Aviation ADS-B, Maritime AIS, Conflict/Thermal/Seismic
Events, SGP4 Orbital Satellites + Ground Track, and Submarine Fiber-Optic Cables)
returns real, non-empty, strictly valid GeoJSON FeatureCollections with zero fake data.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from backend.main import create_app


def _assert_valid_lon_lat(lon: Any, lat: Any) -> None:
    assert isinstance(lon, (int, float)) and math.isfinite(lon), f"Invalid lon: {lon}"
    assert isinstance(lat, (int, float)) and math.isfinite(lat), f"Invalid lat: {lat}"
    assert -180.0 <= lon <= 180.0, f"Longitude out of RFC 7946 range: {lon}"
    assert -90.0 <= lat <= 90.0, f"Latitude out of RFC 7946 range: {lat}"


def _assert_valid_geometry(geom: dict[str, Any]) -> None:
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    assert gtype in {"Point", "LineString", "MultiLineString", "Polygon"}, f"Unexpected geom: {gtype}"
    if gtype == "Point":
        assert isinstance(coords, list) and len(coords) >= 2
        _assert_valid_lon_lat(coords[0], coords[1])
    elif gtype == "LineString":
        assert isinstance(coords, list) and len(coords) >= 2
        for idx, pt in enumerate(coords):
            _assert_valid_lon_lat(pt[0], pt[1])
            if idx > 0:
                assert abs(pt[0] - coords[idx - 1][0]) <= 180.0, (
                    f"Antimeridian wrap artifact in LineString: {coords[idx - 1]} -> {pt}"
                )
    elif gtype == "MultiLineString":
        assert isinstance(coords, list) and len(coords) >= 1
        for line in coords:
            assert isinstance(line, list) and len(line) >= 2
            for pt in line:
                _assert_valid_lon_lat(pt[0], pt[1])
    elif gtype == "Polygon":
        assert isinstance(coords, list) and len(coords) >= 1
        ring = coords[0]
        assert len(ring) >= 4
        assert ring[0] == ring[-1], "Polygon exterior ring must be closed"
        for pt in ring:
            _assert_valid_lon_lat(pt[0], pt[1])


@pytest.fixture(scope="module")
def client() -> TestClient:
    app = create_app()
    with TestClient(app) as tc:
        yield tc


def test_health_and_registry_mount_osint_router(client: TestClient) -> None:
    """Verify backend/main.py mounts osint_router and activates all 5 OSINT modules."""
    health = client.get("/api/health")
    assert health.status_code == 200
    hdata = health.json()
    assert hdata["routers"]["osint_http"] is True

    mods_resp = client.get("/api/platform/modules")
    assert mods_resp.status_code == 200
    by_id = {m["id"]: m for m in mods_resp.json()["modules"]}
    for domain_id in ("aviation", "maritime", "satellites", "events", "cyber"):
        assert domain_id in by_id
        assert by_id[domain_id]["status"] == "active", f"Module {domain_id} should be active"


def test_live_aviation_military_and_area(client: TestClient) -> None:
    """Verify live military ADS-B, regional area ADS-B, LADD, emergency, and 15s cache."""
    r_mil = client.get("/api/osint/aircraft", params={"mode": "mil", "force_refresh": "true"})
    assert r_mil.status_code == 200
    fc = r_mil.json()
    assert fc["type"] == "FeatureCollection"
    assert fc["metadata"]["domain"] == "aviation"
    assert fc["metadata"]["sources"]["adsb_lol"]["ok"] is True
    assert len(fc["features"]) > 0, "Expected live global military aircraft from adsb.lol"

    for feat in fc["features"][:50]:
        assert feat["type"] == "Feature"
        _assert_valid_geometry(feat["geometry"])
        props = feat["properties"]
        assert isinstance(props["hex"], str) and len(props["hex"]) >= 4
        assert isinstance(props["callsign"], str) and len(props["callsign"]) > 0
        assert props["is_military"] is True
        assert props["suggested_rf_hz"] in (11_175_000, 121_500_000, 243_000_000, 1_090_000_000)
        assert props["source"] == "adsb.lol"

    # Second call should hit SQLite 15s cache
    r_mil_cached = client.get("/api/osint/aircraft", params={"mode": "mil"})
    assert r_mil_cached.status_code == 200
    assert r_mil_cached.json()["metadata"]["cached"] is True

    # Regional area mode around Washington DC (civil + military)
    r_area = client.get(
        "/api/osint/aircraft",
        params={"mode": "area", "lat": 38.89, "lon": -77.03, "dist_nm": 150, "limit": 100},
    )
    assert r_area.status_code == 200
    area_fc = r_area.json()
    assert area_fc["type"] == "FeatureCollection"
    assert len(area_fc["features"]) > 0, "Expected live regional aircraft near Washington DC"
    assert len(area_fc["features"]) <= 100
    for feat in area_fc["features"][:25]:
        _assert_valid_geometry(feat["geometry"])

    # LADD mode
    r_ladd = client.get("/api/osint/aircraft", params={"mode": "ladd", "limit": 50})
    assert r_ladd.status_code == 200
    assert r_ladd.json()["metadata"]["sources"]["adsb_lol"]["ok"] is True

    # Emergency mode (may have 0 live emergencies, must return clean 200 FeatureCollection)
    r_emg = client.get("/api/osint/aircraft", params={"mode": "emergency"})
    assert r_emg.status_code == 200
    assert r_emg.json()["type"] == "FeatureCollection"
    assert r_emg.json()["metadata"]["sources"]["adsb_lol"]["ok"] is True

    # Area mode without coordinates must return 400
    r_bad = client.get("/api/osint/aircraft", params={"mode": "area"})
    assert r_bad.status_code == 400


def test_live_maritime_ais_vessels(client: TestClient) -> None:
    """Verify live Digitraffic AIS vessels with static metadata enrichment & honest source telemetry."""
    resp = client.get("/api/osint/vessels", params={"limit": 500, "force_refresh": "true"})
    assert resp.status_code == 200
    fc = resp.json()
    assert fc["type"] == "FeatureCollection"
    meta = fc["metadata"]
    assert meta["domain"] == "maritime"
    assert meta["sources"]["digitraffic_live"]["ok"] is True
    assert "aisstream" in meta["sources"]
    assert "Nordic" in meta["sources"]["digitraffic_live"]["coverage"] or "Baltic" in meta["sources"]["digitraffic_live"]["coverage"]
    assert 0 < len(fc["features"]) <= 500

    enriched = 0
    for feat in fc["features"][:100]:
        _assert_valid_geometry(feat["geometry"])
        p = feat["properties"]
        assert isinstance(p["mmsi"], int) and p["mmsi"] > 0
        assert isinstance(p["name"], str) and len(p["name"]) > 0
        assert isinstance(p["ship_type"], str) and len(p["ship_type"]) > 0
        assert isinstance(p["sog_kt"], (int, float)) and 0.0 <= p["sog_kt"] < 102.0
        assert p["suggested_rf_hz"] in (156_800_000, 2_182_000)
        assert p["source"] == "digitraffic_live"
        if p.get("has_metadata"):
            enriched += 1

    assert enriched > 0, "Expected static vessel metadata enrichment from Digitraffic /vessels"

    # Cache hit + moving_only filter check
    r_mov = client.get("/api/osint/vessels", params={"limit": 50, "moving_only": "true"})
    assert r_mov.status_code == 200
    mov_fc = r_mov.json()
    assert mov_fc["metadata"]["cached"] is True
    assert len(mov_fc["features"]) <= 50
    for feat in mov_fc["features"]:
        assert feat["properties"]["sog_kt"] >= 0.5


def test_live_conflicts_thermal_and_seismic_events(client: TestClient) -> None:
    """Verify live GDELT 2.0 military/conflict, NASA EONET thermal, and USGS seismic feeds."""
    for cat, expected_source_key in (
        ("military", "gdelt_v2_events"),
        ("thermal", "nasa_eonet"),
        ("seismic", "usgs_seismic"),
    ):
        r = client.get("/api/osint/events", params={"category": cat, "force_refresh": "true"})
        assert r.status_code == 200
        fc = r.json()
        assert fc["type"] == "FeatureCollection"
        assert fc["metadata"]["sources"][expected_source_key]["ok"] is True
        assert len(fc["features"]) > 0, f"Expected live real events for category={cat}"
        for feat in fc["features"][:40]:
            _assert_valid_geometry(feat["geometry"])
            p = feat["properties"]
            assert p["category"] == cat
            assert isinstance(p["title"], str) and len(p["title"]) > 3
            assert p["severity"] in {"critical", "high", "medium", "low"}
            assert isinstance(p["source"], str) and len(p["source"]) > 0
            assert isinstance(p["timestamp"], str) and "T" in p["timestamp"]
            assert isinstance(p["count"], int) and p["count"] >= 1
            _assert_valid_lon_lat(p["lon"], p["lat"])

    # Combined ?category=all must hit cache and include all 3 live categories
    r_all = client.get("/api/osint/events", params={"category": "all"})
    assert r_all.status_code == 200
    all_fc = r_all.json()
    assert all_fc["metadata"]["cached"] is True
    by_cat = all_fc["metadata"]["by_category"]
    assert by_cat["military"] > 0
    assert by_cat["thermal"] > 0
    assert by_cat["seismic"] > 0


def test_live_satellites_sgp4_and_iss_ground_track(client: TestClient) -> None:
    """Verify live CelesTrak OMM + SGP4 propagation across all 4 groups and ISS 90-min track."""
    r = client.get("/api/osint/satellites", params={"group": "all", "force_refresh": "true"})
    assert r.status_code == 200
    fc = r.json()
    assert fc["type"] == "FeatureCollection"
    meta = fc["metadata"]
    assert meta["domain"] == "satellites"
    assert len(fc["features"]) >= 100, "Expected 100+ live propagated satellites across 4 CelesTrak groups"

    for grp in ("stations", "military", "weather", "amateur"):
        assert meta["sources"][f"celestrak_{grp}"]["ok"] is True
        assert meta["by_group"][grp] > 0

    iss = None
    for feat in fc["features"]:
        _assert_valid_geometry(feat["geometry"])
        p = feat["properties"]
        assert isinstance(p["norad_id"], int) and p["norad_id"] > 0
        assert p["altitude_km"] > 80.0
        assert p["velocity_kms"] > 0.5
        assert p["footprint_radius_km"] > 500.0
        assert p["suggested_rf_hz"] > 0
        assert p["satnogs_db_url"] == f"https://db.satnogs.org/satellite/{p['norad_id']}"
        if p["norad_id"] == 25544:
            iss = p

    assert iss is not None, "ISS (NORAD 25544) must be present in live CelesTrak stations catalog"
    assert 330.0 <= iss["altitude_km"] <= 480.0, f"Unexpected ISS altitude: {iss['altitude_km']} km"
    assert 7.3 <= iss["velocity_kms"] <= 7.9, f"Unexpected ISS velocity: {iss['velocity_kms']} km/s"

    # 90-minute predicted orbital ground-track for ISS (25544)
    rt = client.get("/api/osint/satellites/25544/track", params={"minutes": 90, "step_sec": 60})
    assert rt.status_code == 200
    tfc = rt.json()
    assert tfc["type"] == "FeatureCollection"
    assert tfc["metadata"]["norad_id"] == 25544
    assert tfc["metadata"]["sample_count"] >= 90

    track_feats = [f for f in tfc["features"] if f["properties"].get("kind") == "ground_track"]
    pos_feats = [f for f in tfc["features"] if f["properties"].get("kind") == "current_position"]
    assert len(track_feats) >= 1
    assert len(pos_feats) == 1
    for feat in tfc["features"]:
        _assert_valid_geometry(feat["geometry"])
    for tf in track_feats:
        assert tf["geometry"]["type"] == "LineString"

    # Unknown NORAD ID should return 404 cleanly
    r_404 = client.get("/api/osint/satellites/999999999/track")
    assert r_404.status_code == 404


def test_live_submarine_cables_infra(client: TestClient) -> None:
    """Verify live TeleGeography submarine cable GeoJSON + landing points + search."""
    r = client.get("/api/osint/cables", params={"force_refresh": "true"})
    assert r.status_code == 200
    fc = r.json()
    assert fc["type"] == "FeatureCollection"
    meta = fc["metadata"]
    assert meta["domain"] == "infra"
    assert meta["sources"]["telegeography_cables"]["ok"] is True
    assert meta["cable_count"] >= 400, f"Expected 400+ live submarine cables, got {meta['cable_count']}"

    for feat in fc["features"][:100]:
        _assert_valid_geometry(feat["geometry"])
        p = feat["properties"]
        assert p["kind"] == "submarine_cable"
        assert isinstance(p["name"], str) and len(p["name"]) > 0
        assert p["source"] == "telegeography_submarinecablemap"

    # Cached search filter + landing points
    r_lp = client.get(
        "/api/osint/cables",
        params={"q": "atlantic", "include_landing_points": "true"},
    )
    assert r_lp.status_code == 200
    lp_fc = r_lp.json()
    assert lp_fc["metadata"]["cached"] is True
    assert lp_fc["metadata"]["cable_count"] > 0


def test_osint_summary_all_five_domains_live(client: TestClient) -> None:
    """Verify GET /api/osint/summary reports all 5 domains healthy and non-empty."""
    r = client.get("/api/osint/summary")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["domains_total"] == 5
    assert data["domains_healthy"] == 5
    assert data["total_live_entities"] > 500
    assert data["endpoints"]["aircraft_atc"] == "/api/osint/aircraft/atc"
    for key in ("aviation", "maritime", "events", "satellites", "cables"):
        assert data["domains"][key]["ok"] is True
        assert data["domains"][key]["count"] > 0


def test_dynamic_aircraft_atc_four_real_scenarios(client: TestClient) -> None:
    """Verify live OurAirports + ARTCC + MWARA + VHF LOS SDR + solar-aware HF ATC across 4 real scenarios."""
    # 1. Low-altitude plane near Miami (25.80, -80.28, alt=2500) -> KMIA Tower/Approach + LiveATC + Americas VOLMET
    r_mia = client.get(
        "/api/osint/aircraft/atc",
        params={"lat": 25.80, "lon": -80.28, "altitude_ft": 2500, "is_military": "false", "callsign": "AAL250"},
    )
    assert r_mia.status_code == 200
    mia = r_mia.json()
    assert mia["catalog"]["ok"] is True
    assert mia["catalog"]["airport_count"] >= 5000, "Expected thousands of real OurAirports VHF airports"
    assert mia["phase"] == "terminal_tower"
    assert mia["nearest_airport"] is not None
    assert mia["nearest_airport"]["ident"] == "KMIA"
    assert mia["nearest_airport"]["liveatc_url"] == "https://www.liveatc.net/search/?icao=KMIA"
    assert mia["liveatc_url"] == "https://www.liveatc.net/search/?icao=KMIA"
    assert mia["primary_vhf"] is not None
    assert 118.0 <= mia["primary_vhf"]["freq_mhz"] <= 137.0
    assert mia["primary_vhf"]["mode"] == "am"
    kmia_kinds = {f["kind"] for f in mia["nearest_airport"]["frequencies"]}
    assert "TWR" in kmia_kinds and "APP" in kmia_kinds
    assert mia["vhf_sdr_in_range"] is False
    assert mia["vhf_sdrs"] == []
    assert "LOS" in mia["vhf_coverage_note"]
    assert len(mia["hf_channels"]) >= 2
    assert any("VOLMET" in ch["label"] for ch in mia["hf_channels"])
    assert mia["best_live_action"]["kind"] == "hf_atc"
    assert mia["best_live_action"]["mode"] == "usb"

    # 2. High-altitude jet near Zurich (47.46, 8.55, alt=32000) -> LSZH / LSAS Swiss Control + LIVE VHF SDR in LOS!
    r_zrh = client.get(
        "/api/osint/aircraft/atc",
        params={"lat": 47.46, "lon": 8.55, "altitude_ft": 32000, "is_military": "false", "callsign": "SWR14A"},
    )
    assert r_zrh.status_code == 200
    zrh = r_zrh.json()
    assert zrh["phase"] == "enroute_artcc"
    assert zrh["artcc"] is not None and zrh["artcc"]["code"] == "LSAS"
    assert zrh["nearest_airport"] is not None and zrh["nearest_airport"]["ident"] == "LSZH"
    assert zrh["liveatc_url"] == "https://www.liveatc.net/search/?icao=LSZH"
    assert zrh["los_km"] >= 400.0
    assert zrh["vhf_sdr_in_range"] is True, "Expected live Swiss VHF Airband SDR (Hasenberg/HB9RE/etc.) within LOS of Zurich"
    assert len(zrh["vhf_sdrs"]) >= 1
    top_sdr = zrh["vhf_sdrs"][0]
    assert top_sdr["distance_km"] <= zrh["los_km"]
    assert top_sdr["mode"] == "am"
    assert top_sdr["receiver"]["online"] is True
    assert top_sdr["receiver"]["streamable"] is True
    assert zrh["best_live_action"]["kind"] == "vhf_sdr"
    assert zrh["best_live_action"]["mode"] == "am"
    assert zrh["best_live_action"]["receiver"]["id"] == top_sdr["receiver"]["id"]

    # 3. High-altitude military jet over Midwest US (43.4, -93.4, alt=35000, is_military=True) -> FAA ARTCC + Trenton/HFGCS + honest no-VHF LOS
    r_mil = client.get(
        "/api/osint/aircraft/atc",
        params={"lat": 43.4, "lon": -93.4, "altitude_ft": 35000, "is_military": "true", "callsign": "REACH42"},
    )
    assert r_mil.status_code == 200
    mil = r_mil.json()
    assert mil["phase"] == "enroute_artcc"
    assert mil["artcc"] is not None and mil["artcc"]["code"].startswith("Z")
    assert mil["vhf_sdr_in_range"] is False
    assert "LOS" in mil["vhf_coverage_note"]
    hf_labels = " | ".join(ch["label"] for ch in mil["hf_channels"])
    assert "Trenton Military" in hf_labels
    assert "HFGCS" in hf_labels
    expected_trenton_khz = 11232.0 if mil["is_daylight"] else 6754.0
    assert any(abs(ch["freq_khz"] - expected_trenton_khz) < 0.5 for ch in mil["hf_channels"])
    assert mil["best_live_action"]["kind"] == "hf_atc"
    assert mil["best_live_action"]["mode"] == "usb"
    assert mil["best_live_action"]["passband"] == {"low": 150, "high": 2850}

    # 4. Mid-Atlantic oceanic plane (45.0, -35.0, alt=37000) -> oceanic_hf / NAT MWARA + Gander & Shannon VOLMET
    r_nat = client.get(
        "/api/osint/aircraft/atc",
        params={"lat": 45.0, "lon": -35.0, "altitude_ft": 37000, "is_military": "false", "callsign": "BAW177"},
    )
    assert r_nat.status_code == 200
    nat = r_nat.json()
    assert nat["phase"] == "oceanic_hf"
    assert nat["oceanic_region"] is not None and nat["oceanic_region"]["code"] == "NAT"
    assert nat["vhf_sdr_in_range"] is False
    nat_labels = " | ".join(ch["label"] for ch in nat["hf_channels"])
    assert "Gander" in nat_labels and "Shannon" in nat_labels and "NAT" in nat_labels
    assert nat["best_live_action"]["kind"] == "hf_atc"
    assert nat["best_live_action"]["mode"] == "usb"


def test_streetview_panoramax_parsing_and_360_detection() -> None:
    """Verify Panoramax STAC parsing extracts view:azimuth, EXIF fallback, fov_deg, and 360° flag accurately."""
    from backend.modules.osint.streetview import parse_panoramax_feature

    pano_360 = {
        "id": "ef1eafc8-329",
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [2.3522, 48.8566]},
        "providers": [{"name": "Lejun", "roles": ["producer"]}],
        "assets": {
            "hd": {"href": "https://example.org/hd.jpg"},
            "sd": {"href": "https://example.org/sd.jpg"},
            "thumb": {"href": "https://example.org/thumb.jpg"},
        },
        "properties": {
            "view:azimuth": 102.4,
            "license": "CC-BY-SA-4.0",
            "datetime": "2025-12-02T15:00:50Z",
            "pers:interior_orientation": {
                "camera_manufacturer": "GoPro",
                "camera_model": "MAX2",
                "field_of_view": 360,
                "sensor_array_dimensions": [7680, 3840],
            },
            "exif": {"Xmp.GPano.ProjectionType": "equirectangular"},
        },
    }
    parsed = parse_panoramax_feature(pano_360, 48.8566, 2.3522)
    assert parsed is not None
    assert parsed["id"] == "panoramax:ef1eafc8-329"
    assert parsed["provider"] == "panoramax"
    assert parsed["is_360"] is True
    assert parsed["fov_deg"] == 360.0
    assert parsed["heading_deg"] == 102.4
    assert parsed["image_url"] == "https://example.org/hd.jpg"
    assert parsed["thumb_url"] == "https://example.org/thumb.jpg"
    assert "Lejun" in parsed["attribution"] and "CC-BY-SA-4.0" in parsed["attribution"]

    # Flat photo with EXIF rational GPSImgDirection fallback (not 360°)
    flat_feat = {
        "id": "flat-001",
        "geometry": {"type": "Point", "coordinates": [-74.006, 40.7128]},
        "assets": {"sd": {"href": "https://example.org/flat_sd.jpg"}},
        "properties": {
            "pers:interior_orientation": {"sensor_array_dimensions": [4000, 3000]},
            "exif": {"Exif.GPSInfo.GPSImgDirection": "365/2"},
        },
    }
    parsed_flat = parse_panoramax_feature(flat_feat, 40.7128, -74.006)
    assert parsed_flat is not None
    assert parsed_flat["is_360"] is False
    assert parsed_flat["heading_deg"] == 182.5
    assert parsed_flat["image_url"] == "https://example.org/flat_sd.jpg"

    # Wide 20:9 smartphone photo with explicit fov_deg=27 must NOT be misclassified as 360°
    wide_phone = {
        "id": "phone-wide-001",
        "geometry": {"type": "Point", "coordinates": [-74.0054, 40.7123]},
        "assets": {"hd": {"href": "https://example.org/phone_hd.jpg"}},
        "properties": {
            "view:azimuth": 0.0,
            "pers:interior_orientation": {
                "field_of_view": 27.0,
                "sensor_array_dimensions": [4000, 1800],
            },
        },
    }
    parsed_phone = parse_panoramax_feature(wide_phone, 40.7128, -74.006)
    assert parsed_phone is not None
    assert parsed_phone["is_360"] is False
    assert parsed_phone["fov_deg"] == 27.0


def test_streetview_wikimedia_non_photo_filter_and_external_links() -> None:
    """Verify strict Wikimedia photo filter rejects SVGs/maps/logos/seals and external_links build cleanly."""
    from backend.modules.osint.streetview import (
        build_external_links,
        is_valid_wikimedia_photo,
        parse_wikimedia_page,
    )

    assert is_valid_wikimedia_photo("File:City_Hall_NYC.jpg", "image/jpeg") is True
    assert is_valid_wikimedia_photo("File:Maple_Street_View.webp", "image/webp") is True
    assert is_valid_wikimedia_photo("File:Manhattan_Map.jpg", "image/jpeg") is False
    assert is_valid_wikimedia_photo("File:Flag_of_New_York.svg", "image/svg+xml") is False
    assert is_valid_wikimedia_photo("File:Agency_Logo_2025.jpg", "image/jpeg") is False
    assert is_valid_wikimedia_photo("File:City_Coat_of_Arms.jpg", "image/jpeg") is False
    assert is_valid_wikimedia_photo("File:Subway_Diagram.png", "image/png") is False
    assert is_valid_wikimedia_photo("File:Locator_chart.jpg", "image/jpeg") is False

    # Verify HTML stripping on attribution and File: cleaning
    good_page = {
        "pageid": 12345,
        "title": "File:Brooklyn_Bridge_Walkway.jpg",
        "coordinates": [{"lat": 40.7061, "lon": -73.9969}],
        "imageinfo": [
            {
                "mime": "image/jpeg",
                "thumburl": "https://thumb.wikimedia.org/bridge_1280.jpg",
                "url": "https://upload.wikimedia.org/bridge.jpg",
                "extmetadata": {
                    "Artist": {"value": '<a href="//commons.wikimedia.org/wiki/User:Test">Jane Doe</a>'},
                    "LicenseShortName": {"value": "CC BY-SA 4.0"},
                    "DateTimeOriginal": {"value": "2024-06-15"},
                },
            }
        ],
    }
    p = parse_wikimedia_page(good_page, 40.7128, -74.006)
    assert p is not None
    assert p["title"] == "Brooklyn Bridge Walkway"
    assert "<a" not in p["attribution"] and "Jane Doe" in p["attribution"]
    assert p["is_360"] is False

    links = build_external_links(40.7128, -74.006, 90.0)
    assert "viewpoint=40.7128,-74.006" in links["google_street_view"]
    assert "heading=90" in links["google_street_view"]
    assert "mapillary.com/app/" in links["mapillary"]
    assert "api.panoramax.xyz" in links["panoramax"]
    assert "openstreetmap.org" in links["osm"]


def test_live_streetview_endpoint_paris_and_cache(client: TestClient) -> None:
    """Verify live HTTP GET /api/osint/streetview returns real Panoramax 360° + Wikimedia photos & caches cleanly."""
    r = client.get(
        "/api/osint/streetview",
        params={"lat": 48.8566, "lon": 2.3522, "heading": 90, "radius_m": 1500, "limit": 12, "force_refresh": "true"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["lat"] == 48.8566
    assert data["lon"] == 2.3522
    assert data["heading_deg"] == 90.0
    assert data["radius_m"] == 1500
    assert data["cached"] is False
    assert data["sources"]["panoramax"] == "ok"
    assert data["sources"]["wikimedia"] == "ok"
    assert data["sources"]["mapillary"] in ("no_token", "ok")
    assert data["total"] == len(data["photos"])
    assert data["total"] > 0, "Expected real live Panoramax / Wikimedia photos in central Paris"
    assert "google_street_view" in data["external_links"]
    assert "panoramax" in data["external_links"]

    for photo in data["photos"]:
        _assert_valid_lon_lat(photo["lon"], photo["lat"])
        assert photo["provider"] in ("panoramax", "wikimedia", "mapillary")
        assert isinstance(photo["distance_m"], (int, float)) and photo["distance_m"] >= 0.0
        assert isinstance(photo["is_360"], bool)
        assert photo["image_url"].startswith("http")
        assert photo["thumb_url"].startswith("http")
        assert isinstance(photo["title"], str) and len(photo["title"]) > 0

    # Repeat call within 5 min should hit in-memory TTL cache
    r_cached = client.get(
        "/api/osint/streetview",
        params={"lat": 48.8566, "lon": 2.3522, "heading": 180, "radius_m": 1500, "limit": 12},
    )
    assert r_cached.status_code == 200
    cd = r_cached.json()
    assert cd["cached"] is True
    assert cd["heading_deg"] == 180.0
    assert "heading=180" in cd["external_links"]["google_street_view"]

    # Near Zurich Airport (cached from ATC test above) -> populates nearest_airport with elevation_ft
    r_zrh = client.get(
        "/api/osint/streetview",
        params={"lat": 47.4581, "lon": 8.5481, "radius_m": 1500, "limit": 6},
    )
    assert r_zrh.status_code == 200
    zdata = r_zrh.json()
    assert zdata["nearest_airport"] is not None
    assert zdata["nearest_airport"]["icao"] == "LSZH"
    assert isinstance(zdata["nearest_airport"]["elevation_ft"], int)


