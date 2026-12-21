"""Backend dispatch: pick the Codex, Claude API, or (desktop-mode) local Claude Code runner
from a node's `backend` field and run it in a background daemon thread.
"""
from __future__ import annotations

import threading

from ..db import get_node
from .claude import run_claude_for_node
from .claude_cli import run_claude_cli_for_node
from .codex import run_codex_for_node

__all__ = ["run_codex_for_node", "run_claude_for_node", "run_claude_cli_for_node", "start_worker"]


def start_worker(node_id: str) -> None:
    node = get_node(node_id)
    backend = (node or {}).get("backend")
    if backend == "claude":
        target = run_claude_for_node
    elif backend == "local":
        # Only reached in desktop mode; on the web the browser drives "local" via the bridge.
        target = run_claude_cli_for_node
    else:
        target = run_codex_for_node
    thread = threading.Thread(target=target, args=(node_id,), daemon=True)
    thread.start()
