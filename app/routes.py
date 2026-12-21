"""All HTTP routes, attached to a single FastAPI APIRouter and registered by create_app()."""
from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Cookie, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.background import BackgroundTask

from .auth import AUTH_ENABLED, create_session_token, verify_credentials, verify_session_token
from .config import (
    AUTH_SESSION_TIMEOUT_SECONDS,
    BACKENDS,
    BASE_DIR,
    ENABLE_WEB_SEARCH,
    WORKSPACE_TEXT_PREVIEW_BYTES,
    WORK_DIR,
)
from . import notes
from .db import (
    DB_LOCK,
    create_category,
    create_document,
    create_highlight,
    create_node,
    get_document_by_filename,
    create_study_session,
    create_workspace,
    create_workspace_category,
    beat_study_session,
    stop_study_session,
    db_connection,
    delete_category,
    delete_document,
    delete_highlight,
    delete_workspace,
    delete_workspace_category,
    get_category,
    get_document,
    get_file,
    get_highlight,
    get_node,
    get_workspace,
    get_workspace_category,
    link_highlight_to_node,
    list_categories,
    list_documents,
    move_document_to_workspace,
    list_files_for_workspace,
    list_highlights,
    list_workspace_categories,
    list_workspaces,
    nodes_for_document,
    nodes_for_project,
    public_node,
    set_document_placement,
    set_workspace_placement,
    touch_document,
    touch_workspace,
    unlink_note_file,
    update_category,
    update_document,
    update_document_schedule,
    update_highlight,
    update_node,
    update_workspace,
    update_workspace_category,
)
from .events import (
    collect_tools_count,
    collect_usage,
    extract_answer_from_events,
    find_first_key,
    trim_events_for_storage,
)
from .export import export_subtree_markdown
from .prompts import build_prompt_for_node
from . import config
from .runners import start_worker
from .runners.claude_code_stream import claude_version, find_claude
from .transfer import ImportError_, export_workspace, import_workspace
from .uploads import secure_filename, store_upload
from .utils import compact_title, now_iso, rows_to_dicts
from .workspace import (
    normalize_workspace_refs,
    public_workspace_file,
    resolve_workspace_file,
    workspace_files_for_node,
    workspace_kind,
)

router = APIRouter()

INDEX_HTML = BASE_DIR / "templates" / "index.html"

def _session_token(request: Request) -> Optional[str]:
    """The session JWT sent with this request, or None.

    An ``Authorization: Bearer <jwt>`` header (native apps, agents, scripts) takes precedence
    over the ``auth_token`` cookie (the browser frontend). Both carry the same token returned
    by /api/auth/login.
    """
    auth_header = request.headers.get("authorization", "")
    if auth_header[:7].lower() == "bearer ":
        return auth_header[7:].strip() or None
    return request.cookies.get("auth_token") or None


def _require_auth(request: Request) -> None:
    """Raise 401 unless auth is disabled or the request carries a valid session token."""
    if not AUTH_ENABLED:
        return

    token = _session_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required")

    if not verify_session_token(token):
        raise HTTPException(status_code=401, detail="Invalid or expired session")


# ── Authentication endpoints ────────────────────────────────────────────

@router.get("/api/auth/status", tags=["Authentication"])
def api_auth_status() -> Dict[str, Any]:
    """Return authentication status."""
    # `desktop` tells the frontend it runs inside the native app: the "local" backend is then
    # answered server-side (no localhost bridge) and native window hooks may be available.
    return {"auth_enabled": AUTH_ENABLED, "desktop": config.DESKTOP_MODE}


@router.get("/api/local-claude/status", tags=["Application"])
def api_local_claude_status(request: Request) -> Dict[str, Any]:
    """Desktop mode: whether the server can find the user's `claude` CLI (replaces the bridge
    health check, which only applies to the browser-driven web deployment)."""
    _require_auth(request)
    claude_bin = find_claude()
    return {
        "ok": claude_bin is not None,
        "project": "readpaper",
        "claude": claude_version(claude_bin) if claude_bin else None,
    }


@router.post("/api/auth/login", tags=["Authentication"])
async def api_auth_login(request: Request) -> JSONResponse:
    """Login endpoint: verify credentials and return session token."""
    if not AUTH_ENABLED:
        raise HTTPException(status_code=403, detail="Authentication is not enabled")
    
    payload = await _json_body(request)
    email = str(payload.get("email") or "").strip()
    password = str(payload.get("password") or "").strip()
    
    if not email or not password:
        raise HTTPException(status_code=400, detail="Email and password are required")
    
    if not verify_credentials(email, password):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    
    token = create_session_token(email)
    response = JSONResponse({"message": "Login successful", "email": email, "token": token}, status_code=200)
    # Detect HTTPS from the Forwarded/X-Forwarded-Proto headers Traefik/nginx set,
    # or from the request URL scheme. Use secure=True when on HTTPS so the cookie
    # is sent back by the browser; non-secure cookies are silently dropped over HTTPS.
    forwarded_proto = (
        request.headers.get("x-forwarded-proto") or
        request.headers.get("forwarded", "").split("proto=")[-1].split(";")[0]
    ).strip().lower()
    is_https = forwarded_proto == "https" or str(request.url.scheme) == "https"
    response.set_cookie(
        key="auth_token",
        value=token,
        httponly=True,
        secure=is_https,
        samesite="lax",
        max_age=AUTH_SESSION_TIMEOUT_SECONDS,  # matches the JWT's own expiry
    )
    return response


@router.post("/api/auth/logout", tags=["Authentication"])
def api_auth_logout() -> JSONResponse:
    """Logout endpoint: clear session token."""
    response = JSONResponse({"message": "Logout successful"})
    response.delete_cookie(key="auth_token")
    return response


@router.get("/api/auth/verify", tags=["Authentication"])
def api_auth_verify(request: Request) -> Dict[str, Any]:
    """Verify if the current session is valid."""
    if not AUTH_ENABLED:
        return {"authenticated": True}
    
    token = _session_token(request)
    if not token:
        return {"authenticated": False}

    email = verify_session_token(token)
    if email:
        return {"authenticated": True, "email": email}
    
    return {"authenticated": False}


_STATIC_REF_RE = re.compile(r'((?:src|href)=")/static/([^"?#]+)(")')


def _static_version(rel_path: str) -> str:
    path = BASE_DIR / "static" / rel_path
    try:
        stat = path.stat()
    except OSError:
        return ""
    return hashlib.sha1(f"{stat.st_mtime_ns}:{stat.st_size}".encode()).hexdigest()[:10]


def _versioned_index_html() -> str:
    """Append ?v=<hash> to /static/ asset URLs so a deploy busts proxy/CDN/browser caches
    (e.g. Cloudflare caches .js/.css by extension, which would pair new HTML with stale JS)."""
    html = INDEX_HTML.read_text(encoding="utf-8")

    def repl(m: re.Match) -> str:
        version = _static_version(m.group(2))
        suffix = f"?v={version}" if version else ""
        return f"{m.group(1)}/static/{m.group(2)}{suffix}{m.group(3)}"

    return _STATIC_REF_RE.sub(repl, html)


@router.get("/", response_class=HTMLResponse, tags=["Application"])
def index() -> HTMLResponse:
    return HTMLResponse(
        _versioned_index_html(),
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@router.get("/favicon.ico", tags=["Application"])
def favicon() -> Response:
    return Response(status_code=204)


@router.get("/api/tree", tags=["Questions"])
def api_tree(request: Request) -> Dict[str, Any]:
    """Return every node and file in the database (the frontend's initial tree load)."""
    _require_auth(request)
    with DB_LOCK, db_connection() as conn:
        node_rows = conn.execute("SELECT * FROM nodes ORDER BY created_at").fetchall()
        file_rows = conn.execute("SELECT * FROM files ORDER BY created_at DESC").fetchall()
    return {
        "nodes": [public_node(row) for row in node_rows],
        "files": rows_to_dicts(file_rows),
        "work_dir": str(WORK_DIR),
    }


@router.post("/api/ask", tags=["Questions"])
async def api_ask(request: Request) -> JSONResponse:
    """Create a queued Q&A node and kick off a background worker to answer it.

    Returns 202 immediately with the created node; the answer streams in later and the
    frontend polls /api/tree to see the node move queued → running → done/failed.
    """
    _require_auth(request)
    payload = await _json_body(request)
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt is required")
    parent_id = payload.get("parent_id") or None
    file_ids = payload.get("file_ids") or []
    if not isinstance(file_ids, list):
        raise HTTPException(status_code=400, detail="file_ids must be an array")
    workspace_refs_payload = payload.get("workspace_refs") or []
    if not isinstance(workspace_refs_payload, list):
        raise HTTPException(status_code=400, detail="workspace_refs must be an array")
    workspace_refs = normalize_workspace_refs(workspace_refs_payload)
    backend = str(payload.get("backend") or "claude").strip() or "claude"
    if backend not in BACKENDS:
        raise HTTPException(status_code=400, detail=f"backend must be one of {sorted(BACKENDS)}")
    enable_web_search = payload.get("enable_web_search")
    enable_web_search = ENABLE_WEB_SEARCH if enable_web_search is None else bool(enable_web_search)

    document_id = payload.get("document_id") or None
    source_highlight_id = payload.get("source_highlight_id") or None
    # Inherit document_id from the parent: a forked child still belongs to the same PDF.
    if not document_id and parent_id:
        parent = get_node(parent_id)
        if parent:
            document_id = parent.get("document_id")

    try:
        node = create_node(
            parent_id,
            prompt,
            file_ids,
            workspace_refs,
            backend=backend,
            enable_web_search=enable_web_search,
            document_id=document_id,
            source_highlight_id=source_highlight_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if source_highlight_id:
        link_highlight_to_node(source_highlight_id, node["id"])
    if backend == "local" and config.DESKTOP_MODE:
        # Native app: the server runs on the user's machine, so it runs their `claude` itself.
        local_model = str(payload.get("model") or "").strip()
        if local_model:
            update_node(node["id"], model=local_model)
            node["model"] = local_model
    elif backend == "local":
        # Browser-driven: the user's local Claude Code answers this via the localhost bridge, so
        # no server-side worker runs. Hand back the fully built prompt (the browser can't walk the
        # ancestor tree itself) and let the browser POST results to /api/nodes/{id}/bridge-events.
        # The browser will also fetch the PDF and send it to the bridge as a base64 file, so we
        # just tell the prompt what filename to expect in the working directory.
        pdf_filename = ""
        if node.get("document_id"):
            doc = get_document(node["document_id"])
            if doc:
                pdf_filename = doc.get("original_name") or ""
        built_prompt = build_prompt_for_node(node, pdf_filename=pdf_filename)
        return JSONResponse({"node": node, "prompt": built_prompt}, status_code=201)
    start_worker(node["id"])
    return JSONResponse({"node": node}, status_code=202)


@router.post("/api/nodes/{node_id}/bridge-events", tags=["Questions"])
async def api_bridge_events(node_id: str, request: Request) -> Dict[str, Any]:
    """Persist events/answer produced by the browser-driven local Claude Code bridge.

    The browser runs the model on the user's machine and POSTs here periodically while running
    and once at the end. No key or LLM call touches the server; this only writes the result into
    the normal node lifecycle (reusing the same event→answer/tokens/tools derivation the runners
    use), so the tree, polling, export, and tool-activity UI all work unchanged.
    """
    _require_auth(request)
    node = get_node(node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Node does not exist")
    if node.get("backend") != "local":
        raise HTTPException(status_code=400, detail="Node is not a local-backend node")
    if node.get("status") in {"done", "failed"}:
        raise HTTPException(status_code=409, detail="Node is already finalized")

    payload = await _json_body(request)
    events = payload.get("events")
    if not isinstance(events, list):
        raise HTTPException(status_code=400, detail="events must be an array")
    status = str(payload.get("status") or "running")
    if status not in {"running", "done", "failed"}:
        raise HTTPException(status_code=400, detail="status must be running, done, or failed")

    fields: Dict[str, Any] = {
        "status": status,
        "raw_events_json": json.dumps(trim_events_for_storage(events), ensure_ascii=False),
        "tools_count": collect_tools_count(events),
    }
    session_id = find_first_key(events, ("thread_id", "session_id", "sessionId", "conversation_id"))
    if session_id:
        fields["codex_session_id"] = session_id
    model = payload.get("model")
    if isinstance(model, str) and model.strip():
        fields["model"] = model.strip()

    if status in {"running"}:
        update_node(node_id, **fields)
        return {"node": get_node(node_id)}

    # Terminal: derive the answer + token usage from the event stream, same as the runners.
    answer = extract_answer_from_events(events)
    usage = collect_usage(events, node.get("prompt") or "", answer)
    fields.update(
        answer=answer,
        prompt_tokens=usage["prompt_tokens"],
        completion_tokens=usage["completion_tokens"],
        total_tokens=usage["total_tokens"],
        completed_at=now_iso(),
    )
    if status == "failed":
        fields["error"] = str(payload.get("error") or "Local Claude Code bridge reported a failure")[-8000:]
    elif not answer:
        fields["status"] = "failed"
        fields["error"] = "The local bridge finished but produced no answer"
    else:
        fields["error"] = None

    update_node(node_id, **fields)
    return {"node": get_node(node_id)}


@router.post(
    "/api/upload",
    tags=["Files"],
    summary="Upload question attachments",
)
async def api_upload(
    request: Request,
    files: Optional[List[UploadFile]] = File(None),
    file: Optional[List[UploadFile]] = File(None),
    workspace_id: str = Form(""),
) -> JSONResponse:
    """Store one or more files as attachments for questions.

    This endpoint does not create PDF documents. Use ``/api/batch-upload`` to
    import PDFs into the document library with duplicate handling.
    Send uploads using the ``files`` field (repeat it for multiple files).
    The legacy ``file`` field is also accepted but is not shown in Swagger.
    """
    _require_auth(request)
    uploaded = files or file or []
    if not uploaded:
        raise HTTPException(status_code=400, detail="No file received")
    workspace_id = (workspace_id or "").strip() or None
    if workspace_id and not get_workspace(workspace_id):
        raise HTTPException(status_code=400, detail="Workspace does not exist")
    saved_files = []
    for item in uploaded:
        if not item.filename:
            continue
        data = await item.read()
        saved_files.append(store_upload(item.filename, data, item.content_type, workspace_id=workspace_id))
    return JSONResponse({"files": saved_files}, status_code=201)


@router.post(
    "/api/batch-upload",
    tags=["Files"],
    summary="Import PDFs as workspace documents",
)
async def api_batch_upload(
    request: Request,
    files: Optional[List[UploadFile]] = File(None),
    file: Optional[List[UploadFile]] = File(None),
    workspace_id: str = Form(""),
    workspace_name: str = Form(""),
    category_id: str = Form(""),
    on_conflict: str = Form("skip"),
) -> JSONResponse:
    """Import one or more PDFs as documents, using filename as a workspace-scoped key.

    Unlike ``/api/upload``, this creates document records in the PDF library rather
    than storing question attachments. Use ``workspace_id`` or ``workspace_name``
    to choose a workspace; omit both to place PDFs in the dashboard's Uploaded
    inbox. ``category_id`` optionally assigns the created documents to a category
    in the selected workspace.

    Send PDFs as binary multipart uploads using the ``files`` field (repeat it
    for multiple PDFs). The legacy ``file`` field is also accepted but is not
    shown in Swagger. Do not send both fields or text placeholders.

    Auth: accepts ``Authorization: Bearer <session-JWT>`` (from ``/api/auth/login``) so
    agents and scripts can call this without a browser session. Falls back to the standard
    session-cookie check when no Bearer token is present.

    ``on_conflict`` controls what happens when a document with the same filename already
    exists in the target workspace:
      - ``skip``    (default) — return the existing document, do not re-upload.
      - ``replace`` — overwrite the stored file and update the document record.

    Returns a list of per-file results, each with ``status`` set to one of
    ``created``, ``already_exists``, or ``failed``.
    A file replaced using ``on_conflict=replace`` has status ``replaced``.
    """
    _require_auth(request)

    uploaded = files or file or []
    if not uploaded:
        raise HTTPException(status_code=400, detail="No file received")

    if on_conflict not in {"skip", "replace"}:
        raise HTTPException(status_code=400, detail="on_conflict must be 'skip' or 'replace'")

    workspace_id = (workspace_id or "").strip() or None
    workspace_name = (workspace_name or "").strip()
    category_id = (category_id or "").strip() or None

    # Resolve workspace by name when only the name (not the ID) is given.
    if not workspace_id and workspace_name:
        with DB_LOCK, db_connection() as conn:
            row = conn.execute(
                "SELECT id FROM workspaces WHERE title = ? AND archived = 0 LIMIT 1",
                (workspace_name,),
            ).fetchone()
        if not row:
            raise HTTPException(status_code=400, detail=f"Workspace '{workspace_name}' not found")
        workspace_id = row["id"]

    if workspace_id and not get_workspace(workspace_id):
        raise HTTPException(status_code=400, detail="Workspace does not exist")
    if category_id:
        category = get_category(category_id)
        if not category:
            raise HTTPException(status_code=400, detail="Category does not exist")
        if category["workspace_id"] != workspace_id:
            raise HTTPException(status_code=400, detail="Category does not belong to the selected workspace")

    results = []
    for item in uploaded:
        if not item.filename:
            continue
        filename = item.filename
        try:
            if not filename.lower().endswith(".pdf"):
                raise ValueError("Only PDF files can be imported")
            existing = get_document_by_filename(filename, workspace_id)
            if existing and on_conflict == "skip":
                results.append({"filename": filename, "status": "already_exists", "document": existing})
                continue

            data = await item.read()
            if b"%PDF-" not in data[:1024]:
                raise ValueError("File does not contain a valid PDF header")

            if existing and on_conflict == "replace":
                # Overwrite the underlying file and keep the same document row.
                saved = store_upload(filename, data, item.content_type, workspace_id=workspace_id)
                with DB_LOCK, db_connection() as conn:
                    conn.execute(
                        "UPDATE documents SET file_id = ?, updated_at = ? WHERE id = ?",
                        (saved["id"], now_iso(), existing["id"]),
                    )
                results.append({"filename": filename, "status": "replaced", "document": get_document(existing["id"])})
            else:
                saved = store_upload(filename, data, item.content_type, workspace_id=workspace_id)
                doc = create_document(
                    saved["id"],
                    filename,
                    filename,
                    None,
                    workspace_id=workspace_id,
                    category_id=category_id,
                )
                results.append({"filename": filename, "status": "created", "document": doc})
        except Exception as exc:
            results.append({"filename": filename, "status": "failed", "error": str(exc)})

    return JSONResponse({"results": results}, status_code=207)


@router.get("/api/files/{file_id}/download", tags=["Files"])
def api_download_file(request: Request, file_id: str) -> Any:
    _require_auth(request)
    item = get_file(file_id)
    if not item:
        raise HTTPException(status_code=404, detail="File does not exist")
    return FileResponse(item["path"], filename=item["original_name"])


# ── workspaces (a user project: a group of PDFs + a shared file drawer) ───


@router.get("/api/workspaces", tags=["Workspaces"])
def api_list_workspaces(request: Request, include_archived: str = "") -> Dict[str, Any]:
    _require_auth(request)
    return {
        "workspaces": list_workspaces(include_archived=str(include_archived or "") == "1"),
        "categories": list_workspace_categories(),
    }


@router.post("/api/workspaces", tags=["Workspaces"])
async def api_create_workspace(request: Request) -> JSONResponse:
    _require_auth(request)
    payload = await _json_body(request)
    title = str(payload.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    description = str(payload.get("description") or "")
    ws = create_workspace(title, description)
    return JSONResponse({"workspace": ws}, status_code=201)


@router.get("/api/workspaces/{workspace_id}", tags=["Workspaces"])
def api_get_workspace(request: Request, workspace_id: str) -> Dict[str, Any]:
    _require_auth(request)
    ws = get_workspace(workspace_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace does not exist")
    touch_workspace(workspace_id)
    return {
        "workspace": ws,
        "documents": list_documents(workspace_id),
        "categories": list_categories(workspace_id),
        "files": list_files_for_workspace(workspace_id),
    }


@router.patch("/api/workspaces/{workspace_id}", tags=["Workspaces"])
async def api_patch_workspace(workspace_id: str, request: Request) -> Dict[str, Any]:
    _require_auth(request)
    if not get_workspace(workspace_id):
        raise HTTPException(status_code=404, detail="Workspace does not exist")
    payload = await _json_body(request)
    fields: Dict[str, Any] = {}
    if "title" in payload:
        title = str(payload["title"] or "").strip()
        if not title:
            raise HTTPException(status_code=400, detail="title cannot be empty")
        fields["title"] = title
    if "description" in payload:
        fields["description"] = str(payload["description"] or "")
    if "archived" in payload:
        fields["archived"] = 1 if payload["archived"] else 0
    # Per-workspace LLM settings (bring-your-own endpoint/key/model for the Claude backend).
    # A blank value clears the field (→ env default). api_key is special: a blank/absent value
    # leaves the stored key untouched, so editing only the model never wipes an existing key.
    if "api_base_url" in payload:
        fields["api_base_url"] = str(payload["api_base_url"] or "").strip()
    if "api_model" in payload:
        fields["api_model"] = str(payload["api_model"] or "").strip()
    if "api_auth_type" in payload:
        auth_type = str(payload["api_auth_type"] or "").strip().lower()
        fields["api_auth_type"] = auth_type if auth_type in {"bearer", "api_key"} else ""
    if str(payload.get("api_key") or "").strip():
        fields["api_key"] = str(payload["api_key"]).strip()
    elif payload.get("clear_api_key"):
        fields["api_key"] = ""

    # Home-dashboard placement (drag/reorder): applied when either key is present. Kept out
    # of `fields`/update_workspace so it never collides with the title/LLM-settings logic.
    if "category_id" in payload or "position" in payload:
        category_id = payload.get("category_id")
        category_id = str(category_id).strip() if category_id else None
        if category_id and not get_workspace_category(category_id):
            raise HTTPException(status_code=400, detail="Category does not exist")
        try:
            position = float(payload.get("position"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="position must be a number")
        set_workspace_placement(workspace_id, category_id, position)

    if fields:
        update_workspace(workspace_id, **fields)
    return {"workspace": get_workspace(workspace_id)}


@router.post("/api/workspace-categories", tags=["Workspaces"])
async def api_create_workspace_category(request: Request) -> JSONResponse:
    _require_auth(request)
    payload = await _json_body(request)
    title = str(payload.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    return JSONResponse({"category": create_workspace_category(title)}, status_code=201)


@router.patch("/api/workspace-categories/{category_id}", tags=["Workspaces"])
async def api_update_workspace_category(category_id: str, request: Request) -> Dict[str, Any]:
    _require_auth(request)
    if not get_workspace_category(category_id):
        raise HTTPException(status_code=404, detail="Category does not exist")
    payload = await _json_body(request)
    title = None
    if "title" in payload:
        title = str(payload["title"] or "").strip()
        if not title:
            raise HTTPException(status_code=400, detail="title cannot be empty")
    position = None
    if "position" in payload:
        try:
            position = float(payload["position"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="position must be a number")
    return {"category": update_workspace_category(category_id, title=title, position=position)}


@router.delete("/api/workspace-categories/{category_id}", tags=["Workspaces"])
def api_delete_workspace_category(request: Request, category_id: str) -> Dict[str, Any]:
    _require_auth(request)
    if not get_workspace_category(category_id):
        raise HTTPException(status_code=404, detail="Category does not exist")
    return {**delete_workspace_category(category_id)}


@router.delete("/api/workspaces/{workspace_id}", tags=["Workspaces"])
def api_delete_workspace(request: Request, workspace_id: str) -> Dict[str, Any]:
    _require_auth(request)
    if not get_workspace(workspace_id):
        raise HTTPException(status_code=404, detail="Workspace does not exist")
    result = delete_workspace(workspace_id)
    return {"deleted": True, **result}


@router.get("/api/workspaces/{workspace_id}/export", tags=["Import & Export"])
def api_export_workspace(request: Request, workspace_id: str) -> Any:
    """Download the whole workspace (PDFs, shared files, highlights, chat tree, notes,
    AI scratch) as a single portable .zip. The secret API key is never included."""
    _require_auth(request)
    ws = get_workspace(workspace_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace does not exist")
    try:
        zip_path = export_workspace(workspace_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    safe_title = secure_filename(ws.get("title") or "") or "workspace"
    filename = f"workspace-{safe_title}-{now_iso()[:10]}.zip"
    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=filename,
        background=BackgroundTask(Path(zip_path).unlink, missing_ok=True),
    )


@router.post("/api/workspaces/import", tags=["Import & Export"])
async def api_import_workspace(request: Request, file: UploadFile = File(...)) -> JSONResponse:
    """Import a workspace .zip exported by this app, recreating it with fresh IDs."""
    _require_auth(request)
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file received")
    tmp = tempfile.NamedTemporaryFile(prefix="ws-import-", suffix=".zip", delete=False)
    tmp_path = Path(tmp.name)
    try:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            tmp.write(chunk)
        tmp.close()
        workspace = import_workspace(tmp_path)
    except ImportError_ as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except (OSError, PermissionError, IOError) as exc:
        raise HTTPException(
            status_code=500,
            detail=f"File system error during import: {str(exc)}"
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Import failed: {str(exc)}"
        )
    finally:
        try:
            tmp.close()
        except Exception:
            pass
        tmp_path.unlink(missing_ok=True)
    return JSONResponse({"workspace": workspace}, status_code=201)


# ── documents / highlights ──────────────────────────────────────────────


@router.post("/api/documents", tags=["Documents"])
async def api_create_document(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(""),
    num_pages: Optional[int] = Form(None),
    workspace_id: str = Form(""),
    category_id: str = Form(""),
) -> JSONResponse:
    _require_auth(request)
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file received")
    workspace_id = (workspace_id or "").strip() or None
    if workspace_id and not get_workspace(workspace_id):
        raise HTTPException(status_code=400, detail="Workspace does not exist")
    category_id = (category_id or "").strip() or None
    data = await file.read()
    saved = store_upload(file.filename, data, file.content_type, workspace_id=workspace_id)
    try:
        doc = create_document(
            saved["id"], title or saved["original_name"], saved["original_name"], num_pages,
            workspace_id=workspace_id, category_id=category_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return JSONResponse({"document": doc}, status_code=201)


@router.get("/api/documents", tags=["Documents"])
def api_list_documents(
    request: Request, workspace_id: str = "", unassigned: bool = False
) -> Dict[str, Any]:
    _require_auth(request)
    if unassigned and workspace_id.strip():
        raise HTTPException(status_code=400, detail="Choose a workspace or unassigned documents, not both")
    return {"documents": list_documents((workspace_id or "").strip() or None, unassigned_only=unassigned)}


@router.post("/api/documents/{document_id}/move", tags=["Documents"])
async def api_move_document(document_id: str, request: Request) -> Dict[str, Any]:
    """Move a PDF to a workspace, or back to Uploaded with ``workspace_id: null``."""
    _require_auth(request)
    try:
        body = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
    if not isinstance(body, dict) or "workspace_id" not in body:
        raise HTTPException(status_code=400, detail="workspace_id is required (null for Uploaded)")
    workspace_id = body["workspace_id"]
    if workspace_id is not None:
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            raise HTTPException(status_code=400, detail="workspace_id must be a non-empty string or null")
        workspace_id = workspace_id.strip()
    try:
        document = move_document_to_workspace(document_id, workspace_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"document": document}


@router.get("/api/documents/{document_id}", tags=["Documents"])
def api_get_document(request: Request, document_id: str) -> Dict[str, Any]:
    _require_auth(request)
    doc = get_document(document_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document does not exist")
    touch_document(document_id)
    return {
        "document": doc,
        "highlights": list_highlights(document_id),
        "nodes": nodes_for_document(document_id),
    }


@router.patch("/api/documents/{document_id}", tags=["Documents"])
async def api_update_document(document_id: str, request: Request) -> Dict[str, Any]:
    """Partial update of a document. A `title` key renames it (and the file on disk);
    `category_id`/`position` keys move it between kanban columns (a drag) without
    touching the file."""
    _require_auth(request)
    if not get_document(document_id):
        raise HTTPException(status_code=404, detail="Document does not exist")

    body = await request.json()

    # Placement update (drag/reorder): applied when either key is present.
    if "category_id" in body or "position" in body:
        category_id = body.get("category_id")
        category_id = str(category_id).strip() if category_id else None
        if category_id:
            cat = get_category(category_id)
            if not cat:
                raise HTTPException(status_code=400, detail="Category does not exist")
        try:
            position = float(body.get("position"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="position must be a number")
        set_document_placement(document_id, category_id, position)

    # Study-schedule update: a deadline date and/or a studied toggle.
    if "deadline" in body or "studied" in body:
        kwargs: Dict[str, Any] = {}
        if "deadline" in body:
            raw = body.get("deadline")
            if raw in (None, ""):
                kwargs["deadline"] = None
            else:
                deadline = str(raw).strip()
                try:
                    datetime.strptime(deadline, "%Y-%m-%d")
                except ValueError:
                    raise HTTPException(
                        status_code=400, detail="deadline must be an ISO date (YYYY-MM-DD) or null"
                    )
                kwargs["deadline"] = deadline
        if "studied" in body:
            if not isinstance(body.get("studied"), bool):
                raise HTTPException(status_code=400, detail="studied must be a boolean")
            kwargs["studied"] = body["studied"]
        update_document_schedule(document_id, **kwargs)

    # Title update (rename): only when a title key is actually sent.
    if "title" in body:
        title = (body.get("title") or "").strip()
        if not title:
            raise HTTPException(status_code=400, detail="Title cannot be empty")
        try:
            update_document(document_id, title)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    return {"document": get_document(document_id)}


@router.post("/api/workspaces/{workspace_id}/categories", tags=["Documents"])
async def api_create_category(workspace_id: str, request: Request) -> JSONResponse:
    _require_auth(request)
    if not get_workspace(workspace_id):
        raise HTTPException(status_code=404, detail="Workspace does not exist")
    payload = await _json_body(request)
    title = str(payload.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    cat = create_category(workspace_id, title)
    return JSONResponse({"category": cat}, status_code=201)


@router.patch("/api/categories/{category_id}", tags=["Documents"])
async def api_update_category(category_id: str, request: Request) -> Dict[str, Any]:
    _require_auth(request)
    if not get_category(category_id):
        raise HTTPException(status_code=404, detail="Category does not exist")
    payload = await _json_body(request)
    title = None
    if "title" in payload:
        title = str(payload["title"] or "").strip()
        if not title:
            raise HTTPException(status_code=400, detail="title cannot be empty")
    position = None
    if "position" in payload:
        try:
            position = float(payload["position"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="position must be a number")
    return {"category": update_category(category_id, title=title, position=position)}


@router.delete("/api/categories/{category_id}", tags=["Documents"])
def api_delete_category(request: Request, category_id: str) -> Dict[str, Any]:
    _require_auth(request)
    if not get_category(category_id):
        raise HTTPException(status_code=404, detail="Category does not exist")
    result = delete_category(category_id)
    return {**result}


@router.delete("/api/documents/{document_id}", tags=["Documents"])
def api_delete_document(request: Request, document_id: str) -> Dict[str, Any]:
    _require_auth(request)
    if not get_document(document_id):
        raise HTTPException(status_code=404, detail="Document does not exist")
    result = delete_document(document_id)
    return {"deleted": True, **result}


@router.get("/api/documents/{document_id}/file", tags=["Documents"])
def api_document_file(request: Request, document_id: str) -> Any:
    _require_auth(request)
    doc = get_document(document_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document does not exist")
    item = get_file(doc["file_id"])
    if not item:
        raise HTTPException(status_code=404, detail="PDF file is missing")
    return FileResponse(
        item["path"],
        media_type=item.get("mime") or "application/pdf",
        filename=item["original_name"],
    )


@router.get("/api/documents/{document_id}/highlights", tags=["Highlights"])
def api_list_highlights(request: Request, document_id: str) -> Dict[str, Any]:
    _require_auth(request)
    if not get_document(document_id):
        raise HTTPException(status_code=404, detail="Document does not exist")
    return {"highlights": list_highlights(document_id)}


@router.post("/api/documents/{document_id}/highlights", tags=["Highlights"])
async def api_create_highlight(document_id: str, request: Request) -> JSONResponse:
    _require_auth(request)
    if not get_document(document_id):
        raise HTTPException(status_code=404, detail="Document does not exist")
    payload = await _json_body(request)
    rects = payload.get("rects") or []
    if not isinstance(rects, list):
        raise HTTPException(status_code=400, detail="rects must be an array")
    try:
        hl = create_highlight(
            document_id,
            int(payload.get("page") or 0),
            rects,
            str(payload.get("quote") or ""),
            str(payload.get("color") or "yellow"),
            visibility=str(payload.get("visibility") or "shared"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return JSONResponse({"highlight": hl}, status_code=201)


@router.patch("/api/highlights/{highlight_id}", tags=["Highlights"])
async def api_patch_highlight(highlight_id: str, request: Request) -> Dict[str, Any]:
    _require_auth(request)
    if not get_highlight(highlight_id):
        raise HTTPException(status_code=404, detail="Highlight does not exist")
    payload = await _json_body(request)
    fields: Dict[str, Any] = {}
    if "color" in payload:
        fields["color"] = str(payload["color"] or "yellow")
    if "quote" in payload:
        fields["quote"] = str(payload["quote"] or "")
    if "visibility" in payload:
        fields["visibility"] = str(payload["visibility"] or "")
    try:
        hl = update_highlight(highlight_id, **fields)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if "visibility" in fields:
        # A highlight's note follows the highlight: making a highlight private hides its note too.
        note = notes.get_note("highlight", highlight_id)
        if note and note.get("visibility") != fields["visibility"]:
            notes.set_note("highlight", highlight_id, note["md"], visibility=fields["visibility"])
    return {"highlight": hl}


@router.delete("/api/highlights/{highlight_id}", tags=["Highlights"])
def api_delete_highlight(request: Request, highlight_id: str) -> Dict[str, Any]:
    _require_auth(request)
    if not delete_highlight(highlight_id):
        raise HTTPException(status_code=404, detail="Highlight does not exist")
    return {"deleted": True}


# ── time tracking (study sessions) ─────────────────────────────────────────
# A session is one contiguous counted interval for a document. The client owns a monotonic
# "active seconds" counter (ticking only while visible + focused + not idle, and paused while a
# Pomodoro work phase runs) and reports its cumulative value; the server stores the max it sees.


@router.post("/api/documents/{document_id}/sessions", tags=["Study Sessions"])
async def api_start_session(document_id: str, request: Request) -> JSONResponse:
    _require_auth(request)
    payload = await _json_body(request)
    kind = str(payload.get("kind") or "passive")
    try:
        session = create_study_session(document_id, kind)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return JSONResponse({"session": session}, status_code=201)


@router.post("/api/sessions/{session_id}/beat", tags=["Study Sessions"])
async def api_beat_session(session_id: str, request: Request) -> Dict[str, Any]:
    _require_auth(request)
    payload = await _json_body(request)
    session = beat_study_session(session_id, payload.get("active_seconds", 0))
    if session is None:
        raise HTTPException(status_code=404, detail="Session does not exist")
    return {"session": session}


@router.post("/api/sessions/{session_id}/stop", tags=["Study Sessions"])
async def api_stop_session(session_id: str, request: Request) -> Dict[str, Any]:
    _require_auth(request)
    payload = await _json_body(request)
    session = stop_study_session(session_id, payload.get("active_seconds", 0))
    if session is None:
        raise HTTPException(status_code=404, detail="Session does not exist")
    return {"session": session}


# ── workspace scratch dir (files the AI read/wrote under WORK_DIR; shown in the side tab) ──


@router.get("/api/workspace/files", tags=["Workspace Files"])
def api_workspace_files(request: Request, node_id: str = "") -> Dict[str, Any]:
    _require_auth(request)
    node_id = (node_id or "").strip() or None
    return {"root": str(WORK_DIR), "files": workspace_files_for_node(node_id)}


@router.get("/api/workspace/content", tags=["Workspace Files"])
def api_workspace_content(request: Request, path: str = "") -> Dict[str, Any]:
    _require_auth(request)
    try:
        resolved = resolve_workspace_file(str(path or ""))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    kind = workspace_kind(resolved)
    if kind not in {"markdown", "text"}:
        raise HTTPException(status_code=415, detail="This file type does not support text preview")

    with resolved.open("rb") as file_obj:
        data = file_obj.read(WORKSPACE_TEXT_PREVIEW_BYTES + 1)
    truncated = len(data) > WORKSPACE_TEXT_PREVIEW_BYTES
    if truncated:
        data = data[:WORKSPACE_TEXT_PREVIEW_BYTES]
    text = data.decode("utf-8", errors="replace")
    return {"file": public_workspace_file(resolved), "content": text, "truncated": truncated}


@router.get("/api/workspace/file", tags=["Workspace Files"])
def api_workspace_file(request: Request, path: str = "", download: str = "") -> Any:
    _require_auth(request)
    try:
        resolved = resolve_workspace_file(str(path or ""))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    is_download = str(download or "") == "1"
    return FileResponse(
        resolved,
        media_type=mimetypes.guess_type(resolved.name)[0] or None,
        filename=resolved.name if is_download else None,
    )


# ── notes / nodes ─────────────────────────────────────────────────────────


@router.patch("/api/nodes/{node_id}/note", tags=["Notes"])
async def api_patch_node_note(node_id: str, request: Request) -> Dict[str, Any]:
    _require_auth(request)
    if not get_node(node_id):
        raise HTTPException(status_code=404, detail="Node does not exist")
    payload = await _json_body(request)
    note_md = payload.get("note_md", "")
    if not isinstance(note_md, str):
        note_md = str(note_md)
    notes.set_note("node", node_id, note_md)
    return {"node": get_node(node_id)}


@router.post("/api/nodes/{node_id}/note/append", tags=["Notes"])
async def api_append_node_note(node_id: str, request: Request) -> Dict[str, Any]:
    _require_auth(request)
    if not get_node(node_id):
        raise HTTPException(status_code=404, detail="Node does not exist")
    payload = await _json_body(request)
    text = payload.get("text", "")
    if not isinstance(text, str):
        text = str(text)
    try:
        notes.append_note("node", node_id, text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"node": get_node(node_id)}


# ── notes (file-backed Markdown; one per node/highlight) ────────────────────


def _require_note_target(kind: str, target_id: str) -> None:
    """Validate the note kind and that its target (node or highlight) exists."""
    if kind not in notes.VALID_KINDS:
        raise HTTPException(status_code=404, detail="Unknown note target type")
    exists = get_node(target_id) if kind == "node" else get_highlight(target_id)
    if not exists:
        raise HTTPException(status_code=404, detail=f"{kind.capitalize()} does not exist")


@router.get("/api/notes/{kind}/{target_id}", tags=["Notes"])
def api_get_note(request: Request, kind: str, target_id: str) -> Dict[str, Any]:
    _require_auth(request)
    _require_note_target(kind, target_id)
    return {"note": notes.get_note(kind, target_id)}


@router.put("/api/notes/{kind}/{target_id}", tags=["Notes"])
async def api_put_note(kind: str, target_id: str, request: Request) -> Dict[str, Any]:
    _require_auth(request)
    _require_note_target(kind, target_id)
    payload = await _json_body(request)
    md = payload.get("md", "")
    if not isinstance(md, str):
        md = str(md)
    visibility = payload.get("visibility")
    try:
        return {"note": notes.set_note(kind, target_id, md, visibility=visibility or None)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/notes/{kind}/{target_id}", tags=["Notes"])
def api_delete_note(request: Request, kind: str, target_id: str) -> Dict[str, Any]:
    _require_auth(request)
    _require_note_target(kind, target_id)
    return {"deleted": notes.delete_note(kind, target_id)}


@router.get("/api/projects/{project_id}/notes", tags=["Notes"])
def api_project_notes(request: Request, project_id: str) -> Dict[str, Any]:
    _require_auth(request)
    project = get_node(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project does not exist")
    notes = [
        {
            "id": node["id"],
            "title": node.get("title") or "Node",
            "note_md": node.get("note_md") or "",
            "created_at": node.get("created_at"),
            "updated_at": node.get("updated_at"),
        }
        for node in nodes_for_project(project_id)
        if str(node.get("note_md") or "").strip()
    ]
    return {"project": {"id": project["id"], "title": project.get("title") or "Project"}, "notes": notes}


@router.get("/api/documents/{document_id}/notes", tags=["Notes"])
def api_document_notes(request: Request, document_id: str) -> Dict[str, Any]:
    """Every marked part of a PDF — node notes, highlight notes, and the bare highlights
    with no note yet — each carrying the highlight it anchors to (a node note anchors to
    the node's source highlight) so the reader can jump the PDF viewer to where it was
    marked. Items without a note carry an empty ``md`` and ``has_note=False`` so the list
    reads as the full record of interesting parts marked in the paper. Ordered by page,
    then time."""
    _require_auth(request)
    document = get_document(document_id)
    if not document:
        raise HTTPException(status_code=404, detail="Document does not exist")

    highlights_by_id = {hl["id"]: hl for hl in list_highlights(document_id)}

    def _loc(hl: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Page/rect anchor for a highlight (page None sorts such notes last)."""
        if not hl:
            return {"highlight_id": None, "page": None, "quote": None, "color": None}
        return {
            "highlight_id": hl["id"],
            "page": hl.get("page"),
            "quote": hl.get("quote") or "",
            "color": hl.get("color"),
        }

    items: List[Dict[str, Any]] = []
    # Node notes. A node's source highlight is "represented" by its node row, so we don't
    # also emit a bare highlight row for it below.
    covered_highlight_ids: set = set()
    for node in nodes_for_document(document_id):
        md = str(node.get("note_md") or "").strip()
        hl = highlights_by_id.get(node.get("source_highlight_id"))
        if hl:
            covered_highlight_ids.add(hl["id"])
        # A node with neither a note nor a source highlight is just a bare question with
        # nothing to anchor to; skip it (its highlight, if any, is listed on its own).
        if not md and not hl:
            continue
        items.append({
            "kind": "node",
            "target_id": node["id"],
            "node_id": node["id"],
            "title": node.get("title") or "Node",
            "md": md,
            "has_note": bool(md),
            "updated_at": node.get("updated_at") or node.get("created_at"),
            **_loc(hl),
        })
    # Every highlight that isn't already shown via its node row — with its note if it has
    # one, otherwise as a bare marked part (empty md, has_note=False).
    for hl in highlights_by_id.values():
        if hl["id"] in covered_highlight_ids:
            continue
        md = ""
        updated_at = hl.get("created_at")
        if hl.get("has_note"):
            note = notes.get_note("highlight", hl["id"])
            md = str((note or {}).get("md") or "").strip()
            updated_at = (note or {}).get("updated_at") or updated_at
        items.append({
            "kind": "highlight",
            "target_id": hl["id"],
            "node_id": hl.get("node_id"),
            "title": (hl.get("quote") or "Highlight").strip() or "Highlight",
            "md": md,
            "has_note": bool(md),
            "updated_at": updated_at,
            **_loc(hl),
        })

    # Reading order: page ascending (anchorless notes last), then by time.
    items.sort(key=lambda it: (it["page"] is None, it["page"] or 0, str(it.get("updated_at") or "")))
    return {
        "document": {"id": document["id"], "title": document.get("title") or "Document"},
        "notes": items,
    }


@router.patch("/api/nodes/{node_id}", tags=["Questions"])
async def api_patch_node(node_id: str, request: Request) -> Dict[str, Any]:
    _require_auth(request)
    if not get_node(node_id):
        raise HTTPException(status_code=404, detail="Node does not exist")
    payload = await _json_body(request)
    updates: Dict[str, Any] = {}
    if "title" in payload:
        title = compact_title(str(payload["title"]), 80)
        if title:
            updates["title"] = title
    if "archived" in payload:
        updates["archived"] = 1 if bool(payload["archived"]) else 0
    if "bookmarked" in payload:
        updates["bookmarked"] = 1 if bool(payload["bookmarked"]) else 0
    update_node(node_id, **updates)
    return {"node": get_node(node_id)}


@router.delete("/api/nodes/{node_id}", tags=["Questions"])
def api_delete_node(request: Request, node_id: str) -> Dict[str, Any]:
    _require_auth(request)
    node = get_node(node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Node does not exist")
    with DB_LOCK, db_connection() as conn:
        count_row = conn.execute(
            """
            WITH RECURSIVE doomed(id) AS (
                SELECT ?
                UNION ALL
                SELECT nodes.id FROM nodes JOIN doomed ON nodes.parent_id = doomed.id
            )
            SELECT COUNT(*) AS count FROM doomed
            """,
            (node_id,),
        ).fetchone()
        deleted_count = int(count_row["count"] if count_row else 0)
        # Collect the doomed subtree's node-note files, drop their rows, unlink after commit.
        note_rows = conn.execute(
            """
            WITH RECURSIVE doomed(id) AS (
                SELECT ?
                UNION ALL
                SELECT nodes.id FROM nodes JOIN doomed ON nodes.parent_id = doomed.id
            )
            SELECT rel_path FROM notes
            WHERE kind = 'node' AND target_id IN (SELECT id FROM doomed)
            """,
            (node_id,),
        ).fetchall()
        note_paths = [row["rel_path"] for row in note_rows]
        conn.execute(
            """
            WITH RECURSIVE doomed(id) AS (
                SELECT ?
                UNION ALL
                SELECT nodes.id FROM nodes JOIN doomed ON nodes.parent_id = doomed.id
            )
            DELETE FROM notes WHERE kind = 'node' AND target_id IN (SELECT id FROM doomed)
            """,
            (node_id,),
        )
        conn.execute(
            """
            WITH RECURSIVE doomed(id) AS (
                SELECT ?
                UNION ALL
                SELECT nodes.id FROM nodes JOIN doomed ON nodes.parent_id = doomed.id
            )
            DELETE FROM node_workspace_files WHERE node_id IN (SELECT id FROM doomed)
            """,
            (node_id,),
        )
        # Clear the back-link from any highlight that pointed at a doomed node, so the
        # highlight survives but loses its stale "has-node" marker.
        conn.execute(
            """
            WITH RECURSIVE doomed(id) AS (
                SELECT ?
                UNION ALL
                SELECT nodes.id FROM nodes JOIN doomed ON nodes.parent_id = doomed.id
            )
            UPDATE highlights SET node_id = NULL WHERE node_id IN (SELECT id FROM doomed)
            """,
            (node_id,),
        )
        conn.execute(
            """
            WITH RECURSIVE doomed(id) AS (
                SELECT ?
                UNION ALL
                SELECT nodes.id FROM nodes JOIN doomed ON nodes.parent_id = doomed.id
            )
            DELETE FROM nodes WHERE id IN (SELECT id FROM doomed)
            """,
            (node_id,),
        )
    for rel in note_paths:
        unlink_note_file(rel)
    return {"deleted": deleted_count, "parent_id": node.get("parent_id")}


@router.get("/api/export/{node_id}", tags=["Import & Export"])
def api_export(request: Request, node_id: str) -> Response:
    _require_auth(request)
    try:
        markdown = export_subtree_markdown(node_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    filename = f"qa-tree-{node_id[:8]}.md"
    return Response(
        content=markdown,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


async def _json_body(request: Request) -> Dict[str, Any]:
    """Parse the JSON request body leniently, falling back to an empty dict on error."""
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}
