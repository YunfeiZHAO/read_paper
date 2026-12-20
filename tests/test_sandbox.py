"""Sandbox for AI tool processes."""
from __future__ import annotations

import subprocess
import sys

import pytest

from app import config, sandbox


def test_scrub_env_levels():
    env = {"PATH": "/bin", "AUTH_SECRET_KEY": "s", "READPAPER_SECRET_KEY": "k",
           "ANTHROPIC_API_KEY": "a", "GITHUB_TOKEN": "g", "HOME": "/h"}
    cli = sandbox.scrub_env(env)
    assert "AUTH_SECRET_KEY" not in cli and "READPAPER_SECRET_KEY" not in cli
    assert cli["ANTHROPIC_API_KEY"] == "a"  # CLIs may authenticate with it
    bash = sandbox.scrub_env(env, all_credentials=True)
    assert set(bash) == {"PATH", "HOME"}


def test_off_mode_and_require_mode(monkeypatch):
    monkeypatch.setenv("READPAPER_SANDBOX", "off")
    assert sandbox.wrap(["echo", "x"]) == ["echo", "x"]
    monkeypatch.setenv("READPAPER_SANDBOX", "require")
    monkeypatch.setattr(sandbox, "backend", lambda: None)
    with pytest.raises(sandbox.SandboxUnavailable):
        sandbox.wrap(["echo"])


def test_workspace_is_never_hidden(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "WORK_DIR", tmp_path / "workspace")
    monkeypatch.setattr(config, "NOTES_DIR", tmp_path / "notes")
    paths = sandbox.protected_paths()
    work = str((tmp_path / "workspace").resolve())
    assert work not in paths and not any(work.startswith(p + "/") for p in paths)
    assert str((tmp_path / "notes").resolve()) in paths


@pytest.mark.skipif(sys.platform != "darwin" or not sandbox._probe("seatbelt"), reason="needs macOS sandbox-exec")
def test_seatbelt_blocks_app_data_but_not_workspace(monkeypatch, tmp_path):
    data = tmp_path / "data"
    (data / "notes").mkdir(parents=True)
    (data / "workspace").mkdir()
    (data / "qa.sqlite").write_text("db")
    (data / "notes" / "n.md").write_text("note")
    (data / "workspace" / "w.txt").write_text("work")
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "DB_PATH", data / "qa.sqlite", raising=False)
    monkeypatch.setattr(config, "NOTES_DIR", data / "notes")
    monkeypatch.setattr(config, "WORK_DIR", data / "workspace")
    monkeypatch.setenv("READPAPER_SANDBOX", "auto")

    def run(cmd):
        return subprocess.run(sandbox.wrap(["/bin/sh", "-c", cmd]), capture_output=True, text=True)

    assert run(f"cat {data}/qa.sqlite").returncode != 0
    assert run(f"cat {data}/notes/n.md").returncode != 0
    assert run(f"cat {data}/workspace/w.txt").stdout == "work"
    assert run(f"echo out > {data}/workspace/new.txt").returncode == 0
    assert run("touch ~/.zshrc").returncode != 0
