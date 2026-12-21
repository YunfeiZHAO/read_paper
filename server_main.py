"""Headless server entry point for the native macOS app (see docs/macos-app-plan.md).

The Swift shell runs this (in development via `uv run python server_main.py`, in release as the
PyInstaller-frozen `readpaper-server`) with READPAPER_DESKTOP=1 and friends in the environment.

Contract with the shell:
  * binds 127.0.0.1 on $PORT, or on a free port when that one is taken (or $PORT is 0/unset);
  * prints exactly one line `READPAPER_READY <port>` to stdout once it accepts connections;
  * exits when $READPAPER_PARENT_PID is set and that process is gone, so a crashed or
    force-quit app never leaves an orphaned server holding shell-executing tools;
  * exits cleanly on SIGTERM/SIGINT (uvicorn's handlers).
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time

HOST = "127.0.0.1"


def bind_socket(preferred_port: int) -> socket.socket:
    """Bind HOST:preferred_port, falling back to an OS-assigned free port."""
    for port in ([preferred_port] if preferred_port > 0 else []) + [0]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((HOST, port))
        except OSError:
            sock.close()
            continue
        sock.set_inheritable(True)
        return sock
    raise RuntimeError("could not bind any port on 127.0.0.1")


def _process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    return True


def watch_parent(pid: int, on_gone, interval: float = 1.0) -> threading.Thread:
    """Call on_gone() once `pid` no longer exists (checked every `interval` seconds)."""

    def run() -> None:
        while _process_alive(pid):
            time.sleep(interval)
        on_gone()

    thread = threading.Thread(target=run, name="parent-watch", daemon=True)
    thread.start()
    return thread


def main() -> int:
    # Desktop mode is the point of this entry point; default it on (the token is still required).
    os.environ.setdefault("READPAPER_DESKTOP", "1")

    import uvicorn

    from app import create_app

    sock = bind_socket(int(os.environ.get("PORT", "0") or 0))
    port = sock.getsockname()[1]

    server = uvicorn.Server(uvicorn.Config(create_app(), log_level=os.environ.get("LOG_LEVEL", "warning")))

    def announce_when_started() -> None:
        while not server.started and not server.should_exit:
            time.sleep(0.05)
        if server.started:
            print(f"READPAPER_READY {port}", flush=True)

    threading.Thread(target=announce_when_started, name="ready-announce", daemon=True).start()

    parent_pid = int(os.environ.get("READPAPER_PARENT_PID", "0") or 0)
    if parent_pid > 0:

        def parent_gone() -> None:
            print(f"parent process {parent_pid} exited; shutting down", file=sys.stderr, flush=True)
            server.should_exit = True

        watch_parent(parent_pid, parent_gone)

    server.run(sockets=[sock])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
