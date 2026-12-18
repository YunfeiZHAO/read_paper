"""Desktop mode (native macOS app): token gate, local-backend routing, Claude Code CLI runner,
and the server_main.py launch contract. See docs/macos-app-plan.md."""
from __future__ import annotations

import importlib
import json
import os
import socket
import stat
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

import app.config as config
import app.routes as routes

TOKEN = "t" * 32
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def desktop_client(fresh_db, monkeypatch):
    from fastapi.testclient import TestClient

    from app import create_app

    monkeypatch.setattr(config, "DESKTOP_MODE", True)
    monkeypatch.setattr(config, "DESKTOP_TOKEN", TOKEN)
    with TestClient(create_app()) as test_client:
        yield test_client


# ── Token gate ──────────────────────────────────────────────────────────


def test_requests_without_token_are_rejected(desktop_client):
    assert desktop_client.get("/api/tree").status_code == 401
    assert desktop_client.get("/").status_code == 401
    assert desktop_client.get("/static/app.js").status_code == 401


def test_health_is_open(desktop_client):
    resp = desktop_client.get("/api/health")
    assert resp.status_code == 200 and resp.json() == {"ok": True}


def test_bootstrap_rejects_wrong_token(desktop_client):
    resp = desktop_client.get("/desktop/bootstrap", params={"token": "wrong"}, follow_redirects=False)
    assert resp.status_code == 403
    assert desktop_client.get("/api/tree").status_code == 401


def test_bootstrap_sets_cookie_and_unlocks(desktop_client):
    resp = desktop_client.get("/desktop/bootstrap", params={"token": TOKEN}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    set_cookie = resp.headers["set-cookie"].lower()
    assert "httponly" in set_cookie and "samesite=strict" in set_cookie
    assert desktop_client.get("/api/tree").status_code == 200


@pytest.mark.parametrize("target", ["//evil.example", "https://evil.example", "/\\evil.example"])
def test_bootstrap_blocks_open_redirect(desktop_client, target):
    resp = desktop_client.get(
        "/desktop/bootstrap", params={"token": TOKEN, "next": target}, follow_redirects=False
    )
    assert resp.headers["location"] == "/"


def test_header_token_works(desktop_client):
    assert desktop_client.get("/api/tree", headers={"X-Desktop-Token": TOKEN}).status_code == 200
    assert desktop_client.get("/api/tree", headers={"X-Desktop-Token": "nope"}).status_code == 401


def test_auth_status_reports_desktop(desktop_client):
    data = desktop_client.get("/api/auth/status", headers={"X-Desktop-Token": TOKEN}).json()
    assert data["desktop"] is True


def test_web_mode_has_no_gate_and_no_bootstrap(client):
    assert client.get("/api/tree").status_code == 200
    assert client.get("/api/health").status_code == 200
    assert client.get("/desktop/bootstrap", params={"token": TOKEN}).status_code == 404
    assert client.get("/api/auth/status").json()["desktop"] is False


# ── Config ──────────────────────────────────────────────────────────────


def _reload_config(monkeypatch, **env):
    for key, value in env.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    return importlib.reload(config)


@pytest.fixture()
def restore_config(monkeypatch):
    yield
    monkeypatch.undo()  # restore the env first, even if the test failed midway
    importlib.reload(config)


def test_desktop_mode_requires_token(monkeypatch, restore_config):
    with pytest.raises(RuntimeError, match="READPAPER_DESKTOP_TOKEN"):
        _reload_config(monkeypatch, READPAPER_DESKTOP="1", READPAPER_DESKTOP_TOKEN=None)


def test_desktop_mode_disables_user_login(monkeypatch, restore_config):
    cfg = _reload_config(
        monkeypatch,
        READPAPER_DESKTOP="1",
        READPAPER_DESKTOP_TOKEN=TOKEN,
        AUTH_USERS="a@b.c:pw",
        AUTH_SECRET_KEY=None,  # would raise in web mode; desktop mode must not require it
    )
    assert cfg.DESKTOP_MODE is True and cfg.AUTH_ENABLED is False


def test_tools_env_activates_venv(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    monkeypatch.setattr(config, "TOOLS_VENV_DIR", tmp_path)
    env = config.tools_env()
    assert env["PATH"].split(os.pathsep)[0] == str(tmp_path / "bin")
    assert env["VIRTUAL_ENV"] == str(tmp_path)


# ── /api/ask routing for the local backend ──────────────────────────────


def test_local_backend_runs_server_side_in_desktop_mode(desktop_client, monkeypatch):
    started = []
    monkeypatch.setattr(routes, "start_worker", started.append)
    resp = desktop_client.post(
        "/api/ask",
        json={"prompt": "hi", "backend": "local", "model": "opus"},
        headers={"X-Desktop-Token": TOKEN},
    )
    assert resp.status_code == 202
    node = resp.json()["node"]
    assert started == [node["id"]]
    assert node["model"] == "opus"
    assert "prompt" not in resp.json()  # no hand-off to the browser


def test_local_backend_is_browser_driven_on_web(client, monkeypatch):
    started = []
    monkeypatch.setattr(routes, "start_worker", started.append)
    resp = client.post("/api/ask", json={"prompt": "hi", "backend": "local"})
    assert resp.status_code == 201
    assert started == []
    assert "Current user question" in resp.json()["prompt"]


# ── Claude Code CLI runner (against a fake `claude`) ─────────────────────

FAKE_CLAUDE = r"""#!/usr/bin/env python3
import json, os, sys
prompt = sys.stdin.read()
with open(os.environ["FAKE_CLAUDE_LOG"], "w") as f:
    json.dump({"argv": sys.argv[1:], "cwd": os.getcwd(), "prompt": prompt}, f)
if os.environ.get("FAKE_CLAUDE_FAIL"):
    sys.stderr.write("boom\n")
    sys.exit(2)
def emit(o):
    print(json.dumps(o), flush=True)
emit({"type": "system", "subtype": "init", "session_id": "sess-1", "model": "claude-test"})
emit({"type": "assistant", "message": {"content": [
    {"type": "text", "text": "Let me look."},
    {"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": "ls"}}]}})
emit({"type": "user", "message": {"content": [
    {"type": "tool_result", "tool_use_id": "tu1", "content": "paper.pdf"}]}})
emit({"type": "result", "result": "The answer is 42.", "session_id": "sess-1",
      "usage": {"input_tokens": 100, "output_tokens": 7}})
"""


@pytest.fixture()
def fake_claude(tmp_path, monkeypatch):
    script = tmp_path / "claude"
    script.write_text(FAKE_CLAUDE.replace("/usr/bin/env python3", sys.executable, 1))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "log.json"
    monkeypatch.setenv("CLAUDE_BIN", str(script))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    return log


def test_cli_runner_success(fresh_db, fake_claude):
    from app.runners.claude_cli import run_claude_cli_for_node

    node = fresh_db.create_node(None, "What is it?", [], [], backend="local", enable_web_search=False)
    run_claude_cli_for_node(node["id"])
    done = fresh_db.get_node(node["id"])

    assert done["status"] == "done", done.get("error")
    assert done["answer"] == "The answer is 42."
    assert done["tools_count"] == 1
    assert done["model"] == "claude-test"
    assert done["codex_session_id"] == "sess-1"
    assert done["total_tokens"] == 107

    call = json.loads(fake_claude.read_text())
    assert Path(call["cwd"]).resolve() == config.WORK_DIR.resolve()
    assert "What is it?" in call["prompt"]
    assert "--disallowedTools" in call["argv"]  # web search toggle respected


def test_cli_runner_passes_model_and_allows_web(fresh_db, fake_claude):
    from app.runners.claude_cli import run_claude_cli_for_node

    node = fresh_db.create_node(None, "q", [], [], backend="local", enable_web_search=True)
    fresh_db.update_node(node["id"], model="opus")
    run_claude_cli_for_node(node["id"])

    argv = json.loads(fake_claude.read_text())["argv"]
    assert argv[argv.index("--model") + 1] == "opus"
    assert "--disallowedTools" not in argv


def test_cli_runner_failure_reports_stderr(fresh_db, fake_claude, monkeypatch):
    from app.runners.claude_cli import run_claude_cli_for_node

    monkeypatch.setenv("FAKE_CLAUDE_FAIL", "1")
    node = fresh_db.create_node(None, "q", [], [], backend="local")
    run_claude_cli_for_node(node["id"])
    failed = fresh_db.get_node(node["id"])
    assert failed["status"] == "failed"
    assert "code 2" in failed["error"] and "boom" in failed["error"]


def test_cli_runner_without_claude(fresh_db, monkeypatch):
    import app.runners.claude_cli as claude_cli

    monkeypatch.setattr(claude_cli, "find_claude", lambda: None)
    node = fresh_db.create_node(None, "q", [], [], backend="local")
    claude_cli.run_claude_cli_for_node(node["id"])
    failed = fresh_db.get_node(node["id"])
    assert failed["status"] == "failed" and "not found" in failed["error"]


# ── server_main.py ──────────────────────────────────────────────────────


def test_bind_socket_falls_back_when_port_taken():
    import server_main

    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    try:
        busy_port = taken.getsockname()[1]
        sock = server_main.bind_socket(busy_port)
        try:
            assert sock.getsockname()[1] != busy_port
        finally:
            sock.close()
    finally:
        taken.close()


def test_server_main_contract(tmp_path):
    """Announces READY, gates requests, and exits when its parent pid disappears."""
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    env = {
        **os.environ,
        "READPAPER_DESKTOP": "1",
        "READPAPER_DESKTOP_TOKEN": TOKEN,
        "READPAPER_PARENT_PID": str(parent.pid),
        "QA_DATA_DIR": str(tmp_path / "data"),
        "PORT": "0",
    }
    env.pop("AUTH_USERS", None)
    server = subprocess.Popen(
        [sys.executable, str(ROOT / "server_main.py")],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = server.stdout.readline().strip()
        assert line.startswith("READPAPER_READY "), server.stderr.read()
        base = f"http://127.0.0.1:{int(line.split()[1])}"

        with urllib.request.urlopen(base + "/api/health", timeout=5) as resp:
            assert json.load(resp) == {"ok": True}
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(base + "/api/tree", timeout=5)
        assert err.value.code == 401
        req = urllib.request.Request(base + "/api/tree", headers={"X-Desktop-Token": TOKEN})
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200

        parent.kill()
        parent.wait()
        assert server.wait(timeout=15) == 0
    finally:
        if server.poll() is None:
            server.kill()
        if parent.poll() is None:
            parent.kill()
