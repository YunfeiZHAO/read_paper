"""Claude Code CLI helpers shared by the desktop runner (app/runners/claude_cli.py) and the
standalone localhost bridge (bridge/server.py).

STDLIB ONLY and Python 3.9-compatible: the bridge loads this file by path with the system
python3, without importing the `app` package (whose __init__ pulls in FastAPI).

`ClaudeTranslator` turns `claude -p --output-format stream-json --verbose` events into the app's
own event vocabulary (item.started / item.completed / agent_message), so the tree and
tool-activity UI render Claude Code runs exactly like Codex/Claude API runs.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

# Per-tool_result output kept small; the app trims the whole event list again for storage.
MAX_TOOL_OUTPUT = 8000


def find_claude() -> Optional[str]:
    """Locate the `claude` binary. A LaunchAgent's PATH is minimal, so check common spots too."""
    override = os.environ.get("CLAUDE_BIN")
    if override and Path(override).exists():
        return override
    found = shutil.which("claude")
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / "claude",
        Path.home() / ".claude" / "local" / "claude",
        Path("/opt/homebrew/bin/claude"),
        Path("/usr/local/bin/claude"),
    ):
        if candidate.exists():
            return str(candidate)
    return None


def claude_version(claude_bin: str) -> Optional[str]:
    try:
        out = subprocess.run(
            [claude_bin, "--version"], capture_output=True, text=True, timeout=10
        )
        return (out.stdout or out.stderr or "").strip() or None
    except Exception:
        return None


def _flatten_tool_result(content: Any) -> str:
    """claude tool_result content is either a string or a list of {type:text, text:...} blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
                elif block.get("type") == "image":
                    parts.append("[image]")
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    return ""


def _tool_kind(name: str) -> str:
    """Map a Claude Code tool name to the app's item.type vocabulary."""
    lowered = (name or "").lower()
    if lowered == "bash":
        return "command_execution"
    if lowered in ("websearch", "webfetch", "web_search"):
        return "web_search"
    return "tool_use"


class ClaudeTranslator:
    """Turn a stream of claude stream-json events into app-shaped events.

    Emits an item.started when a tool is invoked and an item.completed when its result arrives,
    keyed by the tool_use id, plus one final agent_message carrying the answer + token usage.
    """

    def __init__(self) -> None:
        self.session_id: Optional[str] = None
        self.model: Optional[str] = None
        self.last_text: str = ""
        self.pending: Dict[str, Dict[str, Any]] = {}

    def handle(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        etype = event.get("type")
        if etype == "system":
            if isinstance(event.get("session_id"), str):
                self.session_id = event["session_id"]
            if isinstance(event.get("model"), str):
                self.model = event["model"]
            return []
        if etype == "assistant":
            return self._handle_assistant(event)
        if etype == "user":
            return self._handle_user(event)
        if etype == "result":
            return self._handle_result(event)
        return []

    def _handle_assistant(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        message = event.get("message") or {}
        if isinstance(event.get("session_id"), str):
            self.session_id = event["session_id"]
        if isinstance(message.get("model"), str):
            self.model = message["model"]
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    self.last_text = text.strip()
            elif btype == "tool_use":
                tool_id = str(block.get("id") or "")
                name = str(block.get("name") or "tool")
                kind = _tool_kind(name)
                tool_input = block.get("input") or {}
                item: Dict[str, Any] = {"id": tool_id, "type": kind, "status": "in_progress"}
                if kind == "command_execution":
                    item["command"] = str(tool_input.get("command") or json.dumps(tool_input, ensure_ascii=False))
                elif kind == "web_search":
                    item["query"] = str(tool_input.get("query") or tool_input.get("url") or "")
                else:
                    item["name"] = name
                    item["command"] = json.dumps(tool_input, ensure_ascii=False)[:MAX_TOOL_OUTPUT]
                self.pending[tool_id] = item
                out.append({"type": "item.started", "item": dict(item)})
        return out

    def _handle_user(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        message = event.get("message") or {}
        for block in message.get("content") or []:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            tool_id = str(block.get("tool_use_id") or "")
            text = _flatten_tool_result(block.get("content"))
            if len(text) > MAX_TOOL_OUTPUT:
                text = text[:MAX_TOOL_OUTPUT] + "\n…(truncated)"
            item = dict(self.pending.get(tool_id) or {"id": tool_id, "type": "command_execution"})
            item["status"] = "completed"
            item["aggregated_output"] = text
            out.append({"type": "item.completed", "item": item})
        return out

    def _handle_result(self, event: Dict[str, Any]) -> List[Dict[str, Any]]:
        if isinstance(event.get("session_id"), str):
            self.session_id = event["session_id"]
        result_text = event.get("result")
        answer = result_text if isinstance(result_text, str) and result_text.strip() else self.last_text
        usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
        final: Dict[str, Any] = {"type": "agent_message", "text": answer or ""}
        if usage:
            final["usage"] = {
                "input_tokens": usage.get("input_tokens") or usage.get("prompt_tokens") or 0,
                "output_tokens": usage.get("output_tokens") or usage.get("completion_tokens") or 0,
            }
        if self.session_id:
            final["session_id"] = self.session_id
        if self.model:
            final["model"] = self.model
        return [final]
