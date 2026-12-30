"""Unit & Live Integration Tests for Redeemed Intelligence RF Streaming Bridge & DSP Engine.

Covers:
1. Exact binary frame layout, byte sizes, little-endian alignment, and pack/unpack roundtrips:
   - Waterfall: 24 + 4 * 1024 = 4120 bytes
   - Audio:     12 + 2 * N bytes
2. SimulatedSignalDriver:
   - `is_simulated=True`, realistic dBm noise floor & carrier peaks, smooth `<i2` PCM audio,
     responsive `set_tune` (HF through SHF), `set_waterfall` zoom/pan, `set_agc`, clean teardown.
3. FastAPI `/ws/rf/stream` bridge roundtrip over TestClient WebSocket.
4. LIVE public KiwiSDR integration test:
   - Fetches real online KiwiSDRs with open slots from `http://rx.linkfanel.net/kiwisdr_com.js`
   - Connects via `KiwiSdrDriver` (`is_simulated=False`)
   - Validates calibrated dBm waterfall frames (4120 bytes, realistic -145..+10 dBm, non-flat)
   - Validates live SND audio frames (S-meter -130..0 dBm, empirically proves `<i2` PCM is smooth
     and NOT byte-swapped static!)
   - Dynamically retunes and zooms without reconnecting and verifies exact frequency bounds
   - Verifies clean teardown with zero lingering background tasks.
"""

from __future__ import annotations

import asyncio
import json
import re
import struct
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import httpx
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.modules.rf.drivers import (
    AUDIO_HEADER_FMT,
    AUDIO_HEADER_SIZE,
    FRAME_TYPE_AUDIO,
    FRAME_TYPE_WATERFALL,
    WF_HEADER_FMT,
    WF_HEADER_SIZE,
    KiwiSdrDriver,
    SdrDriverError,
    SimulatedSignalDriver,
    compute_kiwi_start_bin,
    compute_pcm_roughness,
    kiwi_xbin_to_start_hz,
    pack_audio_frame,
    pack_waterfall_frame,
    unpack_audio_frame,
    unpack_waterfall_frame,
)
from backend.modules.rf.kiwi_bridge import ws_router


# ---------------------------------------------------------------------------
# Test 1: Binary Frame Layout, Byte Size & Alignment Verification
# ---------------------------------------------------------------------------


def test_binary_header_pack_unpack_and_alignment() -> None:
    """Verify exact 24-byte WF header (4120 B total) and 12-byte Audio header (12 + 2*N)."""
    assert WF_HEADER_SIZE == 24
    assert AUDIO_HEADER_SIZE == 12

    # --- Waterfall frame (1024 bins -> exact 4120 bytes) ---
    bins = np.linspace(-118.5, -42.25, 1024, dtype="<f4")
    wf_bytes = pack_waterfall_frame(
        flags=3,
        zoom=5,
        start_hz=7_000_000.0,
        span_hz=937_500.0,
        wf_cal=-13.5,
        bins_dbm=bins,
    )
    assert len(wf_bytes) == 24 + 4 * 1024 == 4120

    # Raw byte-offset check matching frontend DataView contract
    ftype, flags, zoom, start_hz, span_hz, wf_cal_x10, n_bins = struct.unpack(
        WF_HEADER_FMT, wf_bytes[:24]
    )
    assert ftype == FRAME_TYPE_WATERFALL == 1
    assert flags == 3
    assert zoom == 5
    assert start_hz == pytest.approx(7_000_000.0)
    assert span_hz == pytest.approx(937_500.0)
    assert wf_cal_x10 == -135
    assert n_bins == 1024

    # Offset 24 must be 4-byte aligned for Float32Array
    parsed_bins = np.frombuffer(wf_bytes, dtype="<f4", offset=24)
    assert parsed_bins.size == 1024
    np.testing.assert_allclose(parsed_bins, bins, rtol=0, atol=1e-5)

    wf_obj = unpack_waterfall_frame(wf_bytes)
    assert wf_obj.zoom == 5
    assert wf_obj.wf_cal == pytest.approx(-13.5)
    np.testing.assert_allclose(wf_obj.bins_dbm, bins, rtol=0, atol=1e-5)

    # --- Audio frame (512 samples -> exact 12 + 1024 = 1036 bytes) ---
    t = np.arange(512, dtype=np.float64) / 12000.0
    pcm = (np.sin(2.0 * np.pi * 1000.0 * t) * 12000.0).astype("<i2")
    audio_bytes = pack_audio_frame(
        flags=1,
        sample_rate=12000,
        smeter_dbm=-73.4,
        seq=424242,
        pcm_le=pcm,
    )
    assert len(audio_bytes) == 12 + 2 * 512 == 1036

    ftype_a, flags_a, sr_a, smeter_a, seq_a = struct.unpack(AUDIO_HEADER_FMT, audio_bytes[:12])
    assert ftype_a == FRAME_TYPE_AUDIO == 2
    assert flags_a == 1
    assert sr_a == 12000
    assert smeter_a == pytest.approx(-73.4, abs=1e-4)
    assert seq_a == 424242

    parsed_pcm = np.frombuffer(audio_bytes, dtype="<i2", offset=12)
    assert parsed_pcm.size == 512
    np.testing.assert_array_equal(parsed_pcm, pcm)

    audio_obj = unpack_audio_frame(audio_bytes)
    assert audio_obj.sample_rate == 12000
    assert audio_obj.seq == 424242
    assert audio_obj.pcm_le == pcm.tobytes()

    # --- KiwiSDR zoom/start_bin <-> start_hz roundtrip accuracy (<10 Hz across zooms 1..14) ---
    bw = 32_000_000.0
    for z in (1, 4, 8, 10, 14):
        target_khz = 12000.0  # comfortably inside [span/2, bw - span/2] for all z >= 1
        sb = compute_kiwi_start_bin(target_khz, zoom=z, bandwidth_hz=bw, wf_fft_size=1024, zoom_max=14)
        s_hz, sp_hz = kiwi_xbin_to_start_hz(sb, zoom=z, bandwidth_hz=bw, wf_fft_size=1024, zoom_max=14)
        assert sp_hz == pytest.approx(bw / (1 << z))
        center_hz = s_hz + sp_hz / 2.0
        assert abs(center_hz - target_khz * 1000.0) < 10.0, f"zoom={z} err={abs(center_hz - target_khz*1000)}"

    # Boundary clamping when target < span/2 (7.1 MHz with 16 MHz span at zoom=1 -> start_hz == 0)
    sb_clamped = compute_kiwi_start_bin(7100.0, zoom=1, bandwidth_hz=bw, wf_fft_size=1024, zoom_max=14)
    assert sb_clamped == 0
    s_hz_c, sp_hz_c = kiwi_xbin_to_start_hz(sb_clamped, zoom=1, bandwidth_hz=bw, wf_fft_size=1024, zoom_max=14)
    assert s_hz_c == 0.0
    assert sp_hz_c == pytest.approx(16_000_000.0)


# ---------------------------------------------------------------------------
# Test 2: SimulatedSignalDriver Streaming & Controls
# ---------------------------------------------------------------------------


def test_simulated_signal_driver_streams_and_retunes() -> None:
    """Verify SimulatedSignalDriver flags is_simulated=True, emits valid WF+Audio, and retunes."""

    async def _run() -> None:
        driver = SimulatedSignalDriver()
        assert driver.is_simulated is True

        info = await driver.connect(
            url="simulated://test",
            freq_khz=10000.0,
            mode="am",
            low_cut=-4000,
            high_cut=4000,
            zoom=0,
            speed=4,
        )
        try:
            assert info.wf_fft_size == 1024
            assert info.audio_rate == 12000

            wf = await driver.read_waterfall(timeout=3.0)
            audio = await driver.read_audio(timeout=3.0)
            assert wf is not None, "Expected simulated WaterfallFrame"
            assert audio is not None, "Expected simulated AudioFrame"

            # Binary sizes & calibrated dBm sanity
            wf_bin = wf.to_binary()
            assert len(wf_bin) == 4120
            assert wf.bins_dbm.size == 1024
            assert float(np.min(wf.bins_dbm)) >= -145.0
            assert float(np.max(wf.bins_dbm)) <= 10.0
            assert float(np.std(wf.bins_dbm)) > 1.5, "Simulated spectrum should have realistic peaks"

            # Audio sanity & endianness smoothness check
            audio_bin = audio.to_binary()
            assert len(audio_bin) == 12 + len(audio.pcm_le)
            assert -130.0 <= audio.smeter_dbm <= 0.0
            pcm = np.frombuffer(audio.pcm_le, dtype="<i2")
            assert pcm.size == SimulatedSignalDriver.AUDIO_SAMPLES_PER_FRAME
            std_ok, ratio_ok = compute_pcm_roughness(pcm)
            std_bad, ratio_bad = compute_pcm_roughness(pcm.byteswap())
            assert std_ok > 50.0
            assert ratio_ok < ratio_bad or std_ok < std_bad * 0.5

            # Dynamic retune & zoom at HF
            await driver.set_tune(freq_khz=7150.0, mode="lsb", low_cut=-2700, high_cut=-300)
            await driver.set_waterfall(zoom=4, center_khz=7150.0, speed=4)
            await driver.set_agc(enabled=False, man_gain=65)

            # Drain stale frames and verify new zoom=4 frame
            wf_zoomed = None
            for _ in range(12):
                cand = await driver.read_waterfall(timeout=2.0)
                if cand is not None and cand.zoom == 4:
                    wf_zoomed = cand
                    break
            assert wf_zoomed is not None, "Expected zoomed simulated WF frame"
            assert wf_zoomed.span_hz == pytest.approx(30_000_000.0 / 16.0, rel=1e-3)
            assert wf_zoomed.start_hz <= 7_150_000.0 <= wf_zoomed.start_hz + wf_zoomed.span_hz

            # Jupiter Decametric 20.1 MHz & 40.0 MHz + 6-Meter 50.110 MHz simulated checks
            for target_khz, expected_min_start in (
                (20_100.0, 0.0),
                (40_000.0, 29_900_000.0),
                (50_110.0, 29_900_000.0),
            ):
                await driver.set_tune(freq_khz=target_khz, mode="usb", low_cut=300, high_cut=2700)
                await driver.set_waterfall(zoom=0, center_khz=target_khz, speed=4)
                wf_band = None
                for _ in range(15):
                    cand = await driver.read_waterfall(timeout=2.0)
                    if (
                        cand is not None
                        and cand.start_hz >= expected_min_start
                        and cand.start_hz <= target_khz * 1000.0 <= cand.start_hz + cand.span_hz
                    ):
                        wf_band = cand
                        break
                assert wf_band is not None, f"Simulated driver failed to cover {target_khz} kHz"
                assert float(np.std(wf_band.bins_dbm)) > 1.5, f"Flat spectrum at {target_khz} kHz"

            # Full-spectrum jump to SHF (QO-100 @ 10.4895 GHz)
            await driver.set_tune(freq_khz=10_489_500.0, mode="usb", low_cut=300, high_cut=2700)
            wf_shf = None
            for _ in range(12):
                cand = await driver.read_waterfall(timeout=2.0)
                if cand is not None and cand.start_hz > 1_000_000_000.0:
                    wf_shf = cand
                    break
            assert wf_shf is not None, "Simulated driver should support SHF/full-spectrum tuning"
            assert wf_shf.start_hz <= 10_489_500_000.0 <= wf_shf.start_hz + wf_shf.span_hz
        finally:
            await driver.close()

        assert driver.active_tasks == [], f"Lingering driver tasks: {driver.active_tasks}"

    asyncio.run(_run())


def test_live_downconverted_50mhz_and_wideband_support() -> None:
    """LIVE proof of >32 MHz / 50 MHz tuning on downconverted KiwiSDR (freq_offset) & 61.44 MHz math."""

    # 1) Unit proof: 61.44 MHz Web-888 wideband math (40.0 MHz Jupiter & 50.110 MHz 6m, zero 30 MHz cap!)
    bw_web888 = 61_440_000.0
    for target_khz in (40_000.0, 50_110.0):
        sb = compute_kiwi_start_bin(target_khz, zoom=4, bandwidth_hz=bw_web888, wf_fft_size=1024, zoom_max=14)
        s_hz, sp_hz = kiwi_xbin_to_start_hz(sb, zoom=4, bandwidth_hz=bw_web888, wf_fft_size=1024, zoom_max=14)
        assert sp_hz == pytest.approx(bw_web888 / 16.0)
        assert abs((s_hz + sp_hz / 2.0) - target_khz * 1000.0) < 20.0

    # 2) LIVE proof against online >32 MHz downconverted KiwiSDR (e.g. 50 MHz Yagi or 110-142 MHz Airband)
    resp = httpx.get("http://rx.linkfanel.net/kiwisdr_com.js", timeout=15.0, follow_redirects=True)
    resp.raise_for_status()
    text = resp.text.strip()
    text = text[text.find("=") + 1 :].strip().rstrip(";")
    text = re.sub(r",\s*([\]}])", r"\1", text)
    nodes = json.loads(text)

    high_band_cands: list[tuple[str, float]] = []
    for n in nodes:
        if str(n.get("offline", "yes")).lower() != "no":
            continue
        url = str(n.get("url", "")).strip()
        if not url.startswith(("http://", "https://")):
            continue
        try:
            u = int(n.get("users", 99))
            um = int(n.get("users_max", 0))
            fo_khz = float(n.get("freq_offset", 0) or 0)
        except (TypeError, ValueError):
            continue
        if u >= um or um <= 0:
            continue
        if fo_khz >= 10_000.0:
            # Prefer 50 MHz band first if present
            target_khz = 50_110.0 if 40_000.0 <= fo_khz <= 50_000.0 else (fo_khz + 10_000.0)
            high_band_cands.append((url, target_khz))

    # Put 50 MHz candidate(s) first
    high_band_cands.sort(key=lambda item: (0 if abs(item[1] - 50_110.0) < 1.0 else 1))

    async def _run_high_band() -> dict[str, Any]:
        errors: list[str] = []
        for url, target_khz in high_band_cands[:6]:
            driver = KiwiSdrDriver()
            try:
                info = await driver.connect(
                    url=url,
                    freq_khz=target_khz,
                    mode="usb",
                    low_cut=300,
                    high_cut=2700,
                    zoom=0,
                    speed=3,
                )
                d = info.to_dict()
                assert d["freq_max_hz"] > 35_000_000.0, f"Expected >35 MHz max on {url}, got {d}"
                assert d["freq_offset_hz"] > 0.0 or d["bandwidth_hz"] > 35_000_000.0

                wf0 = await driver.read_waterfall(timeout=6.0)
                au0 = await driver.read_audio(timeout=6.0)
                assert wf0 is not None and au0 is not None
                assert wf0.start_hz >= d["freq_offset_hz"] - 10.0
                assert wf0.start_hz <= target_khz * 1000.0 <= wf0.start_hz + wf0.span_hz

                # Dynamically retune + zoom=4 right on target_khz (e.g. 50.110 MHz!)
                await driver.set_tune(freq_khz=target_khz, mode="usb", low_cut=300, high_cut=2700)
                await driver.set_waterfall(zoom=4, center_khz=target_khz, speed=3)
                wf4 = None
                deadline = asyncio.get_running_loop().time() + 10.0
                while asyncio.get_running_loop().time() < deadline:
                    cand_wf = await driver.read_waterfall(timeout=1.5)
                    if cand_wf is not None and cand_wf.zoom == 4:
                        wf4 = cand_wf
                        break
                assert wf4 is not None, f"Did not get zoom=4 frame on {url}"
                wf4_center_hz = wf4.start_hz + wf4.span_hz / 2.0
                center_err_hz = abs(wf4_center_hz - target_khz * 1000.0)
                assert wf4.start_hz <= target_khz * 1000.0 <= wf4.start_hz + wf4.span_hz
                assert center_err_hz < 1000.0, (
                    f"Downconverted zoom=4 center mismatch on {url}: "
                    f"got {wf4_center_hz:.1f} Hz vs {target_khz*1000.0:.1f} Hz"
                )

                await driver.close()
                assert driver.active_tasks == []
                return {
                    "url": url,
                    "target_khz": target_khz,
                    "receiver_info": d,
                    "wf0_start_hz": wf0.start_hz,
                    "wf0_span_hz": wf0.span_hz,
                    "wf4_start_hz": wf4.start_hz,
                    "wf4_span_hz": wf4.span_hz,
                    "wf4_center_err_hz": center_err_hz,
                    "smeter_dbm": au0.smeter_dbm,
                }
            except Exception as exc:
                errors.append(f"{url}: {exc}")
                await driver.close()
                assert driver.active_tasks == []
                continue
        raise AssertionError("Failed live >32 MHz downconverted KiwiSDR test:\n" + "\n".join(errors))

    if high_band_cands:
        report = asyncio.run(_run_high_band())
        print("\n[LIVE >32 MHz / 50 MHz KIWISDR PROOF]", json.dumps(report, indent=2))


def test_websocket_bridge_simulated_roundtrip() -> None:
    """Verify `/ws/rf/stream` JSON controls + binary 0x01/0x02 framing via FastAPI TestClient."""
    app = FastAPI()
    app.include_router(ws_router)
    client = TestClient(app)

    with client.websocket_connect("/ws/rf/stream") as ws:
        ws.send_json(
            {
                "type": "connect",
                "driver": "simulated",
                "url": "",
                "freq_khz": 10000.0,
                "mode": "am",
                "low_cut": -4000,
                "high_cut": 4000,
                "zoom": 0,
                "start_bin": 0,
                "speed": 4,
            }
        )
        msg1 = ws.receive_json()
        assert msg1["type"] == "status"
        assert msg1["state"] == "connecting"
        assert msg1["is_simulated"] is True

        msg2 = ws.receive_json()
        assert msg2["type"] == "status"
        assert msg2["state"] == "connected"
        assert msg2["driver"] == "simulated"
        assert msg2["is_simulated"] is True
        assert msg2["receiver_info"]["wf_fft_size"] == 1024
        assert msg2["receiver_info"]["audio_rate"] == 12000

        got_wf = False
        got_audio = False
        for _ in range(30):
            raw = ws.receive_bytes()
            if raw[0] == FRAME_TYPE_WATERFALL:
                assert len(raw) == 4120
                wf = unpack_waterfall_frame(raw)
                assert wf.bins_dbm.size == 1024
                got_wf = True
            elif raw[0] == FRAME_TYPE_AUDIO:
                audio = unpack_audio_frame(raw)
                assert audio.sample_rate == 12000
                assert len(audio.pcm_le) > 0
                got_audio = True
            if got_wf and got_audio:
                break

        assert got_wf and got_audio, f"Expected both WF and Audio frames (wf={got_wf}, audio={got_audio})"

        # Verify live session telemetry captured this active stream with RF & audio peaks
        from backend.core.telemetry import telemetry

        snap = telemetry.get_snapshot()
        streams = snap["active_streams"]
        assert isinstance(streams, list) and len(streams) >= 1, f"Expected active stream in telemetry, got {snap}"
        st_rec = streams[-1]
        assert st_rec["driver"] == "simulated"
        assert st_rec["is_simulated"] is True
        assert st_rec["wf_frames"] >= 1
        assert st_rec["audio_frames"] >= 1
        assert isinstance(st_rec.get("wf_peaks_hz"), list) and len(st_rec["wf_peaks_hz"]) >= 1
        assert st_rec.get("audio_rms_dbfs") is not None

        # Verify {"type":"ping"} -> {"type":"pong"} keepalive heartbeat (for Vite/proxy idle prevention)
        ws.send_json({"type": "ping"})
        pong_msg = None
        for _ in range(40):
            event = ws.receive()
            if "text" in event and event["text"] is not None:
                parsed = json.loads(event["text"])
                if parsed.get("type") == "pong":
                    pong_msg = parsed
                    break
        assert pong_msg is not None and "ts" in pong_msg, "Expected pong response to ping heartbeat"

        ws.send_json({"type": "tune", "freq_khz": 7100.0, "mode": "lsb", "low_cut": -2700, "high_cut": -300})
        ws.send_json({"type": "waterfall", "zoom": 3, "center_khz": 7100.0, "speed": 4})
        ws.send_json({"type": "agc", "enabled": True, "hang": 0, "thresh": -100, "man_gain": 50})
        ws.send_json({"type": "disconnect"})

        # Drain any in-flight binary frames until the disconnected status arrives
        disconnected = None
        for _ in range(40):
            event = ws.receive()
            if "text" in event and event["text"] is not None:
                parsed = json.loads(event["text"])
                if parsed.get("type") == "status" and parsed.get("state") == "disconnected":
                    disconnected = parsed
                    break
        assert disconnected is not None, "Expected disconnected status JSON after disconnect command"
        assert telemetry.get_snapshot()["active_streams"] == [], "Stream should be removed from telemetry on disconnect"

        # Verify failed live KiwiSDR connection reports explicit error & NEVER falls back to simulated
        ws.send_json(
            {
                "type": "connect",
                "driver": "kiwi",
                "url": "http://127.0.0.1:1",
                "freq_khz": 10000.0,
                "mode": "am",
            }
        )
        err_msg1 = ws.receive_json()
        assert err_msg1["state"] == "connecting"
        assert err_msg1["is_simulated"] is False
        err_msg2 = ws.receive_json()
        assert err_msg2["state"] == "error"
        assert err_msg2["driver"] == "kiwi"
        assert err_msg2["is_simulated"] is False
        assert err_msg2["message"]


def test_dropped_remote_socket_no_tune_spam(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate a dropped remote SND socket followed by rapid tune/wf/agc commands:
    must emit ONE clean drop status, ZERO 'Command ... failed' spam, and clean teardown.
    """
    from websockets.exceptions import ConnectionClosedOK
    from websockets.frames import Close

    from backend.core.telemetry import telemetry
    import backend.modules.rf.kiwi_bridge as bridge_mod

    class _DroppingDriver(SimulatedSignalDriver):
        driver_name = "kiwi"
        is_simulated = False

        def __init__(self, fail_mode: str) -> None:
            super().__init__()
            self.fail_mode = fail_mode
            self.closed_count = 0

        async def set_tune(
            self,
            freq_khz: float,
            mode: str = "am",
            low_cut: int = -4000,
            high_cut: int = 4000,
        ) -> None:
            if self.fail_mode == "on_tune":
                self._connected = False
                raise ConnectionClosedOK(Close(1000, ""), Close(1000, ""), rcvd_then_sent=True)
            await super().set_tune(freq_khz, mode, low_cut, high_cut)

        async def set_waterfall(
            self,
            zoom: int,
            center_khz: float | None = None,
            speed: int = 2,
            start_bin: int | None = None,
        ) -> None:
            if self.fail_mode == "on_tune":
                self._connected = False
                raise ConnectionClosedOK(Close(1000, ""), Close(1000, ""), rcvd_then_sent=True)
            await super().set_waterfall(zoom, center_khz, speed, start_bin)

        async def close(self) -> None:
            self.closed_count += 1
            await super().close()

        def simulate_reader_drop(self) -> None:
            self._connected = False
            self._emit_closed(error="KiwiSDR SND stream closed: sent 1000 (OK)")

    app = FastAPI()
    app.include_router(ws_router)
    client = TestClient(app)

    # Scenario A: Tuning while disconnected must emit ZERO errors; then drop during set_tune
    created_a: list[_DroppingDriver] = []

    def _make_a(_driver_type: str) -> _DroppingDriver:
        d = _DroppingDriver("on_tune")
        created_a.append(d)
        return d

    monkeypatch.setattr(bridge_mod, "_create_driver", _make_a)

    with client.websocket_connect("/ws/rf/stream") as ws:
        # Send tune/wf/agc BEFORE connecting -> must be silently ignored (zero error spam)
        # Verify {"type":"ping"} -> {"type":"pong"} keepalive heartbeat (for Vite/proxy idle prevention)
        ws.send_json({"type": "ping"})
        pong_msg = None
        for _ in range(40):
            event = ws.receive()
            if "text" in event and event["text"] is not None:
                parsed = json.loads(event["text"])
                if parsed.get("type") == "pong":
                    pong_msg = parsed
                    break
        assert pong_msg is not None and "ts" in pong_msg, "Expected pong response to ping heartbeat"

        ws.send_json({"type": "tune", "freq_khz": 7100.0, "mode": "lsb", "low_cut": -2700, "high_cut": -300})
        ws.send_json({"type": "waterfall", "zoom": 2, "center_khz": 7100.0, "speed": 2})
        ws.send_json({"type": "agc", "enabled": True})

        ws.send_json(
            {
                "type": "connect",
                "driver": "kiwi",
                "url": "http://mock-drop.local:8073",
                "freq_khz": 10000.0,
                "mode": "am",
                "speed": 4,
            }
        )
        # First JSON received MUST be connecting (proves prior tune/wf/agc emitted zero errors!)
        st1 = ws.receive_json()
        assert st1["state"] == "connecting"
        st2 = ws.receive_json()
        assert st2["state"] == "connected"

        # Now fire 6 rapid tune + waterfall + agc commands right as SND socket drops!
        for i in range(6):
            ws.send_json({"type": "tune", "freq_khz": 7100.0 + i * 5.0, "mode": "lsb", "low_cut": -2700, "high_cut": -300})
            ws.send_json({"type": "waterfall", "zoom": 4, "center_khz": 7100.0 + i * 5.0, "speed": 3})
            ws.send_json({"type": "agc", "enabled": False, "man_gain": 45})

        # Send disconnect as a barrier to flush all responses queued on the server
        ws.send_json({"type": "disconnect"})
        statuses: list[dict[str, Any]] = []
        for _ in range(100):
            ev = ws.receive()
            if ev.get("text") is not None:
                parsed = json.loads(ev["text"])
                statuses.append(parsed)
                if parsed.get("state") == "disconnected":
                    break

        errors = [s for s in statuses if s.get("state") == "error"]
        assert len(errors) == 1, f"Expected exactly 1 clean drop error, got {errors}"
        assert "Command 'tune' failed" not in errors[0]["message"]
        assert "Command 'waterfall' failed" not in errors[0]["message"]
        assert "Auto-Connect" in errors[0]["message"]
        assert created_a[0].closed_count >= 1
        assert created_a[0].active_tasks == []
        assert telemetry.get_snapshot()["active_streams"] == []

    # Scenario B: Background reader loop drops remotely (DriverClosedEvent), followed by 5 tunes
    created_b: list[_DroppingDriver] = []

    def _make_b(_driver_type: str) -> _DroppingDriver:
        d = _DroppingDriver("reader_drop")
        created_b.append(d)
        return d

    monkeypatch.setattr(bridge_mod, "_create_driver", _make_b)

    with client.websocket_connect("/ws/rf/stream") as ws:
        ws.send_json(
            {
                "type": "connect",
                "driver": "kiwi",
                "url": "http://mock-eof.local:8073",
                "freq_khz": 10000.0,
                "mode": "am",
                "speed": 4,
            }
        )
        assert ws.receive_json()["state"] == "connecting"
        assert ws.receive_json()["state"] == "connected"

        # Simulate remote SND reader encountering Close 1000
        created_b[0].simulate_reader_drop()

        # Drain until the clean error status arrives
        drop_status = None
        for _ in range(60):
            ev = ws.receive()
            if ev.get("text") is not None:
                parsed = json.loads(ev["text"])
                if parsed.get("state") == "error":
                    drop_status = parsed
                    break
        assert drop_status is not None
        assert "Auto-Connect" in drop_status["message"]

        # Follow up with 5 tune/wf/agc commands on the now-dropped session -> ZERO new errors!
        for i in range(5):
            ws.send_json({"type": "tune", "freq_khz": 14074.0 + i, "mode": "usb", "low_cut": 300, "high_cut": 2700})
            ws.send_json({"type": "waterfall", "zoom": 5, "center_khz": 14074.0, "speed": 2})
            ws.send_json({"type": "agc", "enabled": True})
        ws.send_json({"type": "disconnect"})

        follow_statuses: list[dict[str, Any]] = []
        for _ in range(20):
            ev = ws.receive()
            if ev.get("text") is not None:
                parsed = json.loads(ev["text"])
                follow_statuses.append(parsed)
                if parsed.get("state") == "disconnected":
                    break

        assert [s for s in follow_statuses if s.get("state") == "error"] == []
        assert created_b[0].closed_count >= 1
        assert created_b[0].active_tasks == []
        assert telemetry.get_snapshot()["active_streams"] == []

    # Verify KiwiSdrDriver explicitly catches MSG too_busy=0 (API-restricted KiwiSDR)
    kd = KiwiSdrDriver()
    err_tb0 = kd._apply_msg_params({"too_busy": "0"}, "snd")
    assert err_tb0 is not None and "too_busy=0" in err_tb0
    err_tb4 = kd._apply_msg_params({"too_busy": "4"}, "snd")
    assert err_tb4 is not None and "too_busy=4" in err_tb4


# ---------------------------------------------------------------------------
# Test 3 (LIVE): Real Public KiwiSDR Connection, Calibration, Endianness & Retune
# ---------------------------------------------------------------------------


def _fetch_online_kiwisdr_candidates(limit: int = 12) -> list[dict[str, Any]]:
    """Fetch live public KiwiSDR directory from rx.linkfanel.net/kiwisdr_com.js."""
    resp = httpx.get("http://rx.linkfanel.net/kiwisdr_com.js", timeout=15.0, follow_redirects=True)
    resp.raise_for_status()
    text = resp.text.strip()
    # Strip JS variable declaration (`var kiwisdr_com = [...]`) and trailing semicolons/commas
    eq_idx = text.find("=")
    if eq_idx != -1:
        text = text[eq_idx + 1 :].strip()
    if text.endswith(";"):
        text = text[:-1].strip()
    text = re.sub(r",\s*([\]}])", r"\1", text)
    nodes = json.loads(text)

    candidates: list[dict[str, Any]] = []
    for n in nodes:
        if str(n.get("offline", "yes")).lower() != "no":
            continue
        url = str(n.get("url", "")).strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            continue
        try:
            users = int(n.get("users", 99))
            users_max = int(n.get("users_max", 0))
        except (TypeError, ValueError):
            continue
        if users >= users_max or users_max <= 0:
            continue
        # Prefer standard 0-30 MHz HF KiwiSDRs with plenty of free slots and no password
        bands = str(n.get("bands", ""))
        if not bands.startswith("0-"):
            continue
        if n.get("password") not in (None, "", "no", False):
            continue
        candidates.append(
            {
                "url": url,
                "name": str(n.get("name", url)),
                "free_slots": users_max - users,
                "users_max": users_max,
                "snr": str(n.get("snr", "")),
            }
        )

    # Sort by most free slots (and higher channel capacity) so connection succeeds reliably
    candidates.sort(key=lambda c: (c["free_slots"], c["users_max"]), reverse=True)
    return candidates[:limit]


def test_live_kiwisdr_streaming_calibration_endianness_and_retune() -> None:
    """LIVE end-to-end proof against a REAL public KiwiSDR server.

    Verifies:
    - Real `W/F ` frames -> exact 4120 bytes, realistic dBm range (-145..+10 dBm), non-flat spectrum
    - Real `SND` frames -> realistic S-meter (-130..0 dBm), smooth `<i2` PCM (proves NOT byte-swapped!)
    - Dynamic `set_tune` + `set_waterfall` zoom=4 -> exact frequency span & start_hz within <1 kHz
    - Zero lingering asyncio tasks after `close()`
    """
    candidates = _fetch_online_kiwisdr_candidates(limit=12)
    assert len(candidates) >= 1, "Expected online public KiwiSDR nodes from kiwisdr_com.js"

    async def _run_live() -> dict[str, Any]:
        errors: list[str] = []
        for cand in candidates:
            driver = KiwiSdrDriver()
            try:
                info = await driver.connect(
                    url=cand["url"],
                    freq_khz=10000.0,
                    mode="am",
                    low_cut=-4000,
                    high_cut=4000,
                    zoom=0,
                    start_bin=0,
                    speed=3,
                )
                assert driver.is_simulated is False

                # Collect live W/F and SND frames
                wf_frames = []
                audio_frames = []
                deadline = asyncio.get_running_loop().time() + 12.0
                while asyncio.get_running_loop().time() < deadline and (
                    len(wf_frames) < 3 or len(audio_frames) < 6
                ):
                    if len(wf_frames) < 3:
                        wf = await driver.read_waterfall(timeout=1.5)
                        if wf is not None:
                            wf_frames.append(wf)
                    if len(audio_frames) < 6:
                        au = await driver.read_audio(timeout=1.5)
                        if au is not None:
                            audio_frames.append(au)

                if len(wf_frames) < 2 or len(audio_frames) < 3:
                    raise SdrDriverError(
                        f"Insufficient live frames from {cand['url']} "
                        f"(wf={len(wf_frames)}, audio={len(audio_frames)})"
                    )

                # --- Verify Waterfall calibration & wire packing ---
                wf0 = wf_frames[-1]
                wf_bin = wf0.to_binary()
                assert len(wf_bin) == 24 + 4 * wf0.bins_dbm.size
                assert wf0.bins_dbm.size == info.wf_fft_size == 1024
                assert len(wf_bin) == 4120

                wf_min = float(np.min(wf0.bins_dbm))
                wf_med = float(np.median(wf0.bins_dbm))
                wf_max = float(np.max(wf0.bins_dbm))
                wf_std = float(np.std(wf0.bins_dbm))
                assert -145.0 <= wf_min <= -20.0, f"WF min out of range: {wf_min}"
                assert -135.0 <= wf_med <= -45.0, f"WF median out of range: {wf_med}"
                assert wf_max <= 10.0, f"WF max out of range: {wf_max}"
                assert wf_std > 0.5, f"WF spectrum looks flat: std={wf_std}"

                # --- Verify Audio S-meter & PCM Endianness ---
                smeters = [a.smeter_dbm for a in audio_frames]
                for sm in smeters:
                    assert -130.0 <= sm <= 0.0, f"S-meter out of range: {sm}"

                pcm_all = np.concatenate(
                    [np.frombuffer(a.pcm_le, dtype="<i2") for a in audio_frames if a.pcm_le]
                )
                assert pcm_all.size >= 512, "Expected >= 512 live PCM samples"
                le_std, le_ratio = compute_pcm_roughness(pcm_all)
                swapped_std, swapped_ratio = compute_pcm_roughness(pcm_all.byteswap())
                # Correctly decoded LE output MUST be dramatically smoother / lower RMS than byte-swapped static!
                assert (le_ratio < swapped_ratio) and (le_std < swapped_std * 0.75 or le_ratio < 0.95), (
                    f"PCM endianness corruption suspected on {cand['url']}! "
                    f"output_le=(std={le_std:.1f}, diff/std={le_ratio:.3f}) vs "
                    f"swapped=(std={swapped_std:.1f}, diff/std={swapped_ratio:.3f})"
                )

                # --- Verify Dynamic Retune + Zoom=4 Frequency Accuracy ---
                target_khz = 7100.0
                await driver.set_tune(freq_khz=target_khz, mode="lsb", low_cut=-2700, high_cut=-300)
                await driver.set_waterfall(zoom=4, center_khz=target_khz, speed=3)

                wf_zoomed = None
                zoom_deadline = asyncio.get_running_loop().time() + 10.0
                while asyncio.get_running_loop().time() < zoom_deadline:
                    cand_wf = await driver.read_waterfall(timeout=1.5)
                    if cand_wf is not None and cand_wf.zoom == 4:
                        wf_zoomed = cand_wf
                        break

                assert wf_zoomed is not None, f"Did not receive zoom=4 WF frame from {cand['url']}"
                expected_span_hz = info.bandwidth_hz / 16.0
                assert wf_zoomed.span_hz == pytest.approx(expected_span_hz, rel=1e-3)
                wf_center_hz = wf_zoomed.start_hz + wf_zoomed.span_hz / 2.0
                # Center of zoomed waterfall must match requested 7100 kHz within <1 kHz!
                freq_err_hz = abs(wf_center_hz - target_khz * 1000.0)
                assert wf_zoomed.start_hz <= target_khz * 1000.0 <= wf_zoomed.start_hz + wf_zoomed.span_hz
                assert freq_err_hz < 1000.0, (
                    f"Zoomed waterfall center mismatch: got {wf_center_hz:.1f} Hz vs "
                    f"{target_khz * 1000.0:.1f} Hz (err={freq_err_hz:.1f} Hz)"
                )

                await driver.close()
                assert driver.active_tasks == [], f"Lingering tasks after close(): {driver.active_tasks}"

                return {
                    "url": cand["url"],
                    "info": info.to_dict(),
                    "wf_min": wf_min,
                    "wf_med": wf_med,
                    "wf_max": wf_max,
                    "wf_std": wf_std,
                    "smeter_mean": float(np.mean(smeters)),
                    "pcm_samples": int(pcm_all.size),
                    "le_std": le_std,
                    "le_ratio": le_ratio,
                    "swapped_std": swapped_std,
                    "swapped_ratio": swapped_ratio,
                    "zoom4_start_hz": wf_zoomed.start_hz,
                    "zoom4_span_hz": wf_zoomed.span_hz,
                    "zoom4_center_err_hz": freq_err_hz,
                }
            except Exception as exc:
                errors.append(f"{cand['url']}: {exc}")
                await driver.close()
                assert driver.active_tasks == []
                continue

        raise AssertionError(
            "Failed to complete live KiwiSDR verification across all candidates:\n"
            + "\n".join(errors)
        )

    report = asyncio.run(_run_live())
    print("\n[LIVE KIWISDR PROOF]", json.dumps(report, indent=2))
