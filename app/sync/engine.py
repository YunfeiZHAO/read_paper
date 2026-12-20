"""The sync engine: push local changes, pull other devices' changes, merge, snapshot, compact.

One :class:`Syncer` serves every linked scope on this device. A *scope* is where a row lives
remotely: ``"<workspace_id>"`` (the workspace's shared folder) or ``"<workspace_id>/private"``
(the author's private area for that workspace). Rows are routed by
:data:`app.sync.schema.TABLES` ``scope_sql``.

Storage layout inside each scope root::

    .sync/library.json                         {"workspace_id", "kind", "format_version"}
    .sync/devices/<device>/device.json         {"cursors": {device: seq}, "seq", "last_seen", ...}
    .sync/devices/<device>/changes/<seq>.jsonl.gz
    .sync/snapshots/<device>.json.gz           full state of the scope as <device> saw it
    blobs (via Storage.put_blob)               PDFs, attachments, scratch files

Change record (one JSON line)::

    {"t": table, "id": row_id, "op": "upsert" | "delete" | "evict", "h": hlc,
     "r": {synced columns}, "body": note markdown, "b": blob sha}

``delete`` is a tombstone (delete wins over any concurrent edit). ``evict`` means "this row left
this scope" (its document moved workspace, or it became private): receivers drop their copy
without a tombstone, so the row can still arrive through another scope.

Merge: last-writer-wins per row by HLC; a note edited on both sides keeps the losing text as a
"conflicted copy" block. Remote values never become paths without sanitizing.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import shutil
import sqlite3
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from ..utils import now_iso
from . import capture
from .hlc import parse as parse_hlc
from .schema import BY_NAME, DEPENDENTS, TABLES, TableSpec
from .storage import AccessRevoked, ReadOnly, Storage, StorageError

log = logging.getLogger("readpaper.sync")

FORMAT_VERSION = 1
SNAPSHOT_EVERY = 50                       # own batches between snapshots
DEVICE_TTL_SECONDS = 90 * 24 * 3600       # devices unseen longer are ignored by compaction
BLOB_GRACE_SECONDS = 30 * 24 * 3600       # unreferenced blobs are kept this long
SYNC_DIR = ".sync"


@dataclass
class Paths:
    work_dir: Path
    notes_dir: Path

    @property
    def upload_dir(self) -> Path:
        return self.work_dir / "uploads"


@dataclass
class ScopeLink:
    key: str
    workspace_id: str
    storage: Storage
    private: bool = False
    writable: bool = True


@dataclass
class SyncReport:
    pushed: Dict[str, int] = field(default_factory=dict)
    pulled: Dict[str, int] = field(default_factory=dict)
    revoked: List[str] = field(default_factory=list)
    errors: Dict[str, str] = field(default_factory=dict)


# ── encoding ──────────────────────────────────────────────────────────────

def encode_lines(records: Iterable[Dict[str, Any]]) -> bytes:
    text = "\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in records)
    return gzip.compress(text.encode("utf-8"))


def decode_lines(data: bytes) -> List[Dict[str, Any]]:
    text = gzip.decompress(data).decode("utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def encode_json(obj: Any) -> bytes:
    return gzip.compress(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def decode_json(data: bytes) -> Any:
    return json.loads(gzip.decompress(data).decode("utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _hlc_age_seconds(hlc: str, now: float) -> float:
    try:
        return now - parse_hlc(hlc)[0] / 1000.0
    except (ValueError, AttributeError):
        return 0.0


def _safe_name(name: str) -> str:
    from ..uploads import secure_filename

    return secure_filename(str(name or "")) or "upload"


def _safe_rel(root: Path, rel: str) -> Optional[Path]:
    parts = PurePosixPath(str(rel or "")).parts
    if not parts or any(p in ("..", "") for p in parts) or PurePosixPath(rel).is_absolute():
        return None
    target = (root / Path(*parts)).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return None
    return target


# ── state helpers ─────────────────────────────────────────────────────────

def get_state(conn: sqlite3.Connection, key: str, default: Optional[str] = None) -> Optional[str]:
    row = conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
    return row[0] if row and row[0] is not None else default


def set_state(conn: sqlite3.Connection, key: str, value: Optional[str]) -> None:
    if value is None:
        conn.execute("DELETE FROM sync_state WHERE key = ?", (key,))
    else:
        conn.execute("INSERT OR REPLACE INTO sync_state (key, value) VALUES (?, ?)", (key, str(value)))


def scope_key(workspace_id: str, private: bool) -> str:
    return f"{workspace_id}/private" if private else workspace_id


class Syncer:
    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        paths: Paths,
        scopes: Dict[str, ScopeLink],
        *,
        device_name: str = "",
        owner: Optional[str] = None,
        lock: Optional[threading.RLock] = None,
        clock_now: Callable[[], float] = time.time,
    ) -> None:
        self.connect = connect
        self.paths = paths
        self.scopes = scopes
        self.device_name = device_name
        self.owner = owner
        self.lock = lock or threading.RLock()
        self.time = clock_now
        with self._conn() as conn:
            self.device_id = capture.device_id(conn)

    # ── plumbing ──
    def _conn(self):
        engine = self

        class _Ctx:
            def __enter__(self_inner):
                self_inner.conn = engine.connect()
                self_inner.conn.row_factory = sqlite3.Row
                return self_inner.conn

            def __exit__(self_inner, exc_type, exc, tb):
                try:
                    if exc_type is None:
                        self_inner.conn.commit()
                    else:
                        self_inner.conn.rollback()
                finally:
                    self_inner.conn.close()

        return _Ctx()

    @staticmethod
    def _device_dir(device: str) -> str:
        return f"{SYNC_DIR}/devices/{device}"

    # ── public API ──
    def ensure_library(self, link: ScopeLink) -> None:
        path = f"{SYNC_DIR}/library.json"
        if link.storage.read(path) is None and link.writable:
            link.storage.write(path, json.dumps({
                "workspace_id": link.workspace_id,
                "kind": "private" if link.private else "shared",
                "format_version": FORMAT_VERSION,
            }).encode("utf-8"))

    def sync(self) -> SyncReport:
        report = SyncReport()
        for key, link in list(self.scopes.items()):
            try:
                report.pulled[key] = self.pull(link)
            except AccessRevoked:
                report.revoked.append(key)
            except (StorageError, OSError, ValueError) as exc:
                report.errors[key] = f"pull: {exc}"
                log.warning("sync pull %s failed: %s", key, exc)
        for key in report.revoked:
            self.scopes.pop(key, None)
        report.pushed = self.push(report)
        for key, link in list(self.scopes.items()):
            if not link.writable or key in report.errors:
                continue
            try:
                self.maybe_snapshot(link)
                self.compact(link)
                self.write_device_json(link)
            except ReadOnly:
                link.writable = False
            except (StorageError, OSError) as exc:
                report.errors[key] = f"maintenance: {exc}"
        return report

    # ── push ─────────────────────────────────────────────────────────────
    def _fetch_row(self, conn: sqlite3.Connection, spec: TableSpec, row_id: str) -> Optional[Dict[str, Any]]:
        extra = {"files": ["path"], "notes": ["rel_path"]}.get(spec.name, [])
        cols = list(spec.columns) + extra
        row = conn.execute(
            f"SELECT {', '.join(cols)} FROM {spec.name} WHERE {spec.where_pk()}",
            list(spec.split_row_id(row_id).values()),
        ).fetchone()
        return dict(row) if row else None

    def _scope_of(self, conn: sqlite3.Connection, spec: TableSpec, row_id: str) -> Optional[str]:
        params = spec.split_row_id(row_id)
        row = conn.execute(spec.scope_sql, params).fetchone()
        if not row or not row[0]:
            return None
        return scope_key(row[0], (row[1] or "shared") == "private")

    def _build_record(
        self, conn: sqlite3.Connection, spec: TableSpec, row_id: str, row: Dict[str, Any], hlc: str,
        blobs: Dict[str, Tuple[Path, str]],
    ) -> Tuple[Dict[str, Any], Optional[str]]:
        r = {c: row.get(c) for c in spec.columns}
        rec: Dict[str, Any] = {"t": spec.name, "id": row_id, "op": "upsert", "h": hlc, "r": r}
        blob: Optional[str] = None
        if spec.name == "files":
            local = Path(row["path"])
            if not local.is_absolute():
                local = self.paths.work_dir / local
            if local.is_file():
                sha = row.get("sha256") or sha256_file(local)
                if not row.get("sha256"):
                    capture.set_applying(conn, True)
                    conn.execute("UPDATE files SET sha256 = ? WHERE id = ?", (sha, row_id))
                    capture.set_applying(conn, False)
                    r["sha256"] = sha
                blobs[sha] = (local, str(row.get("original_name") or row.get("stored_name") or sha))
                blob = sha
        elif spec.name == "notes":
            try:
                rec["body"] = (self.paths.notes_dir / row["rel_path"]).read_text(encoding="utf-8")
            except (OSError, ValueError, TypeError):
                rec["body"] = ""
        elif spec.name == "node_workspace_files":
            local = _safe_rel(self.paths.work_dir, row["rel_path"])
            if local and local.is_file():
                blob = sha256_file(local)
                rec["b"] = blob
                blobs[blob] = (local, PurePosixPath(row["rel_path"]).name)
        return rec, blob

    def push(self, report: Optional[SyncReport] = None) -> Dict[str, int]:
        pushable = {k for k, l in self.scopes.items() if l.writable and not (report and k in report.errors)}
        batches: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        blobs: Dict[str, Dict[str, Tuple[Path, str]]] = defaultdict(dict)
        meta_updates: Dict[str, List[Tuple]] = defaultdict(list)  # scope ('' = none) -> rows
        deferred: List[Tuple[str, str, str, str]] = []
        with self.lock, self._conn() as conn:
            max_seq_row = conn.execute("SELECT MAX(seq) FROM sync_outbox").fetchone()
            max_seq = max_seq_row[0] if max_seq_row and max_seq_row[0] is not None else 0
            if not max_seq:
                return {}
            latest: Dict[Tuple[str, str], Tuple[str, str]] = {}
            for r in conn.execute(
                "SELECT tbl, row_id, op, hlc FROM sync_outbox WHERE seq <= ? ORDER BY seq", (max_seq,)
            ):
                latest[(r["tbl"], r["row_id"])] = (r["op"], r["hlc"])
            work = list(latest.items())
            seen: Set[Tuple[str, str]] = set()
            while work:
                (tbl, row_id), (op, hlc) = work.pop(0)
                spec = BY_NAME.get(tbl)
                if spec is None or (tbl, row_id) in seen:
                    continue
                seen.add((tbl, row_id))
                meta = conn.execute(
                    "SELECT hlc, scope, deleted, blob FROM sync_meta WHERE tbl = ? AND row_id = ?", (tbl, row_id)
                ).fetchone()
                old_scope = meta["scope"] if meta else None
                row = self._fetch_row(conn, spec, row_id) if op == "upsert" else None
                if op == "upsert" and row is None:
                    op = "delete"
                if op == "delete":
                    if old_scope and old_scope in pushable:
                        batches[old_scope].append({"t": tbl, "id": row_id, "op": "delete", "h": hlc})
                        meta_updates[old_scope].append((tbl, row_id, hlc, old_scope, 1, meta["blob"]))
                    elif not old_scope:
                        meta_updates[""].append((tbl, row_id, hlc, None, 1, meta["blob"] if meta else None))
                    continue
                if tbl == "nodes" and row.get("status") in ("queued", "running"):
                    deferred.append((tbl, row_id, op, hlc))  # pushed once the run finishes
                    continue
                new_scope = self._scope_of(conn, spec, row_id)
                if old_scope and old_scope != new_scope:
                    if old_scope in pushable:
                        batches[old_scope].append({"t": tbl, "id": row_id, "op": "evict", "h": hlc})
                    for child_tbl, sql in DEPENDENTS.get(tbl, []):
                        for child in conn.execute(sql, (row_id,)).fetchall():
                            if child[0] and (child_tbl, child[0]) not in seen:
                                work.append(((child_tbl, child[0]), ("upsert", capture.clock().now())))
                if not new_scope or new_scope not in pushable:
                    if old_scope and old_scope != new_scope:
                        meta_updates[old_scope if old_scope in pushable else ""].append(
                            (tbl, row_id, hlc, None, 0, meta["blob"] if meta else None)
                        )
                    continue
                rec, blob = self._build_record(conn, spec, row_id, row, hlc, blobs[new_scope])
                batches[new_scope].append(rec)
                meta_updates[new_scope].append((tbl, row_id, hlc, new_scope, 0, blob))

        failed: Set[str] = set()
        counts: Dict[str, int] = {}
        for scope, records in batches.items():
            link = self.scopes[scope]
            try:
                for sha, (path, name) in blobs.get(scope, {}).items():
                    if not link.storage.has_blob(sha):
                        link.storage.put_blob(sha, path.read_bytes(), name)
                    else:
                        link.storage.rename_blob(sha, name)
                with self._conn() as conn:
                    seq = int(get_state(conn, f"seq:{scope}", "0")) + 1
                link.storage.write(f"{self._device_dir(self.device_id)}/changes/{seq:010d}.jsonl.gz", encode_lines(records))
                with self._conn() as conn:
                    set_state(conn, f"seq:{scope}", str(seq))
                counts[scope] = len(records)
            except ReadOnly:
                link.writable = False
                failed.add(scope)
            except (StorageError, OSError) as exc:
                failed.add(scope)
                if report is not None:
                    report.errors[scope] = f"push: {exc}"
                log.warning("sync push %s failed: %s", scope, exc)

        with self.lock, self._conn() as conn:
            retry: List[Tuple[str, str, str, str]] = list(deferred)
            for scope, rows in meta_updates.items():
                if scope in failed:
                    retry += [(t, rid, "delete" if deleted else "upsert", h) for (t, rid, h, _s, deleted, _b) in rows]
                    continue
                for (t, rid, h, sc, deleted, blob) in rows:
                    current = conn.execute(
                        "SELECT hlc FROM sync_meta WHERE tbl = ? AND row_id = ?", (t, rid)
                    ).fetchone()
                    if current and current[0] > h:
                        continue  # a newer remote version landed meanwhile
                    conn.execute(
                        "INSERT OR REPLACE INTO sync_meta (tbl, row_id, hlc, scope, deleted, blob) VALUES (?, ?, ?, ?, ?, ?)",
                        (t, rid, h, sc, deleted, blob),
                    )
            conn.execute("DELETE FROM sync_outbox WHERE seq <= ?", (max_seq,))
            for (t, rid, op, h) in retry:
                conn.execute(
                    "INSERT INTO sync_outbox (tbl, row_id, op, hlc) VALUES (?, ?, ?, ?)", (t, rid, op, h)
                )
        return counts

    # ── pull ─────────────────────────────────────────────────────────────
    def _other_devices(self, link: ScopeLink) -> List[str]:
        return [d for d in link.storage.list(f"{SYNC_DIR}/devices") if d != self.device_id]

    def _batch_seqs(self, link: ScopeLink, device: str) -> List[int]:
        out = []
        for name in link.storage.list(f"{self._device_dir(device)}/changes"):
            head = name.split(".", 1)[0]
            if head.isdigit():
                out.append(int(head))
        return sorted(out)

    def pull(self, link: ScopeLink) -> int:
        if link.storage.read(f"{SYNC_DIR}/library.json") is None and not link.writable:
            raise AccessRevoked(f"{link.key}: library missing")
        applied = 0
        blob_jobs: List[Tuple[str, Path]] = []
        with self._conn() as conn:
            bootstrapped = get_state(conn, f"bootstrapped:{link.key}") == "1"
        snapshots_done = False
        if not bootstrapped:
            applied += self._apply_snapshots(link, blob_jobs)
            snapshots_done = True
            with self._conn() as conn:
                set_state(conn, f"bootstrapped:{link.key}", "1")
        for device in self._other_devices(link):
            with self._conn() as conn:
                cursor = int(get_state(conn, f"cursor:{link.key}:{device}", "0"))
            pending = [s for s in self._batch_seqs(link, device) if s > cursor]
            if pending and pending[0] != cursor + 1 and not snapshots_done:
                # Batches we never saw were compacted away: rebuild from snapshots, then resume.
                applied += self._apply_snapshots(link, blob_jobs)
                snapshots_done = True
                with self._conn() as conn:
                    cursor = int(get_state(conn, f"cursor:{link.key}:{device}", "0"))
                pending = [s for s in pending if s > cursor]
            for seq in pending:
                data = link.storage.read(f"{self._device_dir(device)}/changes/{seq:010d}.jsonl.gz")
                if data is None:
                    break
                records = decode_lines(data)
                with self.lock, self._conn() as conn:
                    capture.set_applying(conn, True)
                    for rec in records:
                        applied += self._apply(conn, rec, link, blob_jobs)
                    capture.set_applying(conn, False)
                    set_state(conn, f"cursor:{link.key}:{device}", str(seq))
        self._fetch_blobs(link, blob_jobs)
        self._repair_missing_files(link)
        return applied

    def _apply_snapshots(self, link: ScopeLink, blob_jobs: List[Tuple[str, Path]]) -> int:
        applied = 0
        for name in link.storage.list(f"{SYNC_DIR}/snapshots"):
            if name.split(".", 1)[0] == self.device_id:
                continue
            data = link.storage.read(f"{SYNC_DIR}/snapshots/{name}")
            if not data:
                continue
            snap = decode_json(data)
            with self.lock, self._conn() as conn:
                capture.set_applying(conn, True)
                for rec in snap.get("records", []):
                    applied += self._apply(conn, rec, link, blob_jobs)
                capture.set_applying(conn, False)
                for device, seq in (snap.get("cursors") or {}).items():
                    if device == self.device_id:
                        continue
                    key = f"cursor:{link.key}:{device}"
                    if int(seq) > int(get_state(conn, key, "0")):
                        set_state(conn, key, str(int(seq)))
        return applied

    def _pending(self, conn: sqlite3.Connection, tbl: str, row_id: str) -> Optional[sqlite3.Row]:
        return conn.execute(
            "SELECT op, hlc FROM sync_outbox WHERE tbl = ? AND row_id = ? ORDER BY seq DESC LIMIT 1",
            (tbl, row_id),
        ).fetchone()

    def _apply(self, conn: sqlite3.Connection, rec: Dict[str, Any], link: ScopeLink,
               blob_jobs: List[Tuple[str, Path]]) -> int:
        spec = BY_NAME.get(str(rec.get("t")))
        row_id, op, hlc = rec.get("id"), rec.get("op"), rec.get("h")
        if spec is None or not isinstance(row_id, str) or not isinstance(hlc, str):
            return 0
        capture.clock().observe(hlc)
        meta = conn.execute(
            "SELECT hlc, scope, deleted, blob FROM sync_meta WHERE tbl = ? AND row_id = ?", (spec.name, row_id)
        ).fetchone()
        pending = self._pending(conn, spec.name, row_id)

        if op == "delete":
            if meta and meta["deleted"]:
                return 0
            self._remove_row(conn, spec, row_id)
            conn.execute("DELETE FROM sync_outbox WHERE tbl = ? AND row_id = ?", (spec.name, row_id))
            conn.execute(
                "INSERT OR REPLACE INTO sync_meta (tbl, row_id, hlc, scope, deleted, blob) VALUES (?, ?, ?, ?, 1, ?)",
                (spec.name, row_id, max(hlc, meta["hlc"]) if meta else hlc, link.key, meta["blob"] if meta else None),
            )
            return 1

        if op == "evict":
            if not meta or meta["scope"] != link.key or meta["hlc"] > hlc or meta["deleted"]:
                return 0
            self._remove_row(conn, spec, row_id)
            conn.execute("DELETE FROM sync_outbox WHERE tbl = ? AND row_id = ?", (spec.name, row_id))
            # Keep the old HLC: the same change usually re-arrives (same HLC) via its new scope.
            conn.execute(
                "UPDATE sync_meta SET scope = NULL WHERE tbl = ? AND row_id = ?", (spec.name, row_id)
            )
            return 1

        if op != "upsert" or not isinstance(rec.get("r"), dict):
            return 0
        if meta and meta["deleted"]:
            return 0  # delete wins
        if pending is not None and pending["op"] == "delete":
            return 0  # our unpushed delete wins too
        local_hlc = max([h for h in (meta["hlc"] if meta else None, pending["hlc"] if pending else None) if h] or [""])
        remote_body = rec.get("body") if spec.name == "notes" else None

        if local_hlc and hlc <= local_hlc:
            if spec.name == "notes" and pending is not None and isinstance(remote_body, str):
                self._merge_conflicting_note(conn, row_id, remote_body, local_wins=True)
            return 0

        body = remote_body
        requeue_note = False
        if spec.name == "notes" and pending is not None and isinstance(remote_body, str):
            local_body = self._read_note_body(conn, row_id)
            if local_body.strip() and local_body.strip() != remote_body.strip():
                body = _with_conflict_block(remote_body, local_body)
                requeue_note = True
        conn.execute("DELETE FROM sync_outbox WHERE tbl = ? AND row_id = ?", (spec.name, row_id))
        if requeue_note:
            rec = {**rec, "r": {**rec["r"], "body_hash": _body_hash(body or "")}}
        blob = self._write_row(conn, spec, row_id, rec, body, blob_jobs)
        conn.execute(
            "INSERT OR REPLACE INTO sync_meta (tbl, row_id, hlc, scope, deleted, blob) VALUES (?, ?, ?, ?, 0, ?)",
            (spec.name, row_id, hlc, link.key, blob),
        )
        if requeue_note:
            conn.execute(
                "INSERT INTO sync_outbox (tbl, row_id, op, hlc) VALUES ('notes', ?, 'upsert', ?)",
                (row_id, capture.clock().now()),
            )
        return 1

    # ── row writers ──
    def _read_note_body(self, conn: sqlite3.Connection, note_id: str) -> str:
        row = conn.execute("SELECT rel_path FROM notes WHERE id = ?", (note_id,)).fetchone()
        if not row:
            return ""
        try:
            return (self.paths.notes_dir / row["rel_path"]).read_text(encoding="utf-8")
        except (OSError, ValueError):
            return ""

    def _write_note_body(self, rel_path: str, body: str) -> None:
        path = _safe_rel(self.paths.notes_dir, rel_path)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(body, encoding="utf-8")
        tmp.replace(path)

    def _merge_conflicting_note(self, conn: sqlite3.Connection, note_id: str, remote_body: str, local_wins: bool) -> None:
        local_body = self._read_note_body(conn, note_id)
        if not remote_body.strip() or remote_body.strip() == local_body.strip() or remote_body.strip() in local_body:
            return
        row = conn.execute("SELECT rel_path FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row:
            merged = _with_conflict_block(local_body, remote_body)
            self._write_note_body(row["rel_path"], merged)
            conn.execute("UPDATE notes SET body_hash = ? WHERE id = ?", (_body_hash(merged), note_id))
            conn.execute(
                "INSERT INTO sync_outbox (tbl, row_id, op, hlc) VALUES ('notes', ?, 'upsert', ?)",
                (note_id, capture.clock().now()),
            )

    def _write_row(self, conn: sqlite3.Connection, spec: TableSpec, row_id: str, rec: Dict[str, Any],
                   body: Optional[str], blob_jobs: List[Tuple[str, Path]]) -> Optional[str]:
        src = rec["r"]
        values: Dict[str, Any] = {c: src.get(c) for c in spec.columns if c in src}
        for c, v in spec.split_row_id(row_id).items():
            values[c] = v
        insert_only: Set[str] = set()
        blob: Optional[str] = None

        if spec.name == "files":
            stored = _safe_name(values.get("stored_name") or values.get("original_name") or "upload")
            values["stored_name"] = stored
            rel = f"uploads/{row_id}/{stored}"
            target = self.paths.work_dir / rel
            if not target.exists():
                folder = target.parent
                folder.mkdir(parents=True, exist_ok=True)
                siblings = [p for p in folder.iterdir() if p.is_file()]
                if len(siblings) == 1:
                    siblings[0].rename(target)  # renamed on another device
            values["path"] = rel
            blob = values.get("sha256")
            if blob and not target.exists():
                blob_jobs.append((blob, target))
        elif spec.name == "notes":
            existing = conn.execute("SELECT rel_path FROM notes WHERE id = ?", (row_id,)).fetchone()
            rel = existing["rel_path"] if existing else f"{row_id}.md"
            values["rel_path"] = rel
            insert_only.add("rel_path")
            self._write_note_body(rel, body or "")
        elif spec.name == "node_workspace_files":
            target = _safe_rel(self.paths.work_dir, values.get("rel_path") or "")
            if target is None:
                return None
            values["path"] = str(target)
            blob = rec.get("b") if isinstance(rec.get("b"), str) else None
            if blob and (not target.exists() or sha256_file(target) != blob):
                blob_jobs.append((blob, target))
        elif spec.name == "nodes":
            values["attachments_json"] = self._localize_attachments(conn, values.get("attachments_json"))

        cols = list(values)
        updates = [c for c in cols if c not in spec.pk and c not in insert_only]
        sql = (
            f"INSERT INTO {spec.name} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)}) "
            f"ON CONFLICT({', '.join(spec.pk)}) DO "
            + (f"UPDATE SET {', '.join(f'{c} = excluded.{c}' for c in updates)}" if updates else "NOTHING")
        )
        conn.execute(sql, [values[c] for c in cols])
        return blob

    def _localize_attachments(self, conn: sqlite3.Connection, raw: Any) -> str:
        try:
            items = json.loads(raw or "[]")
        except (TypeError, ValueError):
            return "[]"
        if not isinstance(items, list):
            return "[]"
        for item in items:
            if isinstance(item, dict) and item.get("id"):
                row = conn.execute("SELECT stored_name FROM files WHERE id = ?", (str(item["id"]),)).fetchone()
                stored = row["stored_name"] if row else _safe_name(item.get("name") or "upload")
                item["path"] = str(self.paths.upload_dir / str(item["id"]) / stored)
        return json.dumps(items, ensure_ascii=False)

    def _remove_row(self, conn: sqlite3.Connection, spec: TableSpec, row_id: str) -> None:
        keys = spec.split_row_id(row_id)
        if spec.name == "notes":
            row = conn.execute("SELECT rel_path FROM notes WHERE id = ?", (row_id,)).fetchone()
            if row:
                path = _safe_rel(self.paths.notes_dir, row["rel_path"])
                if path:
                    path.unlink(missing_ok=True)
        elif spec.name == "files":
            folder = _safe_rel(self.paths.upload_dir, row_id)
            if folder and folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)
        conn.execute(f"DELETE FROM {spec.name} WHERE {spec.where_pk()}", list(keys.values()))

    def _fetch_blobs(self, link: ScopeLink, jobs: List[Tuple[str, Path]]) -> None:
        for sha, target in jobs:
            if target.exists() and target.is_file() and sha256_file(target) == sha:
                continue
            data = link.storage.get_blob(sha)
            if data is None or hashlib.sha256(data).hexdigest() != sha:
                log.warning("sync: blob %s missing or corrupt in %s", sha[:12], link.key)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".part")
            tmp.write_bytes(data)
            tmp.replace(target)

    def _repair_missing_files(self, link: ScopeLink) -> None:
        """Retry downloads for synced files of this scope whose bytes are still missing."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT f.id, f.path, f.sha256 FROM files f JOIN sync_meta m ON m.tbl = 'files' AND m.row_id = f.id "
                "WHERE m.scope = ? AND m.deleted = 0 AND f.sha256 IS NOT NULL",
                (link.key,),
            ).fetchall()
        jobs = []
        for r in rows:
            target = self.paths.work_dir / r["path"] if not Path(r["path"]).is_absolute() else Path(r["path"])
            if not target.exists():
                jobs.append((r["sha256"], target))
        if jobs:
            self._fetch_blobs(link, jobs)

    def purge_workspace(self, workspace_id: str) -> int:
        """Remove every local row (and file) of a workspace without recording tombstones —
        used when a shared workspace's access is revoked. Returns rows removed."""
        removed = 0
        with self.lock, self._conn() as conn:
            capture.set_applying(conn, True)
            # Resolve every row's scope first (lookups join through documents/nodes), then delete.
            doomed = []
            for spec in TABLES:
                for row in conn.execute(f"SELECT {spec.row_id_sql(spec.name)} FROM {spec.name}").fetchall():
                    scope_row = conn.execute(spec.scope_sql, spec.split_row_id(row[0])).fetchone()
                    if scope_row and scope_row[0] == workspace_id:
                        doomed.append((spec, row[0]))
            for spec, row_id in doomed:
                self._remove_row(conn, spec, row_id)
                removed += 1
            conn.execute(
                "DELETE FROM sync_meta WHERE scope = ? OR scope = ?", (workspace_id, f"{workspace_id}/private")
            )
            conn.execute("DELETE FROM llm_credentials WHERE workspace_id = ?", (workspace_id,))
            for prefix in (f"cursor:{workspace_id}", f"bootstrapped:{workspace_id}", f"snapseq:{workspace_id}"):
                conn.execute("DELETE FROM sync_state WHERE key LIKE ?", (prefix + "%",))
            capture.set_applying(conn, False)
        return removed

    # ── snapshots, compaction, device record ─────────────────────────────
    def maybe_snapshot(self, link: ScopeLink, force: bool = False) -> bool:
        with self._conn() as conn:
            seq = int(get_state(conn, f"seq:{link.key}", "0"))
            snap_seq = int(get_state(conn, f"snapseq:{link.key}", "-1"))
        if not force and (seq == 0 or (snap_seq >= 0 and seq - snap_seq < SNAPSHOT_EVERY)):
            return False
        records: List[Dict[str, Any]] = []
        blobs: Dict[str, Tuple[Path, str]] = {}
        with self.lock, self._conn() as conn:
            for m in conn.execute(
                "SELECT tbl, row_id, hlc, deleted FROM sync_meta WHERE scope = ?", (link.key,)
            ).fetchall():
                spec = BY_NAME.get(m["tbl"])
                if spec is None:
                    continue
                if m["deleted"]:
                    records.append({"t": m["tbl"], "id": m["row_id"], "op": "delete", "h": m["hlc"]})
                    continue
                row = self._fetch_row(conn, spec, m["row_id"])
                if row is not None:
                    rec, _ = self._build_record(conn, spec, m["row_id"], row, m["hlc"], blobs)
                    records.append(rec)
            cursors = {self.device_id: seq}
            for r in conn.execute(
                "SELECT key, value FROM sync_state WHERE key LIKE ?", (f"cursor:{link.key}:%",)
            ).fetchall():
                cursors[r["key"].rsplit(":", 1)[1]] = int(r["value"])
        link.storage.write(
            f"{SYNC_DIR}/snapshots/{self.device_id}.json.gz",
            encode_json({"device": self.device_id, "created": now_iso(), "cursors": cursors, "records": records}),
        )
        with self._conn() as conn:
            set_state(conn, f"snapseq:{link.key}", str(seq))
        return True

    def _device_records(self, link: ScopeLink) -> Dict[str, Dict[str, Any]]:
        out = {}
        for device in self._other_devices(link):
            raw = link.storage.read(f"{self._device_dir(device)}/device.json")
            if raw:
                try:
                    out[device] = json.loads(raw)
                except ValueError:
                    continue
        return out

    def compact(self, link: ScopeLink) -> int:
        """Delete own batches every active device (and our snapshot) already covers, then
        garbage-collect blobs that nothing has referenced for BLOB_GRACE_SECONDS."""
        with self._conn() as conn:
            snap_seq = int(get_state(conn, f"snapseq:{link.key}", "-1"))
        if snap_seq < 1:
            return 0
        now = self.time()
        limit = snap_seq
        for record in self._device_records(link).values():
            if now - float(record.get("last_seen_epoch") or 0) > DEVICE_TTL_SECONDS:
                continue
            limit = min(limit, int((record.get("cursors") or {}).get(self.device_id, 0)))
        removed = 0
        for seq in self._batch_seqs(link, self.device_id):
            if seq <= limit:
                link.storage.delete(f"{self._device_dir(self.device_id)}/changes/{seq:010d}.jsonl.gz")
                removed += 1
        self._gc_blobs(link, now)
        return removed

    def _gc_blobs(self, link: ScopeLink, now: float) -> None:
        with self._conn() as conn:
            live = {
                r[0] for r in conn.execute(
                    "SELECT blob FROM sync_meta WHERE scope = ? AND deleted = 0 AND blob IS NOT NULL", (link.key,)
                )
            }
            dead = conn.execute(
                "SELECT tbl, row_id, hlc, blob FROM sync_meta WHERE blob IS NOT NULL AND (deleted = 1 OR scope IS NULL)"
            ).fetchall()
        for row in dead:
            if row["blob"] in live or _hlc_age_seconds(row["hlc"], now) < BLOB_GRACE_SECONDS:
                continue
            try:
                link.storage.delete_blob(row["blob"])
            except (StorageError, OSError):
                continue
            with self._conn() as conn:
                conn.execute(
                    "UPDATE sync_meta SET blob = NULL WHERE tbl = ? AND row_id = ?", (row["tbl"], row["row_id"])
                )

    def write_device_json(self, link: ScopeLink) -> None:
        with self._conn() as conn:
            seq = int(get_state(conn, f"seq:{link.key}", "0"))
            cursors = {
                r["key"].rsplit(":", 1)[1]: int(r["value"])
                for r in conn.execute("SELECT key, value FROM sync_state WHERE key LIKE ?", (f"cursor:{link.key}:%",))
            }
        link.storage.write(
            f"{self._device_dir(self.device_id)}/device.json",
            json.dumps({
                "device_id": self.device_id,
                "name": self.device_name,
                "owner": self.owner,
                "seq": seq,
                "cursors": cursors,
                "last_seen": now_iso(),
                "last_seen_epoch": self.time(),
            }).encode("utf-8"),
        )


def _body_hash(md: str) -> str:
    return hashlib.sha256(md.encode("utf-8")).hexdigest()[:16]


def _with_conflict_block(winner: str, loser: str) -> str:
    stamp = now_iso()
    return f"{winner.rstrip()}\n\n---\n**Conflicted copy** (edited on another device, {stamp}):\n\n{loser.strip()}\n"


def enqueue_workspace(conn: sqlite3.Connection, workspace_id: str) -> int:
    """Queue every row belonging to ``workspace_id`` for push (used when a workspace is linked
    after capture was already on). Returns the number of rows queued."""
    queued = 0
    for spec in TABLES:
        for row in conn.execute(f"SELECT {spec.row_id_sql(spec.name)} FROM {spec.name}").fetchall():
            rid = row[0]
            scope_row = conn.execute(spec.scope_sql, spec.split_row_id(rid)).fetchone()
            if scope_row and scope_row[0] == workspace_id:
                conn.execute(
                    "INSERT INTO sync_outbox (tbl, row_id, op, hlc) VALUES (?, ?, 'upsert', sync_hlc())",
                    (spec.name, rid),
                )
                queued += 1
    return queued
