"""Tiny in-process counters so load claims can be checked instead of guessed (second review, R19).

Counting renders, source fetches and frames served is always on (a dict increment). Counting process spawns uses an audit hook, which
adds a little overhead to every audited event, so it is installed only when the server starts with INKDOCK_METRICS=1.
"""
from __future__ import annotations

import os
import sys
import threading
from collections import Counter

_lock = threading.Lock()
_counts: Counter = Counter()
_hook_installed = False


def inc(name: str, n: int = 1) -> None:
    with _lock:
        _counts[name] += n


def snapshot() -> dict:
    with _lock:
        out = dict(_counts)
    out["spawn_counting"] = _hook_installed
    return out


def reset() -> None:
    with _lock:
        _counts.clear()


def _audit(event: str, args: tuple) -> None:
    if event == "subprocess.Popen":
        inc("spawns")


def install_spawn_counter(force: bool = False) -> bool:
    """Count subprocess.Popen calls. Off unless INKDOCK_METRICS=1 (or force=True): audit hooks cannot be removed once added."""
    global _hook_installed
    if _hook_installed:
        return True
    if not force and os.environ.get("INKDOCK_METRICS") != "1":
        return False
    sys.addaudithook(_audit)
    _hook_installed = True
    return True
