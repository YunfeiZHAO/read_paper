"""Central configuration: loads .env, imports optional dependencies, and defines
every constant and path the app uses.

This is the only module that reads environment variables or defines path constants;
every other module imports what it needs from here.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Dict

# BASE_DIR points at the directory that holds templates/ and static/. Normally that's the
# repository root (the parent of the app/ package), so paths stay stable regardless of where
# Python is launched. When frozen by PyInstaller, the bundled data files are extracted under
# sys._MEIPASS, so BASE_DIR points there instead. (The writable DATA_DIR is kept separate and
# is driven by QA_DATA_DIR, which the desktop launcher sets before import.)
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    BASE_DIR = Path(sys._MEIPASS)  # type: ignore[attr-defined]
else:
    BASE_DIR = Path(__file__).resolve().parent.parent

try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except ImportError:
    pass

# sub-pool-client is only needed by the Codex backend; the Claude backend works without it.
try:
    from sub_pool_client import PooledCodexClient  # noqa: F401  -- re-exported for runners

    SUB_POOL_AVAILABLE = True
except ImportError:
    PooledCodexClient = None  # type: ignore[assignment,misc]
    SUB_POOL_AVAILABLE = False

import anthropic  # noqa: E402,F401  -- imported after .env load, re-exported for runners

# ── Paths ───────────────────────────────────────────────────────────────
# Support both QA_DATA_DIR (new) and CODEX_QA_DATA_DIR (legacy) for backward compatibility
_qa_data_dir = os.environ.get("QA_DATA_DIR") or os.environ.get("CODEX_QA_DATA_DIR")
DATA_DIR = Path(_qa_data_dir) if _qa_data_dir else BASE_DIR / "instance"
DB_PATH = DATA_DIR / "qa.sqlite"
WORK_DIR = Path(os.environ.get("CODEX_QA_WORKDIR", DATA_DIR / "workspace"))
UPLOAD_DIR = WORK_DIR / "uploads"
RUN_DIR = DATA_DIR / "runs"
# Markdown note bodies live here as <note_id>.md files; the `notes` table stores the
# relationship (kind, target_id) -> file. Kept OUTSIDE WORK_DIR on purpose, so the
# workspace-snapshot diffing never mistakes a note for AI-generated scratch output.
NOTES_DIR = DATA_DIR / "notes"

# ── Desktop mode (native macOS app) ──────────────────────────────────────
# Set by the Swift shell (see docs/macos-app-plan.md). In desktop mode the server only serves
# requests carrying the per-launch token cookie (see app/desktop.py), AUTH_USERS login is
# bypassed, and the "local" backend runs the user's `claude` CLI server-side instead of via the
# browser + localhost bridge.
DESKTOP_MODE = os.environ.get("READPAPER_DESKTOP", "").strip().lower() in {"1", "true", "yes", "on"}
DESKTOP_TOKEN = os.environ.get("READPAPER_DESKTOP_TOKEN", "").strip()
if DESKTOP_MODE and len(DESKTOP_TOKEN) < 16:
    raise RuntimeError(
        "READPAPER_DESKTOP=1 requires READPAPER_DESKTOP_TOKEN (at least 16 characters): the "
        "desktop server exposes shell-executing AI tools on localhost and must not run unauthenticated."
    )

# Virtualenv whose bin/ is put first on PATH for the AI's shell tools (Claude API bash tool and
# local Claude Code), so `python` has PyMuPDF etc. Defaults to the repo's .venv.
TOOLS_VENV_DIR = Path(os.environ.get("READPAPER_TOOLS_VENV") or (BASE_DIR / ".venv"))


def tools_env() -> Dict[str, str]:
    """Environment for AI-run shell commands: os.environ with TOOLS_VENV_DIR activated if present."""
    env = os.environ.copy()
    venv_bin = TOOLS_VENV_DIR / "bin"
    if venv_bin.is_dir():
        env["PATH"] = f"{venv_bin}{os.pathsep}{env.get('PATH', '')}"
        env["VIRTUAL_ENV"] = str(TOOLS_VENV_DIR)
        env.pop("PYTHONHOME", None)
    return env


# ── Codex backend ─────────────────────────────────────────────────────────
CODEX_TIMEOUT_SECONDS = int(os.environ.get("CODEX_TIMEOUT_SECONDS", "1200"))
CODEX_MODEL = os.environ.get("CODEX_MODEL", "gpt-5.5").strip() or "gpt-5.5"
CODEX_REASONING_EFFORT = os.environ.get("CODEX_REASONING_EFFORT", "high").strip() or "high"
CODEX_SERVICE_TIER = os.environ.get("CODEX_SERVICE_TIER", "fast").strip() or "fast"

# ── Claude API backend ──────────────────────────────────────────────────
CLAUDE_API_MODEL = os.environ.get("CLAUDE_API_MODEL", "claude-sonnet-4-6").strip() or "claude-sonnet-4-6"
CLAUDE_API_TIMEOUT_SECONDS = int(os.environ.get("CLAUDE_API_TIMEOUT_SECONDS", str(CODEX_TIMEOUT_SECONDS)))
CLAUDE_BASH_TIMEOUT_SECONDS = int(os.environ.get("CLAUDE_BASH_TIMEOUT_SECONDS", "120"))
CLAUDE_MAX_TOOL_ITERATIONS = int(os.environ.get("CLAUDE_MAX_TOOL_ITERATIONS", "40"))

# ── Shared ──────────────────────────────────────────────────────────────
# "local" is answered entirely in the browser: it drives the user's local Claude Code via a
# localhost bridge, so no server-side worker runs for it (see routes /api/ask + bridge-events).
BACKENDS = {"codex", "claude", "local"}
# Default for the web_search tool (Codex's --search / Claude's web_search tool). The
# frontend can override it per request; this default only applies when it doesn't. Off by default.
ENABLE_WEB_SEARCH = os.environ.get("ENABLE_WEB_SEARCH", "false").strip().lower() in {"1", "true", "yes", "on"}

# ── Local paper search (fallback for Claude's web_search) ──────────────────
# When web search is ON for a request but the gateway forbids the server-side web_search
# tool, the Claude backend falls back to this local, key-free academic search instead of
# dropping to bash-only. It is never offered when the user turned web search off.
ENABLE_PAPER_SEARCH_FALLBACK = (
    os.environ.get("ENABLE_PAPER_SEARCH_FALLBACK", "true").strip().lower() in {"1", "true", "yes", "on"}
)
PAPER_SEARCH_SOURCES = [
    s.strip()
    for s in os.environ.get(
        "PAPER_SEARCH_SOURCES", "arxiv,semantic_scholar,openalex,dblp,openreview"
    ).split(",")
    if s.strip()
]
PAPER_SEARCH_MAX_RESULTS = int(os.environ.get("PAPER_SEARCH_MAX_RESULTS", "10"))
PAPER_SEARCH_TIMEOUT_SECONDS = int(os.environ.get("PAPER_SEARCH_TIMEOUT_SECONDS", "20"))
# Optional: raise Semantic Scholar's anonymous rate limit / join OpenAlex's polite pool.
SEMANTIC_SCHOLAR_API_KEY = os.environ.get("SEMANTIC_SCHOLAR_API_KEY", "").strip()
OPENALEX_MAILTO = os.environ.get("OPENALEX_MAILTO", "").strip()
TEXT_EXCERPT_BYTES = int(os.environ.get("CODEX_QA_TEXT_EXCERPT_BYTES", "60000"))
WORKSPACE_TEXT_PREVIEW_BYTES = int(os.environ.get("CODEX_QA_WORKSPACE_TEXT_PREVIEW_BYTES", "524288"))
WORKSPACE_FILE_LIST_LIMIT = int(os.environ.get("CODEX_QA_WORKSPACE_FILE_LIST_LIMIT", "500"))

# File-type classification used by the workspace preview endpoints.
MARKDOWN_EXTENSIONS = {".md", ".markdown", ".mdown"}
TEXT_PREVIEW_EXTENSIONS = {
    ".csv",
    ".css",
    ".html",
    ".js",
    ".json",
    ".jsonl",
    ".log",
    ".py",
    ".rst",
    ".text",
    ".toml",
    ".ts",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}

# ── Authentication ──────────────────────────────────────────────────────
# Multiple users via environment variable:
# AUTH_USERS=user1@example.com:password1,user2@example.com:password2
AUTH_USERS: Dict[str, str] = {}

# Parse AUTH_USERS
auth_users_env = os.environ.get("AUTH_USERS", "").strip()
if auth_users_env:
    for user_pair in auth_users_env.split(","):
        user_pair = user_pair.strip()
        if ":" in user_pair:
            email, password = user_pair.split(":", 1)
            AUTH_USERS[email.strip()] = password.strip()

# Desktop mode has its own per-launch token auth (app/desktop.py); user login is not used.
AUTH_ENABLED = bool(AUTH_USERS) and not DESKTOP_MODE

# Session secret for JWT token signing
AUTH_SECRET_KEY = os.environ.get("AUTH_SECRET_KEY", "").strip()
if AUTH_ENABLED and not AUTH_SECRET_KEY:
    raise RuntimeError(
        "AUTH_USERS is set but AUTH_SECRET_KEY is empty. Refusing to start: session tokens "
        "would be signed with a predictable key, letting anyone forge a session. Set "
        "AUTH_SECRET_KEY to a strong random secret (e.g. `python -c \"import secrets; "
        "print(secrets.token_urlsafe(48))\"`)."
    )
AUTH_SESSION_TIMEOUT_SECONDS = int(os.environ.get("AUTH_SESSION_TIMEOUT_SECONDS", "86400"))  # 24 hours
