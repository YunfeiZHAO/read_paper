# Serverless sync & sharing via Google Drive — spec

**Status:** spec agreed, nothing implemented yet (branch `cloud-sync`).

Goal: every user keeps their workspaces — PDFs, metadata, highlights, Q&A trees, notes — in
**their own Google Drive**, syncs them across their own devices, and shares workspaces with other
people **through Drive's own sharing**. There is **no server to run**: Google provides identity
(Google account), storage (Drive) and access control (Drive permissions). Each user runs the app
locally (macOS app today; the Docker deployment as an optional single-user device).

## Decisions

| Topic | Decision |
|---|---|
| Architecture | Serverless, client-only. No hub, no accounts DB, no multi-tenant server. |
| Identity | The user's Google account (email + Drive `permissionId`). |
| Storage unit | **One folder + SQLite per workspace**, locally and in Drive. |
| Sync transport | Google Drive, a **visible** `Read Paper/` folder. S3 deferred (no identities or sharing; personal-only). |
| Sharing | Drive permissions: owner / writer → editor / reader → viewer. Grant by email, revoke by removing the permission, link sharing via Drive links. |
| Private vs shared items | Each note/highlight author chooses `shared` or `private`, changeable anytime. Private items live in the author's own Drive, never in the shared folder. |
| API keys | Never synced. Local per device; a run uses the **asking user's** key. Platform LLM service later via the same resolver. |
| Not synced | `raw_events_json`, `codex_session_id`, `cwd`, nodes still `queued`/`running`, API keys, OAuth tokens. |
| OAuth scope | Own-device sync works with `drive.file`. Cross-user sync likely needs restricted `drive` scope (see Phase 3 prototype). **Default: stay unverified** — ≤100 users, consent screen shows an "unverified app" warning. Revisit if the app goes public (verification + yearly security assessment). |
| Web | **Default:** existing Docker server becomes a *single-user device* linked to its owner's Drive. Later, optionally, a static browser-only "lite" client (reader + notes + Claude via user's key, no bash/Codex tools). |
| Existing data | Migrated into the per-workspace layout; owned by the Google account that first links Drive. |
| Sandboxing | Single user per machine, so no cross-user isolation needed. AI tool commands still run in a sandbox against **prompt injection from PDFs** (Seatbelt on macOS, bubblewrap on Linux). |

## What serverless removes

Compared to the earlier hosted design: no `accounts.sqlite` user table, password logins, sign-up
allowlist, `memberships` / `share_links` tables, user search, or cross-user run sandbox. The only
future server-side piece is the optional LLM service — a stateless proxy that checks quota and
forwards to the model provider.

## Phases

1. Per-workspace storage + local-only settings + attribution
2. Sync plumbing (HLC, triggers, tombstones, content hashes), tested against a fake storage
3. Google Drive storage: scope prototype → own-device sync → sharing
4. macOS integration (Keychain, sync menu, Seatbelt sandbox)
5. Optional: Docker server as single-user device; browser lite client

---

## Phase 1 — Per-workspace storage

```
DATA_DIR/
├─ local.sqlite                  device_id, linked Google identity, home-page categories/order,
│                                llm_credentials, private_items, sync cursors & state
└─ workspaces/<ws_id>/
    ├─ ws.sqlite                 documents, categories, highlights, nodes, notes index,
    │                            files, node_workspace_files, study_sessions
    ├─ uploads/ notes/           PDFs + attachments, note Markdown bodies
    └─ scratch/                  the AI's working dir for this workspace only
```

- `open_workspace(ws_id)` returns a connection bound to that workspace's paths. `db.py` stops
  reading global `DB_PATH` / `WORK_DIR`; a `contextvars.ContextVar` set by a FastAPI dependency
  carries the current workspace, so most of `db.py` changes mechanically.
- `workspace_categories` (home-page grouping) moves to `local.sqlite` — a personal view.
- `workspaces.api_*` columns move to `local.sqlite.llm_credentials(workspace_id NULL, base_url,
  api_key, auth_type, model)`; `workspace_id NULL` = device default. API keys go in the Keychain
  on macOS.
- `resolve_llm_credentials(workspace)` → per-workspace override → device default → env default.
  A future "platform service" credential source plugs in here.
- **Attribution:** `created_by` (Google email; `NULL` before linking) on `nodes`, `highlights`,
  `notes`, so shared workspaces show who asked/wrote what.
- **Migration:** a one-shot step splits the current `qa.sqlite` into per-workspace DBs and moves
  files/notes/scratch. The old DB is kept as `qa.sqlite.pre-split` until deleted. `transfer.py`'s
  column whitelists are the starting point.

## Phase 2 — Sync plumbing (storage-agnostic)

Sync unit = **one workspace**. Each device writes only its own files to storage; all merging is
local. A collaborator's devices are just more devices of that workspace.

Drive layout (per workspace):

```
Read Paper/<Workspace title>/
├─ <Paper title>.pdf            human-readable; sha256 in appProperties
└─ .sync/
    ├─ library.json             workspace_id, format_version
    ├─ devices/<device_id>/
    │   ├─ device.json          name, owner email, last_seen, cursors {device_id: last_seq}
    │   └─ changes/<seq>.jsonl.gz
    ├─ blobs/<sha256>           attachments + scratch files referenced by nodes
    └─ snapshots/<device>-<seq>.json.gz
Read Paper/.private/<ws_id>/    the author's private notes/highlights for that workspace
```

The PDFs in the visible folder are for browsing; editing or deleting them in Drive is unsupported.
Renaming a paper in the app renames the Drive file (tracked by file ID).

Local machinery in each `ws.sqlite`:
- **Hybrid logical clock** column `sync_hlc` on every synced table (robust to clock skew).
- **Triggers** on insert/update/delete append `(table, row_id, op, hlc)` to `sync_outbox`;
  delete triggers also write `sync_tombstones`. A `sync_state.applying` flag disables triggers
  while applying remote batches (no echo).
- `files.sha256`; `files.path` is never synced — rebuilt locally from `file_id/stored_name`.
- Note bodies travel inside change records and are written to local `notes/`.
- Local-only columns are stripped on push and preserved on apply. Nodes are pushed only once
  `done`/`failed`; other devices show "run log is on <device>" in the activity timeline.

Merge rules:

| Data | Rule |
|---|---|
| Row fields | Last-writer-wins by HLC, per row (per column later if needed) |
| Note text | LWW, but if both sides changed since the last common version, the loser is kept as a "conflicted copy" block |
| Delete vs edit | Delete wins |
| Child before parent | Accepted (FKs not enforced); the tree completes when the parent arrives |

Engine (`app/sync/engine.py`, background thread):
- **Push:** debounce ~5 s after a local change → upload new blobs → upload the change batch
  (blobs first, so a batch never references a missing blob).
- **Pull:** on startup, every ~60 s, and on window focus; Drive `changes` API lists new batches;
  apply them in one transaction.
- **Compaction without a coordinator:** any device may write a snapshot; a batch is deleted once
  every active device's cursor passes it; devices unseen > 90 days are dropped and re-bootstrap
  from a snapshot; unreferenced blobs are deleted after a grace period.
- **First link:** the local workspace becomes the initial snapshot. Linking a device that already
  has a copy merges (uuids never collide).
- Routes: `/api/sync/status`, `/api/sync/now`, `/api/sync/google/connect|callback`,
  `/api/sync/disconnect`. UI status pill: synced / syncing / offline / error.
- `Storage` interface (`put`, `get`, `list`, `list_changes`, `delete`) with an in-memory
  implementation for tests: two workspace DBs exercising every merge rule, tombstones, echo
  suppression, compaction and re-bootstrap.

## Phase 3 — Google Drive

**3a. Scope prototype (first, blocks 3c).** Verify whether, under `drive.file`, Bob's app can
see files Alice's app adds later to a folder shared with Bob (expected: no). Outcome sets the
scope: `drive.file` for own-device sync only, or restricted `drive` for sharing.

**3b. Own-device sync.**
- `app/sync/drive.py`: thin Drive v3 client over `httpx` (resumable upload, list, download,
  `changes`, permissions) — avoids bundling google-api-python-client into PyInstaller.
- OAuth: "Desktop app" client with PKCE and a loopback redirect to the local server's
  `/api/sync/google/callback` (works for both macOS and the single-user Docker device).
- ⚠️ Publish the OAuth app to **In production** — in "Testing", refresh tokens expire after 7 days.
- Refresh token: Keychain on macOS; encrypted in `local.sqlite` (key from `.env`) on Docker.

**3c. Sharing.**
- **Share:** enter an email + role → Drive permissions API on the workspace folder; Drive sends
  the invite. **Link:** Drive "anyone with the link" reader/writer.
- **Open shared:** an in-app "Shared with me" list of Read Paper workspace folders (found via
  `library.json`); opening one creates the local workspace and starts syncing.
- **Revoke:** remove the Drive permission. The revoked user's app loses access and deletes its
  local copy on next sync (best-effort — data already on someone's device can't be guaranteed
  erased).
- **Viewers** (Drive reader) can read everything shared but not edit or ask questions; they
  write no device logs.
- **Private items** sync to `Read Paper/.private/<ws_id>/` in the author's own Drive; toggling
  visibility moves the item between stores.
- Runs in a shared workspace use the asking user's local key.
- Accepted: a collaborator's uploads count against *their* Drive quota; editors are trusted like
  Google Docs editors (they can write anything into the folder).

## Phase 4 — macOS integration

- Sync menu + status item; sync on app activation.
- Keychain for OAuth tokens and API keys (closes the open item in `docs/macos-app-plan.md`).
- `sandboxed_exec(ws, argv)` for all three runners: Seatbelt profile allowing only the workspace's
  `scratch/` (rw), `uploads/` (ro), the tool venv and system libs; env cleared of secrets; network
  allowed. On by default, user-visible off switch. Tests assert a sandboxed command can't read
  `local.sqlite`, another workspace, or the server's env secrets.

## Phase 5 — Optional

- **Docker server as a single-user device:** `AUTH_USERS` reduced to the single owner, links to
  the owner's Drive, same sync engine; sandbox via bubblewrap (needs user namespaces; nsjail
  fallback).
- **Browser lite client:** static site using Google Identity Services + Drive from JS; reader,
  highlights, notes, Claude via the user's key; no bash/Codex.
- **S3:** personal-only sync backend behind the same `Storage` interface, if someone needs it.

## Open items

- Scope prototype result (Phase 3a).
- Per-column merge and lazy PDF download — after v1 if needed.
- Platform LLM service (credential source + metering) — later.
