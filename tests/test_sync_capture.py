"""Change capture: HLC ordering and the outbox triggers."""
from __future__ import annotations

from app.sync.hlc import HybridClock, parse


def test_hlc_monotonic_with_frozen_and_backwards_clock():
    t = [1000]
    c = HybridClock("dev", wall_ms=lambda: t[0])
    a = c.now()
    b = c.now()
    t[0] = 500  # wall clock jumps backwards
    d = c.now()
    assert a < b < d
    assert parse(d)[0] == 1000


def test_hlc_observe_moves_past_remote():
    c = HybridClock("aaa", wall_ms=lambda: 1000)
    c.observe("0000000009999.00003.zzz")
    assert c.now() > "0000000009999.00003.zzz"


def _outbox(db):
    with db.db_connection() as conn:
        return [tuple(r) for r in conn.execute("SELECT tbl, row_id, op FROM sync_outbox ORDER BY seq")]


def _enable(db):
    from app.sync import capture

    with db.db_connection() as conn:
        capture.enable_capture(conn)


def test_no_capture_until_enabled(fresh_db):
    fresh_db.create_workspace("w")
    assert _outbox(fresh_db) == []


def test_enable_seeds_existing_rows(fresh_db):
    ws = fresh_db.create_workspace("w")
    _enable(fresh_db)
    assert ("workspaces", ws["id"], "upsert") in _outbox(fresh_db)


def test_watched_vs_quiet_columns(fresh_db):
    from app.uploads import store_upload

    ws = fresh_db.create_workspace("w")
    f = store_upload("p.pdf", b"%PDF", "application/pdf", workspace_id=ws["id"])
    doc = fresh_db.create_document(f["id"], "p.pdf", "p.pdf", 1, workspace_id=ws["id"])
    node = fresh_db.create_node(None, "q", [], [], document_id=doc["id"])
    _enable(fresh_db)
    with fresh_db.db_connection() as conn:
        conn.execute("DELETE FROM sync_outbox")

    fresh_db.update_node(node["id"], raw_events_json="[1]", codex_session_id="s")  # local-only
    fresh_db.touch_workspace(ws["id"])  # last_opened_at is local
    assert _outbox(fresh_db) == []

    fresh_db.update_node(node["id"], answer="a")
    fresh_db.update_workspace(ws["id"], api_key="k")  # llm_credentials: never captured
    assert _outbox(fresh_db) == [("nodes", node["id"], "upsert")]


def test_applying_flag_silences_and_delete_uses_composite_key(fresh_db):
    from app.sync import capture

    ws = fresh_db.create_workspace("w")
    _enable(fresh_db)
    with fresh_db.db_connection() as conn:
        conn.execute("DELETE FROM sync_outbox")
        capture.set_applying(conn, True)
        conn.execute("UPDATE workspaces SET title = 'x' WHERE id = ?", (ws["id"],))
        capture.set_applying(conn, False)
        conn.execute(
            "INSERT INTO node_workspace_files (node_id, rel_path, path, size, mtime, created_at) "
            "VALUES ('n1', 'a/b.txt', '/x', 1, 1.0, 't')"
        )
        conn.execute("DELETE FROM node_workspace_files")
    assert _outbox(fresh_db) == [
        ("node_workspace_files", "n1\x1fa/b.txt", "upsert"),
        ("node_workspace_files", "n1\x1fa/b.txt", "delete"),
    ]


def test_upload_records_sha256(fresh_db):
    import hashlib

    from app.uploads import store_upload

    f = store_upload("a.txt", b"hello", "text/plain")
    assert f["sha256"] == hashlib.sha256(b"hello").hexdigest()
