"""Drive storage + OAuth helpers, against an in-memory fake of the Drive REST API."""
from __future__ import annotations

import urllib.parse

import httpx
import pytest

from app.sync import google
from app.sync.google import DriveStorage, ensure_child_folder, ensure_root, parse_folder_link
from app.sync.storage import AccessRevoked, ReadOnly
from tests.fake_drive import FakeDrive
from tests.sync_helpers import Device
from tests.test_sync_engine import PDF, _seed


def test_storage_roundtrip_and_human_named_blobs():
    drive = FakeDrive()
    client = drive.client("alice@x.com")
    root = ensure_root(client)
    assert ensure_root(client) == root  # idempotent
    ws = ensure_child_folder(client, root, "Papers", {"rpKind": "workspace", "rpWorkspace": "w1"})
    st = DriveStorage(client, ws)
    st.write(".sync/devices/d1/changes/0000000001.jsonl.gz", b"one")
    st.write(".sync/devices/d1/changes/0000000001.jsonl.gz", b"two")  # overwrite in place
    assert st.read(".sync/devices/d1/changes/0000000001.jsonl.gz") == b"two"
    assert st.list(".sync/devices") == ["d1"]
    assert st.read(".sync/missing/x") is None and st.list(".sync/nope") == []
    st.put_blob("abc123", b"pdf", "Attention.pdf")
    assert st.has_blob("abc123") and st.get_blob("abc123") == b"pdf"
    st.rename_blob("abc123", "Transformers.pdf")
    names = {f["name"] for f in drive.files.values() if f["parents"] == [ws]}
    assert "Transformers.pdf" in names  # visible, human-named
    assert st.list_blobs() == ["abc123"]
    st.delete(".sync/devices/d1/changes/0000000001.jsonl.gz")
    assert st.read(".sync/devices/d1/changes/0000000001.jsonl.gz") is None


def test_large_upload_uses_resumable_session(monkeypatch):
    drive = FakeDrive()
    client = drive.client("a@x.com")
    monkeypatch.setattr(google, "RESUMABLE_THRESHOLD", 10)
    st = DriveStorage(client, ensure_root(client))
    st.put_blob("big", b"x" * 100, "big.pdf")
    assert st.get_blob("big") == b"x" * 100


def test_two_devices_sync_through_drive(tmp_path):
    drive = FakeDrive()
    a, b = Device(tmp_path / "a", "a"), Device(tmp_path / "b", "b")
    ids = _seed(a)
    client = drive.client("alice@x.com")
    folder = ensure_child_folder(client, ensure_root(client), "Reading group", {"rpKind": "workspace", "rpWorkspace": ids["ws"]})
    a.link(ids["ws"], DriveStorage(client, folder)).sync()
    b.link(ids["ws"], DriveStorage(drive.client("alice@x.com"), folder)).sync()
    f = b.one("SELECT path FROM files WHERE id = ?", (ids["file"],))
    assert (b.paths.work_dir / f["path"]).read_bytes() == PDF
    assert b.one("SELECT answer FROM nodes WHERE id = ?", (ids["node"],))["answer"] == "An answer"


def test_sharing_reader_writer_and_revoke(tmp_path):
    drive = FakeDrive()
    alice = drive.client("alice@x.com")
    root = ensure_root(alice)
    folder = ensure_child_folder(alice, root, "W", {"rpKind": "workspace", "rpWorkspace": "w"})
    DriveStorage(alice, folder).write(".sync/library.json", b"{}")

    bob = drive.client("bob@x.com")
    with pytest.raises(AccessRevoked):
        DriveStorage(bob, folder).probe()
    perm = alice.add_permission(folder, "reader", "bob@x.com")
    st = DriveStorage(bob, folder)
    assert st.probe()["capabilities"]["canEdit"] is False
    assert st.read(".sync/library.json") == b"{}"
    with pytest.raises(ReadOnly):
        st.write(".sync/devices/bob/device.json", b"{}")
    shared = bob.query("sharedWithMe and mimeType = 'application/vnd.google-apps.folder' and "
                       "appProperties has { key='rpKind' and value='workspace' }")
    assert [s["id"] for s in shared] == [folder]

    alice.remove_permission(folder, perm["id"])
    with pytest.raises(AccessRevoked):
        DriveStorage(bob, folder).probe()


def test_parse_folder_link():
    assert parse_folder_link("https://drive.google.com/drive/folders/1AbC_d-9?usp=sharing") == "1AbC_d-9"
    assert parse_folder_link("https://drive.google.com/open?id=XyZ") == "XyZ"
    assert parse_folder_link("XyZ") == "XyZ"
    assert parse_folder_link("not a link at all") is None


def test_drive_query_quotes_names():
    drive = FakeDrive()
    client = drive.client("a@x.com")
    root = ensure_root(client)
    client.create_folder("O'Brien \\ notes", root)
    assert client.find(root, "O'Brien \\ notes") is not None


def test_retries_then_maps_errors():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503)
        if calls["n"] == 2:
            return httpx.Response(401)
        return httpx.Response(200, json={"files": []})

    tokens = []
    client = google.DriveClient(lambda force=False: tokens.append(force) or "t",
                                http=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)
    assert client.query("trashed = false") == []
    assert True in tokens  # the 401 forced a token refresh


def test_auth_url_and_code_exchange(monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    url = google.build_auth_url("http://127.0.0.1:9/api/sync/google/callback")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert q["code_challenge_method"] == ["S256"] and q["access_type"] == ["offline"]
    assert google.SCOPE_FILE in q["scope"][0]
    state = q["state"][0]

    def handler(req):
        if req.url.path == "/token":
            form = urllib.parse.parse_qs(req.content.decode())
            assert form["code_verifier"][0] and form["redirect_uri"][0].endswith("/callback")
            return httpx.Response(200, json={"access_token": "at", "refresh_token": "rt", "expires_in": 3600})
        return httpx.Response(200, json={"email": "Alice@X.com"})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    tokens = google.exchange_code("code", state, http=http)
    assert tokens["refresh_token"] == "rt" and tokens["email"] == "alice@x.com"
    with pytest.raises(google.AuthError):
        google.exchange_code("code", state, http=http)  # state is single-use


def test_sharing_flag_widens_scope(monkeypatch):
    monkeypatch.setenv("READPAPER_DRIVE_SHARING", "1")
    assert google.drive_scope() == google.SCOPE_FULL
