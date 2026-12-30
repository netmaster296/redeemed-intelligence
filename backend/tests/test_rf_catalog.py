"""Comprehensive unit + REAL-LIVE integration tests for Redeemed Intelligence RF Catalog.

Proves live external feed ingestion (no fake fallback lists), SQLite TTL caching,
full 3 Hz – 300 GHz spectrum classification, CSV/RepeaterBook handling, spatial
nearest-SDR matching, and full FastAPI /api/rf/* endpoint wiring.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import httpx
import pytest

from backend.database import init_db
from backend.main import create_app
from backend.modules.rf.catalog import (
    _apply_freq_offset_and_sanitize_bands,
    fetch_all_receivers,
    fetch_eibi_schedule,
    fetch_satnogs_stations,
    fetch_satnogs_transmitters,
    is_eibi_on_air,
    parse_bands_string,
    parse_gps_coords,
    parse_js_data,
    query_eibi,
)
from backend.modules.rf.repeater_service import (
    BUILTIN_REPEATERS,
    import_repeaters_from_csv,
    match_receivers,
    parse_repeaters_csv,
    query_repeaterbook_live,
)
from backend.modules.rf.spectrum_db import (
    ITU_BANDS,
    SIGNAL_MODES,
    SUB_ALLOCATIONS,
    classify_frequency,
    get_full_spectrum_catalog,
    get_itu_band,
)


# ---------------------------------------------------------------------------
# 1. Full-Spectrum Database (3 Hz ELF – 300 GHz EHF)
# ---------------------------------------------------------------------------


def test_spectrum_db_full_3hz_to_300ghz_coverage():
    catalog = get_full_spectrum_catalog()
    assert catalog["range_min_hz"] == 3.0
    assert catalog["range_max_hz"] == 300_000_000_000.0
    assert len(ITU_BANDS) == 11
    assert len(SUB_ALLOCATIONS) >= 65
    assert len(SIGNAL_MODES) >= 17

    expected_codes = ["ELF", "SLF", "ULF", "VLF", "LF", "MF", "HF", "VHF", "UHF", "SHF", "EHF"]
    assert [b["code"] for b in ITU_BANDS] == expected_codes

    # Verify continuous coverage with zero gaps from 3 Hz to 300 GHz
    for i in range(len(ITU_BANDS) - 1):
        assert ITU_BANDS[i]["freq_max_hz"] == ITU_BANDS[i + 1]["freq_min_hz"]

    # Boundary & representative frequency lookups across all 11 ITU bands
    probe_points = [
        (3.0, "ELF"),
        (7.83, "ELF"),
        (82.0, "SLF"),
        (1_500.0, "ULF"),
        (24_000.0, "VLF"),
        (77_500.0, "LF"),
        (518_000.0, "MF"),
        (4_625_000.0, "HF"),
        (10_000_000.0, "HF"),
        (121_500_000.0, "VHF"),
        (145_800_000.0, "VHF"),
        (255_550_000.0, "VHF"),
        (390_000_000.0, "UHF"),
        (1_090_000_000.0, "UHF"),
        (1_420_405_751.0, "UHF"),
        (1_575_420_000.0, "UHF"),
        (10_489_750_000.0, "SHF"),
        (77_000_000_000.0, "EHF"),
        (300_000_000_000.0, "EHF"),
    ]
    for freq_hz, expected_band in probe_points:
        band = get_itu_band(freq_hz)
        assert band is not None, f"No ITU band returned for {freq_hz} Hz"
        assert band["code"] == expected_band

    # Verify critical OSINT, Radio Astronomy, Satellite Imagery & Counter-UAS sub-allocation hits
    assert any("UVB-76" in a["name"] for a in classify_frequency(4_625_000.0)["allocations"])
    assert any("HFGCS" in a["name"] for a in classify_frequency(11_175_000.0)["allocations"])
    assert any("NAVTEX" in a["name"] for a in classify_frequency(518_000.0)["allocations"])
    assert any("Jupiter" in a["name"] and "Radio JOVE" in a["name"] for a in classify_frequency(20_100_000.0)["allocations"])
    assert any("Jupiter" in a["name"] and "Cutoff" in a["name"] for a in classify_frequency(40_000_000.0)["allocations"])
    assert any("Radio Astronomy" in a["name"] for a in classify_frequency(38_000_000.0)["allocations"])
    assert any("Solar Type II" in a["name"] for a in classify_frequency(40_000_000.0)["allocations"])
    assert any("6-Meter" in a["name"] for a in classify_frequency(50_110_000.0)["allocations"])
    assert any("NOAA APT" in a["name"] for a in classify_frequency(137_620_000.0)["allocations"])
    assert any("ISS ARISS SSTV" in a["name"] and "PD120" in a["name"] for a in classify_frequency(145_800_000.0)["allocations"])
    assert any("UAS" in a["name"] and "433 MHz" in a["name"] for a in classify_frequency(433_920_000.0)["allocations"])
    assert any("UAS" in a["name"] and "868 MHz" in a["name"] for a in classify_frequency(868_300_000.0)["allocations"])
    assert any("UAS" in a["name"] and "915 MHz" in a["name"] for a in classify_frequency(915_000_000.0)["allocations"])
    assert any("UAS" in a["name"] and "1.2/1.3 GHz" in a["name"] for a in classify_frequency(1_280_000_000.0)["allocations"])
    assert any("UAS" in a["name"] and "Remote ID" in a["name"] for a in classify_frequency(2_440_000_000.0)["allocations"])
    assert any("UAS" in a["name"] and "5.8 GHz" in a["name"] for a in classify_frequency(5_800_000_000.0)["allocations"])
    assert any("ADS-B" in a["name"] for a in classify_frequency(1_090_000_000.0)["allocations"])
    assert any("Hydrogen" in a["name"] for a in classify_frequency(1_420_405_751.0)["allocations"])
    assert any("QO-100" in a["name"] for a in classify_frequency(10_489_750_000.0)["allocations"])
    assert any("77 GHz" in a["name"] for a in classify_frequency(77_000_000_000.0)["allocations"])

    mode_codes = {m["code"] for m in SIGNAL_MODES}
    for required in [
        "AM", "USB", "LSB", "CW", "NFM", "WFM", "FT8", "WSPR",
        "STANAG 4285", "HFDL", "ALE", "DMR", "P25", "TETRA", "ADS-B", "APT", "LoRa",
    ]:
        assert required in mode_codes


# ---------------------------------------------------------------------------
# 2. Deterministic Parsers (JS literals, GPS, Bands, EiBi midnight wraparound)
# ---------------------------------------------------------------------------


def test_js_parser_handles_single_quotes_comments_urls_and_trailing_commas():
    sample = """
    // Static receiver list
    var static_rx = [
        {
            name: 'Twente WebSDR, Netherlands',
            url: 'http://websdr.ewi.utwente.nl:8901/', // keep http:// intact!
            gps: '(52.2381, 6.8577)',
            bands: '0-29160000',
            users_max: '800',
        },
    ];
    """
    parsed = parse_js_data(sample, "static_rx")
    assert len(parsed) == 1
    assert parsed[0]["url"] == "http://websdr.ewi.utwente.nl:8901/"
    assert parse_gps_coords(parsed[0]["gps"]) == (52.2381, 6.8577)
    fmin, fmax, ranges = parse_bands_string(parsed[0]["bands"])
    assert fmin == 0.0 and fmax == 29_160_000.0 and ranges == [[0.0, 29_160_000.0]]


def test_eibi_on_air_now_midnight_wraparound_and_days():
    # Midnight wraparound: 2200-0400 UTC
    dt_2330_mon = datetime(2026, 6, 1, 23, 30, tzinfo=timezone.utc)  # Monday
    dt_0215_tue = datetime(2026, 6, 2, 2, 15, tzinfo=timezone.utc)  # Tuesday
    dt_1200_mon = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)  # Monday
    dt_1200_sat = datetime(2026, 6, 6, 12, 0, tzinfo=timezone.utc)  # Saturday

    assert is_eibi_on_air("2200-0400", "", now_utc=dt_2330_mon) is True
    assert is_eibi_on_air("2200-0400", "", now_utc=dt_0215_tue) is True
    assert is_eibi_on_air("2200-0400", "", now_utc=dt_1200_mon) is False

    assert is_eibi_on_air("0000-2400", "", now_utc=dt_1200_mon) is True
    assert is_eibi_on_air("1000-1400", "Mo-Fr", now_utc=dt_1200_mon) is True
    assert is_eibi_on_air("1000-1400", "Mo-Fr", now_utc=dt_1200_sat) is False
    assert is_eibi_on_air("1000-1400", "Sa,Su", now_utc=dt_1200_sat) is True


def test_csv_importer_chirp_and_repeaterbook(tmp_path: Path):
    chirp_csv = (
        "Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq,Mode,Comment\n"
        "1,W2TEST,146.940000,-,0.600000,Tone,141.3,141.3,FM,NYC Test 2m\n"
        "2,K2SIMP,146.520000,,0.000000,,88.5,88.5,FM,National Simplex\n"
    )
    recs, skipped, fmt = parse_repeaters_csv(chirp_csv)
    assert fmt == "chirp"
    assert skipped == 0
    assert len(recs) == 2
    assert recs[0]["freq_hz"] == pytest.approx(146_940_000.0)
    assert recs[0]["offset_hz"] == pytest.approx(-600_000.0)
    assert recs[1]["offset_hz"] == 0.0

    rb_csv = (
        "Callsign,Frequency,Input Freq,Tone Up,Location,Country,Lat,Long,Mode\n"
        "HB9TEST,438.600,431.000,71.9,Lucerne,Switzerland,47.05,8.30,FM\n"
    )
    db_file = tmp_path / "csv_test.db"

    async def _run():
        await init_db(db_file)
        res = await import_repeaters_from_csv(rb_csv, db_path=str(db_file))
        assert res["imported"] == 1
        assert res["format_detected"] == "repeaterbook"
        assert res["repeaters"][0]["offset_hz"] == pytest.approx(-7_600_000.0)

        rb_unconf = await query_repeaterbook_live(country="United States", db_path=str(db_file))
        assert rb_unconf["configured"] is False
        assert rb_unconf["status"] == "unconfigured"
        assert rb_unconf["repeaters"] == []

    asyncio.run(_run())
    assert len(BUILTIN_REPEATERS) >= 40


# ---------------------------------------------------------------------------
# 3. LIVE External Feeds + SQLite Caching + Spatial Nearest-SDR Matcher
# ---------------------------------------------------------------------------


def test_live_federated_feeds_and_spatial_matching(tmp_path: Path):
    db_file = tmp_path / "live_rf_test.db"

    async def _run():
        await init_db(db_file)

        # 3a. Live KiwiSDR + sdrlist_xyz + static_rx directory (>500 real KiwiSDRs)
        rx_data = await fetch_all_receivers(force_refresh=True, db_path=str(db_file))
        assert rx_data["sources"]["kiwisdr_com"]["status"] == "ok"
        assert rx_data["sources"]["kiwisdr_com"]["count"] > 500
        assert rx_data["sources"]["sdrlist_xyz"]["status"] == "ok"
        assert rx_data["sources"]["static_rx"]["status"] == "ok"

        kiwis = [r for r in rx_data["receivers"] if r["type"] == "kiwisdr"]
        assert len(kiwis) > 500
        streamable_kiwis = [r for r in kiwis if r["streamable"]]
        assert len(streamable_kiwis) > 400
        with_coords = [r for r in kiwis if r["lat"] is not None and r["lon"] is not None]
        assert len(with_coords) > 450
        with_snr = [r for r in kiwis if r["snr_all"] is not None]
        assert len(with_snr) > 100

        # Verify SQLite cache hit returns same updated_at without re-fetching
        cached_rx = await fetch_all_receivers(force_refresh=False, db_path=str(db_file))
        assert cached_rx["updated_at"] == rx_data["updated_at"]
        assert cached_rx["total"] == rx_data["total"]

        # 3b. Live SatNOGS Ground Stations & Active Orbital Transmitters
        stations_data, tx_data, eibi_data = await asyncio.gather(
            fetch_satnogs_stations(force_refresh=True, db_path=str(db_file)),
            fetch_satnogs_transmitters(force_refresh=True, db_path=str(db_file)),
            fetch_eibi_schedule(force_refresh=True, db_path=str(db_file)),
        )

        assert stations_data["source_status"]["status"] == "ok"
        assert stations_data["total"] >= 100
        assert any(s.get("antenna") for s in stations_data["stations"])

        assert tx_data["source_status"]["status"] == "ok"
        assert tx_data["total"] >= 500
        assert any(t.get("downlink_low") and t.get("norad_cat_id") for t in tx_data["transmitters"])

        # 3c. Live EiBi Schedule with dynamic on_air_now
        assert eibi_data["source_status"]["status"] == "ok"
        assert eibi_data["total"] > 3000

        eibi_10m = await query_eibi(
            freq_khz=10000.0, tolerance_khz=50.0, limit=50, db_path=str(db_file)
        )
        assert eibi_10m["total"] >= 3
        assert all(isinstance(e["on_air_now"], bool) for e in eibi_10m["entries"])

        eibi_on_air = await query_eibi(on_air_only=True, limit=30, db_path=str(db_file))
        assert eibi_on_air["total"] > 0
        assert all(e["on_air_now"] is True for e in eibi_on_air["entries"])

        # 3d. Spatial Nearest-SDR Matcher — HF Skywave (10 MHz NYC)
        hf_match = await match_receivers(
            freq_hz=10_000_000.0,
            lat=40.7,
            lon=-74.0,
            limit=15,
            receivers=rx_data["receivers"],
        )
        assert hf_match["propagation_mode"] == "skywave_hf"
        assert len(hf_match["matches"]) == 15
        top_hf = hf_match["matches"][0]
        assert top_hf["in_band"] is True
        assert 0.0 <= top_hf["distance_km"] < 800.0
        assert 0.0 <= top_hf["bearing_deg"] < 360.0
        assert top_hf["score"] > 60.0

        # 3e. Spatial Nearest-SDR Matcher — UHF LOS (438.5 MHz Lucerne, Switzerland)
        uhf_match = await match_receivers(
            freq_hz=438_500_000.0,
            lat=47.06,
            lon=8.29,
            limit=10,
            receivers=rx_data["receivers"],
        )
        assert uhf_match["propagation_mode"] == "line_of_sight"
        assert len(uhf_match["matches"]) > 0
        top_uhf = uhf_match["matches"][0]
        assert top_uhf["in_band"] is True
        assert top_uhf["distance_km"] < 20.0

        # 3f. Spatial Nearest-SDR Matcher — VHF 2m (145.5 MHz Lucerne)
        vhf_match = await match_receivers(
            freq_hz=145_500_000.0,
            lat=47.06,
            lon=8.29,
            limit=10,
            receivers=rx_data["receivers"],
        )
        assert vhf_match["propagation_mode"] == "line_of_sight"
        assert len(vhf_match["matches"]) > 0
        assert all(0.0 <= m["bearing_deg"] < 360.0 for m in vhf_match["matches"])

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. FastAPI Router End-to-End Verification (/api/rf/*)
# ---------------------------------------------------------------------------


def test_fastapi_rf_router_end_to_end():
    app = create_app()

    async def _run():
        await init_db()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Health confirms rf_http router mounted
            h = await client.get("/api/health")
            assert h.status_code == 200
            assert h.json()["routers"]["rf_http"] is True

            # Spectrum bands (3 Hz – 300 GHz)
            sb = await client.get("/api/rf/spectrum/bands")
            assert sb.status_code == 200
            sb_json = sb.json()
            assert len(sb_json["itu_bands"]) == 11
            assert len(sb_json["allocations"]) >= 65

            # Receivers live fetch + custom CRUD roundtrip
            rx_res = await client.get("/api/rf/receivers?online_only=true")
            assert rx_res.status_code == 200
            rx_json = rx_res.json()
            assert rx_json["total"] > 500
            assert rx_json["online"] > 500

            create_rx = await client.post(
                "/api/rf/receivers/custom",
                json={
                    "name": "Redeemed Intel Test Custom Kiwi",
                    "type": "kiwisdr",
                    "url": "http://127.0.0.1:18073",
                    "lat": 40.71,
                    "lon": -74.01,
                    "grid": "FN20xr",
                    "location": "New York Test",
                    "antenna": "Active Loop",
                    "sdr_hw": "KiwiSDR 2",
                    "freq_min_hz": 0,
                    "freq_max_hz": 30000000,
                },
            )
            assert create_rx.status_code == 201
            custom_id = create_rx.json()["id"]
            assert custom_id.startswith("custom:")
            assert create_rx.json()["streamable"] is True

            check_custom = await client.get("/api/rf/receivers?q=Redeemed+Intel+Test+Custom+Kiwi")
            assert check_custom.status_code == 200
            assert any(r["id"] == custom_id for r in check_custom.json()["receivers"])

            del_rx = await client.delete(f"/api/rf/receivers/custom/{custom_id}")
            assert del_rx.status_code == 200
            assert del_rx.json()["deleted"] is True

            # SatNOGS endpoints
            st = await client.get("/api/rf/satnogs/stations?limit=50")
            assert st.status_code == 200
            assert st.json()["total"] >= 100

            tx = await client.get("/api/rf/satnogs/transmitters?freq_hz=145800000&limit=20")
            assert tx.status_code == 200
            assert tx.json()["catalog_total"] >= 500

            # EiBi endpoint
            eb = await client.get("/api/rf/eibi?freq_khz=10000&tolerance_khz=50")
            assert eb.status_code == 200
            assert eb.json()["total"] >= 3

            # Spectrum identify (10 MHz NYC)
            ident = await client.get("/api/rf/spectrum/identify?freq_hz=10000000&lat=40.7&lon=-74.0")
            assert ident.status_code == 200
            id_json = ident.json()
            assert id_json["itu_band"]["code"] == "HF"
            assert len(id_json["eibi_matches"]) >= 1
            assert len(id_json["repeaters"]) >= 1
            assert len(id_json["nearest_receivers"]) >= 5

            # Spatial match endpoint
            m1 = await client.get("/api/rf/match?freq_hz=10000000&lat=40.7&lon=-74.0&limit=10")
            assert m1.status_code == 200
            assert len(m1.json()["matches"]) == 10

            m2 = await client.get("/api/rf/match?freq_hz=145500000&lat=47.06&lon=8.29&limit=10")
            assert m2.status_code == 200
            assert m2.json()["propagation_mode"] == "line_of_sight"
            assert len(m2.json()["matches"]) > 0

            # Repeaters + RepeaterBook unconfigured + custom repeater CRUD
            reps = await client.get("/api/rf/repeaters")
            assert reps.status_code == 200
            assert reps.json()["total"] >= 40

            add_rep = await client.post(
                "/api/rf/repeaters",
                json={
                    "callsign": "W2RINT",
                    "name": "Redeemed Intel Test Repeater",
                    "freq_hz": 146_520_000,
                    "offset_hz": 0,
                    "tone": "100.0",
                    "mode": "NFM",
                    "lat": 40.71,
                    "lon": -74.0,
                    "location": "NYC",
                    "country": "United States",
                },
            )
            assert add_rep.status_code == 201
            rep_id = add_rep.json()["id"]
            del_rep = await client.delete(f"/api/rf/repeaters/{rep_id}")
            assert del_rep.status_code == 200

            # Multipart CSV import endpoint roundtrip + cleanup
            csv_payload = (
                "Location,Name,Frequency,Duplex,Offset,Tone,rToneFreq,cToneFreq,Mode,Comment\n"
                "1,W2CSV,147.000000,+,0.600000,Tone,123.0,123.0,FM,HTTP CSV Upload Test\n"
            ).encode("utf-8")
            imp = await client.post(
                "/api/rf/repeaters/import-csv",
                files={"file": ("chirp.csv", csv_payload, "text/csv")},
            )
            assert imp.status_code == 200
            imp_json = imp.json()
            assert imp_json["imported"] == 1
            assert imp_json["format_detected"] == "chirp"
            for r in imp_json["repeaters"]:
                await client.delete(f"/api/rf/repeaters/{r['id']}")

            rb = await client.get("/api/rf/repeaters/repeaterbook?country=United+States")
            assert rb.status_code == 200
            assert "configured" in rb.json()
            assert "repeaters" in rb.json()

    # Force refresh endpoint
            ref = await client.post("/api/rf/receivers/refresh")
            assert ref.status_code == 200
            assert ref.json()["total"] > 500

            # Jupiter Decametric (20.1 MHz & 40 MHz) + 6m (50 MHz) spectrum identify & wideband SDR discovery
            jove_id = await client.get("/api/rf/spectrum/identify?freq_hz=20100000")
            assert jove_id.status_code == 200
            assert any("Jupiter" in a["name"] for a in jove_id.json()["allocations"])

            jup40_id = await client.get("/api/rf/spectrum/identify?freq_hz=40000000&lat=47.06&lon=8.29")
            assert jup40_id.status_code == 200
            jup40_json = jup40_id.json()
            assert jup40_json["itu_band"]["code"] == "VHF"
            assert any("Jupiter" in a["name"] for a in jup40_json["allocations"])
            assert len(jup40_json["nearest_receivers"]) > 0
            assert jup40_json["nearest_receivers"][0]["in_band"] is True

            # Counter-UAS / Drone RF bands + ISS ARISS SSTV + NOAA APT via HTTP /api/rf/spectrum/identify
            for freq_hz, keyword in [
                (915_000_000, "UAS"),
                (2_440_000_000, "Remote ID"),
                (5_800_000_000, "FPV"),
                (145_800_000, "ISS ARISS SSTV"),
                (137_620_000, "NOAA APT"),
            ]:
                resp = await client.get(f"/api/rf/spectrum/identify?freq_hz={freq_hz}")
                assert resp.status_code == 200
                assert any(keyword in a["name"] for a in resp.json()["allocations"]), (
                    f"Expected {keyword!r} in allocations for {freq_hz} Hz"
                )

            rx40 = await client.get("/api/rf/receivers?freq_hz=40000000&online_only=true&streamable_only=true")
            assert rx40.status_code == 200
            assert rx40.json()["total"] >= 1

            rx50 = await client.get("/api/rf/receivers?freq_hz=50000000&online_only=true&streamable_only=true")
            assert rx50.status_code == 200
            assert rx50.json()["total"] >= 1

            m40 = await client.get("/api/rf/match?freq_hz=40000000&lat=47.06&lon=8.29&limit=5")
            assert m40.status_code == 200
            assert m40.json()["matches"][0]["in_band"] is True
            assert m40.json()["matches"][0]["receiver"]["streamable"] is True

            m50 = await client.get("/api/rf/match?freq_hz=50110000&lat=51.5&lon=-0.1&limit=5")
            assert m50.status_code == 200
            assert m50.json()["matches"][0]["in_band"] is True
            assert m50.json()["matches"][0]["receiver"]["streamable"] is True

    asyncio.run(_run())


def test_freq_offset_shifting_and_no_double_shift():
    # Case 1: Downconverter leaves bands as 0-30 MHz with freq_offset=30000 kHz -> shifts to 30-60 MHz
    lo, hi, ranges, bstr = _apply_freq_offset_and_sanitize_bands(
        0.0, 30_000_000.0, [[0.0, 30_000_000.0]], 30_000_000.0, sdr_hw="KiwiSDR 2", name="VHF Downconverter"
    )
    assert lo == 30_000_000.0 and hi == 60_000_000.0
    assert ranges == [[30_000_000.0, 60_000_000.0]]
    assert bstr == "30000000-60000000"

    # Case 2: Downconverter already baked offset into bands (e.g. 110-142 MHz, offset=110000 kHz) -> do NOT double shift
    lo2, hi2, _, _ = _apply_freq_offset_and_sanitize_bands(
        110_000_000.0, 142_000_000.0, [[110_000_000.0, 142_000_000.0]], 110_000_000.0, sdr_hw="KiwiSDR 1", name="Airband"
    )
    assert lo2 == 110_000_000.0 and hi2 == 142_000_000.0

    # Case 3: Typo 0-300000000 on standard 0-30 MHz KiwiSDR 1 with freq_offset=0 -> clamped to 0-30 MHz
    lo3, hi3, _, _ = _apply_freq_offset_and_sanitize_bands(
        0.0, 300_000_000.0, [[0.0, 300_000_000.0]], 0.0, sdr_hw="KiwiSDR 1 v1.902", name="KIWI SDR 0-30MHZ"
    )
    assert lo3 == 0.0 and hi3 == 30_000_000.0
