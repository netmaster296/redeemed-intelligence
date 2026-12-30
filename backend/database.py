"""SQLite persistence layer (aiosqlite) for Redeemed Intelligence."""

from __future__ import annotations

import json
import logging
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import aiosqlite

from backend.config import DB_PATH, LEGACY_DB_PATH

logger = logging.getLogger("redeemed.database")
_INITIALIZED_DBS: set[str] = set()

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bookmarks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    freq_hz REAL NOT NULL,
    mode TEXT NOT NULL DEFAULT 'am',
    receiver_id TEXT,
    receiver_name TEXT,
    lat REAL,
    lon REAL,
    smeter_dbm REAL,
    tags_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS custom_receivers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'kiwisdr',
    url TEXT NOT NULL,
    lat REAL NOT NULL DEFAULT 0.0,
    lon REAL NOT NULL DEFAULT 0.0,
    grid TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    antenna TEXT NOT NULL DEFAULT '',
    sdr_hw TEXT NOT NULL DEFAULT '',
    freq_min_hz REAL NOT NULL DEFAULT 0.0,
    freq_max_hz REAL NOT NULL DEFAULT 30000000.0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS custom_repeaters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    callsign TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    freq_hz REAL NOT NULL,
    offset_hz REAL NOT NULL DEFAULT 0.0,
    tone TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'FM',
    lat REAL NOT NULL DEFAULT 0.0,
    lon REAL NOT NULL DEFAULT 0.0,
    location TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'custom',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cache_entries (
    key TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at REAL NOT NULL,
    ttl_seconds REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bookmarks_freq ON bookmarks(freq_hz);
CREATE INDEX IF NOT EXISTS idx_bookmarks_created ON bookmarks(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_custom_repeaters_freq ON custom_repeaters(freq_hz);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def resolve_db_path(db_path: Path | str | None = None) -> Path:
    return Path(db_path) if db_path is not None else DB_PATH


async def _connect(db_path: Path | str | None = None) -> aiosqlite.Connection:
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(str(path))
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute("PRAGMA foreign_keys=ON;")
    await conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def _migrate_legacy_db_if_needed(target: Path) -> None:
    """Rename legacy argus.db (+ WAL/SHM sidecars) to redeemed_intelligence.db once."""
    if target.resolve() != DB_PATH.resolve():
        return
    if target.exists() or not LEGACY_DB_PATH.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(LEGACY_DB_PATH), str(target))
    for suffix in ("-wal", "-shm"):
        legacy_sidecar = Path(f"{LEGACY_DB_PATH}{suffix}")
        if legacy_sidecar.exists():
            shutil.move(str(legacy_sidecar), f"{target}{suffix}")
    logger.info("Migrated legacy SQLite database %s -> %s", LEGACY_DB_PATH, target)


async def init_db(db_path: Path | str | None = None) -> Path:
    """Create all Redeemed Intelligence SQLite tables and indexes if absent."""
    path = resolve_db_path(db_path)
    _migrate_legacy_db_if_needed(path)
    conn = await _connect(path)
    try:
        await conn.executescript(SCHEMA_SQL)
        await conn.commit()
    finally:
        await conn.close()
    _INITIALIZED_DBS.add(str(path.resolve()))
    return path


async def _ensure_initialized(db_path: Path | str | None = None) -> Path:
    path = resolve_db_path(db_path)
    resolved = str(path.resolve())
    if resolved not in _INITIALIZED_DBS or not path.exists():
        await init_db(path)
    return path


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------


async def get_cache_entry(
    key: str,
    *,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    """Return full cache entry metadata + parsed payload, or None if absent."""
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        async with conn.execute(
            "SELECT key, payload_json, updated_at, ttl_seconds FROM cache_entries WHERE key = ?",
            (key,),
        ) as cursor:
            row = await cursor.fetchone()
            if row is None:
                return None
            updated_at = float(row["updated_at"])
            ttl_seconds = float(row["ttl_seconds"])
            age_seconds = max(0.0, time.time() - updated_at)
            expired = ttl_seconds >= 0 and age_seconds > ttl_seconds
            payload = json.loads(row["payload_json"])
            updated_at_iso = (
                datetime.fromtimestamp(updated_at, tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )
            return {
                "key": row["key"],
                "payload": payload,
                "updated_at": updated_at,
                "updated_at_iso": updated_at_iso,
                "ttl_seconds": ttl_seconds,
                "age_seconds": age_seconds,
                "expired": expired,
            }
    finally:
        await conn.close()


async def get_cache(
    key: str,
    *,
    allow_expired: bool = False,
    db_path: Path | str | None = None,
) -> Any | None:
    """Return cached JSON payload if present and within TTL (unless allow_expired=True)."""
    entry = await get_cache_entry(key, db_path=db_path)
    if entry is None:
        return None
    if entry["expired"] and not allow_expired:
        return None
    return entry["payload"]


async def set_cache(
    key: str,
    payload: Any,
    ttl_seconds: float = 600.0,
    *,
    db_path: Path | str | None = None,
) -> float:
    """Store a JSON-serializable payload in SQLite with TTL. Returns epoch updated_at."""
    path = await _ensure_initialized(db_path)
    now = time.time()
    payload_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    conn = await _connect(path)
    try:
        await conn.execute(
            """
            INSERT INTO cache_entries (key, payload_json, updated_at, ttl_seconds)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at,
                ttl_seconds = excluded.ttl_seconds
            """,
            (key, payload_json, now, float(ttl_seconds)),
        )
        await conn.commit()
        return now
    finally:
        await conn.close()


async def delete_cache(key: str, *, db_path: Path | str | None = None) -> bool:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        cursor = await conn.execute("DELETE FROM cache_entries WHERE key = ?", (key,))
        await conn.commit()
        return cursor.rowcount > 0
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# Bookmarks CRUD
# ---------------------------------------------------------------------------


def _row_to_bookmark(row: aiosqlite.Row) -> dict[str, Any]:
    raw_tags = row["tags_json"] or "[]"
    try:
        tags = json.loads(raw_tags)
        if not isinstance(tags, list):
            tags = [str(tags)]
    except json.JSONDecodeError:
        tags = []
    return {
        "id": row["id"],
        "title": row["title"],
        "freq_hz": row["freq_hz"],
        "mode": row["mode"],
        "receiver_id": row["receiver_id"],
        "receiver_name": row["receiver_name"],
        "lat": row["lat"],
        "lon": row["lon"],
        "smeter_dbm": row["smeter_dbm"],
        "tags": [str(t) for t in tags],
        "tags_json": raw_tags,
        "notes": row["notes"],
        "created_at": row["created_at"],
    }


async def list_bookmarks(
    *,
    q: str | None = None,
    limit: int = 500,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        if q and q.strip():
            like = f"%{q.strip()}%"
            sql = (
                "SELECT * FROM bookmarks "
                "WHERE title LIKE ? OR notes LIKE ? OR tags_json LIKE ? OR receiver_name LIKE ? OR mode LIKE ? "
                "ORDER BY created_at DESC, id DESC LIMIT ?"
            )
            params: tuple[Any, ...] = (like, like, like, like, like, limit)
        else:
            sql = "SELECT * FROM bookmarks ORDER BY created_at DESC, id DESC LIMIT ?"
            params = (limit,)
        async with conn.execute(sql, params) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_bookmark(r) for r in rows]
    finally:
        await conn.close()


async def get_bookmark(
    bookmark_id: int,
    *,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        async with conn.execute(
            "SELECT * FROM bookmarks WHERE id = ?",
            (bookmark_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return _row_to_bookmark(row) if row else None
    finally:
        await conn.close()


async def create_bookmark(
    data: dict[str, Any],
    *,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    path = await _ensure_initialized(db_path)
    created_at = data.get("created_at") or _utc_now_iso()
    if "tags_json" in data and isinstance(data["tags_json"], str):
        tags_json = data["tags_json"]
    else:
        tags = data.get("tags") or []
        tags_json = json.dumps([str(t) for t in tags], ensure_ascii=False)

    conn = await _connect(path)
    try:
        cursor = await conn.execute(
            """
            INSERT INTO bookmarks (
                title, freq_hz, mode, receiver_id, receiver_name,
                lat, lon, smeter_dbm, tags_json, notes, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(data["title"]),
                float(data["freq_hz"]),
                str(data.get("mode") or "am").lower(),
                data.get("receiver_id"),
                data.get("receiver_name"),
                float(data["lat"]) if data.get("lat") is not None else None,
                float(data["lon"]) if data.get("lon") is not None else None,
                float(data["smeter_dbm"]) if data.get("smeter_dbm") is not None else None,
                tags_json,
                str(data.get("notes") or ""),
                created_at,
            ),
        )
        await conn.commit()
        new_id = cursor.lastrowid
        async with conn.execute(
            "SELECT * FROM bookmarks WHERE id = ?",
            (new_id,),
        ) as fetch_cur:
            row = await fetch_cur.fetchone()
            assert row is not None
            return _row_to_bookmark(row)
    finally:
        await conn.close()


async def delete_bookmark(
    bookmark_id: int,
    *,
    db_path: Path | str | None = None,
) -> bool:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        cursor = await conn.execute("DELETE FROM bookmarks WHERE id = ?", (bookmark_id,))
        await conn.commit()
        return cursor.rowcount > 0
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# Custom Receivers CRUD
# ---------------------------------------------------------------------------


def _row_to_custom_receiver(row: aiosqlite.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "type": row["type"],
        "url": row["url"],
        "lat": row["lat"],
        "lon": row["lon"],
        "grid": row["grid"],
        "location": row["location"],
        "antenna": row["antenna"],
        "sdr_hw": row["sdr_hw"],
        "freq_min_hz": row["freq_min_hz"],
        "freq_max_hz": row["freq_max_hz"],
        "created_at": row["created_at"],
    }


async def list_custom_receivers(
    *,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        async with conn.execute(
            "SELECT * FROM custom_receivers ORDER BY created_at DESC, id DESC"
        ) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_custom_receiver(r) for r in rows]
    finally:
        await conn.close()


async def get_custom_receiver(
    receiver_id: int,
    *,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        async with conn.execute(
            "SELECT * FROM custom_receivers WHERE id = ?",
            (receiver_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return _row_to_custom_receiver(row) if row else None
    finally:
        await conn.close()


async def create_custom_receiver(
    data: dict[str, Any],
    *,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    path = await _ensure_initialized(db_path)
    created_at = data.get("created_at") or _utc_now_iso()
    conn = await _connect(path)
    try:
        cursor = await conn.execute(
            """
            INSERT INTO custom_receivers (
                name, type, url, lat, lon, grid, location,
                antenna, sdr_hw, freq_min_hz, freq_max_hz, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(data["name"]),
                str(data.get("type") or "kiwisdr"),
                str(data["url"]),
                float(data.get("lat") or 0.0),
                float(data.get("lon") or 0.0),
                str(data.get("grid") or ""),
                str(data.get("location") or ""),
                str(data.get("antenna") or ""),
                str(data.get("sdr_hw") or ""),
                float(data.get("freq_min_hz") if data.get("freq_min_hz") is not None else 0.0),
                float(data.get("freq_max_hz") if data.get("freq_max_hz") is not None else 30_000_000.0),
                created_at,
            ),
        )
        await conn.commit()
        new_id = cursor.lastrowid
        async with conn.execute(
            "SELECT * FROM custom_receivers WHERE id = ?",
            (new_id,),
        ) as fetch_cur:
            row = await fetch_cur.fetchone()
            assert row is not None
            return _row_to_custom_receiver(row)
    finally:
        await conn.close()


async def delete_custom_receiver(
    receiver_id: int,
    *,
    db_path: Path | str | None = None,
) -> bool:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        cursor = await conn.execute(
            "DELETE FROM custom_receivers WHERE id = ?",
            (receiver_id,),
        )
        await conn.commit()
        return cursor.rowcount > 0
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# Custom Repeaters CRUD
# ---------------------------------------------------------------------------


def _row_to_custom_repeater(row: aiosqlite.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "callsign": row["callsign"],
        "name": row["name"],
        "freq_hz": row["freq_hz"],
        "offset_hz": row["offset_hz"],
        "tone": row["tone"],
        "mode": row["mode"],
        "lat": row["lat"],
        "lon": row["lon"],
        "location": row["location"],
        "country": row["country"],
        "source": row["source"],
        "notes": row["notes"],
        "created_at": row["created_at"],
    }


async def list_custom_repeaters(
    *,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        async with conn.execute(
            "SELECT * FROM custom_repeaters ORDER BY freq_hz ASC, id DESC"
        ) as cursor:
            rows = await cursor.fetchall()
            return [_row_to_custom_repeater(r) for r in rows]
    finally:
        await conn.close()


async def get_custom_repeater(
    repeater_id: int,
    *,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        async with conn.execute(
            "SELECT * FROM custom_repeaters WHERE id = ?",
            (repeater_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return _row_to_custom_repeater(row) if row else None
    finally:
        await conn.close()


async def create_custom_repeater(
    data: dict[str, Any],
    *,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    path = await _ensure_initialized(db_path)
    created_at = data.get("created_at") or _utc_now_iso()
    conn = await _connect(path)
    try:
        cursor = await conn.execute(
            """
            INSERT INTO custom_repeaters (
                callsign, name, freq_hz, offset_hz, tone, mode,
                lat, lon, location, country, source, notes, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(data.get("callsign") or ""),
                str(data.get("name") or ""),
                float(data["freq_hz"]),
                float(data.get("offset_hz") or 0.0),
                str(data.get("tone") or ""),
                str(data.get("mode") or "FM"),
                float(data.get("lat") or 0.0),
                float(data.get("lon") or 0.0),
                str(data.get("location") or ""),
                str(data.get("country") or ""),
                str(data.get("source") or "custom"),
                str(data.get("notes") or ""),
                created_at,
            ),
        )
        await conn.commit()
        new_id = cursor.lastrowid
        async with conn.execute(
            "SELECT * FROM custom_repeaters WHERE id = ?",
            (new_id,),
        ) as fetch_cur:
            row = await fetch_cur.fetchone()
            assert row is not None
            return _row_to_custom_repeater(row)
    finally:
        await conn.close()


async def bulk_create_custom_repeaters(
    items: list[dict[str, Any]],
    *,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    if not items:
        return []
    path = await _ensure_initialized(db_path)
    default_created = _utc_now_iso()
    created: list[dict[str, Any]] = []
    conn = await _connect(path)
    try:
        for data in items:
            created_at = data.get("created_at") or default_created
            cursor = await conn.execute(
                """
                INSERT INTO custom_repeaters (
                    callsign, name, freq_hz, offset_hz, tone, mode,
                    lat, lon, location, country, source, notes, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(data.get("callsign") or ""),
                    str(data.get("name") or ""),
                    float(data["freq_hz"]),
                    float(data.get("offset_hz") or 0.0),
                    str(data.get("tone") or ""),
                    str(data.get("mode") or "FM"),
                    float(data.get("lat") or 0.0),
                    float(data.get("lon") or 0.0),
                    str(data.get("location") or ""),
                    str(data.get("country") or ""),
                    str(data.get("source") or "csv"),
                    str(data.get("notes") or ""),
                    created_at,
                ),
            )
            new_id = cursor.lastrowid
            async with conn.execute(
                "SELECT * FROM custom_repeaters WHERE id = ?",
                (new_id,),
            ) as fetch_cur:
                row = await fetch_cur.fetchone()
                if row:
                    created.append(_row_to_custom_repeater(row))
        await conn.commit()
        return created
    finally:
        await conn.close()


async def delete_custom_repeater(
    repeater_id: int,
    *,
    db_path: Path | str | None = None,
) -> bool:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        cursor = await conn.execute(
            "DELETE FROM custom_repeaters WHERE id = ?",
            (repeater_id,),
        )
        await conn.commit()
        return cursor.rowcount > 0
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# Settings CRUD
# ---------------------------------------------------------------------------


async def get_all_settings(*, db_path: Path | str | None = None) -> dict[str, str]:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        async with conn.execute("SELECT key, value FROM settings ORDER BY key ASC") as cursor:
            rows = await cursor.fetchall()
            return {row["key"]: row["value"] for row in rows}
    finally:
        await conn.close()


async def get_setting(
    key: str,
    default: str | None = None,
    *,
    db_path: Path | str | None = None,
) -> str | None:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        async with conn.execute(
            "SELECT value FROM settings WHERE key = ?",
            (key,),
        ) as cursor:
            row = await cursor.fetchone()
            return row["value"] if row is not None else default
    finally:
        await conn.close()


async def set_setting(
    key: str,
    value: str,
    *,
    db_path: Path | str | None = None,
) -> None:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        await conn.execute(
            """
            INSERT INTO settings (key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (str(key), str(value)),
        )
        await conn.commit()
    finally:
        await conn.close()


async def set_settings(
    values: dict[str, str],
    *,
    db_path: Path | str | None = None,
) -> dict[str, str]:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        for k, v in values.items():
            await conn.execute(
                """
                INSERT INTO settings (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (str(k), str(v)),
            )
        await conn.commit()
    finally:
        await conn.close()
    return await get_all_settings(db_path=path)


async def delete_setting(key: str, *, db_path: Path | str | None = None) -> bool:
    path = await _ensure_initialized(db_path)
    conn = await _connect(path)
    try:
        cursor = await conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        await conn.commit()
        return cursor.rowcount > 0
    finally:
        await conn.close()
