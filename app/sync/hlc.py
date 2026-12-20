"""Hybrid logical clock.

A timestamp is ``"<wall_ms:013d>.<counter:05d>.<device_id>"``: fixed-width, so plain string
comparison orders them, and the device id breaks ties deterministically. ``now()`` never goes
backwards and ``observe()`` folds in remote timestamps, so a change made *after* seeing a remote
change always sorts after it even when the two devices' wall clocks disagree.
"""
from __future__ import annotations

import threading
import time
from typing import Optional, Tuple

_COUNTER_MAX = 99999


def parse(hlc: str) -> Tuple[int, int, str]:
    wall, counter, device = hlc.split(".", 2)
    return int(wall), int(counter), device


def format_hlc(wall_ms: int, counter: int, device: str) -> str:
    return f"{wall_ms:013d}.{counter:05d}.{device}"


class HybridClock:
    def __init__(self, device_id: str, wall_ms=None) -> None:
        self.device_id = device_id
        self._wall_ms = wall_ms or (lambda: int(time.time() * 1000))
        self._last = (0, 0)
        self._lock = threading.Lock()

    def now(self) -> str:
        with self._lock:
            wall = self._wall_ms()
            last_wall, last_counter = self._last
            if wall > last_wall:
                self._last = (wall, 0)
            elif last_counter < _COUNTER_MAX:
                self._last = (last_wall, last_counter + 1)
            else:  # counter exhausted within one millisecond: borrow the next millisecond
                self._last = (last_wall + 1, 0)
            return format_hlc(self._last[0], self._last[1], self.device_id)

    def observe(self, remote: Optional[str]) -> None:
        """Advance past a timestamp seen from another device (or persisted earlier)."""
        if not remote:
            return
        try:
            r_wall, r_counter, _ = parse(remote)
        except (ValueError, AttributeError):
            return
        with self._lock:
            if (r_wall, r_counter) > self._last:
                self._last = (r_wall, r_counter)
