"""Google sign-in (OAuth 2.0 + PKCE), a thin Drive v3 client, and Drive-backed sync storage.

Layout in the user's Drive::

    Read Paper/                         app root folder   (appProperties rpKind=root)
    ├─ <Workspace title>/               one per workspace (rpKind=workspace, rpWorkspace=<id>)
    │   ├─ <Paper title>.pdf            blobs, human-named (rpKind=blob, rpBlob=<sha256>)
    │   └─ .sync/...                    engine files (library.json, devices/, snapshots/)
    └─ .private/<workspace id>/         this user's private highlights/notes for that workspace

Scopes: ``drive.file`` (the app sees only files it created or the user opened with it) is enough
for syncing your own devices. Seeing files that *collaborators' apps* create inside a shared
folder needs the full ``drive`` scope — enabled with ``READPAPER_DRIVE_SHARING=1``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import secrets
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from .storage import AccessRevoked, ReadOnly, StorageError

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
FOLDER_MIME = "application/vnd.google-apps.folder"
SCOPE_FILE = "https://www.googleapis.com/auth/drive.file"
SCOPE_FULL = "https://www.googleapis.com/auth/drive"
RESUMABLE_THRESHOLD = 5 * 1024 * 1024
ROOT_NAME = "Read Paper"


def client_id() -> str:
    return os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "").strip()


def client_secret() -> str:
    # "Desktop app" clients have a secret that is not actually confidential (Google documents
    # this); "Web application" clients need theirs kept server-side.
    return os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()


def sharing_enabled() -> bool:
    return os.environ.get("READPAPER_DRIVE_SHARING", "").strip().lower() in {"1", "true", "yes", "on"}


def drive_scope() -> str:
    return SCOPE_FULL if sharing_enabled() else SCOPE_FILE


def configured() -> bool:
    return bool(client_id())


class AuthError(Exception):
    """The refresh token is invalid or revoked: the user must reconnect."""


class NotFound(StorageError):
    pass


class Forbidden(StorageError):
    pass


# ── OAuth ─────────────────────────────────────────────────────────────────

_pending: Dict[str, Tuple[str, str, float]] = {}  # state -> (verifier, redirect_uri, created)
_pending_lock = threading.Lock()
PENDING_TTL = 15 * 60


def build_auth_url(redirect_uri: str, login_hint: str = "") -> str:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    now = time.time()
    with _pending_lock:
        for key in [k for k, v in _pending.items() if now - v[2] > PENDING_TTL]:
            _pending.pop(key, None)
        _pending[state] = (verifier, redirect_uri, now)
    params = {
        "client_id": client_id(),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": f"openid email {drive_scope()}",
        "access_type": "offline",
        "prompt": "consent",          # always return a refresh token
        "include_granted_scopes": "true",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


def exchange_code(code: str, state: str, http: Optional[httpx.Client] = None) -> Dict[str, Any]:
    """Trade the callback's code for tokens. Returns {refresh_token, access_token, expires_in,
    email, scope}. Raises AuthError on a bad/expired state or a rejected code."""
    with _pending_lock:
        pending = _pending.pop(state, None)
    if not pending or time.time() - pending[2] > PENDING_TTL:
        raise AuthError("Sign-in expired or was started elsewhere. Try connecting again.")
    verifier, redirect_uri, _ = pending
    http = http or httpx.Client(timeout=30)
    resp = http.post(TOKEN_URL, data={
        "code": code,
        "client_id": client_id(),
        "client_secret": client_secret(),
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    })
    if resp.status_code != 200:
        raise AuthError(f"Google rejected the sign-in: {resp.text[:200]}")
    tokens = resp.json()
    if not tokens.get("refresh_token"):
        raise AuthError("Google returned no refresh token; remove the app's access in your Google account and retry.")
    info = http.get(USERINFO_URL, headers={"Authorization": f"Bearer {tokens['access_token']}"})
    email = (info.json() if info.status_code == 200 else {}).get("email") or ""
    if not email:
        raise AuthError("Could not read the Google account's email address.")
    tokens["email"] = email.lower()
    return tokens


class TokenSource:
    """Hands out access tokens, refreshing with the stored refresh token as needed."""

    def __init__(self, refresh_token: str, http: Optional[httpx.Client] = None) -> None:
        self.refresh_token = refresh_token
        self.http = http or httpx.Client(timeout=30)
        self._access: Optional[str] = None
        self._expires = 0.0
        self._lock = threading.Lock()

    def seed(self, access_token: str, expires_in: int) -> None:
        self._access, self._expires = access_token, time.time() + int(expires_in) - 60

    def __call__(self, force: bool = False) -> str:
        with self._lock:
            if self._access and not force and time.time() < self._expires:
                return self._access
            try:
                resp = self.http.post(TOKEN_URL, data={
                    "client_id": client_id(),
                    "client_secret": client_secret(),
                    "refresh_token": self.refresh_token,
                    "grant_type": "refresh_token",
                })
            except httpx.HTTPError as exc:
                raise StorageError(f"token refresh failed: {exc}") from exc
            if resp.status_code in (400, 401):
                raise AuthError("Google access was revoked or expired. Reconnect Google Drive.")
            if resp.status_code != 200:
                raise StorageError(f"token refresh failed: HTTP {resp.status_code}")
            data = resp.json()
            self.seed(data["access_token"], data.get("expires_in", 3600))
            return self._access  # type: ignore[return-value]


def revoke(refresh_token: str) -> None:
    try:
        httpx.post("https://oauth2.googleapis.com/revoke", data={"token": refresh_token}, timeout=15)
    except httpx.HTTPError:
        pass


# ── Drive v3 client ───────────────────────────────────────────────────────

def _q(value: str) -> str:
    """Quote a string literal for a Drive query."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


FILE_FIELDS = "id,name,mimeType,appProperties,createdTime,trashed,webViewLink,capabilities(canEdit),owners(emailAddress)"


class DriveClient:
    def __init__(self, token: Callable[..., str], http: Optional[httpx.Client] = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.token = token
        self.http = http or httpx.Client(timeout=httpx.Timeout(60, connect=15))
        self._sleep = sleep

    def _request(self, method: str, url: str, *, headers: Optional[Dict[str, str]] = None, **kw: Any) -> httpx.Response:
        """One Drive call with auth, a single token refresh on 401, and exponential backoff on
        429 / 5xx / rate-limit 403s. Maps 404 → NotFound and other 403s → Forbidden."""
        delay, force_refresh, refreshed = 1.0, False, False
        for attempt in range(5):
            hdrs = {**(headers or {}), "Authorization": f"Bearer {self.token(force=force_refresh)}"}
            force_refresh = False
            try:
                resp = self.http.request(method, url, headers=hdrs, **kw)
            except httpx.HTTPError as exc:
                if attempt == 4:
                    raise StorageError(f"Drive unreachable: {exc}") from exc
                self._sleep(delay)
                delay *= 2
                continue
            if resp.status_code == 401 and not refreshed:
                force_refresh = refreshed = True
                continue
            if resp.status_code == 429 or resp.status_code >= 500 or (
                resp.status_code == 403 and "ateLimit" in resp.text
            ):
                if attempt == 4:
                    raise StorageError(f"Drive busy: HTTP {resp.status_code}")
                self._sleep(delay)
                delay *= 2
                continue
            if resp.status_code == 404:
                raise NotFound(resp.text[:200])
            if resp.status_code == 403:
                raise Forbidden(resp.text[:200])
            if resp.status_code >= 400:
                raise StorageError(f"Drive error HTTP {resp.status_code}: {resp.text[:200]}")
            return resp
        raise StorageError("Drive request failed")

    def query(self, q: str, fields: str = FILE_FIELDS, order: str = "createdTime") -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        token = None
        while True:
            params = {
                "q": q, "fields": f"nextPageToken,files({fields})", "pageSize": 1000, "orderBy": order,
                "supportsAllDrives": "true", "includeItemsFromAllDrives": "true", "spaces": "drive",
            }
            if token:
                params["pageToken"] = token
            data = self._request("GET", f"{DRIVE}/files", params=params).json()
            out += data.get("files", [])
            token = data.get("nextPageToken")
            if not token:
                return out

    def children(self, parent_id: str, extra: str = "") -> List[Dict[str, Any]]:
        q = f"{_q(parent_id)} in parents and trashed = false"
        return self.query(q + (f" and {extra}" if extra else ""))

    def find(self, parent_id: str, name: str) -> Optional[Dict[str, Any]]:
        found = self.children(parent_id, f"name = {_q(name)}")
        return found[0] if found else None

    def find_by_props(self, props: Dict[str, str], parent_id: Optional[str] = None, extra: str = "") -> List[Dict[str, Any]]:
        parts = [f"appProperties has {{ key={_q(k)} and value={_q(v)} }}" for k, v in props.items()]
        parts.append("trashed = false")
        if parent_id:
            parts.append(f"{_q(parent_id)} in parents")
        if extra:
            parts.append(extra)
        return self.query(" and ".join(parts))

    def get(self, file_id: str, fields: str = FILE_FIELDS) -> Dict[str, Any]:
        return self._request("GET", f"{DRIVE}/files/{file_id}", params={"fields": fields, "supportsAllDrives": "true"}).json()

    def create_folder(self, name: str, parent_id: Optional[str], props: Optional[Dict[str, str]] = None) -> str:
        meta: Dict[str, Any] = {"name": name, "mimeType": FOLDER_MIME}
        if parent_id:
            meta["parents"] = [parent_id]
        if props:
            meta["appProperties"] = props
        return self._request("POST", f"{DRIVE}/files", params={"supportsAllDrives": "true", "fields": "id"}, json=meta).json()["id"]

    def upload(self, name: str, parent_id: Optional[str], data: bytes, mime: Optional[str] = None,
               props: Optional[Dict[str, str]] = None, file_id: Optional[str] = None) -> str:
        mime = mime or mimetypes.guess_type(name)[0] or "application/octet-stream"
        meta: Dict[str, Any] = {} if file_id else {"name": name}
        if parent_id and not file_id:
            meta["parents"] = [parent_id]
        if props:
            meta["appProperties"] = props
        method = "PATCH" if file_id else "POST"
        url = f"{UPLOAD}/files" + (f"/{file_id}" if file_id else "")
        params = {"supportsAllDrives": "true", "fields": "id"}
        if len(data) > RESUMABLE_THRESHOLD:
            start = self._request(method, url, params={**params, "uploadType": "resumable"}, json=meta,
                                  headers={"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(len(data))})
            session = start.headers["Location"]
            return self._request("PUT", session, content=data, headers={"Content-Type": mime}).json()["id"]
        boundary = "rp" + secrets.token_hex(12)
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
            f"--{boundary}\r\nContent-Type: {mime}\r\n\r\n"
        ).encode("utf-8") + data + f"\r\n--{boundary}--".encode("utf-8")
        return self._request(method, url, params={**params, "uploadType": "multipart"}, content=body,
                             headers={"Content-Type": f"multipart/related; boundary={boundary}"}).json()["id"]

    def download(self, file_id: str) -> bytes:
        return self._request("GET", f"{DRIVE}/files/{file_id}", params={"alt": "media", "supportsAllDrives": "true"}).content

    def update(self, file_id: str, **meta: Any) -> None:
        self._request("PATCH", f"{DRIVE}/files/{file_id}", params={"supportsAllDrives": "true", "fields": "id"}, json=meta)

    def delete(self, file_id: str) -> None:
        try:
            self._request("DELETE", f"{DRIVE}/files/{file_id}", params={"supportsAllDrives": "true"})
        except NotFound:
            pass

    # permissions (sharing)
    def permissions(self, file_id: str) -> List[Dict[str, Any]]:
        data = self._request("GET", f"{DRIVE}/files/{file_id}/permissions", params={
            "fields": "permissions(id,type,role,emailAddress,displayName)", "supportsAllDrives": "true",
        }).json()
        return data.get("permissions", [])

    def add_permission(self, file_id: str, role: str, email: Optional[str] = None, notify: bool = True,
                       message: str = "") -> Dict[str, Any]:
        body: Dict[str, Any] = {"role": role, "type": "user" if email else "anyone"}
        params: Dict[str, Any] = {"supportsAllDrives": "true", "fields": "id,type,role,emailAddress,displayName"}
        if email:
            body["emailAddress"] = email
            params["sendNotificationEmail"] = "true" if notify else "false"
            if notify and message:
                params["emailMessage"] = message
        return self._request("POST", f"{DRIVE}/files/{file_id}/permissions", params=params, json=body).json()

    def remove_permission(self, file_id: str, permission_id: str) -> None:
        self._request("DELETE", f"{DRIVE}/files/{file_id}/permissions/{permission_id}", params={"supportsAllDrives": "true"})


# ── folders ──

def ensure_root(client: DriveClient) -> str:
    found = client.find_by_props({"rpKind": "root"}, extra="'me' in owners")
    if found:
        return found[0]["id"]
    return client.create_folder(ROOT_NAME, None, {"rpKind": "root"})


def ensure_child_folder(client: DriveClient, parent_id: str, name: str, props: Dict[str, str]) -> str:
    found = client.find_by_props(props, parent_id=parent_id)
    if found:
        return found[0]["id"]
    return client.create_folder(name, parent_id, props)


def folder_name(title: str) -> str:
    cleaned = "".join(ch for ch in (title or "") if ch not in '/\\\x00').strip()
    return cleaned[:120] or "Untitled workspace"


def parse_folder_link(link: str) -> Optional[str]:
    """Extract a folder id from a Drive URL (…/folders/<id>, ?id=<id>) or a bare id."""
    link = (link or "").strip()
    if not link:
        return None
    if "/" not in link and "?" not in link:
        return link if all(c.isalnum() or c in "-_" for c in link) else None
    parsed = urllib.parse.urlparse(link)
    parts = [p for p in parsed.path.split("/") if p]
    if "folders" in parts and parts.index("folders") + 1 < len(parts):
        return parts[parts.index("folders") + 1]
    qid = urllib.parse.parse_qs(parsed.query).get("id")
    return qid[0] if qid else None


# ── storage ──

class DriveStorage:
    """:class:`app.sync.storage.Storage` over one Drive folder (a scope root)."""

    def __init__(self, client: DriveClient, root_id: str) -> None:
        self.client = client
        self.root_id = root_id
        self._folders: Dict[str, str] = {"": root_id}
        self._lock = threading.Lock()

    def probe(self) -> Dict[str, Any]:
        """Root metadata; raises AccessRevoked if it's gone or no longer shared with us."""
        try:
            meta = self.client.get(self.root_id)
        except (NotFound, Forbidden) as exc:
            raise AccessRevoked(str(exc)) from exc
        if meta.get("trashed"):
            raise AccessRevoked("folder is in the trash")
        return meta

    def _wrap(self, fn: Callable[[], Any], write: bool = False) -> Any:
        try:
            return fn()
        except Forbidden as exc:
            if write:
                raise ReadOnly(str(exc)) from exc
            raise AccessRevoked(str(exc)) from exc

    def _folder(self, rel: str, create: bool) -> Optional[str]:
        rel = rel.strip("/")
        with self._lock:
            if rel in self._folders:
                return self._folders[rel]
        parent_rel, _, name = rel.rpartition("/")
        parent = self._folder(parent_rel, create)
        if parent is None:
            return None
        found = self.client.find(parent, name)
        if found:
            folder_id = found["id"]
        elif create:
            folder_id = self.client.create_folder(name, parent)
        else:
            return None
        with self._lock:
            self._folders[rel] = folder_id
        return folder_id

    def _split(self, path: str) -> Tuple[str, str]:
        parent, _, name = path.strip("/").rpartition("/")
        return parent, name

    def read(self, path: str) -> Optional[bytes]:
        def run():
            parent, name = self._split(path)
            folder = self._folder(parent, create=False)
            if folder is None:
                return None
            found = self.client.find(folder, name)
            return self.client.download(found["id"]) if found else None
        return self._wrap(run)

    def write(self, path: str, data: bytes) -> None:
        def run():
            parent, name = self._split(path)
            folder = self._folder(parent, create=True)
            found = self.client.find(folder, name)
            self.client.upload(name, folder, data, "application/octet-stream", file_id=found["id"] if found else None)
        self._wrap(run, write=True)

    def list(self, prefix: str) -> List[str]:
        def run():
            folder = self._folder(prefix, create=False)
            if folder is None:
                return []
            return sorted({f["name"] for f in self.client.children(folder)})
        return self._wrap(run)

    def delete(self, path: str) -> None:
        def run():
            parent, name = self._split(path)
            folder = self._folder(parent, create=False)
            if folder is None:
                return
            found = self.client.find(folder, name)
            if found:
                self.client.delete(found["id"])
        self._wrap(run, write=True)

    def _blob(self, sha: str) -> Optional[Dict[str, Any]]:
        found = self.client.find_by_props({"rpKind": "blob", "rpBlob": sha}, parent_id=self.root_id)
        return found[0] if found else None

    def has_blob(self, sha: str) -> bool:
        return self._wrap(lambda: self._blob(sha) is not None)

    def put_blob(self, sha: str, data: bytes, display_name: str) -> None:
        self._wrap(lambda: self.client.upload(display_name or sha, self.root_id, data,
                                              props={"rpKind": "blob", "rpBlob": sha}), write=True)

    def get_blob(self, sha: str) -> Optional[bytes]:
        def run():
            found = self._blob(sha)
            return self.client.download(found["id"]) if found else None
        return self._wrap(run)

    def rename_blob(self, sha: str, display_name: str) -> None:
        def run():
            found = self._blob(sha)
            if found and display_name and found.get("name") != display_name:
                self.client.update(found["id"], name=display_name)
        try:
            self._wrap(run, write=True)
        except ReadOnly:
            pass  # a collaborator can't rename the owner's file; harmless

    def delete_blob(self, sha: str) -> None:
        def run():
            found = self._blob(sha)
            if found:
                self.client.delete(found["id"])
        self._wrap(run, write=True)

    def list_blobs(self) -> List[str]:
        return self._wrap(lambda: sorted({
            (f.get("appProperties") or {}).get("rpBlob", "")
            for f in self.client.find_by_props({"rpKind": "blob"}, parent_id=self.root_id)
        } - {""}))
