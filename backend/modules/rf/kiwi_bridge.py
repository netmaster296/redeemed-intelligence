"""FastAPI WebSocket Streaming Bridge (`/ws/rf/stream`) for Redeemed Intelligence.

Bridges browser clients to live SDR drivers (`KiwiSdrDriver`, `RtlTcpDriver`) or the
explicit full-spectrum test generator (`SimulatedSignalDriver`), while reporting live
session telemetry (receiver URL, frequency, passband, S-meter, RF & audio spectral peaks)
to `backend.core.telemetry.telemetry`.

Protocol summary:
- Client -> Server (JSON text frames):
    {"type":"connect","driver":"kiwi"|"simulated"|"rtl_tcp","url":"http://...",
     "freq_khz":10000,"mode":"am","low_cut":-4000,"high_cut":4000,"zoom":0,"start_bin":0,"password":""}
    {"type":"tune","freq_khz":7100,"mode":"lsb","low_cut":-2700,"high_cut":-300}
    {"type":"waterfall","zoom":4,"center_khz":7100,"speed":2}
    {"type":"agc","enabled":true,"hang":0,"thresh":-100,"man_gain":50}
    {"type":"disconnect"}
- Server -> Client (JSON status frames):
    {"type":"status","state":"connecting"|"connected"|"error"|"disconnected",
     "driver":"kiwi"|"simulated"|"rtl_tcp","is_simulated":bool,"url":"...",
     "message":"...","receiver_info":{...}}
- Server -> Client (Binary frames):
    0x01 Waterfall: 24-byte LE header `<BBHddhH` + 4*n_bins float32 LE dBm values
    0x02 Audio:     12-byte LE header `<BBHfI`   + 2*n_samples int16 LE PCM samples
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
import uuid
from typing import Any, Optional

import numpy as np
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from websockets.exceptions import ConnectionClosed, WebSocketException

from .drivers import (
    AudioFrame,
    BaseSdrDriver,
    DriverClosedEvent,
    KiwiSdrDriver,
    ReceiverInfo,
    RtlTcpDriver,
    SdrDriverError,
    SimulatedSignalDriver,
    WaterfallFrame,
)

try:
    from backend.core.telemetry import telemetry as _telemetry
except Exception:  # pragma: no cover - optional standalone import fallback
    _telemetry = None

logger = logging.getLogger("redeemed.rf.bridge")

ws_router = APIRouter()

_TELEMETRY_SPECTRAL_INTERVAL_S = 1.0
_DROPPED_SDR_MESSAGE = "Remote SDR connection dropped by server — click Auto-Connect to switch receivers"


def _friendly_drop_message(raw_error: Optional[str]) -> str:
    if not raw_error:
        return _DROPPED_SDR_MESSAGE
    low = raw_error.lower()
    if "restricts external api clients" in low:
        return raw_error
    if any(k in low for k in ("inactivity timeout", "too_busy", "channels are busy", "badp", "offline")):
        return f"{raw_error} — click Auto-Connect to switch receivers"
    return _DROPPED_SDR_MESSAGE


def _create_driver(driver_type: str) -> BaseSdrDriver:
    kind = (driver_type or "kiwi").strip().lower()
    if kind == "kiwi":
        return KiwiSdrDriver()
    if kind == "simulated":
        return SimulatedSignalDriver()
    if kind == "rtl_tcp":
        return RtlTcpDriver()
    raise SdrDriverError(
        f"Unsupported SDR driver: {driver_type!r} (expected 'kiwi', 'simulated', or 'rtl_tcp')"
    )


def _extract_wf_peaks_hz(frame: WaterfallFrame, top_k: int = 5) -> list[float]:
    """Extract top K distinct RF peak frequencies (Hz) at least 6 dB above median floor."""
    bins = frame.bins_dbm
    n = int(bins.size)
    if n < 5 or frame.span_hz <= 0.0:
        return []
    med = float(np.median(bins))
    thresh = med + 6.0
    # Local maxima strictly above immediate neighbors
    mid = bins[1:-1]
    mask = (mid > bins[:-2]) & (mid >= bins[2:]) & (mid >= thresh)
    idxs = np.flatnonzero(mask) + 1
    if idxs.size == 0:
        return []
    order = idxs[np.argsort(bins[idxs])[::-1]]
    selected: list[int] = []
    min_sep = max(4, n // 128)
    for idx in order:
        i = int(idx)
        if all(abs(i - prev) >= min_sep for prev in selected):
            selected.append(i)
            if len(selected) >= top_k:
                break
    bin_hz = frame.span_hz / float(n)
    return [round(frame.start_hz + (i + 0.5) * bin_hz, 1) for i in selected]


def _extract_audio_telemetry(frame: AudioFrame, top_k: int = 5) -> tuple[float, list[float]]:
    """Compute `(audio_rms_dbfs, top_audio_peaks_hz)` from a little-endian int16 AudioFrame."""
    if not frame.pcm_le or len(frame.pcm_le) < 32 or frame.sample_rate <= 0:
        return -120.0, []
    samples = np.frombuffer(frame.pcm_le, dtype="<i2").astype(np.float32) / 32768.0
    n = int(samples.size)
    rms = float(np.sqrt(float(np.mean(samples * samples)) + 1e-12))
    rms_dbfs = round(20.0 * math.log10(max(rms, 1e-6)), 2)
    if n < 64:
        return rms_dbfs, []

    window = np.hanning(n).astype(np.float32)
    mag = np.abs(np.fft.rfft((samples - float(np.mean(samples))) * window))
    mag_db = 20.0 * np.log10(np.maximum(mag, 1e-9))
    freqs = np.fft.rfftfreq(n, d=1.0 / float(frame.sample_rate))

    # Ignore DC/sub-80 Hz rumble
    min_bin = max(2, int(np.searchsorted(freqs, 80.0)))
    if min_bin >= mag_db.size - 2:
        return rms_dbfs, []
    sub_db = mag_db[min_bin:]
    thresh = float(np.median(sub_db)) + 6.0
    mid = sub_db[1:-1]
    mask = (mid > sub_db[:-2]) & (mid >= sub_db[2:]) & (mid >= thresh)
    rel_idxs = np.flatnonzero(mask) + 1
    if rel_idxs.size == 0:
        return rms_dbfs, []
    order = rel_idxs[np.argsort(sub_db[rel_idxs])[::-1]]
    selected: list[int] = []
    for rel in order:
        abs_i = min_bin + int(rel)
        if all(abs(abs_i - prev) >= 3 for prev in selected):
            selected.append(abs_i)
            if len(selected) >= top_k:
                break
    return rms_dbfs, [round(float(freqs[i]), 1) for i in selected]


class _BridgeSession:
    """Manages a single browser WebSocket connection's active SDR driver and frame pump."""

    def __init__(self, websocket: WebSocket) -> None:
        self.ws = websocket
        self.session_id = f"rf-{uuid.uuid4().hex[:10]}"
        self._send_lock = asyncio.Lock()
        self.driver: Optional[BaseSdrDriver] = None
        self.pump_task: Optional[asyncio.Task[Any]] = None
        self._closed = False

        # Tracked session metadata for live telemetry
        self._freq_hz: float = 10_000_000.0
        self._mode: str = "am"
        self._low_cut: int = -4000
        self._high_cut: int = 4000
        self._zoom: int = 0
        self._wf_frames: int = 0
        self._audio_frames: int = 0
        self._last_wf_tel_t: float = 0.0
        self._last_au_tel_t: float = 0.0

    def _record_telemetry(self, **fields: Any) -> None:
        if _telemetry is not None:
            try:
                _telemetry.record_stream_event(self.session_id, **fields)
            except Exception:
                pass

    def _remove_telemetry(self) -> None:
        if _telemetry is not None:
            try:
                _telemetry.remove_stream(self.session_id)
            except Exception:
                pass

    async def send_status(
        self,
        state: str,
        driver_name: str,
        is_simulated: bool,
        url: str,
        message: str,
        receiver_info: Optional[ReceiverInfo] = None,
    ) -> None:
        payload = {
            "type": "status",
            "state": state,
            "driver": driver_name,
            "is_simulated": bool(is_simulated),
            "url": url,
            "message": message,
            "receiver_info": (receiver_info or ReceiverInfo()).to_dict(),
        }
        async with self._send_lock:
            if not self._closed:
                await self.ws.send_json(payload)

    async def send_binary(self, data: bytes) -> None:
        async with self._send_lock:
            if not self._closed:
                await self.ws.send_bytes(data)

    async def teardown_driver(self) -> None:
        pump, self.pump_task = self.pump_task, None
        driver, self.driver = self.driver, None

        if driver is not None:
            try:
                await driver.close()
            except Exception as exc:
                logger.debug("Error closing driver: %s", exc)

        if pump is not None and not pump.done():
            pump.cancel()
            try:
                await pump
            except (asyncio.CancelledError, Exception):
                pass

    async def _handle_dropped_driver(
        self, driver: BaseSdrDriver, raw_error: Optional[str] = None
    ) -> None:
        """Tear down a dropped remote SDR once and emit ONE clean status message."""
        if self.driver is not driver:
            return
        prev_name = driver.driver_name
        prev_sim = driver.is_simulated
        prev_url = driver.url
        prev_info = driver.receiver_info
        self.driver = None
        pump = self.pump_task
        self.pump_task = None
        current_task = asyncio.current_task()

        try:
            await driver.close()
        except Exception as exc:
            logger.debug("Error closing dropped driver: %s", exc)

        if pump is not None and pump is not current_task and not pump.done():
            pump.cancel()
            try:
                await pump
            except (asyncio.CancelledError, Exception):
                pass

        self._remove_telemetry()
        if not self._closed:
            await self.send_status(
                state="error",
                driver_name=prev_name,
                is_simulated=prev_sim,
                url=prev_url,
                message=_friendly_drop_message(raw_error),
                receiver_info=prev_info,
            )

    async def _pump_frames(self, driver: BaseSdrDriver) -> None:
        try:
            async for event in driver.iter_events():
                if self._closed or self.driver is not driver:
                    return
                if isinstance(event, WaterfallFrame):
                    await self.send_binary(event.to_binary())
                    self._wf_frames += 1
                    now = time.monotonic()
                    if self._wf_frames == 1 or (now - self._last_wf_tel_t) >= _TELEMETRY_SPECTRAL_INTERVAL_S:
                        self._last_wf_tel_t = now
                        self._record_telemetry(
                            wf_frames=self._wf_frames,
                            zoom=event.zoom,
                            bandwidth_hz=driver.receiver_info.bandwidth_hz,
                            freq_offset_hz=driver.receiver_info.freq_offset_hz,
                            wf_peaks_hz=_extract_wf_peaks_hz(event),
                        )
                elif isinstance(event, AudioFrame):
                    await self.send_binary(event.to_binary())
                    self._audio_frames += 1
                    now = time.monotonic()
                    if self._audio_frames == 1 or (now - self._last_au_tel_t) >= _TELEMETRY_SPECTRAL_INTERVAL_S:
                        self._last_au_tel_t = now
                        rms_dbfs, audio_peaks = _extract_audio_telemetry(event)
                        self._record_telemetry(
                            audio_frames=self._audio_frames,
                            smeter_dbm=round(float(event.smeter_dbm), 2),
                            audio_rms_dbfs=rms_dbfs,
                            audio_peaks_hz=audio_peaks,
                        )
                elif isinstance(event, DriverClosedEvent):
                    if self.driver is driver:
                        if event.error:
                            await self._handle_dropped_driver(driver, raw_error=event.error)
                        else:
                            self.driver = None
                            self.pump_task = None
                            try:
                                await driver.close()
                            except Exception:
                                pass
                            self._remove_telemetry()
                    return
        except asyncio.CancelledError:
            raise
        except WebSocketDisconnect:
            self._closed = True
        except Exception as exc:
            if not self._closed:
                logger.debug("Frame pump terminated: %s", exc)

    async def handle_connect(self, msg: dict[str, Any]) -> None:
        await self.teardown_driver()

        driver_type = str(msg.get("driver", "kiwi")).strip().lower()
        url = str(msg.get("url", "") or "").strip()
        receiver_name = str(msg.get("receiver_name", "") or "").strip()
        freq_khz = float(msg.get("freq_khz", 10000.0))
        mode = str(msg.get("mode", "am") or "am")
        low_cut = int(msg.get("low_cut", -4000))
        high_cut = int(msg.get("high_cut", 4000))
        zoom = int(msg.get("zoom", 0))
        start_bin = int(msg.get("start_bin", 0))
        password = str(msg.get("password", "") or "")
        speed = int(msg.get("speed", 2))

        self._freq_hz = freq_khz * 1000.0
        self._mode = mode.lower()
        self._low_cut = low_cut
        self._high_cut = high_cut
        self._zoom = zoom
        self._wf_frames = 0
        self._audio_frames = 0
        self._last_wf_tel_t = 0.0
        self._last_au_tel_t = 0.0

        try:
            driver = _create_driver(driver_type)
        except SdrDriverError as exc:
            self._record_telemetry(
                state="error",
                driver=driver_type,
                is_simulated=(driver_type == "simulated"),
                url=url,
                last_error=str(exc),
            )
            await self.send_status(
                state="error",
                driver_name=driver_type,
                is_simulated=(driver_type == "simulated"),
                url=url,
                message=str(exc),
            )
            return

        self._record_telemetry(
            state="connecting",
            driver=driver.driver_name,
            is_simulated=driver.is_simulated,
            url=url,
            receiver_name=receiver_name or url,
            freq_hz=self._freq_hz,
            mode=self._mode,
            low_cut=self._low_cut,
            high_cut=self._high_cut,
            zoom=self._zoom,
            wf_frames=0,
            audio_frames=0,
            last_error=None,
        )

        await self.send_status(
            state="connecting",
            driver_name=driver.driver_name,
            is_simulated=driver.is_simulated,
            url=url,
            message=f"Connecting via {driver.driver_name}...",
            receiver_info=driver.receiver_info,
        )

        try:
            info = await driver.connect(
                url=url,
                freq_khz=freq_khz,
                mode=mode,
                low_cut=low_cut,
                high_cut=high_cut,
                zoom=zoom,
                start_bin=start_bin,
                password=password,
                speed=speed,
            )
        except Exception as exc:
            await driver.close()
            # Never silently fall back to simulated when a live driver fails!
            self._record_telemetry(
                state="error",
                driver=driver.driver_name,
                is_simulated=driver.is_simulated,
                url=url,
                last_error=str(exc),
            )
            await self.send_status(
                state="error",
                driver_name=driver.driver_name,
                is_simulated=driver.is_simulated,
                url=url,
                message=str(exc),
                receiver_info=driver.receiver_info,
            )
            return

        self.driver = driver
        self._record_telemetry(
            state="connected",
            driver=driver.driver_name,
            is_simulated=driver.is_simulated,
            url=driver.url,
            receiver_name=receiver_name or driver.url,
            freq_hz=self._freq_hz,
            mode=self._mode,
            low_cut=self._low_cut,
            high_cut=self._high_cut,
            zoom=self._zoom,
            bandwidth_hz=info.bandwidth_hz,
            freq_offset_hz=info.freq_offset_hz,
            wf_frames=0,
            audio_frames=0,
            last_error=None,
        )
        await self.send_status(
            state="connected",
            driver_name=driver.driver_name,
            is_simulated=driver.is_simulated,
            url=driver.url,
            message=(
                f"Connected to live {driver.driver_name.upper()} receiver ({driver.url})"
                if not driver.is_simulated
                else "Connected to Simulated RF Signal Generator (non-live test source)"
            ),
            receiver_info=info,
        )
        self.pump_task = asyncio.create_task(
            self._pump_frames(driver),
            name=f"ws-pump-{driver.driver_name}",
        )

    async def handle_tune(self, msg: dict[str, Any]) -> None:
        freq_khz = float(msg.get("freq_khz", 10000.0))
        mode = str(msg.get("mode", "am") or "am")
        low_cut = int(msg.get("low_cut", -4000))
        high_cut = int(msg.get("high_cut", 4000))
        self._freq_hz = freq_khz * 1000.0
        self._mode = mode.lower()
        self._low_cut = low_cut
        self._high_cut = high_cut

        driver = self.driver
        if driver is None or not driver.connected:
            # Never spam error banners when tuning/dragging while disconnected or mid-connect
            return

        try:
            await driver.set_tune(freq_khz=freq_khz, mode=mode, low_cut=low_cut, high_cut=high_cut)
        except (ConnectionClosed, WebSocketException, OSError, SdrDriverError, RuntimeError) as exc:
            logger.debug("Remote SDR dropped during tune: %s", exc)
            await self._handle_dropped_driver(driver, raw_error=str(exc))
            return

        self._record_telemetry(
            freq_hz=self._freq_hz,
            mode=self._mode,
            low_cut=self._low_cut,
            high_cut=self._high_cut,
        )

    async def handle_waterfall(self, msg: dict[str, Any]) -> None:
        zoom = int(msg.get("zoom", 0))
        center_khz = msg.get("center_khz")
        speed = int(msg.get("speed", 2))
        start_bin = msg.get("start_bin")
        self._zoom = zoom

        driver = self.driver
        if driver is None or not driver.connected:
            return

        try:
            await driver.set_waterfall(
                zoom=zoom,
                center_khz=None if center_khz is None else float(center_khz),
                speed=speed,
                start_bin=None if start_bin is None else int(start_bin),
            )
        except (ConnectionClosed, WebSocketException, OSError, SdrDriverError, RuntimeError) as exc:
            logger.debug("Remote SDR dropped during waterfall control: %s", exc)
            await self._handle_dropped_driver(driver, raw_error=str(exc))
            return

        self._record_telemetry(zoom=self._zoom)

    async def handle_agc(self, msg: dict[str, Any]) -> None:
        driver = self.driver
        if driver is None or not driver.connected:
            return
        try:
            await driver.set_agc(
                enabled=bool(msg.get("enabled", True)),
                hang=int(msg.get("hang", 0)),
                thresh=int(msg.get("thresh", -100)),
                man_gain=int(msg.get("man_gain", 50)),
                slope=int(msg.get("slope", 6)),
                decay=int(msg.get("decay", 1000)),
            )
        except (ConnectionClosed, WebSocketException, OSError, SdrDriverError, RuntimeError) as exc:
            logger.debug("Remote SDR dropped during AGC control: %s", exc)
            await self._handle_dropped_driver(driver, raw_error=str(exc))

    async def handle_ping(self) -> None:
        async with self._send_lock:
            if not self._closed:
                await self.ws.send_json({"type": "pong", "ts": round(time.time(), 3)})

    async def handle_disconnect(self) -> None:
        prev_name = self.driver.driver_name if self.driver else "none"
        prev_sim = self.driver.is_simulated if self.driver else False
        prev_url = self.driver.url if self.driver else ""
        prev_info = self.driver.receiver_info if self.driver else ReceiverInfo()
        await self.teardown_driver()
        self._remove_telemetry()
        await self.send_status(
            state="disconnected",
            driver_name=prev_name,
            is_simulated=prev_sim,
            url=prev_url,
            message="Disconnected from SDR stream",
            receiver_info=prev_info,
        )

    async def close(self) -> None:
        self._closed = True
        await self.teardown_driver()
        self._remove_telemetry()


@ws_router.websocket("/ws/rf/stream")
async def rf_stream_websocket(websocket: WebSocket) -> None:
    """Real-time bidirectional RF control (JSON) & Waterfall/Audio streaming (Binary)."""
    await websocket.accept()
    session = _BridgeSession(websocket)
    try:
        while True:
            raw_text = await websocket.receive_text()
            try:
                msg = json.loads(raw_text)
                if not isinstance(msg, dict):
                    raise ValueError("JSON command must be an object")
            except Exception as exc:
                await session.send_status(
                    state="error",
                    driver_name=session.driver.driver_name if session.driver else "none",
                    is_simulated=session.driver.is_simulated if session.driver else False,
                    url=session.driver.url if session.driver else "",
                    message=f"Invalid JSON command: {exc}",
                )
                continue

            cmd_type = str(msg.get("type", "")).strip().lower()
            try:
                if cmd_type == "connect":
                    await session.handle_connect(msg)
                elif cmd_type == "tune":
                    await session.handle_tune(msg)
                elif cmd_type == "waterfall":
                    await session.handle_waterfall(msg)
                elif cmd_type == "agc":
                    await session.handle_agc(msg)
                elif cmd_type == "ping":
                    await session.handle_ping()
                elif cmd_type == "disconnect":
                    await session.handle_disconnect()
                else:
                    await session.send_status(
                        state="error",
                        driver_name=session.driver.driver_name if session.driver else "none",
                        is_simulated=session.driver.is_simulated if session.driver else False,
                        url=session.driver.url if session.driver else "",
                        message=f"Unknown command type: {cmd_type!r}",
                    )
            except Exception as exc:
                logger.warning("Command %r failed: %s", cmd_type, exc)
                await session.send_status(
                    state="error",
                    driver_name=session.driver.driver_name if session.driver else "none",
                    is_simulated=session.driver.is_simulated if session.driver else False,
                    url=session.driver.url if session.driver else "",
                    message=f"Command {cmd_type!r} failed: {exc}",
                )
    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("WebSocket session ended with error: %s", exc)
    finally:
        await session.close()
