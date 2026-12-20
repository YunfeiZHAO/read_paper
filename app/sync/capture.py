"""Change capture: SQLite triggers append every local change of a synced table to
``sync_outbox``; the engine drains it on push.

- Triggers fire only while capture is enabled (``sync_state.capture = '1'``, set when the first
  workspace is linked), so an unlinked install never accumulates an outbox.
- While the engine applies remote changes it sets ``sync_state.applying = '1'`` inside the same
  transaction, which silences the triggers (no echo of remote changes back to storage).
- Each outbox row carries an HLC from the app-defined ``sync_hlc()`` SQL function, registered on
  every connection by :func:`app.db.connect_db`.
"""
from __future__ import annotations

import sqlite3
import uuid
from typing import Optional

from .hlc import HybridClock
from .schema import TABLES

DDL = """
CREATE TABLE IF NOT EXISTS sync_outbox (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    tbl TEXT NOT NULL,
    row_id TEXT NOT NULL,
    op TEXT NOT NULL,            -- 'upsert' | 'delete'
    hlc TEXT NOT NULL
);
-- Last known version of every synced row on this device: its HLC, the scope it was last
-- pushed to / received from, and whether it is a tombstone.
CREATE TABLE IF NOT EXISTS sync_meta (
    tbl TEXT NOT NULL,
    row_id TEXT NOT NULL,
    hlc TEXT NOT NULL,
    scope TEXT,                  -- '<workspace_id>' or '<workspace_id>/private', NULL = never pushed
    deleted INTEGER NOT NULL DEFAULT 0,
    blob TEXT,                   -- content hash this row references (files, scratch files)
    PRIMARY KEY (tbl, row_id)
);
CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE INDEX IF NOT EXISTS idx_sync_outbox_row ON sync_outbox(tbl, row_id);
-- LOCAL-ONLY: which workspaces sync where. role: owner | writer | reader. joined = 1 when the
-- workspace was shared with us (purged locally if access is revoked).
CREATE TABLE IF NOT EXISTS sync_links (
    workspace_id TEXT PRIMARY KEY,
    shared_folder TEXT NOT NULL,
    private_folder TEXT,
    folder_title TEXT,
    role TEXT NOT NULL DEFAULT 'owner',
    owner_email TEXT,
    joined INTEGER NOT NULL DEFAULT 0,
    linked_at TEXT NOT NULL,
    last_sync_at TEXT,
    last_error TEXT
);
"""

_GUARD = (
    "EXISTS (SELECT 1 FROM sync_state WHERE key = 'capture' AND value = '1') "
    "AND NOT EXISTS (SELECT 1 FROM sync_state WHERE key = 'applying' AND value = '1')"
)

_clock: Optional[HybridClock] = None


def clock() -> HybridClock:
    global _clock
    if _clock is None:
        _clock = HybridClock("unset")
    return _clock


def _sql_hlc() -> str:
    return clock().now()


def register_functions(conn: sqlite3.Connection) -> None:
    conn.create_function("sync_hlc", 0, _sql_hlc, deterministic=False)


def device_id(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM local_settings WHERE key = 'device_id'").fetchone()
    if row and row[0]:
        return row[0]
    new_id = uuid.uuid4().hex[:12]
    conn.execute("INSERT OR REPLACE INTO local_settings (key, value) VALUES ('device_id', ?)", (new_id,))
    return new_id


def install(conn: sqlite3.Connection) -> None:
    """Create the sync tables and (re)create every capture trigger. Idempotent."""
    global _clock
    conn.executescript(DDL)
    dev = device_id(conn)
    if _clock is None:
        _clock = HybridClock(dev)
    else:
        _clock.device_id = dev  # keep the clock's high-water mark; only the tie-breaker changes
    row = conn.execute("SELECT MAX(hlc) FROM sync_meta").fetchone()
    _clock.observe(row[0] if row else None)
    row = conn.execute("SELECT MAX(hlc) FROM sync_outbox").fetchone()
    _clock.observe(row[0] if row else None)

    existing = [
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'sync\\_%' ESCAPE '\\'"
        ).fetchall()
    ]
    for name in existing:
        conn.execute(f"DROP TRIGGER IF EXISTS {name}")
    for spec in TABLES:
        t = spec.name
        new_key, old_key = spec.row_id_sql("NEW"), spec.row_id_sql("OLD")
        conn.execute(
            f"CREATE TRIGGER sync_ins_{t} AFTER INSERT ON {t} WHEN {_GUARD} BEGIN "
            f"INSERT INTO sync_outbox (tbl, row_id, op, hlc) VALUES ('{t}', {new_key}, 'upsert', sync_hlc()); END"
        )
        watched = ", ".join(spec.watched)
        changed = " OR ".join(f"OLD.{col} IS NOT NEW.{col}" for col in spec.watched)
        conn.execute(
            f"CREATE TRIGGER sync_upd_{t} AFTER UPDATE OF {watched} ON {t} "
            f"WHEN ({changed}) AND {_GUARD} BEGIN "
            f"INSERT INTO sync_outbox (tbl, row_id, op, hlc) VALUES ('{t}', {new_key}, 'upsert', sync_hlc()); END"
        )
        conn.execute(
            f"CREATE TRIGGER sync_del_{t} AFTER DELETE ON {t} WHEN {_GUARD} BEGIN "
            f"INSERT INTO sync_outbox (tbl, row_id, op, hlc) VALUES ('{t}', {old_key}, 'delete', sync_hlc()); END"
        )


def capture_enabled(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM sync_state WHERE key = 'capture'").fetchone()
    return bool(row and row[0] == "1")


def enable_capture(conn: sqlite3.Connection) -> None:
    """Turn change capture on. The first time, enqueue every existing row so the initial push
    uploads the whole library (no separate "initial snapshot" code path)."""
    if capture_enabled(conn):
        return
    for spec in TABLES:
        conn.execute(
            f"INSERT INTO sync_outbox (tbl, row_id, op, hlc) "
            f"SELECT '{spec.name}', {spec.row_id_sql(spec.name)}, 'upsert', sync_hlc() FROM {spec.name}"
        )
    conn.execute("INSERT OR REPLACE INTO sync_state (key, value) VALUES ('capture', '1')")


def disable_capture(conn: sqlite3.Connection) -> None:
    """Stop capturing and drop unpushed changes (account disconnected). Per-scope batch
    sequence numbers are kept so a later reconnect never reuses a batch name."""
    conn.execute("DELETE FROM sync_state WHERE key = 'capture'")
    conn.execute("DELETE FROM sync_outbox")


def set_applying(conn: sqlite3.Connection, on: bool) -> None:
    if on:
        conn.execute("INSERT OR REPLACE INTO sync_state (key, value) VALUES ('applying', '1')")
    else:
        conn.execute("DELETE FROM sync_state WHERE key = 'applying'")
