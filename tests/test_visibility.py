"""Attribution (created_by) and shared/private visibility of highlights and notes."""
from __future__ import annotations


def _doc(db):
    from app.uploads import store_upload

    ws = db.create_workspace("w")
    f = store_upload("p.pdf", b"%PDF-1.4", "application/pdf", workspace_id=ws["id"])
    return ws, db.create_document(f["id"], "p.pdf", "p.pdf", 1, workspace_id=ws["id"])


def test_created_by_uses_linked_account_and_backfills(fresh_db):
    from app import notes

    _, doc = _doc(fresh_db)
    before = fresh_db.create_highlight(doc["id"], 0, [], "q")
    assert before["created_by"] is None
    fresh_db.set_local_setting("google_email", "me@example.com")
    after = fresh_db.create_highlight(doc["id"], 0, [], "q2")
    assert after["created_by"] == "me@example.com"
    assert notes.set_note("highlight", after["id"], "hi")["created_by"] == "me@example.com"
    fresh_db.backfill_created_by("me@example.com")
    assert fresh_db.get_highlight(before["id"])["created_by"] == "me@example.com"


def test_note_inherits_private_highlight(fresh_db):
    from app import notes

    _, doc = _doc(fresh_db)
    hl = fresh_db.create_highlight(doc["id"], 0, [], "q", visibility="private")
    assert hl["visibility"] == "private"
    assert notes.set_note("highlight", hl["id"], "secret")["visibility"] == "private"


def test_patch_highlight_visibility_moves_note(client):
    from app import db, notes

    _, doc = _doc(db)
    hl = client.post(f"/api/documents/{doc['id']}/highlights", json={"page": 0, "rects": [], "quote": "q"}).json()["highlight"]
    client.put(f"/api/notes/highlight/{hl['id']}", json={"md": "n"})
    resp = client.patch(f"/api/highlights/{hl['id']}", json={"visibility": "private"})
    assert resp.json()["highlight"]["visibility"] == "private"
    assert notes.get_note("highlight", hl["id"])["visibility"] == "private"
    assert client.patch(f"/api/highlights/{hl['id']}", json={"visibility": "nope"}).status_code == 400
