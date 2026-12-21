"""Local Claude Code backend, run server-side (desktop mode).

On the web deployment the "local" backend is browser-driven: the browser POSTs the built prompt
to the user's localhost bridge (bridge/server.py). In the native desktop app the server *is* on
the user's machine, so it spawns their `claude` CLI directly — same command line and the same
stream-json → app-event translation as the bridge (shared via claude_code_stream.py) — and
persists events onto the node incrementally like the other runners.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import CLAUDE_API_TIMEOUT_SECONDS, TOOLS_VENV_DIR, WORK_DIR, tools_env
from .. import sandbox
from ..db import get_document, get_file, get_node, update_node
from ..events import collect_tools_count, collect_usage, extract_answer_from_events, trim_events_for_storage
from ..prompts import build_prompt_for_node
from ..utils import now_iso
from ..workspace import record_workspace_changes, workspace_snapshot
from .claude_code_stream import ClaudeTranslator, find_claude

# Minimum seconds between incremental DB writes of the event list while streaming.
_PERSIST_INTERVAL = 0.75


def _pdf_path_for_prompt(node: Dict[str, Any]) -> str:
    """The node's source PDF as a path relative to WORK_DIR (claude's cwd), or "".

    Uploaded PDFs already live under WORK_DIR/uploads/, so unlike the bridge nothing is copied.
    """
    if not node.get("document_id"):
        return ""
    doc = get_document(node["document_id"])
    item = get_file(doc["file_id"]) if doc and doc.get("file_id") else None
    if not item or not item.get("path"):
        return ""
    path = Path(item["path"])
    try:
        return str(path.resolve().relative_to(WORK_DIR.resolve()))
    except ValueError:
        return str(path)


def build_claude_cli_command(claude_bin: str, model: Optional[str], enable_web_search: bool) -> List[str]:
    cmd = [claude_bin, "-p", "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions"]
    if (TOOLS_VENV_DIR / "bin" / "python").exists():
        cmd += [
            "--append-system-prompt",
            (
                f"A Python virtual environment is active for your Bash tool at {TOOLS_VENV_DIR} "
                "(VIRTUAL_ENV is set and its bin/ is first on PATH, so `python` resolves to it). Use it "
                "for all Python work; PDF libraries (pymupdf, pypdf, pdfplumber) are preinstalled. "
                "Never use the system Python, `pip install --user`, or `--break-system-packages`."
            ),
        ]
    if not enable_web_search:
        # Respect the app's web-search toggle: Claude Code has built-in web tools.
        cmd += ["--disallowedTools", "WebSearch", "WebFetch"]
    if model:
        cmd += ["--model", model]
    return cmd


async def _run_claude_cli_for_node_async(node_id: str) -> None:
    node = get_node(node_id)
    if not node:
        return

    claude_bin = find_claude()
    if not claude_bin:
        update_node(
            node_id,
            status="failed",
            error="Claude Code CLI (`claude`) not found. Install Claude Code, or set CLAUDE_BIN to its path.",
            completed_at=now_iso(),
        )
        return

    prompt_text = build_prompt_for_node(node, pdf_filename=_pdf_path_for_prompt(node))
    model = (node.get("model") or "").strip() or None
    cmd = build_claude_cli_command(claude_bin, model, bool(node.get("enable_web_search")))

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    before_workspace = workspace_snapshot()
    update_node(node_id, status="running", model=model)

    translator = ClaudeTranslator()
    events: List[Dict[str, Any]] = []
    error_message: Optional[str] = None
    last_persist = 0.0

    def persist(force: bool = False) -> None:
        nonlocal last_persist
        now = time.monotonic()
        if not force and now - last_persist < _PERSIST_INTERVAL:
            return
        last_persist = now
        fields: Dict[str, Any] = {
            "raw_events_json": json.dumps(trim_events_for_storage(events), ensure_ascii=False),
            "tools_count": collect_tools_count(events),
        }
        if translator.session_id:
            fields["codex_session_id"] = translator.session_id
        update_node(node_id, **fields)

    try:
        proc = await asyncio.create_subprocess_exec(
            *sandbox.wrap(cmd),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(WORK_DIR),
            env=sandbox.scrub_env(tools_env()),
            limit=64 * 1024 * 1024,
        )
    except Exception as exc:  # noqa: BLE001
        update_node(node_id, status="failed", error=f"failed to launch claude: {exc}", completed_at=now_iso())
        return

    stderr_chunks: List[bytes] = []

    async def drain_stderr() -> None:
        assert proc.stderr is not None
        while True:
            chunk = await proc.stderr.read(65536)
            if not chunk:
                return
            stderr_chunks.append(chunk)

    async def pump_stdout() -> None:
        assert proc.stdout is not None
        while True:
            try:
                raw = await proc.stdout.readline()
            except ValueError:
                continue  # an absurdly long line; skip it
            if not raw:
                return
            line = raw.decode("utf-8", errors="replace").strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            new_events = translator.handle(event)
            if new_events:
                events.extend(new_events)
                persist()

    stderr_task = asyncio.create_task(drain_stderr())
    returncode: Optional[int] = None
    try:
        assert proc.stdin is not None
        proc.stdin.write(prompt_text.encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
        await asyncio.wait_for(pump_stdout(), timeout=CLAUDE_API_TIMEOUT_SECONDS)
        returncode = await asyncio.wait_for(proc.wait(), timeout=30)
    except asyncio.TimeoutError:
        error_message = f"Claude Code timed out: not finished within {CLAUDE_API_TIMEOUT_SECONDS} seconds"
    except Exception as exc:  # noqa: BLE001
        error_message = f"Claude Code run failed: {exc}"
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=10)
            except asyncio.TimeoutError:
                pass
        try:
            await asyncio.wait_for(stderr_task, timeout=5)
        except asyncio.TimeoutError:
            stderr_task.cancel()

    record_workspace_changes(node_id, before_workspace)

    if error_message is None and returncode not in (0, None):
        tail = b"".join(stderr_chunks).decode("utf-8", errors="replace")[-1000:].strip()
        error_message = f"claude exited with code {returncode}" + (f": {tail}" if tail else "")

    answer = extract_answer_from_events(events)
    usage = collect_usage(events, node.get("prompt") or "", answer)
    fields: Dict[str, Any] = {
        "answer": answer,
        "raw_events_json": json.dumps(trim_events_for_storage(events), ensure_ascii=False),
        "tools_count": collect_tools_count(events),
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "total_tokens": usage["total_tokens"],
        "completed_at": now_iso(),
    }
    if translator.session_id:
        fields["codex_session_id"] = translator.session_id
    if translator.model:
        fields["model"] = translator.model
    if error_message or not answer:
        fields["status"] = "failed"
        fields["error"] = (error_message or "Claude Code finished but produced no answer")[-8000:]
    else:
        fields["status"] = "done"
        fields["error"] = None
    update_node(node_id, **fields)


def run_claude_cli_for_node(node_id: str) -> None:
    try:
        asyncio.run(_run_claude_cli_for_node_async(node_id))
    except Exception as exc:  # noqa: BLE001
        update_node(node_id, status="failed", error=str(exc), completed_at=now_iso())
