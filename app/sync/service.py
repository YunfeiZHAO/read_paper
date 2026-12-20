"""Background sync service: connects the Google account, links workspaces to Drive folders,
and runs the engine on a schedule (every ``INTERVAL`` seconds, ~``DEBOUNCE`` seconds after a
local change, and on demand).

Account state lives in ``local_settings`` (``google_email``, ``google_refresh_token`` —
encrypted, ``google_root`` / ``google_private_root`` folder ids). Which workspace syncs where
lives in ``sync_links``. Everything here is device-local.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from .. import config, db, secretbox
from ..utils import now_iso
from . import capture, google
from .engine import Paths, ScopeLink, Syncer, enqueue_workspace, scope_key, set_state
from .google import DriveClient, DriveStorage, ensure_child_folder, ensure_root
from .storage import AccessRevoked, StorageError

log = logging.getLogger("readpaper.sync")

INTERVAL = 60.0
DEBOUNCE = 5.0


def _default_client(refresh_token: str) -> DriveClient:
    return DriveClient(google.TokenSource(refresh_token))


class SyncService:
    def __init__(self, client_factory: Callable[[str], DriveClient] = _default_client,
                 device_name: str = "") -> None:
        self.client_factory = client_factory
        self.device_name = device_name or _default_device_name()
        self._client: Optional[DriveClient] = None
        self._client_token: Optional[str] = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._tick_lock = threading.Lock()
        self._due = 0.0
        self.running = False
        self.last_sync_at: Optional[str] = None
        self.last_error: Optional[str] = None
        # Bumped whenever a pass applied remote changes, so open pages know to refresh.
        self.remote_generation = 0

    # ── account ──
    def account(self) -> Dict[str, Any]:
        token = secretbox.decrypt(db.get_local_setting("google_refresh_token"))
        return {
            "connected": bool(token),
            "email": db.get_local_setting("google_email"),
            "token": token,
        }

    def connect(self, tokens: Dict[str, Any]) -> None:
        """Store a freshly authorized account and start syncing every workspace."""
        email = tokens["email"]
        previous = db.get_local_setting("google_email")
        if previous and previous != email:
            self._forget_links()  # another account's folders mean nothing to this one
        db.set_local_setting("google_email", email)
        db.set_local_setting("google_refresh_token", secretbox.encrypt(tokens["refresh_token"]))
        db.set_local_setting("google_scope", google.drive_scope())
        db.backfill_created_by(email)
        with db.DB_LOCK, db.db_connection() as conn:
            capture.enable_capture(conn)
        self._client = None
        self.last_error = None
        self.start()
        self.poke(0)

    def disconnect(self) -> None:
        token = self.account()["token"]
        if token:
            google.revoke(token)
        for key in ("google_refresh_token", "google_root", "google_private_root", "google_scope"):
            db.set_local_setting(key, None)
        self._forget_links()
        with db.DB_LOCK, db.db_connection() as conn:
            capture.disable_capture(conn)
        self._client = None

    def _forget_links(self) -> None:
        with db.DB_LOCK, db.db_connection() as conn:
            conn.execute("DELETE FROM sync_links")
            for prefix in ("cursor:", "bootstrapped:", "snapseq:", "nosync:"):
                conn.execute("DELETE FROM sync_state WHERE key LIKE ?", (prefix + "%",))

    def client(self) -> DriveClient:
        token = self.account()["token"]
        if not token:
            raise google.AuthError("Google Drive is not connected")
        if self._client is None or self._client_token != token:
            self._client, self._client_token = self.client_factory(token), token
        return self._client

    # ── scheduling ──
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="readpaper-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def poke(self, delay: float = DEBOUNCE) -> None:
        """Ask for a sync ``delay`` seconds from now (coalesces bursts of edits)."""
        due = time.monotonic() + delay
        if not self._due or due < self._due or delay == 0:
            self._due = due
        self._wake.set()

    def _loop(self) -> None:
        next_periodic = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            if (self._due and now >= self._due) or now >= next_periodic:
                self._due = 0.0
                next_periodic = now + INTERVAL
                if self.account()["connected"]:
                    try:
                        self.tick()
                    except Exception as exc:  # noqa: BLE001 — never kill the loop
                        log.exception("sync tick failed")
                        self.last_error = str(exc)
            wait_until = min(x for x in (self._due or next_periodic, next_periodic))
            self._wake.wait(timeout=max(0.2, wait_until - time.monotonic()))
            self._wake.clear()

    # ── links ──
    def links(self) -> List[Dict[str, Any]]:
        with db.DB_LOCK, db.db_connection() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT l.*, w.title AS title FROM sync_links l LEFT JOIN workspaces w ON w.id = l.workspace_id"
            ).fetchall()]

    def link_for(self, workspace_id: str) -> Optional[Dict[str, Any]]:
        with db.DB_LOCK, db.db_connection() as conn:
            row = conn.execute("SELECT * FROM sync_links WHERE workspace_id = ?", (workspace_id,)).fetchone()
        return dict(row) if row else None

    def _private_root(self, client: DriveClient) -> str:
        cached = db.get_local_setting("google_private_root")
        if cached:
            return cached
        root = self._root(client)
        folder = ensure_child_folder(client, root, ".private", {"rpKind": "privateRoot"})
        db.set_local_setting("google_private_root", folder)
        return folder

    def _root(self, client: DriveClient) -> str:
        cached = db.get_local_setting("google_root")
        if cached:
            return cached
        root = ensure_root(client)
        db.set_local_setting("google_root", root)
        return root

    def _private_folder(self, client: DriveClient, workspace_id: str) -> str:
        return ensure_child_folder(client, self._private_root(client), workspace_id,
                                   {"rpKind": "private", "rpWorkspace": workspace_id})

    def _discover_own_folders(self, client: DriveClient) -> None:
        """Link workspace folders this account created from another device (same Google project),
        so a new device gets every workspace without being told about each one."""
        root = self._root(client)
        found = client.find_by_props({"rpKind": "workspace"}, parent_id=root)
        with db.DB_LOCK, db.db_connection() as conn:
            known = {r[0] for r in conn.execute("SELECT workspace_id FROM sync_links")}
            skipped = {r[0][len("nosync:"):] for r in conn.execute("SELECT key FROM sync_state WHERE key LIKE 'nosync:%'")}
        for folder in found:
            ws = (folder.get("appProperties") or {}).get("rpWorkspace")
            if not ws or ws in known or ws in skipped:
                continue
            private = self._private_folder(client, ws)
            with db.DB_LOCK, db.db_connection() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO sync_links (workspace_id, shared_folder, private_folder, folder_title, role, "
                    "owner_email, joined, linked_at) VALUES (?, ?, ?, ?, 'owner', ?, 0, ?)",
                    (ws, folder["id"], private, folder.get("name"), db.get_local_setting("google_email"), now_iso()),
                )
            known.add(ws)

    def _link_own_workspaces(self, client: DriveClient) -> None:
        self._discover_own_folders(client)
        with db.DB_LOCK, db.db_connection() as conn:
            unlinked = conn.execute(
                "SELECT w.id, w.title FROM workspaces w WHERE w.id NOT IN (SELECT workspace_id FROM sync_links) "
                "AND NOT EXISTS (SELECT 1 FROM sync_state s WHERE s.key = 'nosync:' || w.id)"
            ).fetchall()
        for ws in unlinked:
            folder = ensure_child_folder(client, self._root(client), google.folder_name(ws["title"]),
                                         {"rpKind": "workspace", "rpWorkspace": ws["id"]})
            private = self._private_folder(client, ws["id"])
            with db.DB_LOCK, db.db_connection() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO sync_links (workspace_id, shared_folder, private_folder, folder_title, role, "
                    "owner_email, joined, linked_at) VALUES (?, ?, ?, ?, 'owner', ?, 0, ?)",
                    (ws["id"], folder, private, ws["title"], db.get_local_setting("google_email"), now_iso()),
                )
                enqueue_workspace(conn, ws["id"])

    def _rename_folders(self, client: DriveClient) -> None:
        for link in self.links():
            if link["role"] == "owner" and link.get("title") and link["title"] != link.get("folder_title"):
                try:
                    client.update(link["shared_folder"], name=google.folder_name(link["title"]))
                except StorageError:
                    continue
                with db.DB_LOCK, db.db_connection() as conn:
                    conn.execute("UPDATE sync_links SET folder_title = ? WHERE workspace_id = ?",
                                 (link["title"], link["workspace_id"]))

    def join(self, folder_id: str) -> Dict[str, Any]:
        """Start syncing a workspace folder someone shared with us."""
        client = self.client()
        try:
            meta = client.get(folder_id)
        except (google.NotFound, google.Forbidden):
            hint = "" if google.sharing_enabled() else (
                " Opening workspaces shared by other people needs READPAPER_DRIVE_SHARING=1 (full Drive access)."
            )
            raise LookupError("That folder isn't shared with this Google account." + hint)
        props = meta.get("appProperties") or {}
        workspace_id = props.get("rpWorkspace")
        if props.get("rpKind") != "workspace" or not workspace_id:
            raise ValueError("That folder is not a Read Paper workspace.")
        existing = self.link_for(workspace_id)
        if existing:
            return existing
        role = "writer" if (meta.get("capabilities") or {}).get("canEdit") else "reader"
        owner = ((meta.get("owners") or [{}])[0]).get("emailAddress")
        if owner and owner == db.get_local_setting("google_email"):
            role = "owner"
        private = self._private_folder(client, workspace_id)
        with db.DB_LOCK, db.db_connection() as conn:
            conn.execute("DELETE FROM sync_state WHERE key = ?", (f"nosync:{workspace_id}",))
            conn.execute(
                "INSERT INTO sync_links (workspace_id, shared_folder, private_folder, folder_title, role, owner_email, "
                "joined, linked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (workspace_id, folder_id, private, meta.get("name"), role, owner, 0 if role == "owner" else 1, now_iso()),
            )
        self.poke(0)
        return self.link_for(workspace_id) or {}

    def shared_with_me(self) -> List[Dict[str, Any]]:
        client = self.client()
        folders = client.query(
            "sharedWithMe and mimeType = 'application/vnd.google-apps.folder' and "
            "appProperties has { key='rpKind' and value='workspace' } and trashed = false"
        )
        linked = {l["shared_folder"] for l in self.links()}
        return [{
            "folder_id": f["id"],
            "title": f.get("name"),
            "owner": ((f.get("owners") or [{}])[0]).get("emailAddress"),
            "can_edit": bool((f.get("capabilities") or {}).get("canEdit")),
            "joined": f["id"] in linked,
        } for f in folders]

    def unlink(self, workspace_id: str) -> Dict[str, Any]:
        """Stop syncing a workspace. A joined (shared-with-me) workspace is also removed from
        this device; your own workspace stays local and in Drive, it just stops syncing."""
        link = self.link_for(workspace_id)
        if not link:
            raise LookupError("This workspace is not synced")
        removed = 0
        if link["joined"]:
            removed = self._syncer({}).purge_workspace(workspace_id)
        with db.DB_LOCK, db.db_connection() as conn:
            conn.execute("DELETE FROM sync_links WHERE workspace_id = ?", (workspace_id,))
            if not link["joined"]:
                set_state(conn, f"nosync:{workspace_id}", "1")
        return {"unlinked": True, "removed_rows": removed}

    # ── one sync pass ──
    def _syncer(self, scopes: Dict[str, ScopeLink]) -> Syncer:
        return Syncer(db.connect_db, Paths(config.WORK_DIR, config.NOTES_DIR), scopes,
                      device_name=self.device_name, owner=db.get_local_setting("google_email"), lock=db.DB_LOCK)

    def tick(self) -> Dict[str, Any]:
        with self._tick_lock:
            self.running = True
            try:
                return self._tick()
            finally:
                self.running = False

    def _tick(self) -> Dict[str, Any]:
        try:
            client = self.client()
            self._link_own_workspaces(client)
            self._rename_folders(client)
        except google.AuthError as exc:
            self.last_error = str(exc)
            return {"error": str(exc)}
        except StorageError as exc:
            self.last_error = f"Google Drive unreachable: {exc}"
            return {"error": self.last_error}

        scopes: Dict[str, ScopeLink] = {}
        revoked: List[str] = []
        for link in self.links():
            ws = link["workspace_id"]
            shared = DriveStorage(client, link["shared_folder"])
            if link["joined"]:
                try:
                    meta = shared.probe()
                except AccessRevoked:
                    revoked.append(ws)
                    continue
                except StorageError as exc:
                    self._record(ws, error=str(exc))
                    continue
                role = "writer" if (meta.get("capabilities") or {}).get("canEdit") else "reader"
                if role != link["role"]:
                    with db.DB_LOCK, db.db_connection() as conn:
                        conn.execute("UPDATE sync_links SET role = ? WHERE workspace_id = ?", (role, ws))
                    link["role"] = role
            writable = link["role"] in ("owner", "writer")
            scopes[ws] = ScopeLink(ws, ws, shared, private=False, writable=writable)
            if link.get("private_folder"):
                key = scope_key(ws, True)
                scopes[key] = ScopeLink(key, ws, DriveStorage(client, link["private_folder"]), private=True)

        syncer = self._syncer(scopes)
        for scope in scopes.values():
            try:
                syncer.ensure_library(scope)
            except StorageError:
                pass
        report = syncer.sync()

        for key in report.revoked:
            ws = key.split("/", 1)[0]
            link = self.link_for(ws)
            if link and link["joined"]:
                revoked.append(ws)
            elif link and not key.endswith("/private"):
                # Our own folder vanished (deleted in Drive): relink to a fresh one next pass.
                with db.DB_LOCK, db.db_connection() as conn:
                    conn.execute("DELETE FROM sync_links WHERE workspace_id = ?", (ws,))
                    for prefix in (f"cursor:{ws}", f"bootstrapped:{ws}", f"snapseq:{ws}"):
                        conn.execute("DELETE FROM sync_state WHERE key LIKE ?", (prefix + "%",))
        for ws in set(revoked):
            syncer.purge_workspace(ws)
            with db.DB_LOCK, db.db_connection() as conn:
                conn.execute("DELETE FROM sync_links WHERE workspace_id = ?", (ws,))

        # Workspaces deleted (locally or by a synced tombstone) no longer need a link; remember
        # them so folder discovery doesn't re-link the (tombstoned) folder every pass.
        with db.DB_LOCK, db.db_connection() as conn:
            gone = [r[0] for r in conn.execute(
                "SELECT workspace_id FROM sync_links WHERE workspace_id NOT IN (SELECT id FROM workspaces) AND EXISTS ("
                "SELECT 1 FROM sync_meta m WHERE m.tbl = 'workspaces' AND m.row_id = sync_links.workspace_id AND m.deleted = 1)"
            )]
            for ws in gone:
                conn.execute("DELETE FROM sync_links WHERE workspace_id = ?", (ws,))
                set_state(conn, f"nosync:{ws}", "1")
        stamp = now_iso()
        for key in scopes:
            if "/" in key:
                continue
            err = report.errors.get(key) or report.errors.get(scope_key(key, True))
            self._record(key, error=err, synced_at=None if err else stamp)
        self.last_sync_at = stamp
        self.last_error = "; ".join(report.errors.values()) or None
        if any(report.pulled.values()) or revoked:
            self.remote_generation += 1
        return {"pushed": report.pushed, "pulled": report.pulled, "revoked": sorted(set(revoked)),
                "errors": report.errors}

    def _record(self, workspace_id: str, error: Optional[str] = None, synced_at: Optional[str] = None) -> None:
        with db.DB_LOCK, db.db_connection() as conn:
            if synced_at:
                conn.execute("UPDATE sync_links SET last_sync_at = ?, last_error = NULL WHERE workspace_id = ?",
                             (synced_at, workspace_id))
            else:
                conn.execute("UPDATE sync_links SET last_error = ? WHERE workspace_id = ?", (error, workspace_id))

    def status(self) -> Dict[str, Any]:
        acct = self.account()
        with db.DB_LOCK, db.db_connection() as conn:
            pending = conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0]
            device_id = capture.device_id(conn)
        return {
            "configured": google.configured(),
            "sharing_enabled": google.sharing_enabled(),
            "connected": acct["connected"],
            "email": acct["email"],
            "device_id": device_id,
            "device_name": self.device_name,
            "running": self.running,
            "pending_changes": int(pending) if acct["connected"] else 0,
            "last_sync_at": self.last_sync_at,
            "last_error": self.last_error,
            "remote_generation": self.remote_generation,
            "links": [{k: l.get(k) for k in ("workspace_id", "title", "role", "joined", "owner_email",
                                              "last_sync_at", "last_error", "shared_folder")} for l in self.links()],
        }

    # ── sharing (Drive permissions on the workspace folder) ──
    def _shared_folder(self, workspace_id: str) -> str:
        link = self.link_for(workspace_id)
        if not link:
            raise LookupError("Sync this workspace to Google Drive before sharing it")
        if link["role"] == "reader":
            raise PermissionError("Viewers can't share this workspace")
        return link["shared_folder"]

    def shares(self, workspace_id: str) -> Dict[str, Any]:
        folder = self._shared_folder(workspace_id)
        client = self.client()
        meta = client.get(folder)
        return {
            "folder_url": meta.get("webViewLink") or f"https://drive.google.com/drive/folders/{folder}",
            "permissions": client.permissions(folder),
        }

    def share(self, workspace_id: str, role: str, email: Optional[str] = None) -> Dict[str, Any]:
        if role not in ("writer", "reader"):
            raise ValueError("role must be 'writer' (can edit) or 'reader' (can view)")
        folder = self._shared_folder(workspace_id)
        perm = self.client().add_permission(
            folder, role, email=email,
            message="I shared a Read Paper workspace with you. Open Read Paper → Sync → Shared with me to add it.",
        )
        return {"permission": perm, **self.shares(workspace_id)}

    def unshare(self, workspace_id: str, permission_id: str) -> Dict[str, Any]:
        folder = self._shared_folder(workspace_id)
        self.client().remove_permission(folder, permission_id)
        return self.shares(workspace_id)


def _default_device_name() -> str:
    import platform
    import socket

    if config.DESKTOP_MODE:
        return f"{socket.gethostname()} (Mac app)"
    return f"{socket.gethostname()} ({platform.system()} server)"


_service: Optional[SyncService] = None
_service_lock = threading.Lock()


def get_service() -> SyncService:
    global _service
    with _service_lock:
        if _service is None:
            _service = SyncService()
        return _service


def set_service(service: Optional[SyncService]) -> None:
    """Swap the process-wide service (tests)."""
    global _service
    with _service_lock:
        _service = service
