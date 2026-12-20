"""Desktop mode (native macOS app): per-launch token gate, bootstrap, and health check.

The Swift shell starts the server with READPAPER_DESKTOP=1 and a random READPAPER_DESKTOP_TOKEN,
then loads /desktop/bootstrap?token=... in its WKWebView. That sets an HttpOnly, SameSite=Strict
cookie; from then on every request must carry it (or an X-Desktop-Token header, for scripts).

Why: the server has shell-executing AI tools and listens on localhost. Without a gate, any other
local process, or any web page in the user's browser (via cross-site form posts or DNS
rebinding), could drive it. Cookies are scoped to the exact host, so a rebound/foreign origin
never has the token.
"""
from __future__ import annotations

import hmac
from typing import Any, Dict

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from . import config

COOKIE_NAME = "readpaper_desktop"
HEADER_NAME = "x-desktop-token"
# Reachable without the token: the bootstrap itself, and a content-free readiness probe.
# Google's OAuth redirect lands in the system browser, which has no desktop cookie; that route
# is protected by its single-use OAuth `state` instead.
_OPEN_PATHS = {"/desktop/bootstrap", "/api/health", "/api/sync/google/callback"}

router = APIRouter()


def _token_ok(candidate: str) -> bool:
    expected = config.DESKTOP_TOKEN
    return bool(candidate) and bool(expected) and hmac.compare_digest(candidate.encode(), expected.encode())


def request_is_authorized(request: Request) -> bool:
    return _token_ok(request.cookies.get(COOKIE_NAME, "")) or _token_ok(request.headers.get(HEADER_NAME, ""))


@router.get("/api/health", tags=["Application"])
def api_health() -> Dict[str, Any]:
    """Readiness probe (unauthenticated, reveals nothing)."""
    return {"ok": True}


@router.get("/desktop/bootstrap", include_in_schema=False)
def desktop_bootstrap(token: str = "", next: str = "/") -> RedirectResponse:  # noqa: A002
    if not config.DESKTOP_MODE:
        raise HTTPException(status_code=404, detail="Not found")
    if not _token_ok(token):
        raise HTTPException(status_code=403, detail="Invalid desktop token")
    # Only same-origin relative targets: no open redirect to //evil.com or https://...
    target = next if next.startswith("/") and not next.startswith("//") and "\\" not in next else "/"
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(
        key=COOKIE_NAME,
        value=config.DESKTOP_TOKEN,
        httponly=True,
        samesite="strict",
        secure=False,  # plain http on 127.0.0.1
        path="/",
    )
    return response


def install(app: FastAPI) -> None:
    """Register the health route always, and the token gate + bootstrap in desktop mode."""
    app.include_router(router)
    if not config.DESKTOP_MODE:
        return

    @app.middleware("http")
    async def desktop_token_gate(request: Request, call_next):  # type: ignore[no-untyped-def]
        if request.url.path in _OPEN_PATHS or request_is_authorized(request):
            return await call_next(request)
        return JSONResponse({"detail": "Desktop token required"}, status_code=401)
