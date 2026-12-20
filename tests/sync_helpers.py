"""Two (or more) simulated devices in one process, each with its own DB and data dirs."""
from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

from app import config, db, uploads
from app.sync import capture
from app.sync.engine import Paths, ScopeLink, Syncer, scope_key
from app.sync.storage import StorageError


class Device:
    def __init__(self, root: Path, name: str):
        self.name = name
        self.root = root
        self.db_path = root / "qa.sqlite"
        self.paths = Paths(root / "work", root / "notes")
        self.scopes = {}
        with self.use():
            db.init_db()
            with db.db_connection() as conn:
                capture.enable_capture(conn)

    @contextlib.contextmanager
    def use(self):
        saved = (db.DB_PATH, db.WORK_DIR, db.UPLOAD_DIR, db.NOTES_DIR, db.RUN_DIR, uploads.UPLOAD_DIR, config.WORK_DIR, config.NOTES_DIR)
        db.DB_PATH = self.db_path
        db.WORK_DIR = self.paths.work_dir
        db.UPLOAD_DIR = self.paths.upload_dir
        db.NOTES_DIR = self.paths.notes_dir
        db.RUN_DIR = self.root / "runs"
        uploads.UPLOAD_DIR = self.paths.upload_dir
        config.WORK_DIR = self.paths.work_dir
        config.NOTES_DIR = self.paths.notes_dir
        try:
            yield db
        finally:
            (db.DB_PATH, db.WORK_DIR, db.UPLOAD_DIR, db.NOTES_DIR, db.RUN_DIR, uploads.UPLOAD_DIR, config.WORK_DIR, config.NOTES_DIR) = saved

    def connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        capture.register_functions(conn)
        return conn

    def link(self, workspace_id, storage, private=False, writable=True):
        key = scope_key(workspace_id, private)
        self.scopes[key] = ScopeLink(key, workspace_id, storage, private=private, writable=writable)
        return self

    def syncer(self):
        s = Syncer(self.connect, self.paths, self.scopes, device_name=self.name)
        for link in self.scopes.values():
            try:
                s.ensure_library(link)
            except StorageError:
                pass
        return s

    def sync(self):
        return self.syncer().sync()

    def query(self, sql, params=()):
        conn = self.connect()
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def one(self, sql, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None
