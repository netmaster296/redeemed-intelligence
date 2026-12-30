"""Unit & Live Integration Tests for Redeemed Intelligence Public Releases & Origin-to-Theater Geolocation Engine.

Verifies:
1. Gazetteer coverage (~200+ countries/territories, major intel/defense HQs), NER disambiguation,
   and spherical great-circle arc interpolation (including antimeridian unwrapping).
2. Live fetching of REAL publicly released intelligence from official public endpoints
   (Federal Register DoD/OFAC/BIS/State/IC, U.S. State Dept Advisories, CISA KEV,
   EU Sanctions Map, U.S. DoD Releases, UK MoD/FCDO, UN Peace & Security, IAEA, GDELT 2.0),
   plus honest non-crashing status reporting for registration-gated ReliefWeb v2.
3. Strict GeoJSON Point + Origin->Theater LineString arc validity and zero fabricated items.
4. REST endpoints (`/api/intel/releases`, `/api/intel/sources`, `/api/intel/refresh`),
   filters (`source`, `category`, `country`, `q`, `arcs_only`, `limit`), SQLite TTL cache,
   and live mount inside `backend.main:app` (`/api/health`, `/api/platform/modules`).
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import pytest
from fastapi.testclient import TestClient

import backend.database as db_mod
from backend.core.geo import haversine_km
from backend.main import create_app
from backend.modules.intel.gazetteer import (
    AGENCY_HQS,
    COUNTRIES,
    REGIONS,
    build_great_circle_arc,
    extract_target_location,
    resolve_agency_hq,
    resolve_country,
    resolve_domain_origin,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def intel_client(tmp_path_factory: pytest.TempPathFactory) -> TestClient:
    """Create a fresh FastAPI TestClient backed by an isolated temporary SQLite DB."""
    tmp_dir: Path = tmp_path_factory.mktemp("redeemed_intel_test")
    test_db = tmp_dir / "intel_test.db"
    orig_db_path = db_mod.DB_PATH
    db_mod.DB_PATH = test_db
    db_mod._INITIALIZED_DBS.clear()
    try:
        app = create_app()
        with TestClient(app) as client:
            yield client
    finally:
        db_mod.DB_PATH = orig_db_path
        db_mod._INITIALIZED_DBS.clear()


# ---------------------------------------------------------------------------
# 1. Gazetteer, HQ Registry, NER Disambiguation & Great-Circle Arc Unit Tests
# ---------------------------------------------------------------------------


def test_gazetteer_completeness_and_coordinates() -> None:
    """Gazetteer must cover ~195+ sovereign states/territories, regions, and major agency HQs."""
    sovereign_count = sum(1 for p in COUNTRIES.values() if p.kind == "country")
    assert sovereign_count >= 193, f"Expected >= 193 sovereign countries, got {sovereign_count}"
    assert len(COUNTRIES) >= 200
    assert len(REGIONS) >= 20

    for code, place in COUNTRIES.items():
        assert len(code) == 2
        assert math.isfinite(place.lat) and -90.0 <= place.lat <= 90.0
        assert math.isfinite(place.lon) and -180.0 <= place.lon <= 180.0

    required_hqs = {
        "us_dod",
        "us_state",
        "us_ofac",
        "us_bis",
        "us_cisa",
        "us_odni",
        "us_cia",
        "us_nsa",
        "un_ny",
        "un_geneva",
        "iaea_vienna",
        "nato_brussels",
        "eu_brussels",
        "uk_mod",
        "uk_fcdo",
        "uk_gchq",
    }
    assert required_hqs.issubset(set(AGENCY_HQS.keys()))
    for hq in AGENCY_HQS.values():
        assert math.isfinite(hq.lat) and -90.0 <= hq.lat <= 90.0
        assert math.isfinite(hq.lon) and -180.0 <= hq.lon <= 180.0


def test_country_and_agency_resolution() -> None:
    """Verify ISO-2, ISO-3, official names, variants, advisory titles, and agency slugs."""
    assert resolve_country("IR").name == "Iran"  # type: ignore[union-attr]
    assert resolve_country("IRN").code == "IR"  # type: ignore[union-attr]
    assert resolve_country("DPRK").code == "KP"  # type: ignore[union-attr]
    assert resolve_country("Türkiye").code == "TR"  # type: ignore[union-attr]
    assert resolve_country("Burma").code == "MM"  # type: ignore[union-attr]
    assert resolve_country("Côte d'Ivoire").code == "CI"  # type: ignore[union-attr]
    assert resolve_country("Cuba - Level 3: Reconsider Travel").code == "CU"  # type: ignore[union-attr]
    assert resolve_country("South China Sea").code == "REG-SCS"  # type: ignore[union-attr]

    assert resolve_agency_hq("foreign-assets-control-office").id == "us_ofac"
    assert resolve_agency_hq("defense-department").id == "us_dod"
    assert resolve_agency_hq("industry-and-security-bureau").id == "us_bis"
    assert resolve_agency_hq("UK Ministry of Defence").id == "uk_mod"

    name, iso2, lat, lon = resolve_domain_origin("www.reuters.com")
    assert iso2 == "GB"
    assert 51.0 < lat < 52.0 and -1.0 < lon < 1.0
    assert "Reuters" in name


def test_origin_to_theater_ner_and_disambiguation() -> None:
    """Foreign theater beats domestic agency mention; US Georgia does not false-trigger country GE."""
    ofac = AGENCY_HQS["us_ofac"]

    # Foreign target mentioned alongside "United States" -> Iran wins with long arc
    res_iran = extract_target_location(
        title="United States OFAC Sanctions on Iranian Drone Procurement Network",
        summary="Treasury designates entities in Tehran supporting regional militia transfers.",
        origin_lat=ofac.lat,
        origin_lon=ofac.lon,
        origin_country=ofac.country_code,
        default_scope="domestic",
    )
    assert res_iran.target_country == "IR"
    assert res_iran.target_name == "Iran"
    assert res_iran.has_origin_arc is True
    assert res_iran.distance_km > 9000.0
    assert res_iran.target_scope == "country"

    # U.S. domestic Georgia military base must NOT resolve to country of Georgia (Tbilisi)
    dod = AGENCY_HQS["us_dod"]
    res_ga = extract_target_location(
        title="Contract Award for Infrastructure Upgrade at Fort Moore, Georgia",
        summary="U.S. Army Corps of Engineers project near Atlanta, GA.",
        origin_lat=dod.lat,
        origin_lon=dod.lon,
        origin_country=dod.country_code,
        default_scope="domestic",
    )
    assert res_ga.target_country != "GE"
    assert res_ga.target_scope == "domestic"
    assert res_ga.has_origin_arc is False
    assert res_ga.target_lat == dod.lat
    assert res_ga.target_lon == dod.lon

    # Global cyber advisory cleanly marked global at origin coordinates
    cisa = AGENCY_HQS["us_cisa"]
    res_global = extract_target_location(
        title="CVE-2026-99999: Remote Code Execution in OpenSSL TLS Parser",
        summary="Actively exploited in the wild; apply vendor patch immediately.",
        origin_lat=cisa.lat,
        origin_lon=cisa.lon,
        origin_country=cisa.country_code,
        default_scope="global",
    )
    assert res_global.target_scope == "global"
    assert res_global.target_country == "GLOBAL"
    assert res_global.has_origin_arc is False
    assert res_global.target_lat == cisa.lat
    assert res_global.target_lon == cisa.lon


def test_great_circle_arc_interpolation_and_dateline() -> None:
    """Great-circle arcs must start at origin, end at target, and unwrap smoothly over antimeridian."""
    # Washington DC -> Tokyo (crosses Pacific / near high latitude)
    coords = build_great_circle_arc(-77.0369, 38.9072, 139.6503, 35.6762, num_segments=24)
    assert len(coords) == 25
    assert math.isclose(coords[0][0], -77.0369, abs_tol=1e-3)
    assert math.isclose(coords[0][1], 38.9072, abs_tol=1e-3)
    assert math.isclose(coords[-1][1], 35.6762, abs_tol=1e-3)
    # No sudden >180 deg longitude jump between consecutive vertices
    for a, b in zip(coords, coords[1:]):
        assert abs(b[0] - a[0]) < 180.0
        assert -85.0 <= b[1] <= 85.0


# ---------------------------------------------------------------------------
# 2. Live Mount & Multi-Source Real Public Intelligence Verification
# ---------------------------------------------------------------------------


def test_platform_mount_and_health(intel_client: TestClient) -> None:
    """Verify intel_router is cleanly mounted by backend/main.py and reported in health & registry."""
    health = intel_client.get("/api/health")
    assert health.status_code == 200
    hdata = health.json()
    assert hdata["status"] == "ok"
    assert hdata["service"] == "redeemed-intelligence"
    assert hdata["routers"]["intel_http"] is True
    assert "intel" in hdata["modules"]

    mods = intel_client.get("/api/platform/modules")
    assert mods.status_code == 200
    intel_mod = next((m for m in mods.json()["modules"] if m["id"] == "intel"), None)
    assert intel_mod is not None
    assert intel_mod["status"] == "active"


def test_live_multi_source_intel_fetch_and_geojson_contract(intel_client: TestClient) -> None:
    """
    LIVE END-TO-END TEST:
    Fetches REAL publicly released intelligence from official live APIs, verifying:
    - At least 5+ independent official sources return live real items (requirement: >= 3+)
    - Zero fabricated/placeholder items; every item has a real live official URL & date
    - Accurate origin + target geolocation and valid RFC 7946 GeoJSON Points + LineString arcs
    - Registration-gated ReliefWeb v2 fails cleanly without crashing
    """
    # Force live fetch into isolated SQLite cache (also returns full GeoJSON features + arcs)
    refresh_resp = intel_client.post("/api/intel/refresh")
    assert refresh_resp.status_code == 200
    rdata = refresh_resp.json()
    assert rdata["refreshed"] is True
    assert rdata["total"] >= 100, f"Expected >=100 real live intel items returned, got {rdata['total']}"
    assert rdata["total_available"] >= 200
    assert rdata["features"]["type"] == "FeatureCollection"
    assert len(rdata["features"]["features"]) == rdata["total"]
    assert rdata["arcs"]["type"] == "FeatureCollection"
    assert len(rdata["arcs"]["features"]) >= 25

    sources_map: dict[str, dict[str, Any]] = rdata["sources"]
    ok_sources = [sid for sid, st in sources_map.items() if st["ok"] and st["count"] > 0]
    assert len(ok_sources) >= 5, (
        f"Expected >=5 live working official intel sources, got {len(ok_sources)}: {sources_map}"
    )

    # Confirm ReliefWeb reports honest non-crashing status when unconfigured
    assert "reliefweb" in sources_map
    if not sources_map["reliefweb"]["ok"]:
        assert sources_map["reliefweb"]["count"] == 0
        assert "appname" in (sources_map["reliefweb"]["error"] or "").lower()

    # Query default /api/intel/releases
    rel_resp = intel_client.get("/api/intel/releases", params={"limit": 150})
    assert rel_resp.status_code == 200
    body = rel_resp.json()

    assert body["total"] > 50
    assert body["updated_at"].endswith("Z")
    assert body["features"]["type"] == "FeatureCollection"
    assert body["arcs"]["type"] == "FeatureCollection"

    point_features = body["features"]["features"]
    arc_features = body["arcs"]["features"]
    assert len(point_features) == body["total"]
    assert len(arc_features) >= 25, f"Expected >=25 Origin->Theater arcs, got {len(arc_features)}"

    # Validate every single returned feature and verify ZERO fabricated items
    arc_by_release_id = {f["properties"]["release_id"]: f for f in arc_features}
    seen_sources: set[str] = set()
    seen_origins: set[str] = set()
    seen_targets: set[str] = set()

    for feat in point_features:
        assert feat["type"] == "Feature"
        geom = feat["geometry"]
        assert geom["type"] == "Point"
        lon, lat = geom["coordinates"]
        assert math.isfinite(lon) and -180.0 <= lon <= 180.0
        assert math.isfinite(lat) and -90.0 <= lat <= 90.0

        props = feat["properties"]
        assert props["title"] and len(props["title"]) >= 5
        assert props["url"].startswith(("https://", "http://"))
        assert "example.com" not in props["url"] and "localhost" not in props["url"]
        assert props["published_at"].endswith("Z")
        assert props["origin_name"]
        assert props["origin_country"]
        assert math.isfinite(props["origin_lat"]) and math.isfinite(props["origin_lon"])
        assert props["target_name"]
        assert props["target_scope"] in {"country", "theater", "domestic", "global"}
        assert math.isclose(lon, props["target_lon"], abs_tol=1e-4)
        assert math.isclose(lat, props["target_lat"], abs_tol=1e-4)

        seen_sources.add(props["source"])
        seen_origins.add(props["origin_name"])
        seen_targets.add(props["target_name"])

        if props["has_origin_arc"]:
            assert props["id"] in arc_by_release_id
            dist = haversine_km(
                props["origin_lat"], props["origin_lon"], props["target_lat"], props["target_lon"]
            )
            assert dist > 100.0
            arc = arc_by_release_id[props["id"]]
            assert arc["geometry"]["type"] == "LineString"
            coords = arc["geometry"]["coordinates"]
            assert len(coords) >= 2
            assert math.isclose(coords[0][0], props["origin_lon"], abs_tol=1e-3)
            assert math.isclose(coords[0][1], props["origin_lat"], abs_tol=1e-3)
            assert math.isclose(coords[-1][1], props["target_lat"], abs_tol=1e-3)
        else:
            assert props["id"] not in arc_by_release_id

    assert len(seen_sources) >= 5, f"Default feed should balance >=5 live sources, got {seen_sources}"
    assert len(seen_origins) >= 4, f"Expected >=4 distinct issuing agencies/origins, got {seen_origins}"
    assert len(seen_targets) >= 15, f"Expected >=15 distinct global target theaters, got {len(seen_targets)}"


def test_live_source_and_filter_endpoints(intel_client: TestClient) -> None:
    """Verify per-source filtering, category filtering, country filtering, q search, arcs_only, and /sources."""
    # 1. /api/intel/sources reflects populated SQLite cache
    src_resp = intel_client.get("/api/intel/sources")
    assert src_resp.status_code == 200
    sdata = src_resp.json()
    assert sdata["total_sources"] >= 9
    assert sdata["active_sources"] >= 5
    assert sdata["total_cached_items"] >= 100
    cached_ok = [s for s in sdata["sources"] if s["health"]["ok"] and s["health"]["cached"]]
    assert len(cached_ok) >= 5

    # 2. CISA KEV filter -> real CVE IDs, cyber category, global scope at CISA Arlington VA
    kev = intel_client.get("/api/intel/releases", params={"source": "cisa_kev", "limit": 25})
    assert kev.status_code == 200
    kfeats = kev.json()["features"]["features"]
    assert len(kfeats) == 25
    for f in kfeats:
        p = f["properties"]
        assert p["source"] == "cisa_kev"
        assert p["category"] == "cyber"
        assert p["document_id"].startswith("CVE-")
        assert p["target_scope"] == "global"
        assert p["has_origin_arc"] is False
        assert "CISA" in p["origin_name"]

    # 3. U.S. State Dept Travel Advisories -> official travel.state.gov URLs, threat levels 1-4, arcs
    ta = intel_client.get("/api/intel/releases", params={"source": "state_advisories", "limit": 250})
    assert ta.status_code == 200
    ta_body = ta.json()
    assert ta_body["total"] >= 180
    assert len(ta_body["arcs"]["features"]) >= 170
    ta_by_title_prefix: dict[str, dict[str, Any]] = {}
    for f in ta_body["features"]["features"]:
        p = f["properties"]
        assert p["source"] == "state_advisories"
        assert p["category"] == "advisory"
        assert p["advisory_level"] in {1, 2, 3, 4}
        assert "state.gov" in p["url"]
        prefix = p["title"].split(" - ")[0].strip().lower()
        ta_by_title_prefix[prefix] = p

    # Regression guard: FIPS 10-4 vs ISO-2 collision checks (Oman != Mauritius, Trinidad != Chad!)
    if "oman" in ta_by_title_prefix:
        assert ta_by_title_prefix["oman"]["target_country"] == "OM"
        assert ta_by_title_prefix["oman"]["target_name"] == "Oman"
    if "trinidad and tobago" in ta_by_title_prefix:
        assert ta_by_title_prefix["trinidad and tobago"]["target_country"] == "TT"
        assert ta_by_title_prefix["trinidad and tobago"]["target_name"] == "Trinidad and Tobago"
    if "australia" in ta_by_title_prefix:
        assert ta_by_title_prefix["australia"]["target_country"] == "AU"
    if "austria" in ta_by_title_prefix:
        assert ta_by_title_prefix["austria"]["target_country"] == "AT"
    if "cuba" in ta_by_title_prefix:
        assert ta_by_title_prefix["cuba"]["target_country"] == "CU"

    # 4. U.S. Federal Register -> official federalregister.gov URLs & document numbers
    fr = intel_client.get("/api/intel/releases", params={"source": "federal_register", "limit": 30})
    assert fr.status_code == 200
    fr_feats = fr.json()["features"]["features"]
    assert len(fr_feats) >= 15
    for f in fr_feats:
        p = f["properties"]
        assert p["source"] == "federal_register"
        assert "federalregister.gov" in p["url"]
        assert p["document_id"]

    # 5. EU Sanctions Map -> Brussels origin -> target countries with arcs
    eu = intel_client.get("/api/intel/releases", params={"source": "eu_sanctions", "limit": 25})
    assert eu.status_code == 200
    eu_body = eu.json()
    assert eu_body["total"] >= 20
    assert len(eu_body["arcs"]["features"]) >= 15
    for f in eu_body["features"]["features"]:
        p = f["properties"]
        assert p["source"] == "eu_sanctions"
        assert p["category"] == "sanctions"
        assert p["origin_country"] == "BE"

    # 6. Category filter
    cyber = intel_client.get("/api/intel/releases", params={"category": "cyber", "limit": 30})
    assert cyber.status_code == 200
    assert cyber.json()["total"] >= 10
    assert all(f["properties"]["category"] == "cyber" for f in cyber.json()["features"]["features"])

    # 7. Country filter (Ukraine / UA — covered by State Advisories, EU Sanctions, IAEA, UN/UK)
    ua = intel_client.get("/api/intel/releases", params={"country": "Ukraine", "limit": 50})
    assert ua.status_code == 200
    assert ua.json()["total"] >= 2
    assert all(
        f["properties"]["target_country"] == "UA"
        or "ukraine" in f["properties"]["target_name"].lower()
        or "ukraine" in " ".join(f["properties"]["matched_entities"]).lower()
        for f in ua.json()["features"]["features"]
    )

    # 8. arcs_only filter
    arcs_only = intel_client.get("/api/intel/releases", params={"arcs_only": "true", "limit": 40})
    assert arcs_only.status_code == 200
    ao_body = arcs_only.json()
    assert ao_body["total"] >= 20
    assert len(ao_body["arcs"]["features"]) == ao_body["total"]
    assert all(f["properties"]["has_origin_arc"] is True for f in ao_body["features"]["features"])

    # 9. Invalid source/category returns 400
    assert intel_client.get("/api/intel/releases", params={"source": "fake_feed"}).status_code == 400
    assert intel_client.get("/api/intel/releases", params={"category": "aliens"}).status_code == 400
