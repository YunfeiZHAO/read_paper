"""What syncs: tables, columns, primary keys, and how a row maps to its workspace.

Anything not listed here is device-local by construction: ``raw_events_json``,
``codex_session_id``, ``cwd`` and the legacy ``note_md`` on nodes; ``files.path`` (rebuilt on
each device); workspace home-page placement and ``last_opened_at``; ``llm_credentials`` and
``local_settings`` entirely.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Tuple

KEY_SEP = "\x1f"  # joins composite primary keys into one row_id


@dataclass(frozen=True)
class TableSpec:
    name: str
    pk: Tuple[str, ...]
    columns: Tuple[str, ...]           # synced columns (always includes the pk)
    # SQL returning (workspace_id, visibility) for a row, with ``:id`` (or the pk columns) bound.
    scope_sql: str
    # Synced columns whose change alone does NOT trigger a sync (they ride along with real
    # changes). updated_at by default: e.g. streaming run-log writes bump it on nodes.
    quiet: Tuple[str, ...] = field(default=("updated_at",))

    @property
    def watched(self) -> Tuple[str, ...]:
        return tuple(c for c in self.columns if c not in self.pk and c not in self.quiet)

    def row_id_sql(self, alias: str) -> str:
        parts = [f"{alias}.{c}" for c in self.pk]
        return f" || char(31) || ".join(parts)

    def split_row_id(self, row_id: str) -> Dict[str, str]:
        values = row_id.split(KEY_SEP) if len(self.pk) > 1 else [row_id]
        return dict(zip(self.pk, values))

    def where_pk(self) -> str:
        return " AND ".join(f"{c} = ?" for c in self.pk)


_DOC_SCOPE = "SELECT d.workspace_id, 'shared' FROM documents d WHERE d.id = "

TABLES: List[TableSpec] = [
    TableSpec(
        "workspaces", ("id",),
        ("id", "title", "description", "archived", "created_at", "updated_at"),
        "SELECT id, 'shared' FROM workspaces WHERE id = :id",
    ),
    TableSpec(
        "categories", ("id",),
        ("id", "workspace_id", "title", "position", "created_at", "updated_at"),
        "SELECT workspace_id, 'shared' FROM categories WHERE id = :id",
    ),
    TableSpec(
        "files", ("id",),
        ("id", "workspace_id", "original_name", "stored_name", "mime", "size", "text_excerpt",
         "sha256", "created_at"),
        # A file belongs to its workspace, else to the workspace of a document using it as its
        # PDF, else to the workspace of a node that attached it.
        """SELECT COALESCE(
               (SELECT workspace_id FROM files WHERE id = :id),
               (SELECT d.workspace_id FROM documents d WHERE d.file_id = :id AND d.workspace_id IS NOT NULL LIMIT 1),
               (SELECT d.workspace_id FROM nodes n JOIN documents d ON d.id = n.document_id
                 WHERE n.attachments_json LIKE '%' || :id || '%' AND d.workspace_id IS NOT NULL LIMIT 1)
           ), 'shared'""",
    ),
    TableSpec(
        "documents", ("id",),
        ("id", "workspace_id", "file_id", "title", "original_name", "num_pages", "category_id",
         "position", "archived", "deadline", "studied_at", "created_at", "updated_at"),
        "SELECT workspace_id, 'shared' FROM documents WHERE id = :id",
    ),
    TableSpec(
        "highlights", ("id",),
        ("id", "document_id", "page", "rects_json", "quote", "color", "node_id", "created_by",
         "visibility", "created_at", "updated_at"),
        "SELECT d.workspace_id, h.visibility FROM highlights h JOIN documents d ON d.id = h.document_id WHERE h.id = :id",
    ),
    TableSpec(
        "nodes", ("id",),
        ("id", "parent_id", "document_id", "source_highlight_id", "title", "prompt", "answer",
         "status", "backend", "enable_web_search", "model", "prompt_tokens", "completion_tokens",
         "total_tokens", "tools_count", "attachments_json", "workspace_refs_json", "error",
         "archived", "bookmarked", "created_by", "created_at", "updated_at", "completed_at"),
        "SELECT d.workspace_id, 'shared' FROM nodes n JOIN documents d ON d.id = n.document_id WHERE n.id = :id",
    ),
    TableSpec(
        "notes", ("id",),
        ("id", "kind", "target_id", "created_by", "visibility", "body_hash", "created_at", "updated_at"),
        """SELECT COALESCE(
               (SELECT d.workspace_id FROM notes x JOIN nodes n ON x.kind = 'node' AND n.id = x.target_id
                  JOIN documents d ON d.id = n.document_id WHERE x.id = :id),
               (SELECT d.workspace_id FROM notes x JOIN highlights h ON x.kind = 'highlight' AND h.id = x.target_id
                  JOIN documents d ON d.id = h.document_id WHERE x.id = :id)
           ), (SELECT visibility FROM notes WHERE id = :id)""",
        # A body edit changes body_hash (the Markdown itself lives in a file, sent as "body").
    ),
    TableSpec(
        "node_workspace_files", ("node_id", "rel_path"),
        ("node_id", "rel_path", "size", "mtime", "created_at"),
        "SELECT d.workspace_id, 'shared' FROM nodes n JOIN documents d ON d.id = n.document_id WHERE n.id = :node_id",
    ),
    TableSpec(
        "study_sessions", ("id",),
        ("id", "document_id", "workspace_id", "kind", "seconds", "started_at", "ended_at",
         "created_at", "updated_at"),
        "SELECT NULLIF(workspace_id, ''), 'shared' FROM study_sessions WHERE id = :id",
    ),
]

BY_NAME: Dict[str, TableSpec] = {t.name: t for t in TABLES}

# Rows that hang off a row: when a document moves workspace (or a highlight changes visibility)
# its dependents must be re-pushed to the new scope. (table, child_table, SQL selecting child row_ids)
DEPENDENTS: Dict[str, List[Tuple[str, str]]] = {
    "documents": [
        ("highlights", "SELECT id FROM highlights WHERE document_id = ?"),
        ("nodes", "SELECT id FROM nodes WHERE document_id = ?"),
        ("files", "SELECT file_id FROM documents WHERE id = ?"),
        ("study_sessions", "SELECT id FROM study_sessions WHERE document_id = ?"),
        ("notes", "SELECT x.id FROM notes x JOIN nodes n ON x.kind='node' AND n.id = x.target_id WHERE n.document_id = ?"),
        ("notes", "SELECT x.id FROM notes x JOIN highlights h ON x.kind='highlight' AND h.id = x.target_id WHERE h.document_id = ?"),
        ("node_workspace_files", "SELECT f.node_id || char(31) || f.rel_path FROM node_workspace_files f JOIN nodes n ON n.id = f.node_id WHERE n.document_id = ?"),
    ],
}
