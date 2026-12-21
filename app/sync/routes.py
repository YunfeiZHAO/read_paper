"""HTTP API for sync & sharing (mounted under /api/sync)."""
from __future__ import annotations

import html
import os
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from . import google
from .service import get_service
from .storage import StorageError

router = APIRouter(prefix="/api/sync", tags=["Sync"])


def _auth(request: Request) -> None:
    from ..routes import _require_auth

    _require_auth(request)


async def _body(request: Request) -> Dict[str, Any]:
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, google.AuthError):
        return HTTPException(status_code=401, detail=str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, StorageError):
        return HTTPException(status_code=502, detail=f"Google Drive error: {exc}")
    return HTTPException(status_code=500, detail=str(exc))


def _redirect_uri(request: Request) -> str:
    override = os.environ.get("GOOGLE_OAUTH_REDIRECT_URI", "").strip()
    return override or str(request.base_url).rstrip("/") + "/api/sync/google/callback"


@router.get("/status")
def sync_status(request: Request) -> Dict[str, Any]:
    _auth(request)
    return get_service().status()


@router.post("/google/connect")
def google_connect(request: Request) -> Dict[str, Any]:
    _auth(request)
    if not google.configured():
        raise HTTPException(status_code=400, detail="Set GOOGLE_OAUTH_CLIENT_ID (and GOOGLE_OAUTH_CLIENT_SECRET) to enable Google Drive sync.")
    return {"auth_url": google.build_auth_url(_redirect_uri(request))}


def _page(title: str, message: str, ok: bool) -> HTMLResponse:
    color = "#1a7f37" if ok else "#b42318"
    return HTMLResponse(
        f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{html.escape(title)}</title>
<body style="font:16px system-ui;max-width:32rem;margin:15vh auto;padding:0 16px;color:#222">
<h1 style="font-size:1.4rem;color:{color}">{html.escape(title)}</h1><p>{html.escape(message)}</p>
<p><a href="/">Back to Read Paper</a></p>
<script>setTimeout(function(){{try{{window.close()}}catch(e){{}}}}, 1500)</script></body>""",
        status_code=200 if ok else 400,
    )


@router.get("/google/callback", include_in_schema=False)
def google_callback(code: str = "", state: str = "", error: str = "") -> HTMLResponse:
    # Not behind _auth: the browser that finished Google sign-in may not carry our session
    # (the Mac app opens it in the system browser). The single-use `state` from
    # build_auth_url() is what ties this request to a connect the user started.
    if error:
        return _page("Google Drive not connected", f"Google said: {error}", ok=False)
    try:
        tokens = google.exchange_code(code, state)
    except google.AuthError as exc:
        return _page("Google Drive not connected", str(exc), ok=False)
    get_service().connect(tokens)
    return _page("Google Drive connected", f"Syncing as {tokens['email']}. You can close this tab and return to Read Paper.", ok=True)


@router.post("/disconnect")
def sync_disconnect(request: Request) -> Dict[str, Any]:
    _auth(request)
    get_service().disconnect()
    return get_service().status()


@router.post("/now")
def sync_now(request: Request) -> Dict[str, Any]:
    _auth(request)
    service = get_service()
    if not service.account()["connected"]:
        raise HTTPException(status_code=400, detail="Google Drive is not connected")
    service.start()
    service.poke(0)
    return service.status()


@router.get("/shared")
def sync_shared_with_me(request: Request) -> Dict[str, Any]:
    _auth(request)
    try:
        return {"folders": get_service().shared_with_me()}
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc)


@router.post("/shared/join")
async def sync_join(request: Request) -> Dict[str, Any]:
    _auth(request)
    payload = await _body(request)
    folder_id = google.parse_folder_link(str(payload.get("folder_id") or payload.get("link") or ""))
    if not folder_id:
        raise HTTPException(status_code=400, detail="Paste a Google Drive folder link")
    try:
        return {"link": get_service().join(folder_id)}
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc)


@router.delete("/workspaces/{workspace_id}/link")
def sync_unlink(request: Request, workspace_id: str) -> Dict[str, Any]:
    _auth(request)
    try:
        return get_service().unlink(workspace_id)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc)


@router.get("/workspaces/{workspace_id}/shares")
def sync_shares(request: Request, workspace_id: str) -> Dict[str, Any]:
    _auth(request)
    try:
        return get_service().shares(workspace_id)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc)


@router.post("/workspaces/{workspace_id}/shares")
async def sync_share(request: Request, workspace_id: str) -> Dict[str, Any]:
    _auth(request)
    payload = await _body(request)
    role = str(payload.get("role") or "reader")
    email = str(payload.get("email") or "").strip().lower() or None
    if not email and not payload.get("anyone"):
        raise HTTPException(status_code=400, detail="Give an email address, or anyone: true for link sharing")
    try:
        return get_service().share(workspace_id, role, email=email)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc)


@router.delete("/workspaces/{workspace_id}/shares/{permission_id}")
def sync_unshare(request: Request, workspace_id: str, permission_id: str) -> Dict[str, Any]:
    _auth(request)
    try:
        return get_service().unshare(workspace_id, permission_id)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc)
