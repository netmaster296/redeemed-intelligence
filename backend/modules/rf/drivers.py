"""Live Real-Time SDR Drivers & Binary Frame Packing for Redeemed Intelligence.

Provides:
- Wire-format binary frame packers/unpackers matching the exact `/ws/rf/stream` contract:
    * Waterfall (type=1): 24-byte LE header `<BBHddhH` + float32 LE calibrated dBm bins
    * Audio     (type=2): 12-byte LE header `<BBHfI`   + int16 LE mono PCM samples
- `BaseSdrDriver`: clean async driver interface with bounded drop-oldest queues
- `KiwiSdrDriver`: live dual-socket (`W/F` + `SND`) KiwiSDR client with big-endian -> LE PCM
  conversion, calibrated dBm waterfall decoding, keepalive loop, dynamic tune/zoom/AGC controls,
  and strict socket/task cleanup.
- `SimulatedSignalDriver`: explicit test/full-spectrum (3 Hz - 300 GHz) RF & audio generator
  (`is_simulated = True`).
- `RtlTcpDriver`: async `rtl_tcp` IQ server driver scaffold with numpy FFT waterfall & audio.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import struct
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, AsyncIterator, Optional, Union
from urllib.parse import unquote, urlparse

import numpy as np
import websockets
from websockets.exceptions import ConnectionClosed

logger = logging.getLogger("redeemed.rf.drivers")

# ---------------------------------------------------------------------------
# Binary WebSocket Wire Protocol Constants (Server -> Client)
# ---------------------------------------------------------------------------

FRAME_TYPE_WATERFALL = 1
FRAME_TYPE_AUDIO = 2

# 24-byte little-endian waterfall header:
#   offset 0:  u8  type (1)
#   offset 1:  u8  flags
#   offset 2:  u16 zoom
#   offset 4:  f64 start_hz
#   offset 12: f64 span_hz
#   offset 20: i16 wf_cal_x10  (int(round(wf_cal * 10)))
#   offset 22: u16 n_bins
WF_HEADER_FMT = "<BBHddhH"
WF_HEADER_SIZE = struct.calcsize(WF_HEADER_FMT)
assert WF_HEADER_SIZE == 24

# 12-byte little-endian audio header:
#   offset 0: u8  type (2)
#   offset 1: u8  flags
#   offset 2: u16 sample_rate
#   offset 4: f32 smeter_dbm
#   offset 8: u32 seq
AUDIO_HEADER_FMT = "<BBHfI"
AUDIO_HEADER_SIZE = struct.calcsize(AUDIO_HEADER_FMT)
assert AUDIO_HEADER_SIZE == 12

# KiwiSDR SND flag bits (from rx/rx_sound.h)
SND_FLAG_ADC_OVFL = 0x02
SND_FLAG_NEW_FREQ = 0x04
SND_FLAG_STEREO = 0x08
SND_FLAG_COMPRESSED = 0x10
SND_FLAG_RESTART = 0x20
SND_FLAG_SQUELCH_UI = 0x40
SND_FLAG_LITTLE_ENDIAN = 0x80

VALID_KIWI_MODES = {
    "am",
    "amn",
    "amw",
    "sam",
    "sal",
    "sau",
    "sas",
    "qam",
    "usb",
    "usn",
    "lsb",
    "lsn",
    "cw",
    "cwn",
    "nbfm",
    "nnfm",
    "iq",
    "drm",
}

MODE_ALIASES = {
    "fm": "nbfm",
    "nfm": "nbfm",
    "wfm": "nbfm",
}

DEFAULT_PASSBANDS: dict[str, tuple[int, int]] = {
    "am": (-4000, 4000),
    "amn": (-2500, 2500),
    "sam": (-4000, 4000),
    "usb": (300, 2700),
    "lsb": (-2700, -300),
    "cw": (300, 700),
    "cwn": (470, 530),
    "nbfm": (-6000, 6000),
    "iq": (-5000, 5000),
}


# ---------------------------------------------------------------------------
# Exceptions & Data Models
# ---------------------------------------------------------------------------


class SdrDriverError(RuntimeError):
    """Structured error raised by SDR drivers (network, auth, busy, protocol)."""


@dataclass
class ReceiverInfo:
    """Metadata describing the active SDR receiver."""

    center_freq_hz: float = 15_000_000.0
    bandwidth_hz: float = 30_000_000.0
    wf_fft_size: int = 1024
    zoom_max: int = 14
    audio_rate: int = 12000
    wf_cal: float = -13.0
    freq_offset_hz: float = 0.0
    freq_min_hz: Optional[float] = None
    freq_max_hz: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        eff_min = (
            float(self.freq_min_hz)
            if self.freq_min_hz is not None
            else max(0.0, float(self.freq_offset_hz))
        )
        eff_max = (
            float(self.freq_max_hz)
            if self.freq_max_hz is not None
            else float(self.freq_offset_hz) + float(self.bandwidth_hz)
        )
        return {
            "center_freq_hz": float(self.center_freq_hz),
            "bandwidth_hz": float(self.bandwidth_hz),
            "wf_fft_size": int(self.wf_fft_size),
            "zoom_max": int(self.zoom_max),
            "audio_rate": int(self.audio_rate),
            "wf_cal": float(self.wf_cal),
            "freq_offset_hz": float(self.freq_offset_hz),
            "freq_min_hz": eff_min,
            "freq_max_hz": eff_max,
        }


@dataclass(slots=True)
class WaterfallFrame:
    """Single calibrated FFT waterfall scanline."""

    flags: int
    zoom: int
    start_hz: float
    span_hz: float
    wf_cal: float
    bins_dbm: np.ndarray  # 1-D float32 (<f4) array of calibrated dBm values
    seq: int = 0

    def to_binary(self) -> bytes:
        return pack_waterfall_frame(
            flags=self.flags,
            zoom=self.zoom,
            start_hz=self.start_hz,
            span_hz=self.span_hz,
            wf_cal=self.wf_cal,
            bins_dbm=self.bins_dbm,
        )


@dataclass(slots=True)
class AudioFrame:
    """Single demodulated audio PCM chunk (always little-endian int16 `<i2`)."""

    flags: int
    sample_rate: int
    smeter_dbm: float
    seq: int
    pcm_le: bytes

    def to_binary(self) -> bytes:
        return pack_audio_frame(
            flags=self.flags,
            sample_rate=self.sample_rate,
            smeter_dbm=self.smeter_dbm,
            seq=self.seq,
            pcm_le=self.pcm_le,
        )


@dataclass(slots=True)
class DriverClosedEvent:
    """Sentinel placed into the unified frame queue when a driver stops or errors."""

    error: Optional[str] = None


StreamEvent = Union[WaterfallFrame, AudioFrame, DriverClosedEvent]


# ---------------------------------------------------------------------------
# Binary Frame Packing / Unpacking & DSP Helpers
# ---------------------------------------------------------------------------


def pack_waterfall_frame(
    flags: int,
    zoom: int,
    start_hz: float,
    span_hz: float,
    wf_cal: float,
    bins_dbm: np.ndarray,
) -> bytes:
    """Pack a waterfall frame into exact 24-byte LE header + float32 LE bins."""
    arr = np.ascontiguousarray(bins_dbm, dtype="<f4").ravel()
    n_bins = int(arr.size)
    if n_bins > 65535:
        arr = arr[:65535]
        n_bins = 65535
    wf_cal_x10 = max(-32768, min(32767, int(round(float(wf_cal) * 10.0))))
    header = struct.pack(
        WF_HEADER_FMT,
        FRAME_TYPE_WATERFALL,
        int(flags) & 0xFF,
        max(0, min(65535, int(zoom))),
        float(start_hz),
        float(span_hz),
        wf_cal_x10,
        n_bins,
    )
    return header + arr.tobytes()


def unpack_waterfall_frame(data: bytes) -> WaterfallFrame:
    """Unpack a binary waterfall frame and validate exact byte length & alignment."""
    if len(data) < WF_HEADER_SIZE:
        raise ValueError(f"Waterfall frame too short: {len(data)} < {WF_HEADER_SIZE}")
    ftype, flags, zoom, start_hz, span_hz, wf_cal_x10, n_bins = struct.unpack(
        WF_HEADER_FMT, data[:WF_HEADER_SIZE]
    )
    if ftype != FRAME_TYPE_WATERFALL:
        raise ValueError(f"Expected waterfall frame type 1, got {ftype}")
    expected_len = WF_HEADER_SIZE + 4 * n_bins
    if len(data) != expected_len:
        raise ValueError(
            f"Waterfall payload length mismatch: got {len(data)}, expected {expected_len}"
        )
    bins = np.frombuffer(data, dtype="<f4", count=n_bins, offset=WF_HEADER_SIZE).copy()
    return WaterfallFrame(
        flags=flags,
        zoom=zoom,
        start_hz=start_hz,
        span_hz=span_hz,
        wf_cal=wf_cal_x10 / 10.0,
        bins_dbm=bins,
    )


def pack_audio_frame(
    flags: int,
    sample_rate: int,
    smeter_dbm: float,
    seq: int,
    pcm_le: Union[bytes, bytearray, memoryview, np.ndarray],
) -> bytes:
    """Pack an audio frame into exact 12-byte LE header + int16 LE PCM."""
    if isinstance(pcm_le, np.ndarray):
        pcm_bytes = np.ascontiguousarray(pcm_le, dtype="<i2").tobytes()
    else:
        pcm_bytes = bytes(pcm_le)
        if len(pcm_bytes) & 1:
            pcm_bytes = pcm_bytes[:-1]
    header = struct.pack(
        AUDIO_HEADER_FMT,
        FRAME_TYPE_AUDIO,
        int(flags) & 0xFF,
        max(0, min(65535, int(sample_rate))),
        float(smeter_dbm),
        int(seq) & 0xFFFFFFFF,
    )
    return header + pcm_bytes


def unpack_audio_frame(data: bytes) -> AudioFrame:
    """Unpack a binary audio frame and validate exact byte length & alignment."""
    if len(data) < AUDIO_HEADER_SIZE:
        raise ValueError(f"Audio frame too short: {len(data)} < {AUDIO_HEADER_SIZE}")
    ftype, flags, sample_rate, smeter_dbm, seq = struct.unpack(
        AUDIO_HEADER_FMT, data[:AUDIO_HEADER_SIZE]
    )
    if ftype != FRAME_TYPE_AUDIO:
        raise ValueError(f"Expected audio frame type 2, got {ftype}")
    payload = data[AUDIO_HEADER_SIZE:]
    if len(payload) & 1:
        raise ValueError(f"Audio PCM payload has odd byte count: {len(payload)}")
    return AudioFrame(
        flags=flags,
        sample_rate=sample_rate,
        smeter_dbm=smeter_dbm,
        seq=seq,
        pcm_le=payload,
    )


def compute_pcm_roughness(samples: np.ndarray) -> tuple[float, float]:
    """Return (std, diff_to_std_ratio) for an int16 PCM array to detect endianness corruption.

    Correctly decoded audio has bounded std and low sample-to-sample roughness (diff/std),
    whereas byte-swapped PCM turns random low bytes into full-scale MSB jumps (std ~ 18000,
    high diff/std).
    """
    arr = np.asarray(samples, dtype=np.float64).ravel()
    if arr.size < 2:
        return 0.0, 0.0
    std = float(np.std(arr))
    mean_abs_diff = float(np.mean(np.abs(np.diff(arr))))
    ratio = mean_abs_diff / (std + 1e-9)
    return std, ratio


class _ImaAdpcmDecoder:
    """Defensive IMA-ADPCM decoder in case a KiwiSDR ignores SET compression=0."""

    _INDEX_TABLE = (
        -1, -1, -1, -1, 2, 4, 6, 8,
        -1, -1, -1, -1, 2, 4, 6, 8,
    )
    _STEP_TABLE = (
        7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
        19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
        50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
        130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
        337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
        876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
        2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
        5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
        15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
    )

    def __init__(self) -> None:
        self.index = 0
        self.predictor = 0

    def reset(self) -> None:
        self.index = 0
        self.predictor = 0

    def decode(self, data: bytes) -> bytes:
        out = np.empty(len(data) * 2, dtype="<i2")
        idx = self.index
        pred = self.predictor
        step_table = self._STEP_TABLE
        index_table = self._INDEX_TABLE
        pos = 0
        for byte in data:
            for nibble in (byte & 0x0F, (byte >> 4) & 0x0F):
                step = step_table[idx]
                diff = step >> 3
                if nibble & 1:
                    diff += step >> 2
                if nibble & 2:
                    diff += step >> 1
                if nibble & 4:
                    diff += step
                if nibble & 8:
                    pred -= diff
                else:
                    pred += diff
                if pred > 32767:
                    pred = 32767
                elif pred < -32768:
                    pred = -32768
                idx += index_table[nibble]
                if idx < 0:
                    idx = 0
                elif idx > 88:
                    idx = 88
                out[pos] = pred
                pos += 1
        self.index = idx
        self.predictor = pred
        return out.tobytes()


def normalize_mode(mode: str) -> str:
    """Normalize demodulation mode names to valid KiwiSDR mode identifiers."""
    m = (mode or "am").strip().lower()
    m = MODE_ALIASES.get(m, m)
    return m if m in VALID_KIWI_MODES else "am"


def sanitize_passband(mode: str, low_cut: Optional[int], high_cut: Optional[int]) -> tuple[int, int]:
    """Ensure valid passband cuts with low_cut < high_cut."""
    default_lo, default_hi = DEFAULT_PASSBANDS.get(mode, (-4000, 4000))
    lo = default_lo if low_cut is None else int(low_cut)
    hi = default_hi if high_cut is None else int(high_cut)
    if lo >= hi:
        lo, hi = default_lo, default_hi
    lo = max(-10000, min(10000, lo))
    hi = max(-10000, min(10000, hi))
    if lo >= hi:
        lo, hi = default_lo, default_hi
    return lo, hi


def _put_drop_oldest(queue: asyncio.Queue[Any], item: Any) -> None:
    """Non-blocking bounded enqueue: discards the oldest frame when consumer lags."""
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(item)
    except asyncio.QueueFull:
        pass


def parse_kiwi_msg(text: str) -> dict[str, str]:
    """Parse KiwiSDR `MSG key=val ...` line into a dictionary."""
    body = text[4:] if text.startswith("MSG ") else text
    parsed: dict[str, str] = {}
    for token in body.strip().split():
        if "=" not in token:
            continue
        k, v = token.split("=", 1)
        # Skip URL-unquoting huge config blobs that we do not need
        if k in ("load_cfg", "load_dxcfg", "load_dxcomm_cfg"):
            parsed[k] = v
        else:
            parsed[k] = unquote(v)
    return parsed


def build_kiwi_ws_urls(raw_url: str, ts: Optional[int] = None) -> tuple[str, str, str, str]:
    """Convert any KiwiSDR URL into `(normalized_http_url, origin, wf_ws_url, snd_ws_url)`.

    Both `W/F` and `SND` share the same integer timestamp `ts` so the KiwiSDR server pairs
    them onto a single receiver slot instead of consuming two slots.
    """
    url = (raw_url or "").strip()
    if not url:
        raise SdrDriverError("KiwiSDR URL is empty")
    if "://" not in url:
        url = f"http://{url}"
    parsed = urlparse(url)
    if not parsed.hostname:
        raise SdrDriverError(f"Invalid KiwiSDR URL: {raw_url!r}")

    scheme = parsed.scheme.lower()
    if scheme in ("http", "ws"):
        http_scheme = "http"
        ws_scheme = "ws"
    elif scheme in ("https", "wss"):
        http_scheme = "https"
        ws_scheme = "wss"
    else:
        raise SdrDriverError(f"Unsupported KiwiSDR URL scheme: {scheme!r}")

    netloc = parsed.netloc
    base_path = parsed.path.rstrip("/")
    if base_path.endswith("/kiwi"):
        base_path = base_path[:-5]

    stamp = int(time.time()) if ts is None else int(ts)
    normalized_http = f"{http_scheme}://{netloc}{base_path}"
    origin = f"{http_scheme}://{netloc}"
    wf_url = f"{ws_scheme}://{netloc}{base_path}/kiwi/{stamp}/W/F"
    snd_url = f"{ws_scheme}://{netloc}{base_path}/kiwi/{stamp}/SND"
    return normalized_http, origin, wf_url, snd_url


def compute_kiwi_start_bin(
    center_khz: float,
    zoom: int,
    bandwidth_hz: float,
    wf_fft_size: int = 1024,
    zoom_max: int = 14,
) -> int:
    """Compute KiwiSDR `SET zoom=<z> start=<start_bin>` in `wf_fft_size * 2**zoom_max` units.

    Empirically verified against live KiwiSDR (sa4bna.hopto.org:8073, DCF77 77.5 kHz &
    RWM 4996.0 kHz -> <100 Hz accuracy) and Web-888/KiwiProxy (il38.ddns.net:8073):
    both `SET zoom=Z start=S` and the returned `W/F` header `x_bin_server` use the fixed
    `max_bins = wf_fft_size << zoom_max` coordinate space (16,777,216 for 1024 bins, z_max=14).
    """
    z_max = max(0, int(zoom_max))
    z = max(0, min(z_max, int(zoom)))
    max_bins = wf_fft_size * (1 << z_max)
    window_bins = wf_fft_size * (1 << (z_max - z))
    max_start = max(0, max_bins - window_bins)
    if bandwidth_hz <= 0 or max_start == 0:
        return 0
    center_hz = float(center_khz) * 1000.0
    span_hz = bandwidth_hz / float(1 << z)
    start_hz = max(0.0, min(bandwidth_hz - span_hz, center_hz - span_hz / 2.0))
    start_bin = int(round((start_hz / bandwidth_hz) * float(max_bins)))
    return max(0, min(max_start, start_bin))


def kiwi_xbin_to_start_hz(
    x_bin_server: int,
    zoom: int,
    bandwidth_hz: float,
    wf_fft_size: int = 1024,
    zoom_max: int = 14,
) -> tuple[float, float]:
    """Convert KiwiSDR `W/F` binary header `(x_bin_server, zoom)` into `(start_hz, span_hz)`.

    `x_bin_server` is in `wf_fft_size << zoom_max` units across `bandwidth_hz`, and
    `span_hz = bandwidth_hz / (1 << zoom)`.
    """
    z_max = max(0, int(zoom_max))
    z = max(0, min(z_max, int(zoom)))
    span_hz = float(bandwidth_hz) / float(1 << z)
    max_bins = float(wf_fft_size * (1 << z_max))
    start_hz = (float(x_bin_server) / max_bins) * float(bandwidth_hz)
    max_start_hz = max(0.0, float(bandwidth_hz) - span_hz)
    start_hz = max(0.0, min(max_start_hz, start_hz))
    return start_hz, span_hz


# ---------------------------------------------------------------------------
# Base Driver Interface
# ---------------------------------------------------------------------------


class BaseSdrDriver(ABC):
    """Abstract base class for live and simulated SDR streaming drivers."""

    driver_name: str = "base"
    is_simulated: bool = False

    def __init__(self) -> None:
        self.receiver_info = ReceiverInfo()
        self.url: str = ""
        self._wf_queue: asyncio.Queue[WaterfallFrame] = asyncio.Queue(maxsize=16)
        self._audio_queue: asyncio.Queue[AudioFrame] = asyncio.Queue(maxsize=32)
        self._event_queue: asyncio.Queue[StreamEvent] = asyncio.Queue(maxsize=64)
        self._tasks: list[asyncio.Task[Any]] = []
        self._connected: bool = False
        self._closed: bool = False
        self._close_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._connected and not self._closed

    @property
    def active_tasks(self) -> list[asyncio.Task[Any]]:
        return [t for t in self._tasks if not t.done()]

    def _emit_waterfall(self, frame: WaterfallFrame) -> None:
        if self._closed:
            return
        _put_drop_oldest(self._wf_queue, frame)
        _put_drop_oldest(self._event_queue, frame)

    def _emit_audio(self, frame: AudioFrame) -> None:
        if self._closed:
            return
        _put_drop_oldest(self._audio_queue, frame)
        _put_drop_oldest(self._event_queue, frame)

    def _emit_closed(self, error: Optional[str] = None) -> None:
        _put_drop_oldest(self._event_queue, DriverClosedEvent(error=error))

    async def read_waterfall(self, timeout: float = 5.0) -> Optional[WaterfallFrame]:
        """Wait for the next calibrated waterfall frame (or None on timeout)."""
        try:
            return await asyncio.wait_for(self._wf_queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

    async def read_audio(self, timeout: float = 5.0) -> Optional[AudioFrame]:
        """Wait for the next little-endian PCM audio frame (or None on timeout)."""
        try:
            return await asyncio.wait_for(self._audio_queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None

    async def iter_events(self) -> AsyncIterator[StreamEvent]:
        """Yield WaterfallFrame / AudioFrame events until DriverClosedEvent."""
        while True:
            ev = await self._event_queue.get()
            yield ev
            if isinstance(ev, DriverClosedEvent):
                return

    @abstractmethod
    async def connect(
        self,
        url: str = "",
        freq_khz: float = 10000.0,
        mode: str = "am",
        low_cut: int = -4000,
        high_cut: int = 4000,
        zoom: int = 0,
        start_bin: int = 0,
        password: str = "",
        speed: int = 2,
    ) -> ReceiverInfo:
        """Connect to the SDR source and start streaming tasks."""

    @abstractmethod
    async def set_tune(
        self,
        freq_khz: float,
        mode: str = "am",
        low_cut: int = -4000,
        high_cut: int = 4000,
    ) -> None:
        """Retune center frequency / demod mode / passband without reconnecting."""

    @abstractmethod
    async def set_waterfall(
        self,
        zoom: int,
        center_khz: Optional[float] = None,
        speed: int = 2,
        start_bin: Optional[int] = None,
    ) -> None:
        """Adjust waterfall zoom, span offset, and frame speed without reconnecting."""

    @abstractmethod
    async def set_agc(
        self,
        enabled: bool = True,
        hang: int = 0,
        thresh: int = -100,
        man_gain: int = 50,
        slope: int = 6,
        decay: int = 1000,
    ) -> None:
        """Configure AGC / manual gain parameters."""

    @abstractmethod
    async def close(self) -> None:
        """Cancel all background tasks and close all underlying sockets cleanly."""


# ---------------------------------------------------------------------------
# Driver 1: Live KiwiSDR Driver (W/F + SND Dual WebSocket)
# ---------------------------------------------------------------------------


class KiwiSdrDriver(BaseSdrDriver):
    """Live KiwiSDR WebSocket bridge supporting dual `W/F` + `SND` binary streams."""

    driver_name = "kiwi"
    is_simulated = False

    KEEPALIVE_INTERVAL_S = 4.0
    CONNECT_TIMEOUT_S = 10.0
    HANDSHAKE_TIMEOUT_S = 7.0

    def __init__(self) -> None:
        super().__init__()
        self._wf_ws: Any = None
        self._snd_ws: Any = None
        self._wf_send_lock = asyncio.Lock()
        self._snd_send_lock = asyncio.Lock()
        self._adpcm = _ImaAdpcmDecoder()

        # Current control state (all `_freq_khz` values are displayed RF kHz)
        self._freq_khz: float = 10000.0
        self._initial_freq_khz: float = 10000.0
        self._freq_offset_khz: float = 0.0
        self._baseband_center_hz: float = 15_000_000.0
        self._mode: str = "am"
        self._low_cut: int = -4000
        self._high_cut: int = 4000
        self._zoom: int = 0
        self._zoom_cap: Optional[int] = None
        self._start_bin: int = 0
        self._speed: int = 2
        self._audio_rate_acked: int = 12000
        self._audio_init_acked: bool = False

        # Handshake synchronization
        self._wf_ready = asyncio.Event()
        self._snd_ready = asyncio.Event()
        self._handshake_error: Optional[str] = None
        self._redirect_url: Optional[str] = None

    async def _send_wf(self, cmd: str) -> None:
        ws = self._wf_ws
        if ws is None or self._closed:
            return
        async with self._wf_send_lock:
            if self._wf_ws is not None and not self._closed:
                await self._wf_ws.send(cmd)

    async def _send_snd(self, cmd: str) -> None:
        ws = self._snd_ws
        if ws is None or self._closed:
            return
        async with self._snd_send_lock:
            if self._snd_ws is not None and not self._closed:
                await self._snd_ws.send(cmd)

    async def _open_ws(self, ws_url: str, origin: str) -> Any:
        """Open a KiwiSDR WebSocket compatible across websockets v12-v15+.

        Handles both TLS-fronted (`http://` -> `https://`) and proxy-port
        (`*.proxy.kiwisdr.com` -> `http://host:8073/...`) HTTP 301/302 redirects
        reported by `websockets` as `InvalidURI` by rewriting `http(s)://` -> `ws(s)://`.
        """
        kwargs: dict[str, Any] = {
            "open_timeout": self.CONNECT_TIMEOUT_S,
            "close_timeout": 2.0,
            "ping_interval": None,
            "max_size": 2 * 1024 * 1024,
        }

        async def _dial(target: str, orig: str) -> Any:
            hdrs = {"Origin": orig, "User-Agent": "RedeemedIntelligence/0.1"}
            try:
                return await websockets.connect(target, additional_headers=hdrs, **kwargs)
            except TypeError:
                return await websockets.connect(target, extra_headers=hdrs, **kwargs)

        try:
            return await _dial(ws_url, origin)
        except Exception as exc:
            err_str = str(exc)
            m = re.search(r"(https?://[^\s'\"]+)", err_str)
            if m and ("scheme isn't ws" in err_str or "isn't a valid URI" in err_str):
                redir_http = m.group(1)
                parsed_r = urlparse(redir_http)
                if parsed_r.scheme == "https":
                    redir_ws = "wss://" + redir_http[len("https://") :]
                    redir_origin = f"https://{parsed_r.netloc}"
                else:
                    redir_ws = "ws://" + redir_http[len("http://") :]
                    redir_origin = f"http://{parsed_r.netloc}"
                return await _dial(redir_ws, redir_origin)
            raise

    async def connect(
        self,
        url: str = "",
        freq_khz: float = 10000.0,
        mode: str = "am",
        low_cut: int = -4000,
        high_cut: int = 4000,
        zoom: int = 0,
        start_bin: int = 0,
        password: str = "",
        speed: int = 2,
    ) -> ReceiverInfo:
        """Connect to a live KiwiSDR (follows at most 1 server redirect)."""
        target_url = url
        for attempt in range(2):
            try:
                return await self._connect_once(
                    url=target_url,
                    freq_khz=freq_khz,
                    mode=mode,
                    low_cut=low_cut,
                    high_cut=high_cut,
                    zoom=zoom,
                    start_bin=start_bin,
                    password=password,
                    speed=speed,
                )
            except _KiwiRedirectSignal as redir:
                if attempt == 0 and redir.target_url:
                    logger.info("KiwiSDR redirected %s -> %s", target_url, redir.target_url)
                    target_url = redir.target_url
                    self._reset_for_reconnect()
                    continue
                raise SdrDriverError(f"KiwiSDR redirect failed: {redir.target_url}") from redir
        raise SdrDriverError("KiwiSDR connection failed after redirect")

    def _reset_for_reconnect(self) -> None:
        self._closed = False
        self._connected = False
        self._wf_ready.clear()
        self._snd_ready.clear()
        self._handshake_error = None
        self._redirect_url = None
        self._freq_offset_khz = 0.0
        self._baseband_center_hz = 15_000_000.0
        self._zoom_cap = None
        self._audio_init_acked = False
        self._adpcm.reset()

    async def _connect_once(
        self,
        url: str,
        freq_khz: float,
        mode: str,
        low_cut: int,
        high_cut: int,
        zoom: int,
        start_bin: int,
        password: str,
        speed: int,
    ) -> ReceiverInfo:
        normalized_http, origin, wf_url, snd_url = build_kiwi_ws_urls(url)
        self.url = normalized_http

        norm_mode = normalize_mode(mode)
        lo, hi = sanitize_passband(norm_mode, low_cut, high_cut)
        self._freq_khz = max(0.0, float(freq_khz))
        self._initial_freq_khz = self._freq_khz
        self._freq_offset_khz = 0.0
        self._baseband_center_hz = 15_000_000.0
        self._mode = norm_mode
        self._low_cut = lo
        self._high_cut = hi
        self._zoom = max(0, min(14, int(zoom)))
        self._start_bin = max(0, int(start_bin))
        self._speed = max(1, min(4, int(speed)))
        self._audio_rate_acked = 12000
        self._audio_init_acked = False
        pw = password.strip() if password and password.strip() else "#"

        # Open W/F and SND sockets concurrently; guarantee zero leaked sockets if either fails
        wf_task = asyncio.create_task(self._open_ws(wf_url, origin))
        snd_task = asyncio.create_task(self._open_ws(snd_url, origin))
        results = await asyncio.gather(wf_task, snd_task, return_exceptions=True)

        wf_res, snd_res = results
        if isinstance(wf_res, Exception) or isinstance(snd_res, Exception):
            # Close whichever socket succeeded
            for ws in (wf_res, snd_res):
                if not isinstance(ws, Exception) and ws is not None:
                    try:
                        await asyncio.wait_for(ws.close(), timeout=2.0)
                    except Exception:
                        pass
            err = wf_res if isinstance(wf_res, Exception) else snd_res
            raise SdrDriverError(f"Failed to connect to KiwiSDR at {normalized_http}: {err}") from err

        self._wf_ws = wf_res
        self._snd_ws = snd_res

        try:
            # 1) Waterfall handshake
            wf_cmds = [
                f"SET auth t=kiwi p={pw}",
                f"SET zoom={self._zoom} start={self._start_bin}",
                "SET maxdb=0 mindb=-100",
                f"SET wf_speed={self._speed}",
                "SET wf_comp=0",
                "SET ident_user=RedeemedIntel",
                "SET keepalive",
            ]
            for cmd in wf_cmds:
                await self._send_wf(cmd)

            # 2) Sound handshake
            snd_cmds = [
                f"SET auth t=kiwi p={pw}",
                "SET AR OK in=12000 out=44100",
                f"SET mod={self._mode} low_cut={self._low_cut} high_cut={self._high_cut} freq={self._freq_khz:.2f}",
                "SET compression=0",
                "SET agc=1 hang=0 thresh=-100 slope=6 decay=1000 manGain=50",
                "SET squelch=0 max=0",
                "SET genattn=0",
                "SET gen=0",
                "SET ident_user=RedeemedIntel",
                "SET keepalive",
            ]
            for cmd in snd_cmds:
                await self._send_snd(cmd)

            # Start background reader + keepalive tasks
            self._tasks = [
                asyncio.create_task(self._wf_reader_loop(), name="kiwi-wf-reader"),
                asyncio.create_task(self._snd_reader_loop(), name="kiwi-snd-reader"),
                asyncio.create_task(self._keepalive_loop(), name="kiwi-keepalive"),
            ]

            # Wait until both sockets confirm handshake metadata/frames (or reject via badp/too_busy/redirect)
            try:
                await asyncio.wait_for(
                    asyncio.gather(self._wf_ready.wait(), self._snd_ready.wait()),
                    timeout=self.HANDSHAKE_TIMEOUT_S,
                )
            except asyncio.TimeoutError as exc:
                if self._redirect_url:
                    redir = self._redirect_url
                    await self.close()
                    raise _KiwiRedirectSignal(redir) from exc
                if self._handshake_error:
                    msg = self._handshake_error
                    await self.close()
                    raise SdrDriverError(msg) from exc
                # If at least one socket became ready and no error occurred, check status
                await self.close()
                raise SdrDriverError(
                    f"KiwiSDR handshake timed out on {normalized_http} "
                    f"(wf_ready={self._wf_ready.is_set()}, snd_ready={self._snd_ready.is_set()})"
                ) from exc

            if self._redirect_url:
                redir = self._redirect_url
                await self.close()
                raise _KiwiRedirectSignal(redir)

            if self._handshake_error:
                msg = self._handshake_error
                await self.close()
                raise SdrDriverError(msg)

            # Re-apply requested RF tune once server `freq_offset` and `bandwidth` are known
            # (essential for downconverted 50 MHz / 110-142 MHz KiwiSDRs & 62 MHz Web-888s)
            if self._freq_offset_khz != 0.0 or self._initial_freq_khz > 30000.0:
                await self.set_tune(
                    freq_khz=self._initial_freq_khz,
                    mode=self._mode,
                    low_cut=self._low_cut,
                    high_cut=self._high_cut,
                )

            # If caller zoomed in at connect with start_bin==0, center around freq_khz cleanly
            if self._zoom > 0 and start_bin == 0:
                await self.set_waterfall(
                    zoom=self._zoom,
                    center_khz=self._freq_khz,
                    speed=self._speed,
                )

            self._connected = True
            return self.receiver_info
        except _KiwiRedirectSignal:
            raise
        except SdrDriverError:
            raise
        except Exception as exc:
            await self.close()
            raise SdrDriverError(f"KiwiSDR handshake failed on {normalized_http}: {exc}") from exc

    def _apply_msg_params(self, params: dict[str, str], source: str) -> Optional[str]:
        """Apply KiwiSDR MSG key/value pairs; returns fatal error string if rejected."""
        if "redirect" in params and params["redirect"]:
            self._redirect_url = params["redirect"]
            self._wf_ready.set()
            self._snd_ready.set()
            return None

        if "badp" in params and params["badp"] not in ("0", ""):
            return f"KiwiSDR authentication rejected (badp={params['badp']})"

        if "too_busy" in params and params["too_busy"] != "":
            val = params["too_busy"]
            if val == "0":
                return (
                    "Remote KiwiSDR restricts external API clients (too_busy=0) — "
                    "try a Web-888 or open-API SDR"
                )
            return f"KiwiSDR external API / receiver channels busy (too_busy={val})"

        if "down" in params and params["down"] not in ("0", ""):
            return "KiwiSDR receiver is currently offline (down=1)"

        if "inactivity_timeout" in params and params["inactivity_timeout"] not in ("0", ""):
            return "KiwiSDR disconnected due to inactivity timeout"

        if "freq_offset" in params:
            try:
                fo_khz = float(params["freq_offset"])
                self._freq_offset_khz = fo_khz
                fo_hz = fo_khz * 1000.0
                self.receiver_info.freq_offset_hz = fo_hz
                self.receiver_info.center_freq_hz = self._baseband_center_hz + fo_hz
                self.receiver_info.freq_min_hz = max(0.0, fo_hz)
                self.receiver_info.freq_max_hz = fo_hz + self.receiver_info.bandwidth_hz
            except ValueError:
                pass

        if "center_freq" in params:
            try:
                self._baseband_center_hz = float(params["center_freq"])
                self.receiver_info.center_freq_hz = (
                    self._baseband_center_hz + self.receiver_info.freq_offset_hz
                )
            except ValueError:
                pass

        if "bandwidth" in params:
            try:
                bw = float(params["bandwidth"])
                if bw > 0:
                    self.receiver_info.bandwidth_hz = bw
                    self.receiver_info.freq_min_hz = max(0.0, self.receiver_info.freq_offset_hz)
                    self.receiver_info.freq_max_hz = self.receiver_info.freq_offset_hz + bw
            except ValueError:
                pass

        if "wf_fft_size" in params:
            try:
                n = int(float(params["wf_fft_size"]))
                if 64 <= n <= 16384:
                    self.receiver_info.wf_fft_size = n
            except ValueError:
                pass

        if "wf_cal" in params:
            try:
                self.receiver_info.wf_cal = float(params["wf_cal"])
            except ValueError:
                pass

        if "zoom_max" in params:
            try:
                zm = int(float(params["zoom_max"]))
                if 0 <= zm <= 20:
                    self.receiver_info.zoom_max = zm
            except ValueError:
                pass

        if "zoom_cap" in params:
            try:
                zc = int(float(params["zoom_cap"]))
                if 0 <= zc <= 20:
                    self._zoom_cap = zc
            except ValueError:
                pass

        # Audio sample rate negotiation (12000 Hz standard, or 20250 Hz on 3-ch KiwiSDRs).
        # Snap clock-calibrated `sample_rate` (e.g. 11998.9 Hz) to nominal rate to avoid
        # spurious re-ACKs while still catching genuine 20250 Hz 3-channel KiwiSDRs.
        if "audio_rate" in params:
            try:
                rate = int(round(float(params["audio_rate"])))
                if 4000 <= rate <= 48000:
                    self.receiver_info.audio_rate = rate
            except ValueError:
                pass
        elif "sample_rate" in params:
            try:
                sr_val = float(params["sample_rate"])
                if 4000.0 <= sr_val <= 48000.0:
                    if abs(sr_val - 12000.0) <= 100.0:
                        self.receiver_info.audio_rate = 12000
                    elif abs(sr_val - 20250.0) <= 150.0:
                        self.receiver_info.audio_rate = 20250
                    else:
                        self.receiver_info.audio_rate = int(round(sr_val))
            except ValueError:
                pass

        if source == "wf" and any(k in params for k in ("wf_cal", "wf_setup")):
            self._wf_ready.set()

        if source == "snd" and any(
            k in params for k in ("audio_rate", "sample_rate", "audio_init", "rx_chans", "version_maj")
        ):
            self._snd_ready.set()

        return None

    async def _wf_reader_loop(self) -> None:
        ws = self._wf_ws
        try:
            async for raw in ws:
                if self._closed:
                    break
                if isinstance(raw, str):
                    if raw.startswith("MSG "):
                        await self._handle_wf_msg(raw)
                        if self._handshake_error or self._redirect_url:
                            return
                    continue

                if len(raw) >= 4 and raw[:4] == b"MSG ":
                    text = raw.decode("utf-8", errors="replace")
                    await self._handle_wf_msg(text)
                    if self._handshake_error or self._redirect_url:
                        return
                    continue

                # Match both classic KiwiSDR `b"W/F "` and Web-888/KiwiProxy `b"W/F\x00"`
                if len(raw) >= 16 and raw[:3] == b"W/F":
                    self._wf_ready.set()
                    x_bin_server, flags_zoom, seq = struct.unpack("<III", raw[4:16])
                    zoom = flags_zoom & 0x0F
                    flags = (flags_zoom >> 16) & 0xFF
                    raw_bins = np.frombuffer(raw, dtype=np.uint8, offset=16)
                    if raw_bins.size == 0:
                        continue

                    # Empirically verified KiwiSDR uncompressed waterfall calibration:
                    # dBm = -(255 - byte) + wf_cal == (byte - 255.0) + wf_cal
                    wf_cal = self.receiver_info.wf_cal
                    bins_dbm = (raw_bins.astype("<f4") - np.float32(255.0)) + np.float32(wf_cal)

                    baseband_start_hz, span_hz = kiwi_xbin_to_start_hz(
                        x_bin_server=x_bin_server,
                        zoom=zoom,
                        bandwidth_hz=self.receiver_info.bandwidth_hz,
                        wf_fft_size=self.receiver_info.wf_fft_size,
                        zoom_max=self.receiver_info.zoom_max,
                    )
                    start_hz = baseband_start_hz + self.receiver_info.freq_offset_hz

                    self._emit_waterfall(
                        WaterfallFrame(
                            flags=flags,
                            zoom=zoom,
                            start_hz=start_hz,
                            span_hz=span_hz,
                            wf_cal=wf_cal,
                            bins_dbm=bins_dbm,
                            seq=seq,
                        )
                    )
            # Graceful EOF (e.g. server Close 1000/1005 on time-limit or API-policy kick) ends `async for` without raising
            if not self._closed:
                self._connected = False
                code = getattr(ws, "close_code", None)
                reason = getattr(ws, "close_reason", "") or ""
                logger.info("KiwiSDR W/F stream EOF (code=%s, reason=%r)", code, reason)
                msg = f"Remote SDR W/F stream closed by server (code={code})"
                self._handshake_error = self._handshake_error or msg
                self._wf_ready.set()
                self._emit_closed(error=msg)
        except asyncio.CancelledError:
            raise
        except ConnectionClosed as exc:
            if not self._closed:
                self._connected = False
                msg = f"KiwiSDR W/F stream closed: {exc}"
                self._handshake_error = self._handshake_error or msg
                self._wf_ready.set()
                self._emit_closed(error=msg)
        except Exception as exc:
            if not self._closed:
                self._connected = False
                logger.warning("KiwiSDR W/F reader error: %s", exc)
                msg = f"KiwiSDR W/F error: {exc}"
                self._handshake_error = self._handshake_error or msg
                self._wf_ready.set()
                self._emit_closed(error=msg)

    async def _snd_reader_loop(self) -> None:
        ws = self._snd_ws
        try:
            async for raw in ws:
                if self._closed:
                    break
                if isinstance(raw, str):
                    if raw.startswith("MSG "):
                        await self._handle_snd_msg(raw)
                        if self._handshake_error or self._redirect_url:
                            return
                    continue

                if len(raw) >= 4 and raw[:4] == b"MSG ":
                    text = raw.decode("utf-8", errors="replace")
                    await self._handle_snd_msg(text)
                    if self._handshake_error or self._redirect_url:
                        return
                    continue

                if len(raw) >= 10 and raw[:3] == b"SND":
                    self._snd_ready.set()
                    flags = raw[3]
                    seq = struct.unpack("<I", raw[4:8])[0]
                    smeter_raw = struct.unpack(">H", raw[8:10])[0]
                    smeter_dbm = 0.1 * smeter_raw - 127.0
                    payload = raw[10:]
                    if not payload:
                        continue

                    if flags & SND_FLAG_RESTART:
                        self._adpcm.reset()

                    # IQ / stereo modes include a 10-byte GPS timestamp header before I/Q samples
                    is_iq = self._mode == "iq"
                    if is_iq and len(payload) > 10:
                        payload = payload[10:]

                    if flags & SND_FLAG_COMPRESSED:
                        pcm_le = self._adpcm.decode(payload)
                        out_flags = flags & ~SND_FLAG_COMPRESSED
                    else:
                        if len(payload) & 1:
                            payload = payload[:-1]
                        if not payload:
                            continue
                        if flags & SND_FLAG_LITTLE_ENDIAN:
                            samples = np.frombuffer(payload, dtype="<i2")
                        else:
                            # Empirically verified: KiwiSDR uncompressed SND PCM is big-endian >i2
                            samples = np.frombuffer(payload, dtype=">i2").astype("<i2")

                        if (is_iq or (flags & SND_FLAG_STEREO)) and samples.size >= 2:
                            # Extract mono I/L channel for Web Audio mono playback
                            samples = np.ascontiguousarray(samples[0::2], dtype="<i2")

                        pcm_le = samples.tobytes()
                        out_flags = flags

                    self._emit_audio(
                        AudioFrame(
                            flags=out_flags,
                            sample_rate=self.receiver_info.audio_rate,
                            smeter_dbm=smeter_dbm,
                            seq=seq,
                            pcm_le=pcm_le,
                        )
                    )
            # Graceful EOF (e.g. server Close 1000/1005 on time-limit or API-policy kick) ends `async for` without raising
            if not self._closed:
                self._connected = False
                code = getattr(ws, "close_code", None)
                reason = getattr(ws, "close_reason", "") or ""
                logger.info("KiwiSDR SND stream EOF (code=%s, reason=%r)", code, reason)
                msg = f"Remote SDR SND stream closed by server (code={code})"
                self._handshake_error = self._handshake_error or msg
                self._snd_ready.set()
                self._emit_closed(error=msg)
        except asyncio.CancelledError:
            raise
        except ConnectionClosed as exc:
            if not self._closed:
                self._connected = False
                msg = f"KiwiSDR SND stream closed: {exc}"
                self._handshake_error = self._handshake_error or msg
                self._snd_ready.set()
                self._emit_closed(error=msg)
        except Exception as exc:
            if not self._closed:
                self._connected = False
                logger.warning("KiwiSDR SND reader error: %s", exc)
                msg = f"KiwiSDR SND error: {exc}"
                self._handshake_error = self._handshake_error or msg
                self._snd_ready.set()
                self._emit_closed(error=msg)

    async def _handle_wf_msg(self, text: str) -> None:
        params = parse_kiwi_msg(text)
        err = self._apply_msg_params(params, "wf")
        if err:
            self._connected = False
            self._handshake_error = err
            self._wf_ready.set()
            self._snd_ready.set()
            self._emit_closed(error=err)
            return
        # Web-888 / KiwiProxy servers require waterfall SET commands after `MSG wf_setup`
        if "wf_setup" in text.split():
            self._wf_ready.set()
            try:
                await self._send_wf(f"SET zoom={self._zoom} start={self._start_bin}")
                await self._send_wf("SET maxdb=0 mindb=-100")
                await self._send_wf(f"SET wf_speed={self._speed}")
                await self._send_wf("SET wf_comp=0")
            except Exception:
                pass

    async def _handle_snd_msg(self, text: str) -> None:
        params = parse_kiwi_msg(text)
        err = self._apply_msg_params(params, "snd")
        if err:
            self._connected = False
            self._handshake_error = err
            self._wf_ready.set()
            self._snd_ready.set()
            self._emit_closed(error=err)
            return
        # Official kiwiclient handshake: acknowledge `SET AR OK` once `audio_init` arrives
        # (and whenever a non-12000 rate like 20250 Hz 3-ch mode is reported).
        if ("audio_init" in params and not self._audio_init_acked) or (
            self.receiver_info.audio_rate != self._audio_rate_acked
        ):
            self._audio_init_acked = True
            self._audio_rate_acked = self.receiver_info.audio_rate
            try:
                await self._send_snd(f"SET AR OK in={self._audio_rate_acked} out=44100")
            except Exception:
                pass

    async def _keepalive_loop(self) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(self.KEEPALIVE_INTERVAL_S)
                if self._closed:
                    break
                await self._send_wf("SET keepalive")
                await self._send_snd("SET keepalive")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._closed:
                self._connected = False
                logger.debug("KiwiSDR keepalive stopped: %s", exc)
                self._emit_closed(error=f"Remote SDR keepalive failed: {exc}")

    async def set_tune(
        self,
        freq_khz: float,
        mode: str = "am",
        low_cut: int = -4000,
        high_cut: int = 4000,
    ) -> None:
        norm_mode = normalize_mode(mode)
        lo, hi = sanitize_passband(norm_mode, low_cut, high_cut)
        # Empirically verified on downconverted KiwiSDR (g8ure.ddns.net:8076, freq_offset=45066.565 kHz):
        # KiwiSDR `SET mod=... freq=` takes BASEBAND kHz (`rf_khz - freq_offset_khz`) in [0, bandwidth_khz].
        # Supports 30/32 MHz KiwiSDR, 61.44/62 MHz Web-888, and downconverted 50/110-142 MHz nodes with no 30 MHz cap!
        bw_khz = max(1000.0, self.receiver_info.bandwidth_hz / 1000.0)
        baseband_khz = max(0.0, min(bw_khz, float(freq_khz) - self._freq_offset_khz))

        self._freq_khz = baseband_khz + self._freq_offset_khz
        self._mode = norm_mode
        self._low_cut = lo
        self._high_cut = hi

        cmd = f"SET mod={norm_mode} low_cut={lo} high_cut={hi} freq={baseband_khz:.3f}"
        await self._send_snd(cmd)

    async def set_waterfall(
        self,
        zoom: int,
        center_khz: Optional[float] = None,
        speed: int = 2,
        start_bin: Optional[int] = None,
    ) -> None:
        max_allowed_zoom = (
            min(self.receiver_info.zoom_max, self._zoom_cap)
            if self._zoom_cap is not None
            else self.receiver_info.zoom_max
        )
        z = max(0, min(max_allowed_zoom, int(zoom)))
        spd = max(1, min(4, int(speed)))

        if start_bin is not None:
            z_max = self.receiver_info.zoom_max
            max_bins = self.receiver_info.wf_fft_size * (1 << z_max)
            window_bins = self.receiver_info.wf_fft_size * (1 << (z_max - z))
            max_start = max(0, max_bins - window_bins)
            s_bin = max(0, min(max_start, int(start_bin)))
        else:
            target_rf_khz = self._freq_khz if center_khz is None else float(center_khz)
            baseband_center_khz = target_rf_khz - self._freq_offset_khz
            s_bin = compute_kiwi_start_bin(
                center_khz=baseband_center_khz,
                zoom=z,
                bandwidth_hz=self.receiver_info.bandwidth_hz,
                wf_fft_size=self.receiver_info.wf_fft_size,
                zoom_max=self.receiver_info.zoom_max,
            )

        self._zoom = z
        self._start_bin = s_bin
        self._speed = spd

        await self._send_wf(f"SET zoom={z} start={s_bin}")
        await self._send_wf(f"SET wf_speed={spd}")

    async def set_agc(
        self,
        enabled: bool = True,
        hang: int = 0,
        thresh: int = -100,
        man_gain: int = 50,
        slope: int = 6,
        decay: int = 1000,
    ) -> None:
        cmd = (
            f"SET agc={1 if enabled else 0} "
            f"hang={int(hang)} "
            f"thresh={int(thresh)} "
            f"slope={int(slope)} "
            f"decay={int(decay)} "
            f"manGain={int(man_gain)}"
        )
        await self._send_snd(cmd)

    async def close(self) -> None:
        async with self._close_lock:
            if self._closed and not self._tasks and self._wf_ws is None and self._snd_ws is None:
                return
            self._closed = True
            self._connected = False

            tasks = list(self._tasks)
            self._tasks.clear()
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

            wf_ws, self._wf_ws = self._wf_ws, None
            snd_ws, self._snd_ws = self._snd_ws, None
            for ws in (wf_ws, snd_ws):
                if ws is not None:
                    try:
                        await asyncio.wait_for(ws.close(), timeout=2.0)
                    except Exception:
                        pass

            self._emit_closed(error=None)


class _KiwiRedirectSignal(Exception):
    def __init__(self, target_url: str) -> None:
        super().__init__(target_url)
        self.target_url = target_url


# ---------------------------------------------------------------------------
# Driver 2: Explicit Simulated Full-Spectrum RF & Audio Generator (3 Hz - 300 GHz)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _SyntheticSignal:
    freq_hz: float
    strength_db: float  # dB above noise floor
    bw_hz: float
    kind: str  # "am", "cw", "ssb", "nbfm", "wideband", "buzzer"
    tone_hz: float = 1000.0


# Iconic HF / VLF reference carriers placed at exact real-world frequencies
_HF_REFERENCE_SIGNALS: tuple[_SyntheticSignal, ...] = (
    _SyntheticSignal(24_000.0, 28.0, 400.0, "cw", 650.0),           # NAA VLF
    _SyntheticSignal(60_000.0, 30.0, 200.0, "am", 500.0),           # WWVB
    _SyntheticSignal(518_000.0, 24.0, 500.0, "cw", 800.0),          # NAVTEX
    _SyntheticSignal(1_000_000.0, 34.0, 9000.0, "am", 880.0),       # MW Broadcast
    _SyntheticSignal(3_573_000.0, 25.0, 2800.0, "wideband", 1200.0),# 80m FT8
    _SyntheticSignal(4_625_000.0, 36.0, 3200.0, "buzzer", 140.0),   # UVB-76 Buzzer
    _SyntheticSignal(5_000_000.0, 40.0, 6000.0, "am", 1000.0),      # WWV 5 MHz
    _SyntheticSignal(5_505_000.0, 27.0, 2700.0, "ssb", 750.0),      # Shannon VOLMET
    _SyntheticSignal(7_074_000.0, 31.0, 3000.0, "wideband", 1100.0),# 40m FT8
    _SyntheticSignal(7_150_000.0, 32.0, 2800.0, "ssb", 620.0),      # 40m SSB
    _SyntheticSignal(7_850_000.0, 35.0, 4500.0, "am", 1000.0),      # CHU Time
    _SyntheticSignal(8_992_000.0, 29.0, 2800.0, "ssb", 900.0),      # HFGCS
    _SyntheticSignal(10_000_000.0, 44.0, 6000.0, "am", 1000.0),     # WWV 10 MHz
    _SyntheticSignal(11_175_000.0, 31.0, 2800.0, "ssb", 820.0),     # HFGCS
    _SyntheticSignal(14_074_000.0, 33.0, 3000.0, "wideband", 1300.0),# 20m FT8
    _SyntheticSignal(14_230_000.0, 28.0, 2700.0, "ssb", 1200.0),    # 20m SSTV
    _SyntheticSignal(15_000_000.0, 42.0, 6000.0, "am", 1000.0),     # WWV 15 MHz
    _SyntheticSignal(20_000_000.0, 34.0, 5000.0, "am", 1000.0),     # WWV 20 MHz
    _SyntheticSignal(20_100_000.0, 33.0, 1_800_000.0, "jupiter", 620.0),  # Jupiter Radio JOVE Io-DAM (20.1 MHz)
    _SyntheticSignal(27_185_000.0, 26.0, 8000.0, "am", 700.0),      # CB Ch 19
)

# VHF-Low / Radio Astronomy / 6-Meter reference signals (30 - 62 MHz)
_VHF_LOW_REFERENCE_SIGNALS: tuple[_SyntheticSignal, ...] = (
    _SyntheticSignal(37_875_000.0, 20.0, 750_000.0, "wideband", 550.0),   # ITU Radio Astronomy Protected Band
    _SyntheticSignal(39_800_000.0, 31.0, 1_400_000.0, "jupiter", 740.0),  # Jupiter Upper Cyclotron Cutoff (39.5-40.0 MHz)
    _SyntheticSignal(50_050_000.0, 29.0, 600.0, "cw", 680.0),             # 6m Propagation Beacon
    _SyntheticSignal(50_110_000.0, 34.0, 2800.0, "ssb", 760.0),           # 6m International DX Calling (USB)
    _SyntheticSignal(50_313_000.0, 35.0, 3000.0, "wideband", 1250.0),     # 6m FT8 Digital Cluster
    _SyntheticSignal(52_525_000.0, 32.0, 12000.0, "nbfm", 900.0),         # 6m FM Simplex
)


class SimulatedSignalDriver(BaseSdrDriver):
    """Explicit full-spectrum (3 Hz - 300 GHz) synthetic RF + audio test generator."""

    driver_name = "simulated"
    is_simulated = True

    MIN_FREQ_HZ = 3.0
    MAX_FREQ_HZ = 300_000_000_000.0
    NOISE_FLOOR_DBM = -112.0
    AUDIO_RATE = 12000
    AUDIO_SAMPLES_PER_FRAME = 1024

    def __init__(self) -> None:
        super().__init__()
        self._rng = np.random.default_rng(42)
        self._freq_hz: float = 10_000_000.0
        self._mode: str = "am"
        self._low_cut: int = -4000
        self._high_cut: int = 4000
        self._zoom: int = 0
        self._speed: int = 2
        self._center_hz: float = 15_000_000.0
        self._base_start_hz: float = 0.0
        self._base_bandwidth_hz: float = 30_000_000.0
        self._view_start_hz: float = 0.0
        self._view_span_hz: float = 30_000_000.0
        self._agc_enabled: bool = True
        self._man_gain: int = 50
        self._phase: float = 0.0
        self._lpf_state: float = 0.0
        self._wf_seq: int = 0
        self._audio_seq: int = 0
        self._last_smeter_dbm: float = -105.0
        self._t0: float = time.monotonic()

    def _configure_band_window(self, freq_hz: float) -> None:
        """Select a realistic SDR baseband window covering any frequency from 3 Hz to 300 GHz."""
        f = max(self.MIN_FREQ_HZ, min(self.MAX_FREQ_HZ, float(freq_hz)))
        if f <= 30_000_000.0:
            self._base_start_hz = 0.0
            self._base_bandwidth_hz = 30_000_000.0
        elif f <= 62_000_000.0:
            # VHF-Low / Jupiter Cutoff (40 MHz) & 6-Meter (50-54 MHz) wideband window
            self._base_start_hz = 30_000_000.0
            self._base_bandwidth_hz = 32_000_000.0
        elif f <= 300_000_000.0:
            bw = 20_000_000.0
            self._base_start_hz = max(0.0, math.floor((f - bw / 2.0) / 1_000_000.0) * 1_000_000.0)
            self._base_bandwidth_hz = bw
        elif f <= 3_000_000_000.0:
            bw = 40_000_000.0
            self._base_start_hz = max(0.0, math.floor((f - bw / 2.0) / 5_000_000.0) * 5_000_000.0)
            self._base_bandwidth_hz = bw
        elif f <= 30_000_000_000.0:
            bw = 200_000_000.0
            self._base_start_hz = max(0.0, math.floor((f - bw / 2.0) / 25_000_000.0) * 25_000_000.0)
            self._base_bandwidth_hz = bw
        else:
            bw = 1_000_000_000.0
            self._base_start_hz = max(0.0, math.floor((f - bw / 2.0) / 100_000_000.0) * 100_000_000.0)
            self._base_bandwidth_hz = bw

        self.receiver_info = ReceiverInfo(
            center_freq_hz=self._base_start_hz + self._base_bandwidth_hz / 2.0,
            bandwidth_hz=self._base_bandwidth_hz,
            wf_fft_size=1024,
            zoom_max=14,
            audio_rate=self.AUDIO_RATE,
            wf_cal=-13.0,
            freq_offset_hz=0.0,
            freq_min_hz=self.MIN_FREQ_HZ,
            freq_max_hz=self.MAX_FREQ_HZ,
        )

    def _update_view_window(self, center_hz: Optional[float] = None) -> None:
        z = max(0, min(self.receiver_info.zoom_max, int(self._zoom)))
        span = self._base_bandwidth_hz / float(1 << z)
        target_center = self._freq_hz if center_hz is None else float(center_hz)
        if z == 0:
            start = self._base_start_hz
        else:
            min_start = self._base_start_hz
            max_start = self._base_start_hz + max(0.0, self._base_bandwidth_hz - span)
            start = max(min_start, min(max_start, target_center - span / 2.0))
        self._view_start_hz = start
        self._view_span_hz = span
        self._center_hz = start + span / 2.0

    def _signals_in_window(self, start_hz: float, end_hz: float) -> list[_SyntheticSignal]:
        """Return deterministic RF carriers/signals inside `[start_hz, end_hz]`."""
        sigs: list[_SyntheticSignal] = []
        margin = max(25_000.0, (end_hz - start_hz) * 0.05)

        if start_hz <= 30_500_000.0:
            for s in _HF_REFERENCE_SIGNALS:
                if (start_hz - margin) <= s.freq_hz <= (end_hz + margin):
                    sigs.append(s)

        if start_hz <= 62_500_000.0 and end_hz >= 29_500_000.0:
            for s in _VHF_LOW_REFERENCE_SIGNALS:
                if (start_hz - margin) <= s.freq_hz <= (end_hz + margin):
                    sigs.append(s)

        # For bands above 62 MHz, synthesize deterministic realistic carriers
        if end_hz > 62_000_000.0:
            # Place a deterministic set of signals relative to the base window
            base = self._base_start_hz
            bw = self._base_bandwidth_hz
            offsets = (
                (0.18, 28.0, bw * 0.002, "nbfm", 800.0),
                (0.35, 34.0, bw * 0.008, "wideband", 1100.0),
                (0.50, 40.0, bw * 0.0015, "am", 1000.0),
                (0.63, 30.0, bw * 0.004, "cw", 700.0),
                (0.79, 36.0, bw * 0.012, "wideband", 1250.0),
            )
            for frac, strength, s_bw, kind, tone in offsets:
                f = base + bw * frac
                if (start_hz - margin) <= f <= (end_hz + margin):
                    sigs.append(_SyntheticSignal(f, strength, max(1200.0, s_bw), kind, tone))

        return sigs

    def _render_waterfall_bins(self, elapsed: float) -> tuple[np.ndarray, float]:
        n_bins = self.receiver_info.wf_fft_size
        start_hz = self._view_start_hz
        span_hz = self._view_span_hz
        end_hz = start_hz + span_hz
        bin_hz = span_hz / float(n_bins)

        freqs = start_hz + (np.arange(n_bins, dtype=np.float64) + 0.5) * bin_hz

        # Slight realistic HF atmospheric slope + Gaussian thermal noise around -112 dBm
        noise = self.NOISE_FLOOR_DBM + self._rng.normal(0.0, 2.1, size=n_bins)
        if start_hz < 30_000_000.0:
            # Mild low-HF atmospheric noise rise below 7 MHz
            hf_rise = np.clip((7_000_000.0 - freqs) / 7_000_000.0, 0.0, 1.0) * 5.0
            noise += hf_rise

        # Accumulate signals in linear power so overlapping peaks add physically
        power = np.power(10.0, noise / 10.0)
        sigs = self._signals_in_window(start_hz, end_hz)

        # Evaluate tuned passband S-meter strength from signals in passband
        passband_lo = self._freq_hz + self._low_cut
        passband_hi = self._freq_hz + self._high_cut
        best_smeter_dbm = self.NOISE_FLOOR_DBM + 4.0 + float(self._rng.normal(0.0, 0.6))

        for idx, sig in enumerate(sigs):
            # Slow realistic QSB ionospheric fading
            qsb = 3.5 * math.sin(elapsed * (0.45 + 0.13 * (idx % 5)) + idx * 1.7)
            if sig.kind == "cw":
                # Morse-like keying envelope
                key_on = 1.0 if math.sin(elapsed * 7.5 + idx) > -0.15 else 0.08
                eff_strength = sig.strength_db * key_on + qsb * 0.4
            elif sig.kind == "buzzer":
                # UVB-76 iconic ~25 bursts/min buzzer pulse
                buzz_on = 1.0 if (elapsed % 2.4) < 1.1 else 0.35
                eff_strength = sig.strength_db * buzz_on + qsb * 0.3
            elif sig.kind == "ssb":
                # Voice syllable modulation envelope
                voice = 0.55 + 0.45 * abs(math.sin(elapsed * 3.8 + idx) * math.cos(elapsed * 9.1))
                eff_strength = sig.strength_db * voice + qsb
            else:
                eff_strength = sig.strength_db + qsb

            peak_dbm = self.NOISE_FLOOR_DBM + eff_strength
            sigma_hz = max(bin_hz * 0.85, sig.bw_hz / 2.355)

            if sig.kind == "am":
                # Sharp carrier + twin sidebands
                carrier_sigma = max(bin_hz * 0.6, 250.0)
                carrier_prof = np.exp(-0.5 * ((freqs - sig.freq_hz) / carrier_sigma) ** 2)
                sb_offset = min(sig.bw_hz * 0.45, max(1200.0, bin_hz * 1.8))
                sb_sigma = max(bin_hz * 0.9, sig.bw_hz * 0.25)
                sb_prof = 0.28 * (
                    np.exp(-0.5 * ((freqs - (sig.freq_hz - sb_offset)) / sb_sigma) ** 2)
                    + np.exp(-0.5 * ((freqs - (sig.freq_hz + sb_offset)) / sb_sigma) ** 2)
                )
                sig_power = (10.0 ** (peak_dbm / 10.0)) * (carrier_prof + sb_prof)
            elif sig.kind == "jupiter":
                # Jupiter Io-DAM L-burst slow broadband surf swell + descending S-burst chirp streaks
                l_swell = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(elapsed * 1.15 + idx * 1.3))
                l_sigma = max(bin_hz * 3.0, sig.bw_hz * 0.42)
                l_prof = l_swell * np.exp(-0.5 * ((freqs - sig.freq_hz) / l_sigma) ** 2)
                # 3 drifting narrow S-burst chirps sweeping downward in frequency
                s_prof = np.zeros_like(freqs)
                for b_i in range(3):
                    phase_frac = ((elapsed * (0.65 + 0.22 * b_i) + b_i * 0.37) % 1.0)
                    sweep_f = (sig.freq_hz + sig.bw_hz * 0.45) - phase_frac * (sig.bw_hz * 0.9)
                    s_sigma = max(bin_hz * 1.1, min(sig.bw_hz * 0.06, 45_000.0))
                    s_prof += 1.35 * np.exp(-0.5 * ((freqs - sweep_f) / s_sigma) ** 2)
                mod_ripple = 0.72 + 0.28 * np.sin(freqs * 0.00004 + elapsed * 3.5)
                sig_power = (10.0 ** (peak_dbm / 10.0)) * (l_prof * mod_ripple + s_prof)
            elif sig.kind == "wideband":
                # Flat-topped digital / OFDM cluster with slight ripple
                dist = np.abs(freqs - sig.freq_hz)
                half_bw = max(bin_hz * 1.5, sig.bw_hz * 0.5)
                shape = np.exp(-((dist / half_bw) ** 6))
                ripple = 0.75 + 0.25 * np.sin((freqs - sig.freq_hz) * 0.012 + elapsed * 4.0)
                sig_power = (10.0 ** (peak_dbm / 10.0)) * shape * ripple
            else:
                profile = np.exp(-0.5 * ((freqs - sig.freq_hz) / sigma_hz) ** 2)
                sig_power = (10.0 ** (peak_dbm / 10.0)) * profile

            power += sig_power

            # Check overlap with tuned receiver passband
            if (sig.freq_hz + sig.bw_hz / 2.0) >= passband_lo and (
                sig.freq_hz - sig.bw_hz / 2.0
            ) <= passband_hi:
                detune_hz = abs(sig.freq_hz - self._freq_hz)
                attenuation = min(35.0, (detune_hz / max(1500.0, sig.bw_hz)) * 12.0)
                best_smeter_dbm = max(best_smeter_dbm, peak_dbm - attenuation)

        bins_dbm = (10.0 * np.log10(np.maximum(power, 1e-18))).astype("<f4")
        bins_dbm = np.clip(bins_dbm, -140.0, 0.0)
        return bins_dbm, float(np.clip(best_smeter_dbm, -127.0, -5.0))

    def _render_audio_pcm(self, elapsed: float, smeter_dbm: float) -> bytes:
        n = self.AUDIO_SAMPLES_PER_FRAME
        sr = float(self.AUDIO_RATE)
        t_idx = np.arange(n, dtype=np.float64) / sr

        # Smooth band-limited RF noise (1-pole low-pass filter so audio sounds like authentic RF static)
        white = self._rng.normal(0.0, 1.0, size=n)
        alpha = 0.28
        noise = np.empty(n, dtype=np.float64)
        state = self._lpf_state
        for i in range(n):
            state += alpha * (white[i] - state)
            noise[i] = state
        self._lpf_state = state

        # Find strongest synthetic signal inside tuned passband
        passband_lo = self._freq_hz + self._low_cut
        passband_hi = self._freq_hz + self._high_cut
        sigs = self._signals_in_window(passband_lo - 10_000.0, passband_hi + 10_000.0)
        active_sig: Optional[_SyntheticSignal] = None
        best_dist = float("inf")
        for s in sigs:
            d = abs(s.freq_hz - self._freq_hz)
            if d <= max(6000.0, s.bw_hz) and d < best_dist:
                best_dist = d
                active_sig = s

        signal_wave = np.zeros(n, dtype=np.float64)
        noise_scale = 900.0

        if active_sig is not None:
            snr_lin = max(0.0, min(1.0, (smeter_dbm - self.NOISE_FLOOR_DBM) / 45.0))
            offset_hz = active_sig.freq_hz - self._freq_hz
            if self._mode in ("cw", "cwn"):
                beat_hz = max(250.0, min(2800.0, 700.0 + offset_hz))
                key_env = 1.0 if math.sin(elapsed * 7.5) > -0.15 else 0.05
                phases = self._phase + 2.0 * math.pi * beat_hz * t_idx
                signal_wave = np.sin(phases) * (6500.0 * snr_lin * key_env)
                self._phase = float((phases[-1] + 2.0 * math.pi * beat_hz / sr) % (2.0 * math.pi))
                noise_scale = 500.0
            elif active_sig.kind == "jupiter":
                # Authentic Jupiter Radio JOVE sound: L-burst ocean-surf roar + S-burst rapid pops
                l_env = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(elapsed * 1.3))
                s_pop = 1.0 if ((elapsed * 11.0) % 1.0) < 0.14 else 0.0
                chirp_hz = active_sig.tone_hz + 420.0 * (1.0 - ((elapsed * 11.0) % 1.0))
                phases = self._phase + 2.0 * math.pi * chirp_hz * t_idx
                signal_wave = (
                    noise * (4200.0 * snr_lin * l_env)
                    + np.sin(phases) * (3600.0 * snr_lin * s_pop)
                )
                self._phase = float((phases[-1] + 2.0 * math.pi * chirp_hz / sr) % (2.0 * math.pi))
                noise_scale = 650.0
            elif active_sig.kind == "buzzer":
                buzz_on = 1.0 if (elapsed % 2.4) < 1.1 else 0.05
                f0 = 140.0
                phases = self._phase + 2.0 * math.pi * f0 * t_idx
                signal_wave = (
                    (np.sin(phases) + 0.5 * np.sin(3.0 * phases) + 0.25 * np.sin(5.0 * phases))
                    * (4500.0 * snr_lin * buzz_on)
                )
                self._phase = float((phases[-1] + 2.0 * math.pi * f0 / sr) % (2.0 * math.pi))
                noise_scale = 550.0
            elif self._mode in ("am", "amn", "sam", "nbfm"):
                # AM/FM demodulated tone (e.g., 1000 Hz WWV time tick pulse + gentle carrier tone)
                tone_hz = active_sig.tone_hz
                tick = 1.0 if (elapsed % 1.0) < 0.08 else 0.35
                phases = self._phase + 2.0 * math.pi * tone_hz * t_idx
                signal_wave = np.sin(phases) * (5800.0 * snr_lin * tick)
                self._phase = float((phases[-1] + 2.0 * math.pi * tone_hz / sr) % (2.0 * math.pi))
                noise_scale = 380.0 if self._mode == "nbfm" else 550.0
            else:
                # USB/LSB: pitch shifts directly with tuning offset
                tone_hz = max(300.0, min(2600.0, abs(offset_hz) + 650.0))
                mod_env = 0.55 + 0.45 * np.sin(2.0 * math.pi * 3.2 * (elapsed + t_idx))
                phases = self._phase + 2.0 * math.pi * tone_hz * t_idx
                signal_wave = np.sin(phases) * mod_env * (5200.0 * snr_lin)
                self._phase = float((phases[-1] + 2.0 * math.pi * tone_hz / sr) % (2.0 * math.pi))
                noise_scale = 600.0

        gain_scale = 1.0 if self._agc_enabled else max(0.05, min(2.0, self._man_gain / 50.0))
        mixed = (noise * noise_scale + signal_wave) * gain_scale
        pcm = np.clip(np.round(mixed), -32767, 32767).astype("<i2")
        return pcm.tobytes()

    async def connect(
        self,
        url: str = "",
        freq_khz: float = 10000.0,
        mode: str = "am",
        low_cut: int = -4000,
        high_cut: int = 4000,
        zoom: int = 0,
        start_bin: int = 0,
        password: str = "",
        speed: int = 2,
    ) -> ReceiverInfo:
        self.url = url or "simulated://full-spectrum"
        self._freq_hz = max(self.MIN_FREQ_HZ, min(self.MAX_FREQ_HZ, float(freq_khz) * 1000.0))
        self._mode = normalize_mode(mode)
        self._low_cut, self._high_cut = sanitize_passband(self._mode, low_cut, high_cut)
        self._zoom = max(0, min(14, int(zoom)))
        self._speed = max(1, min(4, int(speed)))
        self._t0 = time.monotonic()

        self._configure_band_window(self._freq_hz)
        if start_bin > 0 and self._zoom > 0:
            total_bins = self.receiver_info.wf_fft_size * (1 << self._zoom)
            span_hz = self._base_bandwidth_hz / float(1 << self._zoom)
            start_hz = self._base_start_hz + (start_bin / float(total_bins)) * self._base_bandwidth_hz
            self._update_view_window(center_hz=start_hz + span_hz / 2.0)
        else:
            self._update_view_window(center_hz=self._freq_hz)

        self._connected = True
        self._tasks = [
            asyncio.create_task(self._wf_loop(), name="sim-wf-loop"),
            asyncio.create_task(self._audio_loop(), name="sim-audio-loop"),
        ]
        return self.receiver_info

    async def _wf_loop(self) -> None:
        speed_fps = {1: 2.0, 2: 8.0, 3: 15.0, 4: 24.0}
        try:
            while not self._closed:
                elapsed = time.monotonic() - self._t0
                bins_dbm, smeter_dbm = self._render_waterfall_bins(elapsed)
                self._last_smeter_dbm = smeter_dbm
                self._wf_seq += 1
                self._emit_waterfall(
                    WaterfallFrame(
                        flags=0,
                        zoom=self._zoom,
                        start_hz=self._view_start_hz,
                        span_hz=self._view_span_hz,
                        wf_cal=self.receiver_info.wf_cal,
                        bins_dbm=bins_dbm,
                        seq=self._wf_seq,
                    )
                )
                interval = 1.0 / speed_fps.get(self._speed, 8.0)
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise

    async def _audio_loop(self) -> None:
        frame_interval = self.AUDIO_SAMPLES_PER_FRAME / float(self.AUDIO_RATE)
        try:
            while not self._closed:
                elapsed = time.monotonic() - self._t0
                pcm_le = self._render_audio_pcm(elapsed, self._last_smeter_dbm)
                self._audio_seq += 1
                self._emit_audio(
                    AudioFrame(
                        flags=0,
                        sample_rate=self.AUDIO_RATE,
                        smeter_dbm=self._last_smeter_dbm,
                        seq=self._audio_seq,
                        pcm_le=pcm_le,
                    )
                )
                await asyncio.sleep(frame_interval)
        except asyncio.CancelledError:
            raise

    async def set_tune(
        self,
        freq_khz: float,
        mode: str = "am",
        low_cut: int = -4000,
        high_cut: int = 4000,
    ) -> None:
        new_freq_hz = max(self.MIN_FREQ_HZ, min(self.MAX_FREQ_HZ, float(freq_khz) * 1000.0))
        self._freq_hz = new_freq_hz
        self._mode = normalize_mode(mode)
        self._low_cut, self._high_cut = sanitize_passband(self._mode, low_cut, high_cut)

        # If tuned outside the current baseband window (e.g. jumped from HF to VHF/SHF), recenter band
        if not (self._base_start_hz <= new_freq_hz <= (self._base_start_hz + self._base_bandwidth_hz)):
            self._configure_band_window(new_freq_hz)
            self._update_view_window(center_hz=new_freq_hz)
        elif not (self._view_start_hz <= new_freq_hz <= (self._view_start_hz + self._view_span_hz)):
            self._update_view_window(center_hz=new_freq_hz)

    async def set_waterfall(
        self,
        zoom: int,
        center_khz: Optional[float] = None,
        speed: int = 2,
        start_bin: Optional[int] = None,
    ) -> None:
        self._zoom = max(0, min(self.receiver_info.zoom_max, int(zoom)))
        self._speed = max(1, min(4, int(speed)))
        if start_bin is not None and self._zoom > 0:
            total_bins = self.receiver_info.wf_fft_size * (1 << self._zoom)
            span_hz = self._base_bandwidth_hz / float(1 << self._zoom)
            start_hz = self._base_start_hz + (int(start_bin) / float(total_bins)) * self._base_bandwidth_hz
            self._update_view_window(center_hz=start_hz + span_hz / 2.0)
        else:
            c_hz = self._freq_hz if center_khz is None else float(center_khz) * 1000.0
            if not (self._base_start_hz <= c_hz <= (self._base_start_hz + self._base_bandwidth_hz)):
                self._configure_band_window(c_hz)
            self._update_view_window(center_hz=c_hz)

    async def set_agc(
        self,
        enabled: bool = True,
        hang: int = 0,
        thresh: int = -100,
        man_gain: int = 50,
        slope: int = 6,
        decay: int = 1000,
    ) -> None:
        self._agc_enabled = bool(enabled)
        self._man_gain = max(0, min(100, int(man_gain)))

    async def close(self) -> None:
        async with self._close_lock:
            if self._closed and not self._tasks:
                return
            self._closed = True
            self._connected = False
            tasks = list(self._tasks)
            self._tasks.clear()
            for t in tasks:
                if not t.done():
                    t.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._emit_closed(error=None)


# ---------------------------------------------------------------------------
# Driver 3: Local RTL-SDR (`rtl_tcp`) IQ Server Driver Scaffold
# ---------------------------------------------------------------------------


class RtlTcpDriver(BaseSdrDriver):
    """Async driver for local/LAN `rtl_tcp` IQ servers (default `127.0.0.1:1234`).

    Connects over TCP, parses the 12-byte `RTL0` dongle header, configures sample rate &
    center frequency via standard 5-byte big-endian `rtl_tcp` commands, and computes
    1024-bin Hann-windowed numpy FFT waterfalls + basic AM/FM envelope audio.
    """

    driver_name = "rtl_tcp"
    is_simulated = False

    CMD_SET_FREQ = 0x01
    CMD_SET_SAMPLE_RATE = 0x02
    CMD_SET_GAIN_MODE = 0x03
    CMD_SET_GAIN = 0x04
    CMD_SET_AGC_MODE = 0x08

    DEFAULT_SAMPLE_RATE = 2_048_000
    FFT_SIZE = 1024
    AUDIO_RATE = 12000

    def __init__(self) -> None:
        super().__init__()
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._sample_rate: int = self.DEFAULT_SAMPLE_RATE
        self._center_freq_hz: float = 100_000_000.0
        self._tuned_freq_hz: float = 100_000_000.0
        self._mode: str = "nbfm"
        self._zoom: int = 0
        self._window = np.hanning(self.FFT_SIZE).astype(np.float32)
        self._window_power = float(np.sum(self._window**2))
        self._wf_seq = 0
        self._audio_seq = 0
        self.tuner_type: int = 0
        self.gain_count: int = 0

    @staticmethod
    def _parse_host_port(url: str) -> tuple[str, int]:
        raw = (url or "127.0.0.1:1234").strip()
        if "://" not in raw:
            raw = f"rtl-tcp://{raw}"
        parsed = urlparse(raw)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 1234
        return host, port

    async def _send_cmd(self, cmd: int, param: int) -> None:
        if self._writer is None or self._closed:
            return
        packet = struct.pack(">BI", cmd & 0xFF, int(param) & 0xFFFFFFFF)
        self._writer.write(packet)
        await self._writer.drain()

    async def connect(
        self,
        url: str = "127.0.0.1:1234",
        freq_khz: float = 100000.0,
        mode: str = "nbfm",
        low_cut: int = -6000,
        high_cut: int = 6000,
        zoom: int = 0,
        start_bin: int = 0,
        password: str = "",
        speed: int = 2,
    ) -> ReceiverInfo:
        host, port = self._parse_host_port(url)
        self.url = f"rtl_tcp://{host}:{port}"
        self._center_freq_hz = max(24_000_000.0, float(freq_khz) * 1000.0)
        self._tuned_freq_hz = self._center_freq_hz
        self._mode = normalize_mode(mode)
        self._zoom = max(0, min(8, int(zoom)))

        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=5.0,
            )
            header = await asyncio.wait_for(self._reader.readexactly(12), timeout=3.0)
        except Exception as exc:
            await self.close()
            raise SdrDriverError(f"Failed to connect to rtl_tcp at {host}:{port}: {exc}") from exc

        if header[:4] != b"RTL0":
            await self.close()
            raise SdrDriverError(f"Unexpected rtl_tcp header magic: {header[:4]!r}")

        self.tuner_type, self.gain_count = struct.unpack(">II", header[4:12])
        await self._send_cmd(self.CMD_SET_SAMPLE_RATE, self._sample_rate)
        await self._send_cmd(self.CMD_SET_FREQ, int(round(self._center_freq_hz)))
        await self._send_cmd(self.CMD_SET_GAIN_MODE, 0)
        await self._send_cmd(self.CMD_SET_AGC_MODE, 1)

        self.receiver_info = ReceiverInfo(
            center_freq_hz=self._center_freq_hz,
            bandwidth_hz=float(self._sample_rate),
            wf_fft_size=self.FFT_SIZE,
            zoom_max=8,
            audio_rate=self.AUDIO_RATE,
            wf_cal=-13.0,
            freq_offset_hz=0.0,
            freq_min_hz=24_000_000.0,
            freq_max_hz=1_766_000_000.0,
        )
        self._connected = True
        self._tasks = [asyncio.create_task(self._iq_loop(), name="rtltcp-iq-loop")]
        return self.receiver_info

    async def _iq_loop(self) -> None:
        assert self._reader is not None
        # Read blocks of 65536 IQ samples (131072 uint8 bytes, ~32ms at 2.048 MSPS)
        block_samples = 65536
        block_bytes = block_samples * 2
        try:
            while not self._closed:
                raw = await self._reader.readexactly(block_bytes)
                iq_u8 = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
                iq = (iq_u8[0::2] - 127.5) + 1j * (iq_u8[1::2] - 127.5)
                iq /= 127.5

                # Compute averaged 1024-point power spectrum
                seg = iq[: self.FFT_SIZE] * self._window
                spec = np.fft.fftshift(np.fft.fft(seg))
                psd = (np.abs(spec) ** 2) / max(self._window_power, 1e-12)
                bins_dbm = (10.0 * np.log10(np.maximum(psd, 1e-12)) - 45.0).astype("<f4")

                start_hz = self._center_freq_hz - self._sample_rate / 2.0
                span_hz = float(self._sample_rate)
                self._wf_seq += 1
                self._emit_waterfall(
                    WaterfallFrame(
                        flags=0,
                        zoom=self._zoom,
                        start_hz=start_hz,
                        span_hz=span_hz,
                        wf_cal=self.receiver_info.wf_cal,
                        bins_dbm=bins_dbm,
                        seq=self._wf_seq,
                    )
                )

                # Simple AM/FM demodulation decimated to ~12 kHz for preview audio
                decim = max(1, int(round(self._sample_rate / self.AUDIO_RATE)))
                baseband = iq[::decim]
                if self._mode == "nbfm" and baseband.size > 1:
                    demod = np.angle(baseband[1:] * np.conj(baseband[:-1])) / math.pi
                else:
                    env = np.abs(baseband)
                    demod = env - np.mean(env)
                smeter_dbm = float(np.clip(10.0 * np.log10(float(np.mean(np.abs(iq) ** 2)) + 1e-12) - 30.0, -127.0, 0.0))
                pcm = np.clip(np.round(demod * 16000.0), -32767, 32767).astype("<i2")
                self._audio_seq += 1
                self._emit_audio(
                    AudioFrame(
                        flags=0,
                        sample_rate=self.AUDIO_RATE,
                        smeter_dbm=smeter_dbm,
                        seq=self._audio_seq,
                        pcm_le=pcm.tobytes(),
                    )
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self._closed:
                self._connected = False
                self._emit_closed(error=f"rtl_tcp stream ended: {exc}")

    async def set_tune(
        self,
        freq_khz: float,
        mode: str = "nbfm",
        low_cut: int = -6000,
        high_cut: int = 6000,
    ) -> None:
        self._tuned_freq_hz = max(24_000_000.0, float(freq_khz) * 1000.0)
        self._center_freq_hz = self._tuned_freq_hz
        self._mode = normalize_mode(mode)
        self.receiver_info.center_freq_hz = self._center_freq_hz
        await self._send_cmd(self.CMD_SET_FREQ, int(round(self._center_freq_hz)))

    async def set_waterfall(
        self,
        zoom: int,
        center_khz: Optional[float] = None,
        speed: int = 2,
        start_bin: Optional[int] = None,
    ) -> None:
        self._zoom = max(0, min(self.receiver_info.zoom_max, int(zoom)))
        if center_khz is not None:
            self._center_freq_hz = max(24_000_000.0, float(center_khz) * 1000.0)
            self.receiver_info.center_freq_hz = self._center_freq_hz
            await self._send_cmd(self.CMD_SET_FREQ, int(round(self._center_freq_hz)))

    async def set_agc(
        self,
        enabled: bool = True,
        hang: int = 0,
        thresh: int = -100,
        man_gain: int = 50,
        slope: int = 6,
        decay: int = 1000,
    ) -> None:
        await self._send_cmd(self.CMD_SET_GAIN_MODE, 0 if enabled else 1)
        await self._send_cmd(self.CMD_SET_AGC_MODE, 1 if enabled else 0)
        if not enabled:
            # rtl_tcp gain is in tenths of dB (0..496)
            gain_tenths = max(0, min(496, int(round(man_gain * 4.96))))
            await self._send_cmd(self.CMD_SET_GAIN, gain_tenths)

    async def close(self) -> None:
        async with self._close_lock:
            if self._closed and not self._tasks and self._writer is None:
                return
            self._closed = True
            self._connected = False
            tasks = list(self._tasks)
            self._tasks.clear()
            for t in tasks:
                if not t.done():
                    t.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

            writer, self._writer = self._writer, None
            self._reader = None
            if writer is not None:
                try:
                    writer.close()
                    await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
                except Exception:
                    pass
            self._emit_closed(error=None)
