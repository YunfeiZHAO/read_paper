"""SQLite data layer: connection management, schema, and CRUD for
workspaces / documents / highlights / nodes / files.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .config import DATA_DIR, DB_PATH, NOTES_DIR, RUN_DIR, UPLOAD_DIR, WORK_DIR
from .sync import capture as sync_capture
from .utils import compose_node_title, now_iso, rows_to_dicts, safe_json_loads

DB_LOCK = threading.RLock()


def resolve_stored_path(stored: str) -> str:
    """Resolve a stored path to absolute.

    Stored paths may be relative (new style, relative to WORK_DIR) or absolute
    (legacy rows written before this change). Either way returns an absolute path
    string so callers don't have to care about which format a row uses.
    """
    p = Path(stored)
    if p.is_absolute():
        return stored
    return str(WORK_DIR / p)


def delete_file_from_disk(stored: str) -> None:
    """Remove a stored upload's on-disk directory (``uploads/<file_id>/``).

    Each upload lives in its own ``UPLOAD_DIR/<file_id>/`` directory, so we remove
    that whole directory rather than just the file. Guards against deleting anything
    outside UPLOAD_DIR, and never raises if the path is already gone.
    """
    try:
        resolved = Path(resolve_stored_path(stored)).resolve()
        upload_root = UPLOAD_DIR.resolve()
        file_dir = resolved.parent
        # Only remove the per-file directory when it sits directly under UPLOAD_DIR.
        if file_dir.parent == upload_root and file_dir != upload_root:
            shutil.rmtree(file_dir, ignore_errors=True)
        elif resolved.is_file():
            resolved.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def ensure_dirs() -> None:
    for path in (DATA_DIR, WORK_DIR, UPLOAD_DIR, RUN_DIR, NOTES_DIR):
        path.mkdir(parents=True, exist_ok=True)


def note_file_path(rel_path: str) -> Path:
    """Absolute path of a note's Markdown file (rel_path is relative to NOTES_DIR)."""
    return NOTES_DIR / rel_path


def unlink_note_file(rel_path: str) -> None:
    """Remove a note's backing .md file; never raises if it's already gone."""
    if not rel_path:
        return
    try:
        note_file_path(rel_path).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def connect_db() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # Change-capture triggers (app/sync/capture.py) call sync_hlc(); every connection needs it.
    sync_capture.register_functions(conn)
    return conn


@contextmanager
def db_connection() -> Iterable[sqlite3.Connection]:
    conn = connect_db()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    ensure_dirs()
    with DB_LOCK, db_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS nodes (
                id TEXT PRIMARY KEY,
                parent_id TEXT,
                title TEXT NOT NULL,
                prompt TEXT NOT NULL,
                answer TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'queued',
                backend TEXT NOT NULL DEFAULT 'codex',
                enable_web_search INTEGER NOT NULL DEFAULT 0,
                codex_session_id TEXT,
                model TEXT,
                cwd TEXT,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                tools_count INTEGER NOT NULL DEFAULT 0,
                attachments_json TEXT NOT NULL DEFAULT '[]',
                workspace_refs_json TEXT NOT NULL DEFAULT '[]',
                note_md TEXT NOT NULL DEFAULT '',
                raw_events_json TEXT NOT NULL DEFAULT '[]',
                error TEXT,
                archived INTEGER NOT NULL DEFAULT 0,
                bookmarked INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                FOREIGN KEY(parent_id) REFERENCES nodes(id)
            );

            CREATE TABLE IF NOT EXISTS files (
                id TEXT PRIMARY KEY,
                workspace_id TEXT,
                original_name TEXT NOT NULL,
                stored_name TEXT NOT NULL,
                path TEXT NOT NULL,
                mime TEXT,
                size INTEGER NOT NULL,
                text_excerpt TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS node_workspace_files (
                node_id TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                path TEXT NOT NULL,
                size INTEGER NOT NULL,
                mtime REAL NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY(node_id, rel_path),
                FOREIGN KEY(node_id) REFERENCES nodes(id)
            );

            -- "workspace" in this table means a user project (a group of PDFs + a shared
            -- file drawer). This is distinct from WORK_DIR / app/workspace.py / /api/workspace/*,
            -- which is the AI's scratch directory.
            CREATE TABLE IF NOT EXISTS workspaces (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_opened_at TEXT
            );

            -- Workspace categories group the top-level workspaces on the home dashboard
            -- into labeled sections. They are GLOBAL (not scoped to a workspace) — distinct
            -- from the `categories` table below, which groups a workspace's PDFs. A workspace
            -- with category_id NULL is "Uncategorized" (an always-present section in the UI).
            CREATE TABLE IF NOT EXISTS workspace_categories (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                position REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            -- Categories group a workspace's PDFs into kanban columns. A document with
            -- category_id NULL is "Uncategorized" (an always-present column in the UI).
            CREATE TABLE IF NOT EXISTS categories (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                title TEXT NOT NULL,
                position REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(workspace_id) REFERENCES workspaces(id)
            );

            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                workspace_id TEXT,
                file_id TEXT NOT NULL,
                title TEXT NOT NULL,
                original_name TEXT NOT NULL,
                num_pages INTEGER,
                category_id TEXT,
                position REAL NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                deadline TEXT,
                studied_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_opened_at TEXT,
                FOREIGN KEY(workspace_id) REFERENCES workspaces(id),
                FOREIGN KEY(file_id) REFERENCES files(id),
                FOREIGN KEY(category_id) REFERENCES categories(id)
            );

            CREATE TABLE IF NOT EXISTS highlights (
                id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL,
                page INTEGER NOT NULL,
                rects_json TEXT NOT NULL DEFAULT '[]',
                quote TEXT NOT NULL DEFAULT '',
                color TEXT NOT NULL DEFAULT 'yellow',
                node_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(document_id) REFERENCES documents(id),
                FOREIGN KEY(node_id) REFERENCES nodes(id)
            );

            -- File-backed notes. The Markdown body lives on disk (NOTES_DIR/<rel_path>);
            -- this table only records which node/highlight a note file belongs to. One
            -- note per target (UNIQUE), so editing upserts rather than piling up files.
            CREATE TABLE IF NOT EXISTS notes (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,            -- 'node' | 'highlight'
                target_id TEXT NOT NULL,       -- nodes.id or highlights.id
                rel_path TEXT NOT NULL,        -- path to the .md file, relative to NOTES_DIR
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(kind, target_id)
            );

            -- Time tracking. One row per contiguous *counted* study interval: a passive
            -- reading span, or a Pomodoro work phase. Breaks are never persisted here, and
            -- idle/blurred time is excluded by the client (it only reports active seconds).
            -- `seconds` is authoritative (accumulated from heartbeats), NOT ended_at-started_at,
            -- because wall-clock span includes idle/paused time that must not count.
            -- workspace_id is denormalized from the document at creation so workspace totals
            -- are a plain SUM with no join.
            CREATE TABLE IF NOT EXISTS study_sessions (
                id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'passive',  -- 'passive' | 'pomodoro'
                seconds INTEGER NOT NULL DEFAULT 0,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(document_id) REFERENCES documents(id),
                FOREIGN KEY(workspace_id) REFERENCES workspaces(id)
            );

            -- LOCAL-ONLY (never synced): per-workspace bring-your-own LLM settings. A row with
            -- workspace_id '' holds the device default. NULL columns fall back to env defaults.
            CREATE TABLE IF NOT EXISTS llm_credentials (
                workspace_id TEXT PRIMARY KEY,
                base_url TEXT,
                api_key TEXT,
                auth_type TEXT,
                model TEXT,
                updated_at TEXT NOT NULL
            );

            -- LOCAL-ONLY key/value settings for this device (device_id, linked identity, ...).
            CREATE TABLE IF NOT EXISTS local_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_nodes_parent_id ON nodes(parent_id);
            CREATE INDEX IF NOT EXISTS idx_nodes_status ON nodes(status);
            CREATE INDEX IF NOT EXISTS idx_files_created_at ON files(created_at);
            CREATE INDEX IF NOT EXISTS idx_node_workspace_files_node_id ON node_workspace_files(node_id);
            CREATE INDEX IF NOT EXISTS idx_highlights_document_id ON highlights(document_id);
            CREATE INDEX IF NOT EXISTS idx_notes_target ON notes(kind, target_id);
            CREATE INDEX IF NOT EXISTS idx_sessions_document ON study_sessions(document_id);
            CREATE INDEX IF NOT EXISTS idx_sessions_workspace ON study_sessions(workspace_id);
            CREATE INDEX IF NOT EXISTS idx_workspaces_archived ON workspaces(archived);
            -- Indexes on documents/files workspace_id are created further below, AFTER the
            -- ALTER migration that guarantees the column exists on old databases.
            """
        )
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(nodes)").fetchall()}
        if "workspace_refs_json" not in columns:
            conn.execute("ALTER TABLE nodes ADD COLUMN workspace_refs_json TEXT NOT NULL DEFAULT '[]'")
        if "note_md" not in columns:
            conn.execute("ALTER TABLE nodes ADD COLUMN note_md TEXT NOT NULL DEFAULT ''")
        if "backend" not in columns:
            conn.execute("ALTER TABLE nodes ADD COLUMN backend TEXT NOT NULL DEFAULT 'codex'")
        if "enable_web_search" not in columns:
            conn.execute("ALTER TABLE nodes ADD COLUMN enable_web_search INTEGER NOT NULL DEFAULT 0")
        if "document_id" not in columns:
            conn.execute("ALTER TABLE nodes ADD COLUMN document_id TEXT")
        if "source_highlight_id" not in columns:
            conn.execute("ALTER TABLE nodes ADD COLUMN source_highlight_id TEXT")
        # document_id is added by the ALTER above; build its index only after the column
        # exists (keeps old databases upgrading cleanly).
        conn.execute("CREATE INDEX IF NOT EXISTS idx_nodes_document_id ON nodes(document_id)")

        # Backfill the workspace_id column (old databases lacked it on documents/files).
        doc_columns = {row["name"] for row in conn.execute("PRAGMA table_info(documents)").fetchall()}
        if "workspace_id" not in doc_columns:
            conn.execute("ALTER TABLE documents ADD COLUMN workspace_id TEXT")
        file_columns = {row["name"] for row in conn.execute("PRAGMA table_info(files)").fetchall()}
        if "workspace_id" not in file_columns:
            conn.execute("ALTER TABLE files ADD COLUMN workspace_id TEXT")
        # Content hash: the sync blob key (identical bytes upload once).
        if "sha256" not in file_columns:
            conn.execute("ALTER TABLE files ADD COLUMN sha256 TEXT")
        # Kanban categories: documents gain a nullable category_id and a float position
        # (gap-based ordering) on old databases.
        if "category_id" not in doc_columns:
            conn.execute("ALTER TABLE documents ADD COLUMN category_id TEXT")
        if "position" not in doc_columns:
            conn.execute("ALTER TABLE documents ADD COLUMN position REAL NOT NULL DEFAULT 0")
        # Study schedule: a nullable deadline (ISO date) and studied_at timestamp
        # (NULL = not yet studied). Added here on old databases.
        if "deadline" not in doc_columns:
            conn.execute("ALTER TABLE documents ADD COLUMN deadline TEXT")
        if "studied_at" not in doc_columns:
            conn.execute("ALTER TABLE documents ADD COLUMN studied_at TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_workspace_id ON documents(workspace_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_category_id ON documents(category_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_categories_workspace_id ON categories(workspace_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_files_workspace_id ON files(workspace_id)")

        # Per-workspace LLM settings (bring-your-own endpoint/key/model for the Claude backend).
        # NULL on any column means "fall back to the env/config default" — see
        # get_workspace_llm_settings(). Old databases get these columns added here.
        ws_columns = {row["name"] for row in conn.execute("PRAGMA table_info(workspaces)").fetchall()}
        for col in ("api_base_url", "api_key", "api_auth_type", "api_model"):
            if col not in ws_columns:
                conn.execute(f"ALTER TABLE workspaces ADD COLUMN {col} TEXT")
        # Home-dashboard categories: workspaces gain a nullable category_id (→ workspace_categories)
        # and a float position (gap-based ordering) on old databases.
        if "category_id" not in ws_columns:
            conn.execute("ALTER TABLE workspaces ADD COLUMN category_id TEXT")
        if "position" not in ws_columns:
            conn.execute("ALTER TABLE workspaces ADD COLUMN position REAL NOT NULL DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_workspaces_category_id ON workspaces(category_id)")
        _migrate_llm_settings_to_local_table(conn)

        # Attribution + visibility (shared workspaces). created_by is the author's Google email
        # (NULL until this device links an account; backfilled then). visibility is 'shared' or
        # 'private' — private highlights/notes never leave the author's own storage.
        for table, cols in (
            ("nodes", ("created_by",)),
            ("highlights", ("created_by", "visibility")),
            ("notes", ("created_by", "visibility", "body_hash")),
        ):
            existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for col in cols:
                if col in existing:
                    continue
                if col == "visibility":
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN visibility TEXT NOT NULL DEFAULT 'shared'")
                else:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")

        _migrate_node_notes_to_files(conn)
        _reconcile_notes(conn)

        # Sync bookkeeping tables + change-capture triggers (after every ALTER above, since the
        # triggers name synced columns).
        sync_capture.install(conn)


def _migrate_llm_settings_to_local_table(conn: sqlite3.Connection) -> None:
    """One-time move of the legacy ``workspaces.api_*`` columns into ``llm_credentials``.

    The columns stay in the schema (SQLite can't always drop them) but are cleared, so a
    workspace row never carries a secret and the sync engine can copy it verbatim.
    """
    rows = conn.execute(
        "SELECT id, api_base_url, api_key, api_auth_type, api_model FROM workspaces "
        "WHERE COALESCE(api_base_url, api_key, api_auth_type, api_model) IS NOT NULL"
    ).fetchall()
    for row in rows:
        conn.execute(
            "INSERT OR IGNORE INTO llm_credentials (workspace_id, base_url, api_key, auth_type, model, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (row["id"], row["api_base_url"], row["api_key"], row["api_auth_type"], row["api_model"], now_iso()),
        )
        conn.execute(
            "UPDATE workspaces SET api_base_url = NULL, api_key = NULL, api_auth_type = NULL, "
            "api_model = NULL WHERE id = ?",
            (row["id"],),
        )


VISIBILITIES = ("shared", "private")


def current_user_email() -> Optional[str]:
    """The Google account linked on this device (the author of new rows), or None."""
    return get_local_setting("google_email")


def backfill_created_by(email: str) -> None:
    """Attribute every not-yet-attributed node/highlight/note to ``email`` (first link)."""
    with DB_LOCK, db_connection() as conn:
        for table in ("nodes", "highlights", "notes"):
            conn.execute(f"UPDATE {table} SET created_by = ? WHERE created_by IS NULL", (email,))


def get_local_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    with DB_LOCK, db_connection() as conn:
        row = conn.execute("SELECT value FROM local_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row and row["value"] is not None else default


def set_local_setting(key: str, value: Optional[str]) -> None:
    with DB_LOCK, db_connection() as conn:
        if value is None:
            conn.execute("DELETE FROM local_settings WHERE key = ?", (key,))
        else:
            conn.execute(
                "INSERT INTO local_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )


def _migrate_node_notes_to_files(conn: sqlite3.Connection) -> None:
    """One-time backfill: move any legacy inline ``nodes.note_md`` into a file-backed note.

    The ``note_md`` column is left in place (unread afterwards) so the upgrade is
    non-destructive; new writes go through the notes layer / ``notes`` table.
    """
    rows = conn.execute(
        "SELECT id, note_md FROM nodes WHERE note_md IS NOT NULL AND TRIM(note_md) != ''"
    ).fetchall()
    for row in rows:
        node_id = row["id"]
        already = conn.execute(
            "SELECT 1 FROM notes WHERE kind = 'node' AND target_id = ?", (node_id,)
        ).fetchone()
        if already:
            continue
        note_id = uuid.uuid4().hex
        rel_path = f"{note_id}.md"
        try:
            note_file_path(rel_path).write_text(str(row["note_md"]), encoding="utf-8")
        except OSError:
            continue
        created_at = now_iso()
        conn.execute(
            "INSERT INTO notes (id, kind, target_id, rel_path, created_at, updated_at) "
            "VALUES (?, 'node', ?, ?, ?, ?)",
            (note_id, node_id, rel_path, created_at, created_at),
        )


def _reconcile_notes(conn: sqlite3.Connection) -> None:
    """Drop note rows whose backing file has vanished (e.g. a crash between the two writes)."""
    for row in conn.execute("SELECT id, rel_path FROM notes").fetchall():
        if not note_file_path(row["rel_path"]).exists():
            conn.execute("DELETE FROM notes WHERE id = ?", (row["id"],))


def public_node(row: sqlite3.Row) -> Dict[str, Any]:
    """Turn a nodes row into the JSON-friendly dict the API returns.

    JSON text columns are parsed into real lists, and the integer flags become booleans.
    Legacy account_* columns (if present on an old database) are dropped defensively.
    """
    node = dict(row)
    node["attachments"] = safe_json_loads(node.pop("attachments_json", "[]"), [])
    node["workspace_refs"] = safe_json_loads(node.pop("workspace_refs_json", "[]"), [])
    node["raw_events"] = safe_json_loads(node.pop("raw_events_json", "[]"), [])
    for legacy_key in ("account_name", "account_path", "account_reason"):
        node.pop(legacy_key, None)
    node["archived"] = bool(node["archived"])
    node["bookmarked"] = bool(node["bookmarked"])
    node["enable_web_search"] = bool(node.get("enable_web_search"))
    return node


def _read_note_md(rel_path: Optional[str]) -> str:
    if not rel_path:
        return ""
    try:
        return note_file_path(rel_path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""


def _attach_node_notes(conn: sqlite3.Connection, nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Fill each node's ``note_md`` from its file-backed note (empty string when none).

    Done in one batched query over the ``notes`` table rather than per node, so a big
    tree costs a single round-trip plus one small file read per annotated node.
    """
    if not nodes:
        return nodes
    rel_by_target: Dict[str, str] = {}
    ids = [n["id"] for n in nodes]
    chunk = 500
    for start in range(0, len(ids), chunk):
        part = ids[start : start + chunk]
        placeholders = ",".join("?" * len(part))
        rows = conn.execute(
            f"SELECT target_id, rel_path FROM notes WHERE kind = 'node' AND target_id IN ({placeholders})",
            part,
        ).fetchall()
        for row in rows:
            rel_by_target[row["target_id"]] = row["rel_path"]
    for node in nodes:
        node["note_md"] = _read_note_md(rel_by_target.get(node["id"]))
    return nodes


def get_node(node_id: str) -> Optional[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        row = conn.execute("SELECT * FROM nodes WHERE id = ?", (node_id,)).fetchone()
        if not row:
            return None
        node = public_node(row)
        _attach_node_notes(conn, [node])
    return node


def _resolve_file_row(row: sqlite3.Row) -> Dict[str, Any]:
    """Convert a files row to a dict, resolving the stored path to absolute."""
    item = dict(row)
    item["path"] = resolve_stored_path(item["path"])
    return item


def get_file(file_id: str) -> Optional[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        row = conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
    return _resolve_file_row(row) if row else None


def get_files(file_ids: Iterable[str]) -> List[Dict[str, Any]]:
    ids = [str(file_id) for file_id in file_ids if str(file_id).strip()]
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    with DB_LOCK, db_connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM files WHERE id IN ({placeholders}) ORDER BY created_at",
            ids,
        ).fetchall()
    return [_resolve_file_row(row) for row in rows]


def create_node(
    parent_id: Optional[str],
    prompt: str,
    file_ids: List[str],
    workspace_refs: List[Dict[str, Any]],
    backend: str = "codex",
    enable_web_search: bool = False,
    document_id: Optional[str] = None,
    source_highlight_id: Optional[str] = None,
) -> Dict[str, Any]:
    if parent_id and not get_node(parent_id):
        raise ValueError("Parent node does not exist")

    files = get_files(file_ids)
    attachments = [
        {
            "id": item["id"],
            "name": item["original_name"],
            "path": item["path"],
            "mime": item.get("mime"),
            "size": item["size"],
        }
        for item in files
    ]

    quote = ""
    if source_highlight_id:
        hl = get_highlight(source_highlight_id)
        quote = (hl or {}).get("quote") or ""

    node_id = uuid.uuid4().hex
    created_at = now_iso()
    author = current_user_email()
    with DB_LOCK, db_connection() as conn:
        conn.execute(
            """
            INSERT INTO nodes (
                id, parent_id, title, prompt, status, backend, enable_web_search,
                attachments_json, workspace_refs_json, cwd,
                document_id, source_highlight_id, created_by,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                node_id,
                parent_id,
                compose_node_title(quote, prompt),
                prompt,
                backend,
                1 if enable_web_search else 0,
                json.dumps(attachments, ensure_ascii=False),
                json.dumps(workspace_refs, ensure_ascii=False),
                str(WORK_DIR),
                document_id,
                source_highlight_id,
                author,
                created_at,
                created_at,
            ),
        )
    node = get_node(node_id)
    if not node:
        raise RuntimeError("Failed to create node")
    return node


def update_node(node_id: str, **fields: Any) -> None:
    allowed = {
        "title",
        "answer",
        "status",
        "codex_session_id",
        "model",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "tools_count",
        "raw_events_json",
        "error",
        "archived",
        "bookmarked",
        "completed_at",
        "updated_at",
    }
    payload = {key: value for key, value in fields.items() if key in allowed}
    payload["updated_at"] = payload.get("updated_at") or now_iso()
    if not payload:
        return
    assignments = ", ".join(f"{key} = ?" for key in payload.keys())
    values = list(payload.values()) + [node_id]
    with DB_LOCK, db_connection() as conn:
        conn.execute(f"UPDATE nodes SET {assignments} WHERE id = ?", values)


def nodes_for_project(root_id: str) -> List[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        rows = conn.execute(
            """
            WITH RECURSIVE project_nodes(id) AS (
                SELECT ?
                UNION ALL
                SELECT nodes.id FROM nodes JOIN project_nodes ON nodes.parent_id = project_nodes.id
            )
            SELECT nodes.* FROM nodes
            JOIN project_nodes ON nodes.id = project_nodes.id
            ORDER BY nodes.created_at
            """,
            (root_id,),
        ).fetchall()
        return _attach_node_notes(conn, [public_node(row) for row in rows])


def path_to_node(node_id: Optional[str]) -> List[Dict[str, Any]]:
    if not node_id:
        return []

    seen = set()
    path: List[Dict[str, Any]] = []
    current = node_id
    with DB_LOCK, db_connection() as conn:
        while current:
            if current in seen:
                break
            seen.add(current)
            row = conn.execute("SELECT * FROM nodes WHERE id = ?", (current,)).fetchone()
            if not row:
                break
            node = public_node(row)
            path.append(node)
            current = node.get("parent_id")
    path.reverse()
    return path


# ── workspaces (a user project: a group of PDFs + a shared file drawer) ────

# Workspaces are always selected with their local-only LLM settings joined in as cred_*.
_WS_SELECT = (
    "SELECT w.*, c.base_url AS cred_base_url, c.api_key AS cred_api_key, "
    "c.auth_type AS cred_auth_type, c.model AS cred_model "
    "FROM workspaces w LEFT JOIN llm_credentials c ON c.workspace_id = w.id"
)


def public_workspace(row: sqlite3.Row) -> Dict[str, Any]:
    ws = dict(row)
    ws["archived"] = bool(ws.get("archived"))
    # LLM settings live in the local-only llm_credentials table; the legacy columns on the
    # workspaces row are always NULL after migration and are replaced here.
    ws["api_base_url"] = ws.pop("cred_base_url", None)
    ws["api_auth_type"] = ws.pop("cred_auth_type", None)
    ws["api_model"] = ws.pop("cred_model", None)
    # Never expose the stored API key/token to the frontend; report only whether one is set.
    raw_key = ws.pop("cred_api_key", None)
    ws.pop("api_key", None)
    ws["has_api_key"] = bool((raw_key or "").strip())
    return ws


def create_workspace(title: str, description: str = "") -> Dict[str, Any]:
    ws_id = uuid.uuid4().hex
    created_at = now_iso()
    with DB_LOCK, db_connection() as conn:
        # New workspaces append to the bottom of the Uncategorized section (category_id NULL).
        row = conn.execute(
            "SELECT COALESCE(MAX(position), 0) AS m FROM workspaces WHERE category_id IS NULL"
        ).fetchone()
        position = float(row["m"] or 0) + 1.0
        conn.execute(
            """
            INSERT INTO workspaces (id, title, description, position, created_at, updated_at, last_opened_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (ws_id, (title or "Untitled workspace").strip(), description or "", position, created_at, created_at, created_at),
        )
    ws = get_workspace(ws_id)
    if not ws:
        raise RuntimeError("Failed to create workspace")
    return ws


def get_workspace(workspace_id: str) -> Optional[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        row = conn.execute(f"{_WS_SELECT} WHERE w.id = ?", (workspace_id,)).fetchone()
    return public_workspace(row) if row else None


def get_workspace_llm_settings(workspace_id: Optional[str]) -> Dict[str, Any]:
    """Resolve the Claude-backend connection settings for a workspace.

    Returns {base_url, api_key, auth_type, model}. Any field the workspace has not set is
    returned as None, which the runner treats as "fall back to the env/config default"
    (the anthropic SDK reads ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN / ANTHROPIC_API_KEY
    from the environment itself; model falls back to CLAUDE_API_MODEL). This is the only
    accessor that returns the raw key, and it is used server-side only — never serialized
    to the frontend (see public_workspace()).
    """
    empty = {"base_url": None, "api_key": None, "auth_type": None, "model": None}
    if not workspace_id:
        return empty
    with DB_LOCK, db_connection() as conn:
        row = conn.execute(
            "SELECT base_url, api_key, auth_type, model FROM llm_credentials WHERE workspace_id = ?",
            (workspace_id,),
        ).fetchone()
    if not row:
        return empty
    from .secretbox import decrypt

    def _clean(value: Any) -> Optional[str]:
        value = (value or "").strip()
        return value or None

    return {
        "base_url": _clean(row["base_url"]),
        "api_key": _clean(decrypt(row["api_key"])),
        "auth_type": _clean(row["auth_type"]),
        "model": _clean(row["model"]),
    }


def list_workspaces(include_archived: bool = False) -> List[Dict[str, Any]]:
    """List workspaces ordered by board position (then recency), each annotated with its
    total PDF count and a per-document-category breakdown for the home card."""
    where = "" if include_archived else "WHERE w.archived = 0"
    with DB_LOCK, db_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT w.*, c.base_url AS cred_base_url, c.api_key AS cred_api_key,
                   c.auth_type AS cred_auth_type, c.model AS cred_model,
                   (SELECT COUNT(*) FROM documents d
                     WHERE d.workspace_id = w.id AND d.archived = 0) AS document_count,
                   (SELECT MIN(d.deadline) FROM documents d
                     WHERE d.workspace_id = w.id AND d.archived = 0
                       AND d.studied_at IS NULL AND d.deadline IS NOT NULL) AS urgent_deadline,
                   (SELECT COALESCE(SUM(s.seconds), 0) FROM study_sessions s
                     WHERE s.workspace_id = w.id) AS seconds_total
            FROM workspaces w
            LEFT JOIN llm_credentials c ON c.workspace_id = w.id
            {where}
            ORDER BY w.position ASC, COALESCE(w.last_opened_at, w.created_at) DESC
            """
        ).fetchall()
        # Per-document-category paper counts, grouped once for every workspace.
        count_rows = conn.execute(
            """
            SELECT d.workspace_id AS workspace_id,
                   d.category_id AS category_id,
                   c.title AS category_title,
                   c.position AS category_position,
                   COUNT(*) AS n
            FROM documents d
            LEFT JOIN categories c ON c.id = d.category_id
            WHERE d.archived = 0
            GROUP BY d.workspace_id, d.category_id
            """
        ).fetchall()
    # Build {workspace_id: [{category_id, title, count}]}, ordered by category position with
    # the NULL ("Uncategorized") group last.
    counts_by_ws: Dict[str, List[Dict[str, Any]]] = {}
    for r in count_rows:
        counts_by_ws.setdefault(r["workspace_id"], []).append(
            {
                "category_id": r["category_id"],
                "title": r["category_title"] if r["category_id"] else "Uncategorized",
                "count": int(r["n"] or 0),
                "_pos": (float(r["category_position"]) if r["category_id"] is not None else float("inf")),
            }
        )
    for items in counts_by_ws.values():
        items.sort(key=lambda it: (it.pop("_pos"), it["title"].lower()))
    out = []
    for row in rows:
        ws = public_workspace(row)
        ws["document_count"] = int(ws.get("document_count") or 0)
        ws["seconds_total"] = int(ws.get("seconds_total") or 0)
        ws["category_counts"] = counts_by_ws.get(ws["id"], [])
        out.append(ws)
    return out


def update_workspace(workspace_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    """Update a workspace's synced fields (title/description/archived) and/or its
    local-only LLM settings (api_base_url/api_key/api_auth_type/api_model)."""
    row_fields = {k: v for k, v in fields.items() if k in {"title", "description", "archived"}}
    # LLM-settings columns: for these, an empty/blank string means "clear → use the env default",
    # which we store as NULL. (The route omits api_key entirely when the user leaves it blank, so
    # a blank password field never wipes an existing key.)
    settings_map = {"api_base_url": "base_url", "api_key": "api_key", "api_auth_type": "auth_type", "api_model": "model"}
    cred_fields: Dict[str, Any] = {}
    for key, col in settings_map.items():
        if key in fields:
            value = fields[key]
            if isinstance(value, str) and not value.strip():
                value = None
            if col == "api_key" and value is not None:
                from .secretbox import encrypt

                value = encrypt(value)
            cred_fields[col] = value
    if not row_fields and not cred_fields:
        return get_workspace(workspace_id)
    now = now_iso()
    with DB_LOCK, db_connection() as conn:
        if row_fields:
            row_fields["updated_at"] = now
            assignments = ", ".join(f"{key} = ?" for key in row_fields.keys())
            conn.execute(
                f"UPDATE workspaces SET {assignments} WHERE id = ?",
                list(row_fields.values()) + [workspace_id],
            )
        if cred_fields:
            conn.execute(
                "INSERT OR IGNORE INTO llm_credentials (workspace_id, updated_at) VALUES (?, ?)",
                (workspace_id, now),
            )
            cred_fields["updated_at"] = now
            assignments = ", ".join(f"{key} = ?" for key in cred_fields.keys())
            conn.execute(
                f"UPDATE llm_credentials SET {assignments} WHERE workspace_id = ?",
                list(cred_fields.values()) + [workspace_id],
            )
    return get_workspace(workspace_id)


def touch_workspace(workspace_id: str) -> None:
    with DB_LOCK, db_connection() as conn:
        conn.execute(
            "UPDATE workspaces SET last_opened_at = ?, updated_at = ? WHERE id = ?",
            (now_iso(), now_iso(), workspace_id),
        )


def set_workspace_placement(
    workspace_id: str, category_id: Optional[str], position: float
) -> Optional[Dict[str, Any]]:
    """Move a workspace to a home-dashboard category (NULL = Uncategorized) at a float
    position. Kept separate from update_workspace() so a drag never touches title/LLM fields."""
    with DB_LOCK, db_connection() as conn:
        conn.execute(
            "UPDATE workspaces SET category_id = ?, position = ?, updated_at = ? WHERE id = ?",
            (category_id, float(position), now_iso(), workspace_id),
        )
    return get_workspace(workspace_id)


# ── workspace categories (home-dashboard sections, global) ──────────────

def public_workspace_category(row: sqlite3.Row) -> Dict[str, Any]:
    cat = dict(row)
    cat["position"] = float(cat.get("position") or 0)
    return cat


def create_workspace_category(title: str) -> Dict[str, Any]:
    cat_id = uuid.uuid4().hex
    created_at = now_iso()
    with DB_LOCK, db_connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(position), 0) AS m FROM workspace_categories"
        ).fetchone()
        position = float(row["m"] or 0) + 1.0
        conn.execute(
            "INSERT INTO workspace_categories (id, title, position, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (cat_id, title.strip() or "Untitled", position, created_at, created_at),
        )
    cat = get_workspace_category(cat_id)
    if not cat:
        raise RuntimeError("Failed to create workspace category")
    return cat


def get_workspace_category(category_id: str) -> Optional[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        row = conn.execute(
            "SELECT * FROM workspace_categories WHERE id = ?", (category_id,)
        ).fetchone()
    return public_workspace_category(row) if row else None


def list_workspace_categories() -> List[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM workspace_categories ORDER BY position ASC, created_at ASC"
        ).fetchall()
    return [public_workspace_category(row) for row in rows]


def update_workspace_category(
    category_id: str, *, title: Optional[str] = None, position: Optional[float] = None
) -> Optional[Dict[str, Any]]:
    sets: List[str] = []
    params: List[Any] = []
    if title is not None:
        sets.append("title = ?")
        params.append(title.strip() or "Untitled")
    if position is not None:
        sets.append("position = ?")
        params.append(float(position))
    if sets:
        sets.append("updated_at = ?")
        params.append(now_iso())
        params.append(category_id)
        with DB_LOCK, db_connection() as conn:
            conn.execute(
                f"UPDATE workspace_categories SET {', '.join(sets)} WHERE id = ?", params
            )
    return get_workspace_category(category_id)


def delete_workspace_category(category_id: str) -> Dict[str, Any]:
    """Delete a home category; its workspaces fall back to Uncategorized (category_id NULL)."""
    with DB_LOCK, db_connection() as conn:
        conn.execute(
            "UPDATE workspaces SET category_id = NULL, updated_at = ? WHERE category_id = ?",
            (now_iso(), category_id),
        )
        conn.execute("DELETE FROM workspace_categories WHERE id = ?", (category_id,))
    return {"deleted": True}


def delete_workspace(workspace_id: str) -> Dict[str, Any]:
    """Delete a workspace and all its PDFs (their trees, highlights, attachment rows) and shared files."""
    with DB_LOCK, db_connection() as conn:
        doc_ids = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM documents WHERE workspace_id = ?", (workspace_id,)
            ).fetchall()
        ]
        # Collect stored paths for every file the workspace owns (shared files and the
        # PDFs its documents point at) so we can remove them from disk after the commit.
        file_paths = [
            r["path"]
            for r in conn.execute(
                """
                SELECT path FROM files
                WHERE workspace_id = ?
                   OR id IN (SELECT file_id FROM documents WHERE workspace_id = ?)
                """,
                (workspace_id, workspace_id),
            ).fetchall()
        ]
        note_paths: List[str] = []
        node_count = 0
        for doc_id in doc_ids:
            node_count += conn.execute(
                "SELECT COUNT(*) AS c FROM nodes WHERE document_id = ?", (doc_id,)
            ).fetchone()["c"]
            note_paths += _purge_notes(
                conn, "node", "SELECT id FROM nodes WHERE document_id = ?", (doc_id,)
            )
            note_paths += _purge_notes(
                conn, "highlight", "SELECT id FROM highlights WHERE document_id = ?", (doc_id,)
            )
            conn.execute("DELETE FROM highlights WHERE document_id = ?", (doc_id,))
            conn.execute(
                "DELETE FROM node_workspace_files WHERE node_id IN (SELECT id FROM nodes WHERE document_id = ?)",
                (doc_id,),
            )
            conn.execute("DELETE FROM nodes WHERE document_id = ?", (doc_id,))
        conn.execute("DELETE FROM study_sessions WHERE workspace_id = ?", (workspace_id,))
        conn.execute(
            "DELETE FROM files WHERE workspace_id = ? OR id IN (SELECT file_id FROM documents WHERE workspace_id = ?)",
            (workspace_id, workspace_id),
        )
        conn.execute("DELETE FROM documents WHERE workspace_id = ?", (workspace_id,))
        conn.execute("DELETE FROM workspaces WHERE id = ?", (workspace_id,))
        conn.execute("DELETE FROM llm_credentials WHERE workspace_id = ?", (workspace_id,))
    for stored in file_paths:
        delete_file_from_disk(stored)
    for rel in note_paths:
        unlink_note_file(rel)
    return {"deleted_documents": len(doc_ids), "deleted_nodes": int(node_count)}


def list_files_for_workspace(workspace_id: str) -> List[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM files WHERE workspace_id = ? ORDER BY created_at DESC",
            (workspace_id,),
        ).fetchall()
    return [_resolve_file_row(row) for row in rows]


# ── documents / highlights ──────────────────────────────────────────────

def public_document(row: sqlite3.Row) -> Dict[str, Any]:
    doc = dict(row)
    doc["archived"] = bool(doc.get("archived"))
    doc["studied"] = bool(doc.get("studied_at"))
    # Total counted study time (seconds); 0 when the row was selected without the subquery.
    doc["seconds_total"] = int(doc.get("seconds_total") or 0)
    return doc


def public_highlight(row: sqlite3.Row) -> Dict[str, Any]:
    item = dict(row)
    item["rects"] = safe_json_loads(item.pop("rects_json", "[]"), [])
    item["page"] = int(item.get("page") or 0)
    return item


def create_document(
    file_id: str,
    title: str,
    original_name: str,
    num_pages: Optional[int],
    workspace_id: Optional[str] = None,
    category_id: Optional[str] = None,
) -> Dict[str, Any]:
    if not get_file(file_id):
        raise ValueError("File does not exist")
    if workspace_id and not get_workspace(workspace_id):
        raise ValueError("Workspace does not exist")
    category_id = category_id or None
    if category_id and not get_category(category_id):
        raise ValueError("Category does not exist")
    doc_id = uuid.uuid4().hex
    created_at = now_iso()
    with DB_LOCK, db_connection() as conn:
        # New PDFs append to the bottom of their target column (category_id, or NULL
        # for Uncategorized). `IS` matches NULL correctly.
        row = conn.execute(
            "SELECT COALESCE(MAX(position), 0) AS m FROM documents "
            "WHERE workspace_id IS ? AND category_id IS ?",
            (workspace_id, category_id),
        ).fetchone()
        position = float(row["m"] or 0) + 1.0
        conn.execute(
            """
            INSERT INTO documents (id, workspace_id, file_id, title, original_name, num_pages, category_id, position, created_at, updated_at, last_opened_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (doc_id, workspace_id, file_id, title or original_name, original_name, num_pages, category_id, position, created_at, created_at, created_at),
        )
    doc = get_document(doc_id)
    if not doc:
        raise RuntimeError("Failed to create document")
    return doc


# Documents are always selected with their file's byte size joined in (as `size`) and their
# total counted study time (as `seconds_total`), so the UI can show a size, a download
# affordance, and a time-on-paper badge per paper.
_DOC_SELECT = (
    "SELECT d.*, f.size AS size, "
    "(SELECT COALESCE(SUM(s.seconds), 0) FROM study_sessions s WHERE s.document_id = d.id) "
    "AS seconds_total "
    "FROM documents d LEFT JOIN files f ON f.id = d.file_id"
)


def get_document(document_id: str) -> Optional[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        row = conn.execute(f"{_DOC_SELECT} WHERE d.id = ?", (document_id,)).fetchone()
    return public_document(row) if row else None


def get_document_by_filename(original_name: str, workspace_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Look up a document by its original filename within a workspace (or at the top level).

    Used by the batch-upload endpoint to make re-uploads idempotent: same filename in the
    same workspace returns the existing document instead of creating a duplicate.
    """
    with DB_LOCK, db_connection() as conn:
        row = conn.execute(
            f"{_DOC_SELECT} WHERE d.original_name = ? AND d.workspace_id IS ?",
            (original_name, workspace_id),
        ).fetchone()
    return public_document(row) if row else None


def list_documents(
    workspace_id: Optional[str] = None, *, unassigned_only: bool = False
) -> List[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        if unassigned_only:
            rows = conn.execute(
                f"{_DOC_SELECT} WHERE d.archived = 0 AND d.workspace_id IS NULL "
                "ORDER BY d.position ASC, d.created_at DESC"
            ).fetchall()
        elif workspace_id:
            rows = conn.execute(
                f"{_DOC_SELECT} WHERE d.archived = 0 AND d.workspace_id = ? "
                "ORDER BY d.position ASC, COALESCE(d.last_opened_at, d.created_at) DESC",
                (workspace_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                f"{_DOC_SELECT} WHERE d.archived = 0 "
                "ORDER BY d.position ASC, COALESCE(d.last_opened_at, d.created_at) DESC"
            ).fetchall()
    return [public_document(row) for row in rows]


def touch_document(document_id: str, num_pages: Optional[int] = None) -> None:
    fields = {"last_opened_at": now_iso(), "updated_at": now_iso()}
    with DB_LOCK, db_connection() as conn:
        if num_pages is not None:
            conn.execute(
                "UPDATE documents SET num_pages = ?, last_opened_at = ?, updated_at = ? WHERE id = ?",
                (int(num_pages), fields["last_opened_at"], fields["updated_at"], document_id),
            )
        else:
            conn.execute(
                "UPDATE documents SET last_opened_at = ?, updated_at = ? WHERE id = ?",
                (fields["last_opened_at"], fields["updated_at"], document_id),
            )


def update_document(document_id: str, title: str) -> None:
    """Update document title and rename the file on disk."""
    with DB_LOCK, db_connection() as conn:
        # Get the document and its file info
        doc = conn.execute(
            "SELECT file_id FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
        
        if not doc:
            raise ValueError("Document not found")
        
        file_id = doc["file_id"]
        
        # Get the current file record
        file_record = conn.execute(
            "SELECT path, stored_name FROM files WHERE id = ?", (file_id,)
        ).fetchone()
        
        if not file_record:
            raise ValueError("File not found")
        
        # Resolve the old file path
        old_path = Path(resolve_stored_path(file_record["path"]))
        
        # Ensure title ends with .pdf extension
        new_title = title.strip()
        if not new_title.lower().endswith('.pdf'):
            new_title = f"{new_title}.pdf"
        
        # New file path (same directory, new name)
        new_path = old_path.parent / new_title
        
        # Rename the file on disk if it exists and the new name is different
        file_renamed = False
        if old_path.exists() and old_path.is_file():
            if old_path != new_path:  # Only rename if name actually changed
                try:
                    old_path.rename(new_path)
                    file_renamed = True
                except OSError as e:
                    raise ValueError(f"Failed to rename file from {old_path} to {new_path}: {e}")
            else:
                file_renamed = True  # No rename needed, but mark as successful
        
        # Calculate the new stored path (relative to WORK_DIR if possible)
        try:
            new_stored_path = str(new_path.relative_to(WORK_DIR))
        except ValueError:
            # If not relative to WORK_DIR, use absolute path
            new_stored_path = str(new_path)
        
        # Update the files table with new name and path
        conn.execute(
            "UPDATE files SET original_name = ?, stored_name = ?, path = ? WHERE id = ?",
            (new_title, new_title, new_stored_path, file_id),
        )
        
        # Update document title and timestamp
        conn.execute(
            "UPDATE documents SET title = ?, original_name = ?, updated_at = ? WHERE id = ?",
            (new_title, new_title, now_iso(), document_id),
        )


def set_document_placement(
    document_id: str, category_id: Optional[str], position: float
) -> Optional[Dict[str, Any]]:
    """Move a document to a category (NULL = Uncategorized) at a float position.
    Kept separate from update_document() so a drag never touches the file on disk."""
    with DB_LOCK, db_connection() as conn:
        conn.execute(
            "UPDATE documents SET category_id = ?, position = ?, updated_at = ? WHERE id = ?",
            (category_id, float(position), now_iso(), document_id),
        )
    return get_document(document_id)


def move_document_to_workspace(
    document_id: str, workspace_id: Optional[str]
) -> Dict[str, Any]:
    """Reassign a PDF without recreating its document or changing its history."""
    with DB_LOCK, db_connection() as conn:
        doc = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
        if not doc:
            raise LookupError("Document does not exist")
        if workspace_id is not None and not conn.execute(
            "SELECT 1 FROM workspaces WHERE id = ? AND archived = 0", (workspace_id,)
        ).fetchone():
            raise ValueError("Workspace does not exist")
        if doc["workspace_id"] != workspace_id:
            duplicate = conn.execute(
                "SELECT 1 FROM documents WHERE workspace_id IS ? AND original_name = ? AND id != ?",
                (workspace_id, doc["original_name"], document_id),
            ).fetchone()
            if duplicate:
                raise FileExistsError("A PDF with this filename already exists in the destination")
            position = conn.execute(
                "SELECT COALESCE(MAX(position), 0) + 1 FROM documents "
                "WHERE workspace_id IS ? AND category_id IS NULL",
                (workspace_id,),
            ).fetchone()[0]
            conn.execute(
                "UPDATE documents SET workspace_id = ?, category_id = NULL, position = ?, "
                "updated_at = ? WHERE id = ?",
                (workspace_id, position, now_iso(), document_id),
            )
            conn.execute(
                "UPDATE files SET workspace_id = ? WHERE id = ?",
                (workspace_id, doc["file_id"]),
            )
            conn.execute(
                "UPDATE study_sessions SET workspace_id = ? WHERE document_id = ?",
                (workspace_id or "", document_id),
            )
    result = get_document(document_id)
    if not result:
        raise RuntimeError("Moved document could not be loaded")
    return result


_UNSET = object()  # sentinel: "argument not supplied" (distinct from an explicit None)


def update_document_schedule(
    document_id: str,
    *,
    deadline: Any = _UNSET,
    studied: Any = _UNSET,
) -> Optional[Dict[str, Any]]:
    """Partial update of a document's study schedule. Pass `deadline` as an ISO date string
    or None to clear it; pass `studied` as a bool (True stamps studied_at = now, False clears
    it). Omitted arguments are left untouched. Never touches the file on disk."""
    sets: List[str] = []
    params: List[Any] = []
    if deadline is not _UNSET:
        sets.append("deadline = ?")
        params.append(deadline or None)
    if studied is not _UNSET:
        sets.append("studied_at = ?")
        params.append(now_iso() if studied else None)
    if not sets:
        return get_document(document_id)
    sets.append("updated_at = ?")
    params.append(now_iso())
    params.append(document_id)
    with DB_LOCK, db_connection() as conn:
        conn.execute(
            f"UPDATE documents SET {', '.join(sets)} WHERE id = ?",
            params,
        )
    return get_document(document_id)


# ── categories (kanban columns within a workspace) ──────────────────────

def public_category(row: sqlite3.Row) -> Dict[str, Any]:
    cat = dict(row)
    cat["position"] = float(cat.get("position") or 0)
    return cat


def create_category(workspace_id: str, title: str) -> Dict[str, Any]:
    if not get_workspace(workspace_id):
        raise ValueError("Workspace does not exist")
    cat_id = uuid.uuid4().hex
    created_at = now_iso()
    with DB_LOCK, db_connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(position), 0) AS m FROM categories WHERE workspace_id = ?",
            (workspace_id,),
        ).fetchone()
        position = float(row["m"] or 0) + 1.0
        conn.execute(
            "INSERT INTO categories (id, workspace_id, title, position, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (cat_id, workspace_id, title.strip() or "Untitled", position, created_at, created_at),
        )
    cat = get_category(cat_id)
    if not cat:
        raise RuntimeError("Failed to create category")
    return cat


def get_category(category_id: str) -> Optional[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        row = conn.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone()
    return public_category(row) if row else None


def list_categories(workspace_id: str) -> List[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM categories WHERE workspace_id = ? ORDER BY position ASC, created_at ASC",
            (workspace_id,),
        ).fetchall()
    return [public_category(row) for row in rows]


def update_category(
    category_id: str, *, title: Optional[str] = None, position: Optional[float] = None
) -> Optional[Dict[str, Any]]:
    sets: List[str] = []
    params: List[Any] = []
    if title is not None:
        sets.append("title = ?")
        params.append(title.strip() or "Untitled")
    if position is not None:
        sets.append("position = ?")
        params.append(float(position))
    if sets:
        sets.append("updated_at = ?")
        params.append(now_iso())
        params.append(category_id)
        with DB_LOCK, db_connection() as conn:
            conn.execute(f"UPDATE categories SET {', '.join(sets)} WHERE id = ?", params)
    return get_category(category_id)


def delete_category(category_id: str) -> Dict[str, Any]:
    """Delete a category; its documents fall back to Uncategorized (category_id NULL)."""
    with DB_LOCK, db_connection() as conn:
        conn.execute(
            "UPDATE documents SET category_id = NULL, updated_at = ? WHERE category_id = ?",
            (now_iso(), category_id),
        )
        conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
    return {"deleted": True}


def delete_document(document_id: str) -> Dict[str, Any]:
    file_paths: List[str] = []
    with DB_LOCK, db_connection() as conn:
        doc = conn.execute(
            "SELECT file_id FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
        note_paths = _purge_notes(
            conn, "node", "SELECT id FROM nodes WHERE document_id = ?", (document_id,)
        )
        note_paths += _purge_notes(
            conn, "highlight", "SELECT id FROM highlights WHERE document_id = ?", (document_id,)
        )
        conn.execute("DELETE FROM highlights WHERE document_id = ?", (document_id,))
        conn.execute(
            "DELETE FROM node_workspace_files WHERE node_id IN (SELECT id FROM nodes WHERE document_id = ?)",
            (document_id,),
        )
        node_count = conn.execute(
            "SELECT COUNT(*) AS c FROM nodes WHERE document_id = ?", (document_id,)
        ).fetchone()["c"]
        conn.execute("DELETE FROM nodes WHERE document_id = ?", (document_id,))
        conn.execute("DELETE FROM study_sessions WHERE document_id = ?", (document_id,))
        conn.execute("DELETE FROM documents WHERE id = ?", (document_id,))
        # Remove the backing PDF file too, unless some other document still points at it.
        file_id = doc["file_id"] if doc else None
        if file_id:
            still_used = conn.execute(
                "SELECT 1 FROM documents WHERE file_id = ? LIMIT 1", (file_id,)
            ).fetchone()
            if not still_used:
                file_paths = [
                    r["path"]
                    for r in conn.execute(
                        "SELECT path FROM files WHERE id = ?", (file_id,)
                    ).fetchall()
                ]
                conn.execute("DELETE FROM files WHERE id = ?", (file_id,))
    for stored in file_paths:
        delete_file_from_disk(stored)
    for rel in note_paths:
        unlink_note_file(rel)
    return {"deleted_nodes": int(node_count)}


# ── study sessions (time tracking) ─────────────────────────────────────────

_SESSION_KINDS = ("passive", "pomodoro")


def public_session(row: sqlite3.Row) -> Dict[str, Any]:
    s = dict(row)
    s["seconds"] = int(s.get("seconds") or 0)
    return s


def create_study_session(document_id: str, kind: str = "passive") -> Dict[str, Any]:
    """Open a new counted study interval for a document.

    The session's ``workspace_id`` is copied from the document so workspace totals need no
    join. ``seconds`` starts at 0 and is bumped by :func:`beat_study_session`. Raises
    ``ValueError`` if the document is gone or ``kind`` is not a known kind.
    """
    if kind not in _SESSION_KINDS:
        raise ValueError(f"Unknown session kind: {kind!r}")
    session_id = uuid.uuid4().hex
    created_at = now_iso()
    with DB_LOCK, db_connection() as conn:
        doc = conn.execute(
            "SELECT workspace_id FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
        if not doc:
            raise ValueError("Document does not exist")
        workspace_id = doc["workspace_id"] or ""
        conn.execute(
            """
            INSERT INTO study_sessions
                (id, document_id, workspace_id, kind, seconds, started_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (session_id, document_id, workspace_id, kind, created_at, created_at, created_at),
        )
        row = conn.execute(
            "SELECT * FROM study_sessions WHERE id = ?", (session_id,)
        ).fetchone()
    return public_session(row)


def _accrue_session(session_id: str, active_seconds: int, close: bool) -> Optional[Dict[str, Any]]:
    """Set ``seconds = MAX(seconds, active_seconds)`` (robust to dropped/out-of-order beats),
    optionally closing the session. Returns the updated public row, or None if it's gone."""
    try:
        active = max(0, int(active_seconds))
    except (TypeError, ValueError):
        active = 0
    now = now_iso()
    with DB_LOCK, db_connection() as conn:
        exists = conn.execute(
            "SELECT 1 FROM study_sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if not exists:
            return None
        if close:
            conn.execute(
                "UPDATE study_sessions SET seconds = MAX(seconds, ?), ended_at = ?, "
                "updated_at = ? WHERE id = ?",
                (active, now, now, session_id),
            )
        else:
            conn.execute(
                "UPDATE study_sessions SET seconds = MAX(seconds, ?), updated_at = ? WHERE id = ?",
                (active, now, session_id),
            )
        row = conn.execute(
            "SELECT * FROM study_sessions WHERE id = ?", (session_id,)
        ).fetchone()
    return public_session(row) if row else None


def beat_study_session(session_id: str, active_seconds: int) -> Optional[Dict[str, Any]]:
    """Heartbeat: record the client's cumulative active-seconds for an open session."""
    return _accrue_session(session_id, active_seconds, close=False)


def stop_study_session(session_id: str, active_seconds: int) -> Optional[Dict[str, Any]]:
    """Close a session, recording its final cumulative active-seconds."""
    return _accrue_session(session_id, active_seconds, close=True)


def nodes_for_document(document_id: str) -> List[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM nodes WHERE document_id = ? ORDER BY created_at", (document_id,)
        ).fetchall()
        return _attach_node_notes(conn, [public_node(row) for row in rows])


def create_highlight(
    document_id: str,
    page: int,
    rects: List[Dict[str, Any]],
    quote: str,
    color: str = "yellow",
    node_id: Optional[str] = None,
    visibility: str = "shared",
) -> Dict[str, Any]:
    if not get_document(document_id):
        raise ValueError("Document does not exist")
    if visibility not in VISIBILITIES:
        raise ValueError("visibility must be 'shared' or 'private'")
    hl_id = uuid.uuid4().hex
    created_at = now_iso()
    author = current_user_email()
    with DB_LOCK, db_connection() as conn:
        conn.execute(
            """
            INSERT INTO highlights (id, document_id, page, rects_json, quote, color, node_id,
                                    created_by, visibility, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                hl_id,
                document_id,
                int(page),
                json.dumps(rects, ensure_ascii=False),
                quote or "",
                color or "yellow",
                node_id,
                author,
                visibility,
                created_at,
                created_at,
            ),
        )
    return get_highlight(hl_id)  # type: ignore[return-value]


def get_highlight(highlight_id: str) -> Optional[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        row = conn.execute("SELECT * FROM highlights WHERE id = ?", (highlight_id,)).fetchone()
        if not row:
            return None
        hl = public_highlight(row)
        hl["has_note"] = (
            conn.execute(
                "SELECT 1 FROM notes WHERE kind = 'highlight' AND target_id = ?", (highlight_id,)
            ).fetchone()
            is not None
        )
    return hl


def list_highlights(document_id: str) -> List[Dict[str, Any]]:
    with DB_LOCK, db_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM highlights WHERE document_id = ? ORDER BY page, created_at", (document_id,)
        ).fetchall()
        hls = [public_highlight(row) for row in rows]
        annotated = {
            row["target_id"]
            for row in conn.execute(
                """
                SELECT target_id FROM notes
                WHERE kind = 'highlight'
                  AND target_id IN (SELECT id FROM highlights WHERE document_id = ?)
                """,
                (document_id,),
            ).fetchall()
        }
    for hl in hls:
        hl["has_note"] = hl["id"] in annotated
    return hls


def update_highlight(highlight_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    allowed = {"color", "quote", "node_id", "rects_json", "visibility"}
    payload = {key: value for key, value in fields.items() if key in allowed}
    if "visibility" in payload and payload["visibility"] not in VISIBILITIES:
        raise ValueError("visibility must be 'shared' or 'private'")
    if not payload:
        return get_highlight(highlight_id)
    payload["updated_at"] = now_iso()
    assignments = ", ".join(f"{key} = ?" for key in payload.keys())
    values = list(payload.values()) + [highlight_id]
    with DB_LOCK, db_connection() as conn:
        conn.execute(f"UPDATE highlights SET {assignments} WHERE id = ?", values)
    return get_highlight(highlight_id)


def link_highlight_to_node(highlight_id: str, node_id: str) -> None:
    with DB_LOCK, db_connection() as conn:
        conn.execute(
            "UPDATE highlights SET node_id = ?, updated_at = ? WHERE id = ?",
            (node_id, now_iso(), highlight_id),
        )


def _purge_notes(conn: sqlite3.Connection, kind: str, target_subquery: str, params: tuple) -> List[str]:
    """Within an open transaction, delete note rows whose target matches ``target_subquery``
    and return their file paths (unlink them from disk after the commit)."""
    rows = conn.execute(
        f"SELECT rel_path FROM notes WHERE kind = ? AND target_id IN ({target_subquery})",
        (kind, *params),
    ).fetchall()
    rel_paths = [row["rel_path"] for row in rows]
    if rel_paths:
        conn.execute(
            f"DELETE FROM notes WHERE kind = ? AND target_id IN ({target_subquery})",
            (kind, *params),
        )
    return rel_paths


def delete_highlight(highlight_id: str) -> bool:
    with DB_LOCK, db_connection() as conn:
        note_paths = _purge_notes(conn, "highlight", "?", (highlight_id,))
        # Drop the forward link from any node that was asked from this highlight so it
        # doesn't dangle (the node itself is independent and stays).
        conn.execute(
            "UPDATE nodes SET source_highlight_id = NULL WHERE source_highlight_id = ?",
            (highlight_id,),
        )
        cur = conn.execute("DELETE FROM highlights WHERE id = ?", (highlight_id,))
        deleted = cur.rowcount > 0
    for rel in note_paths:
        unlink_note_file(rel)
    return deleted
