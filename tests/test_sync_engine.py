"""Sync engine end-to-end: devices converge through a shared in-memory storage."""
from __future__ import annotations

import pytest

from app.sync.storage import MemoryStorage
from tests.sync_helpers import Device

PDF = b"%PDF-1.4 fake paper bytes"


@pytest.fixture()
def devices(tmp_path):
    a = Device(tmp_path / "a", "laptop")
    b = Device(tmp_path / "b", "desktop")
    return a, b


def _seed(dev):
    """A workspace with one PDF, a highlight, a finished Q&A node and notes."""
    from app import notes
    from app.uploads import store_upload

    with dev.use() as db:
        ws = db.create_workspace("Reading group")
        f = store_upload("paper.pdf", PDF, "application/pdf", workspace_id=ws["id"])
        doc = db.create_document(f["id"], "paper.pdf", "paper.pdf", 3, workspace_id=ws["id"])
        hl = db.create_highlight(doc["id"], 0, [{"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.05}], "quote")
        node = db.create_node(None, "What is this?", [], [], document_id=doc["id"], source_highlight_id=hl["id"])
        db.update_node(node["id"], answer="An answer", status="done", raw_events_json='["local"]',
                       codex_session_id="sess-1")
        notes.set_note("node", node["id"], "my node note")
        notes.set_note("highlight", hl["id"], "my highlight note")
        db.update_workspace(ws["id"], api_key="sk-secret", api_model="m")
    return {"ws": ws["id"], "file": f["id"], "doc": doc["id"], "hl": hl["id"], "node": node["id"]}


def test_full_workspace_reaches_second_device(devices):
    a, b = devices
    ids = _seed(a)
    store = MemoryStorage()
    a.link(ids["ws"], store).sync()
    b.link(ids["ws"], store).sync()

    assert b.one("SELECT title FROM workspaces")["title"] == "Reading group"
    assert b.one("SELECT title FROM documents WHERE id = ?", (ids["doc"],))
    assert b.one("SELECT quote FROM highlights WHERE id = ?", (ids["hl"],))["quote"] == "quote"
    node = b.one("SELECT * FROM nodes WHERE id = ?", (ids["node"],))
    assert node["answer"] == "An answer"
    # Device-local fields never travel.
    assert node["raw_events_json"] == "[]" and node["codex_session_id"] is None
    assert b.query("SELECT * FROM llm_credentials") == []
    # PDF bytes land in B's own upload dir; note bodies in B's notes dir.
    f = b.one("SELECT path FROM files WHERE id = ?", (ids["file"],))
    assert (b.paths.work_dir / f["path"]).read_bytes() == PDF
    bodies = {p.read_text() for p in b.paths.notes_dir.glob("*.md")}
    assert bodies == {"my node note", "my highlight note"}
    # The PDF is stored once, under a human-readable name.
    assert list(store.names.values()) == ["paper.pdf"]


def test_running_node_waits_until_done(devices):
    a, b = devices
    ids = _seed(a)
    store = MemoryStorage()
    with a.use() as db:
        running = db.create_node(None, "later", [], [], document_id=ids["doc"])
        db.update_node(running["id"], status="running", answer="partial")
    a.link(ids["ws"], store).sync()
    b.link(ids["ws"], store).sync()
    assert b.one("SELECT 1 FROM nodes WHERE id = ?", (running["id"],)) is None
    with a.use() as db:
        db.update_node(running["id"], status="done", answer="final")
    a.sync()
    b.sync()
    assert b.one("SELECT answer FROM nodes WHERE id = ?", (running["id"],))["answer"] == "final"


def test_last_writer_wins_and_converges(devices):
    a, b = devices
    ids = _seed(a)
    store = MemoryStorage()
    a.link(ids["ws"], store).sync()
    b.link(ids["ws"], store).sync()
    with a.use() as db:
        db.update_workspace(ids["ws"], title="from A")
    with b.use() as db:
        db.update_workspace(ids["ws"], title="from B")  # later HLC
    a.sync(); b.sync(); a.sync()
    assert a.one("SELECT title FROM workspaces")["title"] == "from B"
    assert b.one("SELECT title FROM workspaces")["title"] == "from B"


def test_delete_wins_over_concurrent_edit(devices):
    a, b = devices
    ids = _seed(a)
    store = MemoryStorage()
    a.link(ids["ws"], store).sync()
    b.link(ids["ws"], store).sync()
    with b.use() as db:
        db.update_highlight(ids["hl"], color="green")
    with a.use() as db:
        db.delete_highlight(ids["hl"])
    b.sync(); a.sync(); b.sync()
    assert a.one("SELECT 1 FROM highlights WHERE id = ?", (ids["hl"],)) is None
    assert b.one("SELECT 1 FROM highlights WHERE id = ?", (ids["hl"],)) is None


def test_concurrent_note_edits_keep_both_texts(devices):
    from app import notes

    a, b = devices
    ids = _seed(a)
    store = MemoryStorage()
    a.link(ids["ws"], store).sync()
    b.link(ids["ws"], store).sync()
    with a.use():
        notes.set_note("node", ids["node"], "A's version")
    with b.use():
        notes.set_note("node", ids["node"], "B's version")
    a.sync(); b.sync(); a.sync(); b.sync()
    with a.use():
        text_a = notes.get_note("node", ids["node"])["md"]
    with b.use():
        text_b = notes.get_note("node", ids["node"])["md"]
    assert text_a == text_b
    assert "A's version" in text_a and "B's version" in text_a and "Conflicted copy" in text_a


def test_private_items_stay_in_private_scope(devices):
    from app import notes

    a, b = devices
    ids = _seed(a)
    shared, private_a = MemoryStorage(), MemoryStorage()
    a.link(ids["ws"], shared).link(ids["ws"], private_a, private=True).sync()
    b.link(ids["ws"], shared).sync()  # a collaborator: shared scope only
    assert b.one("SELECT 1 FROM highlights WHERE id = ?", (ids["hl"],))

    with a.use() as db:
        db.update_highlight(ids["hl"], visibility="private")
        notes.set_note("highlight", ids["hl"], "my highlight note", visibility="private")
    a.sync(); b.sync()
    assert b.one("SELECT 1 FROM highlights WHERE id = ?", (ids["hl"],)) is None
    assert b.one("SELECT 1 FROM notes WHERE kind = 'highlight'") is None
    assert a.one("SELECT 1 FROM highlights WHERE id = ?", (ids["hl"],))  # author keeps it

    # The author's second device (private scope linked) still gets it.
    c = Device(a.root.parent / "c", "phone")
    c.link(ids["ws"], shared).link(ids["ws"], private_a, private=True).sync()
    assert c.one("SELECT visibility FROM highlights WHERE id = ?", (ids["hl"],))["visibility"] == "private"


def test_moving_a_document_moves_its_tree(devices):
    a, b = devices
    ids = _seed(a)
    s1, s2 = MemoryStorage(), MemoryStorage()
    with a.use() as db:
        ws2 = db.create_workspace("Other")["id"]
    a.link(ids["ws"], s1).link(ws2, s2).sync()
    b.link(ids["ws"], s1).link(ws2, s2).sync()
    with a.use() as db:
        db.move_document_to_workspace(ids["doc"], ws2)
    a.sync(); b.sync()
    assert b.one("SELECT workspace_id FROM documents WHERE id = ?", (ids["doc"],))["workspace_id"] == ws2
    assert b.one("SELECT 1 FROM highlights WHERE id = ?", (ids["hl"],))
    assert b.one("SELECT 1 FROM nodes WHERE id = ?", (ids["node"],))

    # A device that only follows the first workspace loses the moved paper.
    c = Device(a.root.parent / "c", "c")
    c.link(ids["ws"], s1).sync()
    assert c.one("SELECT 1 FROM documents WHERE id = ?", (ids["doc"],)) is None


def test_snapshot_bootstrap_after_compaction(devices, monkeypatch):
    from app.sync import engine

    a, b = devices
    ids = _seed(a)
    store = MemoryStorage()
    monkeypatch.setattr(engine, "SNAPSHOT_EVERY", 2)
    a.link(ids["ws"], store)
    for i in range(4):
        with a.use() as db:
            db.update_workspace(ids["ws"], title=f"title {i}")
        a.sync()
    batches = store.list(f".sync/devices/{a.syncer().device_id}/changes")
    assert len(batches) < 4  # compacted (no other device holds a cursor)
    b.link(ids["ws"], store).sync()
    assert b.one("SELECT title FROM workspaces")["title"] == "title 3"
    assert b.one("SELECT 1 FROM highlights WHERE id = ?", (ids["hl"],))
    assert (b.paths.upload_dir / ids["file"] / "paper.pdf").read_bytes() == PDF


def test_compaction_waits_for_active_devices(devices, monkeypatch):
    from app.sync import engine

    a, b = devices
    ids = _seed(a)
    store = MemoryStorage()
    monkeypatch.setattr(engine, "SNAPSHOT_EVERY", 1)
    a.link(ids["ws"], store).sync()
    b.link(ids["ws"], store).sync()  # B writes device.json with its cursor
    with a.use() as db:
        db.update_workspace(ids["ws"], title="unseen by B")
    a.sync()
    a_dev = a.syncer().device_id
    assert store.list(f".sync/devices/{a_dev}/changes")  # B hasn't read it: kept
    b.sync()
    assert b.one("SELECT title FROM workspaces")["title"] == "unseen by B"


def test_viewer_pulls_but_never_writes(devices):
    a, b = devices
    ids = _seed(a)
    store = MemoryStorage()
    a.link(ids["ws"], store).sync()
    viewer_view = MemoryStorage(writable=False)
    viewer_view.files, viewer_view.blobs, viewer_view.names = store.files, store.blobs, store.names
    b.link(ids["ws"], viewer_view, writable=False).sync()
    assert b.one("SELECT 1 FROM documents WHERE id = ?", (ids["doc"],))
    with b.use() as db:
        db.update_workspace(ids["ws"], title="viewer edit")
    before = dict(store.files)
    report = b.sync()
    assert store.files == before and not report.errors


def test_revoked_scope_is_reported(devices):
    a, _ = devices
    ids = _seed(a)
    store = MemoryStorage()
    a.link(ids["ws"], store).sync()
    store.revoked = True
    report = a.sync()
    assert report.revoked == [ids["ws"]]
