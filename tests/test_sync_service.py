"""SyncService end to end over the fake Drive: own devices, sharing, revocation, routes."""
from __future__ import annotations

import pytest

from app.sync.service import SyncService
from tests.fake_drive import FakeDrive
from tests.sync_helpers import Device
from tests.test_sync_engine import PDF, _seed


def _service(drive, monkeypatch):
    svc = SyncService(client_factory=lambda token: drive.client(token), device_name="test")
    monkeypatch.setattr(svc, "start", lambda: None)  # tests call tick() themselves
    return svc


def _connect(dev, svc, email):
    with dev.use():
        svc.connect({"email": email, "refresh_token": email})  # the fake uses the token as the user


def _tick(dev, svc):
    with dev.use():
        return svc.tick()


def test_connect_links_every_workspace_into_a_visible_folder(tmp_path, monkeypatch):
    drive = FakeDrive()
    a = Device(tmp_path / "a", "a")
    ids = _seed(a)
    svc = _service(drive, monkeypatch)
    _connect(a, svc, "alice@x.com")
    result = _tick(a, svc)
    assert not result["errors"]
    names = {f["name"] for f in drive.files.values()}
    assert {"Read Paper", "Reading group", "paper.pdf", ".sync", ".private"} <= names
    with a.use():
        status = svc.status()
        assert status["connected"] and status["email"] == "alice@x.com"
        assert [l["role"] for l in status["links"]] == ["owner"]
        assert a.one("SELECT created_by FROM highlights")["created_by"] == "alice@x.com"  # backfilled

    # A second device of the same account finds the same folder and gets everything.
    a2 = Device(tmp_path / "a2", "a2")
    svc2 = _service(drive, monkeypatch)
    _connect(a2, svc2, "alice@x.com")
    _tick(a2, svc2)  # discovers Alice's existing workspace folder by itself
    with a2.use():
        assert [l["role"] for l in svc2.links()] == ["owner"]
    assert a2.one("SELECT title FROM documents")["title"] == "paper.pdf"
    f = a2.one("SELECT path FROM files WHERE id = ?", (ids["file"],))
    assert (a2.paths.work_dir / f["path"]).read_bytes() == PDF


def test_share_join_collaborate_and_revoke(tmp_path, monkeypatch):
    drive = FakeDrive()
    a, b = Device(tmp_path / "a", "alice"), Device(tmp_path / "b", "bob")
    ids = _seed(a)
    alice, bob = _service(drive, monkeypatch), _service(drive, monkeypatch)
    _connect(a, alice, "alice@x.com")
    _tick(a, alice)
    with a.use():
        shared = alice.share(ids["ws"], "writer", email="bob@x.com")
    perm_id = [p for p in shared["permissions"] if p.get("emailAddress") == "bob@x.com"][0]["id"]

    _connect(b, bob, "bob@x.com")
    with b.use():
        offered = bob.shared_with_me()
        assert [o["title"] for o in offered] == ["Reading group"] and offered[0]["can_edit"]
        link = bob.join(offered[0]["folder_id"])
        assert link["role"] == "writer" and link["joined"] == 1
    _tick(b, bob)
    assert b.one("SELECT title FROM workspaces")["title"] == "Reading group"

    # Bob highlights something; Alice sees it, attributed to Bob.
    with b.use() as db:
        hl = db.create_highlight(ids["doc"], 1, [], "bob's quote")
        private = db.create_highlight(ids["doc"], 1, [], "bob only", visibility="private")
    _tick(b, bob)
    _tick(a, alice)
    row = a.one("SELECT created_by FROM highlights WHERE id = ?", (hl["id"],))
    assert row["created_by"] == "bob@x.com"
    assert a.one("SELECT 1 FROM highlights WHERE id = ?", (private["id"],)) is None

    # Alice revokes: Bob's copy disappears on his next sync; Alice's stays.
    with a.use():
        alice.unshare(ids["ws"], perm_id)
    result = _tick(b, bob)
    assert result["revoked"] == [ids["ws"]]
    assert b.one("SELECT 1 FROM workspaces") is None and b.one("SELECT 1 FROM documents") is None
    assert not list((b.paths.upload_dir).glob("*/*.pdf"))
    assert a.one("SELECT 1 FROM highlights WHERE id = ?", (hl["id"],))


def test_viewer_role_is_read_only(tmp_path, monkeypatch):
    drive = FakeDrive()
    a, b = Device(tmp_path / "a", "alice"), Device(tmp_path / "b", "bob")
    ids = _seed(a)
    alice, bob = _service(drive, monkeypatch), _service(drive, monkeypatch)
    _connect(a, alice, "alice@x.com")
    _tick(a, alice)
    with a.use():
        alice.share(ids["ws"], "reader", email="bob@x.com")
        folder = alice.links()[0]["shared_folder"]
    _connect(b, bob, "bob@x.com")
    with b.use():
        assert bob.join(folder)["role"] == "reader"
        with pytest.raises(PermissionError):
            bob.share(ids["ws"], "reader", email="eve@x.com")
    result = _tick(b, bob)
    assert not result["errors"]
    assert b.one("SELECT 1 FROM documents WHERE id = ?", (ids["doc"],))


def test_unlink_own_workspace_stops_auto_linking(tmp_path, monkeypatch):
    drive = FakeDrive()
    a = Device(tmp_path / "a", "a")
    ids = _seed(a)
    svc = _service(drive, monkeypatch)
    _connect(a, svc, "alice@x.com")
    _tick(a, svc)
    with a.use():
        svc.unlink(ids["ws"])
    _tick(a, svc)
    with a.use():
        assert svc.links() == []
    assert a.one("SELECT 1 FROM workspaces")  # still here locally


def test_disconnect_stops_capture(tmp_path, monkeypatch):
    drive = FakeDrive()
    a = Device(tmp_path / "a", "a")
    _seed(a)
    svc = _service(drive, monkeypatch)
    _connect(a, svc, "alice@x.com")
    _tick(a, svc)
    with a.use() as db:
        svc.disconnect()
        db.create_workspace("after")
        assert not svc.account()["connected"]
    assert a.query("SELECT * FROM sync_outbox") == [] and a.query("SELECT * FROM sync_links") == []


def test_routes(client, monkeypatch):
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_ID", raising=False)
    status = client.get("/api/sync/status").json()
    assert status["configured"] is False and status["connected"] is False
    assert client.post("/api/sync/google/connect").status_code == 400
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    url = client.post("/api/sync/google/connect").json()["auth_url"]
    assert "redirect_uri=http%3A%2F%2Ftestserver%2Fapi%2Fsync%2Fgoogle%2Fcallback" in url
    bad = client.get("/api/sync/google/callback?code=x&state=forged")
    assert bad.status_code == 400 and "not connected" in bad.text
    assert client.post("/api/sync/now").status_code == 400
    assert client.post("/api/sync/shared/join", json={"link": ""}).status_code == 400


def test_deleted_workspace_is_not_rediscovered(tmp_path, monkeypatch):
    drive = FakeDrive()
    a, a2 = Device(tmp_path / "a", "a"), Device(tmp_path / "a2", "a2")
    ids = _seed(a)
    svc, svc2 = _service(drive, monkeypatch), _service(drive, monkeypatch)
    _connect(a, svc, "alice@x.com")
    _tick(a, svc)
    _connect(a2, svc2, "alice@x.com")
    _tick(a2, svc2)
    assert a2.one("SELECT 1 FROM workspaces WHERE id = ?", (ids["ws"],))
    with a.use() as db:
        db.delete_workspace(ids["ws"])
    _tick(a, svc)
    _tick(a2, svc2)
    assert a2.one("SELECT 1 FROM workspaces") is None and a2.one("SELECT 1 FROM documents") is None
    _tick(a2, svc2)
    with a2.use():
        assert svc2.links() == []
