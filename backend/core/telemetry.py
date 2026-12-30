"""Real-time in-memory + throttled disk telemetry hub for Redeemed Intelligence."""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.config import TELEMETRY_PATH

logger = logging.getLogger("redeemed.telemetry")

MAX_RECENT_DECODES = 25
DEFAULT_FLUSH_INTERVAL_SECONDS = 1.0


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _to_jsonable(value: Any) -> Any:
    """Recursively sanitize values (including NumPy scalars/arrays) into strict JSON types."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, deque)):
        return [_to_jsonable(item) for item in value]
    # Handle NumPy scalars / arrays without importing numpy eagerly
    item_fn = getattr(value, "item", None)
    if callable(item_fn):
        try:
            return _to_jsonable(item_fn())
        except Exception:
            pass
    tolist_fn = getattr(value, "tolist", None)
    if callable(tolist_fn):
        try:
            return _to_jsonable(tolist_fn())
        except Exception:
            pass
    return str(value)


def _format_freq_human(freq_hz: float | None) -> str:
    if freq_hz is None or not math.isfinite(freq_hz):
        return "unknown freq"
    abs_hz = abs(freq_hz)
    if abs_hz >= 1e9:
        return f"{freq_hz / 1e9:.4f} GHz"
    if abs_hz >= 1e6:
        return f"{freq_hz / 1e6:.4f} MHz"
    if abs_hz >= 1e3:
        return f"{freq_hz / 1e3:.2f} kHz"
    return f"{freq_hz:.1f} Hz"


def _atomic_write_json(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
        for attempt in range(4):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


class LiveTelemetryHub:
    """
    Thread-safe, event-loop-friendly live session telemetry tracker.

    All mutations update in-memory dictionaries immediately and trigger a
    background daemon writer thread throttled to at most one atomic JSON write
    per `min_flush_interval_s` (default 1.0s), ensuring zero blocking on the
    FastAPI/WebSocket event loop.
    """

    def __init__(
        self,
        output_path: Path | str | None = None,
        min_flush_interval_s: float = DEFAULT_FLUSH_INTERVAL_SECONDS,
        max_recent_decodes: int = MAX_RECENT_DECODES,
    ) -> None:
        self._output_path = Path(output_path) if output_path is not None else TELEMETRY_PATH
        self._min_flush_interval_s = max(0.05, float(min_flush_interval_s))
        self._lock = threading.Lock()
        self._streams: dict[str, dict[str, Any]] = {}
        self._decoders: dict[str, dict[str, Any]] = {}
        self._recent_decodes: deque[dict[str, Any]] = deque(maxlen=max_recent_decodes)
        self._client_state: dict[str, Any] | None = None
        self._client_updated_at: str | None = None

        self._dirty = False
        self._last_flush_mono = 0.0
        self._wake_event = threading.Event()
        self._writer_thread: threading.Thread | None = None

    @property
    def output_path(self) -> Path:
        return self._output_path

    def _ensure_writer_started_locked(self) -> None:
        if self._writer_thread is None or not self._writer_thread.is_alive():
            self._writer_thread = threading.Thread(
                target=self._writer_loop,
                name="redeemed-telemetry-writer",
                daemon=True,
            )
            self._writer_thread.start()

    def _mark_dirty_locked(self) -> None:
        self._dirty = True
        self._ensure_writer_started_locked()
        self._wake_event.set()

    def _writer_loop(self) -> None:
        while True:
            self._wake_event.wait()
            self._wake_event.clear()

            while True:
                with self._lock:
                    if not self._dirty:
                        break
                    elapsed = time.monotonic() - self._last_flush_mono
                    wait_s = self._min_flush_interval_s - elapsed

                if wait_s > 0:
                    # Sleep off-lock so updates coalesce into one write
                    time.sleep(wait_s)

                with self._lock:
                    if not self._dirty:
                        break
                    snapshot = self._build_snapshot_locked()
                    self._dirty = False
                    self._last_flush_mono = time.monotonic()

                try:
                    payload = json.dumps(snapshot, indent=2, ensure_ascii=False)
                    _atomic_write_json(self._output_path, payload)
                except Exception:
                    logger.exception("Failed writing live telemetry snapshot to %s", self._output_path)

    def flush_now(self) -> Path:
        """Synchronously flush the current snapshot atomically to disk."""
        with self._lock:
            snapshot = self._build_snapshot_locked()
            self._dirty = False
            self._last_flush_mono = time.monotonic()
        payload = json.dumps(snapshot, indent=2, ensure_ascii=False)
        _atomic_write_json(self._output_path, payload)
        return self._output_path

    # ------------------------------------------------------------------
    # Stream Telemetry
    # ------------------------------------------------------------------

    def record_stream_event(self, session_id: str, **fields: Any) -> dict[str, Any]:
        """
        Upsert live RF stream telemetry for `session_id`.

        Recognized fields (all optional):
          url, driver, is_simulated, state, freq_hz, mode, low_cut, high_cut,
          zoom, smeter_dbm, wf_frames, audio_frames, wf_frames_delta,
          audio_frames_delta, bandwidth_hz, freq_offset_hz, wf_peaks_hz,
          audio_peaks_hz, audio_rms_dbfs, last_error, receiver_name, updated_at.
        """
        sid = str(session_id)
        now_iso = _utc_now_iso()
        sanitized = _to_jsonable(fields)

        with self._lock:
            entry = self._streams.get(sid)
            if entry is None:
                entry = {
                    "session_id": sid,
                    "started_at": now_iso,
                    "url": None,
                    "driver": None,
                    "is_simulated": False,
                    "state": "connecting",
                    "freq_hz": None,
                    "mode": None,
                    "low_cut": None,
                    "high_cut": None,
                    "zoom": None,
                    "smeter_dbm": None,
                    "wf_frames": 0,
                    "audio_frames": 0,
                    "bandwidth_hz": None,
                    "freq_offset_hz": 0.0,
                    "wf_peaks_hz": [],
                    "audio_peaks_hz": [],
                    "audio_rms_dbfs": None,
                    "last_error": None,
                    "updated_at": now_iso,
                }
                self._streams[sid] = entry

            wf_delta = sanitized.pop("wf_frames_delta", None)
            audio_delta = sanitized.pop("audio_frames_delta", None)
            if isinstance(wf_delta, (int, float)):
                entry["wf_frames"] = int(entry.get("wf_frames") or 0) + int(wf_delta)
            if isinstance(audio_delta, (int, float)):
                entry["audio_frames"] = int(entry.get("audio_frames") or 0) + int(audio_delta)

            for key in ("wf_peaks_hz", "audio_peaks_hz"):
                if key in sanitized and isinstance(sanitized[key], list):
                    sanitized[key] = sanitized[key][:5]

            for k, v in sanitized.items():
                entry[k] = v
            entry["updated_at"] = sanitized.get("updated_at") or now_iso

            result = copy.deepcopy(entry)
            self._mark_dirty_locked()
            return result

    def remove_stream(self, session_id: str) -> bool:
        sid = str(session_id)
        with self._lock:
            removed = self._streams.pop(sid, None) is not None
            if removed:
                self._mark_dirty_locked()
            return removed

    # ------------------------------------------------------------------
    # Decoder Telemetry
    # ------------------------------------------------------------------

    def record_decoder_event(self, session_id: str, **fields: Any) -> dict[str, Any]:
        """
        Upsert live DSP decoder telemetry for `session_id` and append non-empty
        decoded/translated text events to the rolling `recent_decodes` ring buffer.
        """
        sid = str(session_id)
        now_iso = _utc_now_iso()
        sanitized = _to_jsonable(fields)

        with self._lock:
            entry = self._decoders.get(sid)
            if entry is None:
                entry = {
                    "session_id": sid,
                    "started_at": now_iso,
                    "mode": "auto",
                    "source_lang": "auto",
                    "target_lang": "en",
                    "auto_translate": False,
                    "classification": None,
                    "detected_lang": None,
                    "last_decoded_text": None,
                    "last_translated_text": None,
                    "decode_count": 0,
                    "updated_at": now_iso,
                }
                self._decoders[sid] = entry

            decoded_text = sanitized.get("decoded_text")
            if decoded_text is None and sanitized.get("delta_text"):
                decoded_text = sanitized.get("delta_text")
            translated_text = sanitized.get("translated_text")

            decoded_clean = decoded_text.strip() if isinstance(decoded_text, str) else ""
            translated_clean = (
                translated_text.strip() if isinstance(translated_text, str) else ""
            )

            for k, v in sanitized.items():
                if k in ("decoded_text", "delta_text", "translated_text"):
                    continue
                entry[k] = v

            if decoded_clean:
                entry["last_decoded_text"] = decoded_clean
            if translated_clean:
                entry["last_translated_text"] = translated_clean
            entry["updated_at"] = sanitized.get("updated_at") or now_iso

            if decoded_clean or translated_clean:
                # Deduplicate identical back-to-back rolling-window repeats
                last_item = self._recent_decodes[-1] if self._recent_decodes else None
                is_dup = (
                    last_item is not None
                    and last_item.get("session_id") == sid
                    and last_item.get("mode") == entry.get("mode")
                    and last_item.get("decoded_text") == (decoded_clean or None)
                    and last_item.get("translated_text") == (translated_clean or None)
                )
                if not is_dup:
                    entry["decode_count"] = int(entry.get("decode_count") or 0) + 1
                    decode_record: dict[str, Any] = {
                        "utc": entry["updated_at"],
                        "session_id": sid,
                        "mode": entry.get("mode"),
                        "decoded_text": decoded_clean or None,
                        "translated_text": translated_clean or None,
                        "detected_lang": sanitized.get("detected_lang")
                        or entry.get("detected_lang"),
                        "source_lang": entry.get("source_lang"),
                        "target_lang": entry.get("target_lang"),
                    }
                    if entry.get("classification") is not None:
                        decode_record["classification"] = copy.deepcopy(
                            entry["classification"]
                        )
                    if sanitized.get("metadata") is not None:
                        decode_record["metadata"] = copy.deepcopy(sanitized["metadata"])
                    self._recent_decodes.append(decode_record)

            result = copy.deepcopy(entry)
            self._mark_dirty_locked()
            return result

    def remove_decoder(self, session_id: str) -> bool:
        sid = str(session_id)
        with self._lock:
            removed = self._decoders.pop(sid, None) is not None
            if removed:
                self._mark_dirty_locked()
            return removed

    # ------------------------------------------------------------------
    # Frontend Client State Heartbeat
    # ------------------------------------------------------------------

    def update_client_state(self, payload: dict[str, Any]) -> dict[str, Any]:
        now_iso = _utc_now_iso()
        sanitized = _to_jsonable(payload)
        if not isinstance(sanitized, dict):
            sanitized = {"value": sanitized}
        sanitized["updated_at"] = now_iso

        with self._lock:
            self._client_state = sanitized
            self._client_updated_at = now_iso
            result = copy.deepcopy(self._client_state)
            self._mark_dirty_locked()
            return result

    # ------------------------------------------------------------------
    # Clear & Snapshot
    # ------------------------------------------------------------------

    def clear(
        self,
        *,
        clear_streams: bool = False,
        clear_decoders: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            cleared_decodes = len(self._recent_decodes)
            had_client = self._client_state is not None
            self._recent_decodes.clear()
            self._client_state = None
            self._client_updated_at = None
            if clear_streams:
                self._streams.clear()
            if clear_decoders:
                self._decoders.clear()
            self._mark_dirty_locked()
        return {
            "cleared_recent_decodes": cleared_decodes,
            "cleared_client_state": had_client,
            "cleared_streams": clear_streams,
            "cleared_decoders": clear_decoders,
            "utc": _utc_now_iso(),
        }

    def _build_snapshot_locked(self) -> dict[str, Any]:
        streams = sorted(
            (copy.deepcopy(s) for s in self._streams.values()),
            key=lambda s: str(s.get("updated_at") or ""),
            reverse=True,
        )
        decoders = sorted(
            (copy.deepcopy(d) for d in self._decoders.values()),
            key=lambda d: str(d.get("updated_at") or ""),
            reverse=True,
        )
        recent = list(copy.deepcopy(self._recent_decodes))
        client = copy.deepcopy(self._client_state)

        primary_stream = streams[0] if streams else None
        primary_freq_hz: float | None = None
        primary_mode: str | None = None
        primary_receiver: str | None = None
        primary_smeter: float | None = None
        primary_simulated: bool | None = None

        if primary_stream is not None:
            if isinstance(primary_stream.get("freq_hz"), (int, float)):
                primary_freq_hz = float(primary_stream["freq_hz"])
            primary_mode = primary_stream.get("mode")
            primary_receiver = (
                primary_stream.get("receiver_name")
                or primary_stream.get("url")
                or primary_stream.get("driver")
            )
            if isinstance(primary_stream.get("smeter_dbm"), (int, float)):
                primary_smeter = float(primary_stream["smeter_dbm"])
            primary_simulated = bool(primary_stream.get("is_simulated"))

        if client is not None:
            if primary_freq_hz is None:
                raw_freq = client.get("tuned_freq_hz")
                if raw_freq is None:
                    raw_freq = client.get("tunedFreqHz")
                if isinstance(raw_freq, (int, float)):
                    primary_freq_hz = float(raw_freq)
            if primary_mode is None:
                primary_mode = client.get("demod_mode") or client.get("demodMode")
            if primary_receiver is None and isinstance(client.get("receiver"), dict):
                rx = client["receiver"]
                primary_receiver = rx.get("name") or rx.get("url")
            if primary_smeter is None and isinstance(client.get("smeter_dbm"), (int, float)):
                primary_smeter = float(client["smeter_dbm"])
            if primary_simulated is None and "is_simulated" in client:
                primary_simulated = bool(client["is_simulated"])

        summary = {
            "active_stream_count": len(streams),
            "active_decoder_count": len(decoders),
            "recent_decode_count": len(recent),
            "has_client_state": client is not None,
            "primary_freq_hz": primary_freq_hz,
            "primary_mode": primary_mode,
            "primary_receiver": primary_receiver,
            "primary_smeter_dbm": primary_smeter,
            "is_simulated": primary_simulated,
            "latest_decode": recent[-1] if recent else None,
        }

        return {
            "utc": _utc_now_iso(),
            "active_streams": streams,
            "active_decoders": decoders,
            "recent_decodes": recent,
            "client_state": client,
            "summary": summary,
        }

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._build_snapshot_locked()


def build_human_summary(
    snapshot: dict[str, Any],
    identify: dict[str, Any] | None = None,
) -> str:
    """Build a concise 1-line operator summary of the live Redeemed Intelligence session."""
    summary = snapshot.get("summary") or {}
    streams = snapshot.get("active_streams") or []
    decoders = snapshot.get("active_decoders") or []
    recent = snapshot.get("recent_decodes") or []
    client = snapshot.get("client_state")

    parts: list[str] = []
    if streams:
        st = streams[0]
        tag = "SIM RF" if st.get("is_simulated") else "LIVE RF"
        rx_label = st.get("receiver_name") or st.get("url") or st.get("driver") or "SDR"
        freq_txt = _format_freq_human(st.get("freq_hz"))
        mode_txt = str(st.get("mode") or "?").upper()
        seg = f"{tag}: {rx_label} @ {freq_txt} {mode_txt}"
        if st.get("low_cut") is not None and st.get("high_cut") is not None:
            seg += f" [{int(st['low_cut'])}..{int(st['high_cut'])} Hz]"
        if isinstance(st.get("smeter_dbm"), (int, float)):
            seg += f" S={st['smeter_dbm']:.1f} dBm"
        parts.append(seg)
    elif client:
        freq_hz = summary.get("primary_freq_hz")
        mode_txt = str(summary.get("primary_mode") or "?").upper()
        rx = client.get("receiver") if isinstance(client.get("receiver"), dict) else None
        rx_name = rx.get("name") if rx else "No SDR connected"
        parts.append(f"UI: {rx_name} @ {_format_freq_human(freq_hz)} {mode_txt}")
    else:
        parts.append("IDLE: No active RF streams or UI heartbeat")

    if identify:
        band = identify.get("itu_band")
        allocs = identify.get("allocations") or []
        eibi_on_air = identify.get("eibi_on_air") or []
        band_code = band.get("code") if isinstance(band, dict) else None
        if band_code:
            alloc_str = (
                f" ({', '.join(str(a.get('name')) for a in allocs[:2] if a.get('name'))})"
                if allocs
                else ""
            )
            parts.append(f"Band: {band_code}{alloc_str}")
        if eibi_on_air:
            st_names = [str(e.get("station")) for e in eibi_on_air[:3] if e.get("station")]
            if st_names:
                parts.append(f"EiBi ON AIR: {', '.join(st_names)}")

    if decoders:
        dec = decoders[0]
        cls = dec.get("classification")
        cls_txt = (
            f" [{cls.get('family')}]"
            if isinstance(cls, dict) and cls.get("family")
            else ""
        )
        parts.append(f"Decoder: {str(dec.get('mode') or 'auto').upper()}{cls_txt}")

    if recent:
        last = recent[-1]
        snippet = last.get("translated_text") or last.get("decoded_text") or ""
        if snippet:
            clipped = snippet[:80] + ("..." if len(snippet) > 80 else "")
            parts.append(f'Last Decode: "{clipped}"')

    if client and isinstance(client.get("enabled_layers"), list) and client["enabled_layers"]:
        parts.append(f"Overlays: {', '.join(str(x) for x in client['enabled_layers'][:8])}")

    return " | ".join(parts)


# Singleton instance used across backend routers & modules
telemetry = LiveTelemetryHub()
