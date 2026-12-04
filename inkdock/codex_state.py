"""Read-only summary of the newest local Codex session for the task screen.

Codex appends JSONL rollout files under ~/.codex/sessions. We inspect only the newest
file, keep a small in-memory cache, and never read account/authentication files.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .claude_state import READ_LIMIT, clean_paragraphs

ACTIVE_SECONDS = 15 * 60
READ_CAP = 4 * 1024 * 1024
POLL_SECONDS = 0.5


@dataclass
class Snapshot:
    session_id: str
    project: str
    model: str
    state: str                 # working | your_turn | idle
    last: float
    started: float
    prompt: str = ""
    reply: list[str] | None = None
    actions: int = 0

    @property
    def active(self) -> bool:
        return time.time() - self.last < ACTIVE_SECONDS


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(text for x in value if (text := _text(x)))
    if isinstance(value, dict) and isinstance(value.get("text"), str):
        return value["text"]
    return ""


def _project(cwd: str) -> str:
    return Path(cwd).name[:48] if cwd else "Codex"


class CodexState:
    def __init__(self, directory: str | Path | None = None):
        self.directory = Path(directory or os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self.sessions = self.directory / "sessions"
        self._lock = threading.Lock()
        self._cached_at = 0.0
        self._cached: Snapshot | None = None
        self._signature = ""

    def snapshot(self) -> Snapshot | None:
        now = time.monotonic()
        with self._lock:
            if now - self._cached_at < POLL_SECONDS:
                return self._cached
            self._cached_at = now
            try:
                path = max(self.sessions.glob("*/*/*/rollout-*.jsonl"), key=lambda p: p.stat().st_mtime)
                st = path.stat()
            except (OSError, ValueError):
                self._cached = None
                return None
            sig = f"{path}:{st.st_size}:{st.st_mtime_ns}"
            if sig != self._signature:
                self._cached = self._read(path, st.st_mtime)
                self._signature = sig
            return self._cached

    def _read(self, path: Path, mtime: float) -> Snapshot | None:
        try:
            with path.open("rb") as f:
                f.seek(max(0, path.stat().st_size - READ_CAP))
                raw = f.read()
            if not raw.startswith(b"{") and b"\n" in raw:
                raw = raw.split(b"\n", 1)[1]
        except OSError:
            return None

        cwd, model, sid = "", "", path.stem.removeprefix("rollout-")
        prompt = reply_text = ""
        started = task_start = 0.0
        actions = 0
        working = False
        for line in raw.splitlines():
            try:
                row = json.loads(line)
            except (ValueError, TypeError):
                continue
            kind, payload, when = row.get("type"), row.get("payload"), row.get("timestamp")
            try:
                stamp = datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp() if isinstance(when, str) else 0.0
            except (ValueError, OverflowError, OSError):
                stamp = 0.0
            if kind == "session_meta":
                cwd = str(row.get("cwd") or cwd)
                sid = str(row.get("session_id") or row.get("id") or sid)
                started = stamp or started
            elif kind == "turn_context":
                cwd = str(row.get("cwd") or cwd)
                model = str(row.get("model") or model)
            elif kind == "event_msg" and isinstance(payload, dict):
                event = payload.get("type")
                if event == "task_started":
                    task_start, reply_text, actions, working = stamp or task_start, "", 0, True
                elif event == "task_complete":
                    working = False
                elif event == "user_message":
                    prompt = _text(payload.get("message") or payload.get("text")) or prompt
            elif kind == "response_item" and isinstance(payload, dict):
                if payload.get("role") == "user":
                    prompt = _text(payload.get("content")) or prompt
                elif payload.get("role") == "assistant" and payload.get("type") == "message":
                    if str(payload.get("channel") or "").lower() not in {"analysis", "justify", "confidence"}:
                        reply_text = _text(payload.get("content")) or reply_text
                elif payload.get("type") in {"custom_tool_call", "function_call"}:
                    actions += 1
        started = task_start or started or mtime
        state = "working" if working else ("your_turn" if reply_text else "idle")
        reply = clean_paragraphs(reply_text, limit=READ_LIMIT) if reply_text else []
        return Snapshot(sid, _project(cwd), model[:64], state, mtime, started, prompt[:1200], reply, actions)

    def display_key(self, snap: Snapshot | None) -> str:
        if snap is None:
            return ""
        data = (snap.session_id, snap.project, snap.model, snap.state, snap.prompt, snap.reply, snap.actions,
                int(snap.last // 60))
        return hashlib.sha256(repr(data).encode("utf-8", "replace")).hexdigest()[:16]

    @staticmethod
    def as_claude_snapshot(snap: Snapshot | None):
        if snap is None:
            return None
        from .claude_state import Session as ViewSession, Snapshot as ViewSnapshot
        state = snap.state if snap.state in {"working", "your_turn", "idle"} else "idle"
        focus = ViewSession(sid=snap.session_id, project=snap.project, host="Codex", app="", state=state,
                            last=snap.last, started=snap.started, prompt=snap.prompt,
                            message="\n\n".join(snap.reply or []), model=snap.model,
                            prompt_at=snap.started, stopped_at=snap.last if state == "your_turn" else 0,
                            task_tools=snap.actions, tools=snap.actions, reply=list(snap.reply or []))
        focus.provider = "codex"
        return ViewSnapshot(focus, [], [], None)
