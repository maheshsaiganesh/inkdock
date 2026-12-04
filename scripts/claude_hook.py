#!/usr/bin/env python3
"""Claude Code hook + status-line recorder for the Kindle's Claude view (standard library only, fails open).

Claude Code runs this for its hook events (configured in ~/.claude/settings.json by `python -m inkdock claude-setup`):

    claude_hook.py hook         every event: records the session's state under <repo>/.cache/claude/
                                PermissionRequest: also publishes the request for the Kindle and waits for an answer there
    claude_hook.py statusline   the status line command: records context and plan-usage numbers, prints a short line

Approvals: Claude Code shows its own permission prompt WHILE this hook runs and takes whichever answer comes first. This
hook only ever answers when the Kindle's owner tapped Allow/Deny; it never allows anything by itself. When the prompt is
answered in VS Code instead, a later event of the same session (the tool's PostToolUse, the next request, Stop...) removes
the request file, and this process notices and exits without printing anything.

Nothing here talks to the network. Files are written atomically and are readable by the owner only.
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("INKDOCK_CLAUDE_DIR") or ROOT / ".cache" / "claude")
WAIT_CAP = 3600          # a request nobody answers is withdrawn after an hour (Claude's own prompt is still there)
POLL = 0.25
TEXT_CAP = 2000          # characters kept of a prompt, command or message
QUESTION_TOOLS = {"AskUserQuestion", "ExitPlanMode"}
# Blocks Claude Code itself puts into the prompt stream (finished background tasks, reminders, IDE context, slash-command output):
# a prompt made only of these is not a new task from the owner.
_SYSTEM_BLOCKS = r"<(task-notification|system-reminder|ide_[a-z_]+|command-[a-z-]+|local-command-[a-z-]+|user-prompt-submit-hook)\b[^>]*>.*?(</\1>|$)"


def _from_owner(prompt: str) -> bool:
    import re
    return bool(re.sub(_SYSTEM_BLOCKS, " ", str(prompt or ""), flags=re.S | re.I).strip())   # answered with choices in VS Code; the Kindle only shows them


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def _read(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _clip(s, n: int = TEXT_CAP) -> str:
    s = s if isinstance(s, str) else ("" if s is None else json.dumps(s, ensure_ascii=False))
    return s if len(s) <= n else s[: n - 1] + "…"


def _safe_id(s: str) -> str:
    return "".join(c for c in str(s) if c.isalnum() or c in "-_")[:80] or "unknown"


class _Lock:
    """One writer at a time per session (async hooks of one session can overlap)."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            import fcntl
            fcntl.flock(self.fd, fcntl.LOCK_EX)
        except ImportError:   # Windows: msvcrt locks a byte range
            import msvcrt
            for _ in range(200):
                try:
                    msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.02)
        return self

    def __exit__(self, *exc):
        os.close(self.fd)


def _app() -> str:
    ep = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "")
    return {"claude-vscode": "VS Code", "cli": "terminal", "claude-desktop": "Desktop"}.get(ep, "JetBrains" if "jetbrains" in ep else (ep or "terminal"))


def _host() -> str:
    return {"darwin": "Mac", "win32": "PC"}.get(sys.platform, "Linux")


def _todos_from(tool: str, tin: dict, todos: list) -> list:
    """The plan Claude keeps: TodoWrite replaces the list; the Task tools add or update single items."""
    if tool == "TodoWrite" and isinstance(tin.get("todos"), list):
        out = []
        for t in tin["todos"][:40]:
            if isinstance(t, dict):
                st = t.get("status", "pending")
                out.append({"text": _clip(t.get("content") or t.get("activeForm") or "", 160),
                            "status": st if st in ("pending", "in_progress", "completed") else "pending"})
        return out
    if tool == "TaskCreate" and tin.get("subject"):
        return todos + [{"text": _clip(tin["subject"], 160), "status": "pending", "id": str(len(todos) + 1)}]
    if tool == "TaskUpdate" and tin.get("taskId") is not None:
        st = tin.get("status")
        for t in todos:
            if t.get("id") == str(tin["taskId"]) and st in ("pending", "in_progress", "completed"):
                t["status"] = st
        return [t for t in todos if tin.get("status") != "deleted" or t.get("id") != str(tin["taskId"])]
    return todos


def _line_delta(old: str, new: str) -> tuple[int, int]:
    """(lines added, lines removed) between two texts, like a diff stat."""
    import difflib
    a, b = str(old or "").splitlines(), str(new or "").splitlines()
    add = rem = 0
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op in ("replace", "delete"):
            rem += i2 - i1
        if op in ("replace", "insert"):
            add += j2 - j1
    return add, rem


def _edit_stat(tool: str, tin: dict) -> tuple[int, int]:
    if tool == "Edit":
        return _line_delta(tin.get("old_string", ""), tin.get("new_string", ""))
    if tool == "MultiEdit" and isinstance(tin.get("edits"), list):
        tot = [0, 0]
        for e in tin["edits"][:100]:
            if isinstance(e, dict):
                a, r = _line_delta(e.get("old_string", ""), e.get("new_string", ""))
                tot[0] += a; tot[1] += r
        return tot[0], tot[1]
    if tool == "Write":
        return len(str(tin.get("content", "")).splitlines()), 0
    return 0, 0


def _same_call(p: dict, tool: str, tin) -> bool:
    """The finished call is the one that asked: same tool, and every field it asked with is unchanged. (A finished call's input can
    carry more fields than the request had, e.g. AskUserQuestion's answers, so equality would never match.)"""
    if p.get("tool") != tool:
        return False
    try:
        asked = json.loads(p.get("input_key") or "{}")
    except ValueError:
        return False
    if not isinstance(asked, dict) or not isinstance(tin, dict):
        return False
    return all(k in tin and _fp(tin[k]) == v for k, v in asked.items())


def _fp(v) -> str:
    import hashlib
    try:
        raw = json.dumps(v, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        raw = repr(v)
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:16]


def _input_key(tin) -> str:
    """A fingerprint per input field (small, whatever the size of a command or a file's content)."""
    return json.dumps({str(k): _fp(v) for k, v in tin.items()}, sort_keys=True) if isinstance(tin, dict) else ""


def _clear_pending(sid: str, now: float, *, tool: str | None = None, tin=None, everything: bool = False) -> None:
    """A request was answered somewhere (VS Code, or the turn moved on): withdraw it from the Kindle."""
    pend = STATE / "pending"
    if not pend.is_dir():
        return
    for f in pend.glob("*.json"):
        p = _read(f)
        if p.get("sid") != sid:
            continue
        # Only the SAME call finishing proves this request was answered: other tools of the turn can finish (in parallel)
        # while it still waits. A request answered with Deny in VS Code is withdrawn at the latest when the turn ends.
        if everything or (tool is not None and _same_call(p, tool, tin)):
            try:
                f.unlink()
            except OSError:
                pass


def _describe(tool: str, tin: dict, cwd: str) -> dict:
    """What the Kindle shows for a permission request: a short question, the thing itself, and Claude's reason."""
    def rel(p):
        p = str(p or "")
        try:
            r = os.path.relpath(p, cwd) if cwd and os.path.isabs(p) else p
            return p if r.startswith("..") else r
        except ValueError:
            return p
    if tool == "Bash":
        return {"title": "Run this command?", "body": _clip(tin.get("command", ""), 2000), "why": _clip(tin.get("description", ""), 200), "mono": True}
    if tool in ("Edit", "MultiEdit"):
        return {"title": "Edit this file?", "body": rel(tin.get("file_path")), "why": "", "mono": True}
    if tool == "Write":
        return {"title": "Write this file?", "body": rel(tin.get("file_path")), "why": "", "mono": True}
    if tool == "NotebookEdit":
        return {"title": "Edit this notebook?", "body": rel(tin.get("notebook_path")), "why": "", "mono": True}
    if tool == "WebFetch":
        return {"title": "Fetch this page?", "body": _clip(tin.get("url", ""), 300), "why": _clip(tin.get("prompt", ""), 200), "mono": True}
    if tool == "WebSearch":
        return {"title": "Search the web?", "body": _clip(tin.get("query", ""), 300), "why": "", "mono": False}
    if tool == "AskUserQuestion":
        qs = tin.get("questions") if isinstance(tin.get("questions"), list) else []
        q = qs[0] if qs and isinstance(qs[0], dict) else {}
        return {"title": "Claude is asking you", "body": _clip(q.get("question", ""), 1000), "why": "Answer in " + _app(), "mono": False}
    if tool == "ExitPlanMode":
        return {"title": "Claude has a plan ready", "body": _clip(tin.get("plan", ""), 3000), "why": "Review it in " + _app(), "mono": False}
    name = tool.split("__")[-1] if tool.startswith("mcp__") else tool
    return {"title": f"Use {name}?", "body": _clip(json.dumps(tin, ensure_ascii=False), 1000), "why": "", "mono": True}


def handle(ev: dict) -> str | None:
    """Record one hook event. Returns the JSON to print (only for an answered PermissionRequest)."""
    name = ev.get("hook_event_name", "")
    sid = _safe_id(ev.get("session_id", ""))
    now = time.time()
    cwd = ev.get("cwd") or os.getcwd()
    path = STATE / "sessions" / f"{sid}.json"
    tool = ev.get("tool_name") or ""
    tin = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    with _Lock(STATE / "locks" / f"{sid}.lock"):
        s = _read(path) or {"sid": sid, "started": now, "tools": 0, "todos": [], "files": {}}
        s.update(cwd=cwd, project=os.path.basename(os.path.normpath(cwd)) or cwd, app=_app(), host=_host(), last=now,
                 transcript=ev.get("transcript_path") or s.get("transcript", ""), ended=False)
        if ev.get("model"):
            s["model"] = ev["model"] if isinstance(ev["model"], str) else str(ev["model"])
        if name == "SessionStart":
            s["state"] = "idle"
        elif name == "UserPromptSubmit":
            if _from_owner(ev.get("prompt", "")):   # a new task; a background-task notice only wakes Claude for the same task
                s.update(prompt=_clip(ev.get("prompt", ""), 4000), prompt_at=now, message="", step_since=now,
                         task_tools=0, task_files={}, tests=None)
            s.update(state="working", stopped_at=0)
            _clear_pending(sid, now, everything=True)
        elif name in ("PostToolUse", "PostToolUseFailure"):
            s["state"] = "working"
            s["tools"] = int(s.get("tools", 0)) + 1
            s["task_tools"] = int(s.get("task_tools", 0)) + 1
            before = [t.get("text") for t in s.get("todos", []) if t.get("status") == "in_progress"]
            s["todos"] = _todos_from(tool, tin, list(s.get("todos", [])))
            after = [t.get("text") for t in s.get("todos", []) if t.get("status") == "in_progress"]
            if after != before:
                s["step_since"] = now
            if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                f = str(tin.get("file_path") or tin.get("notebook_path") or "")
                if f:
                    files = s.get("files", {})
                    files[f] = int(files.get(f, 0)) + 1
                    s["files"] = dict(list(files.items())[-50:])
                    if name == "PostToolUse":
                        add, rem = _edit_stat(tool, tin)
                        tf = s.get("task_files") if isinstance(s.get("task_files"), dict) else {}
                        old = tf.get(f) if isinstance(tf.get(f), list) else [0, 0]
                        tf[f] = [old[0] + add, old[1] + rem]
                        s["task_files"] = dict(list(tf.items())[-60:])
            if tool == "Bash" and name == "PostToolUse":
                cmd = str(tin.get("command", ""))
                if any(k in cmd for k in ("pytest", "unittest", "run_all", "npm test", "go test", "cargo test")):
                    resp = ev.get("tool_response") if isinstance(ev.get("tool_response"), dict) else {}
                    s["tests"] = {"ok": not resp.get("interrupted") and not resp.get("is_error"), "at": now}
            if tool == "Bash" and name == "PostToolUseFailure":
                cmd = str(tin.get("command", ""))
                if any(k in cmd for k in ("pytest", "unittest", "run_all", "npm test", "go test", "cargo test")):
                    s["tests"] = {"ok": False, "at": now}
            _clear_pending(sid, now, tool=tool, tin=tin)
        elif name == "Notification":
            if ev.get("notification_type") == "idle_prompt":
                s["state"] = "your_turn"
        elif name in ("Stop", "StopFailure"):
            s.update(state="your_turn", message=_clip(ev.get("last_assistant_message", ""), 6000), stopped_at=now)
            _clear_pending(sid, now, everything=True)
        elif name == "SessionEnd":
            s.update(state="ended", ended=True)
            _clear_pending(sid, now, everything=True)
        elif name == "PermissionRequest":
            s["state"] = "approval"
        _write(path, s)
    if name != "PermissionRequest":
        return None
    return _await_answer(sid, tool, tin, cwd, now)


def _await_answer(sid: str, tool: str, tin: dict, cwd: str, now: float) -> str | None:
    rid = uuid.uuid4().hex[:16]
    d = _describe(tool, tin, cwd)
    pend = STATE / "pending" / f"{rid}.json"
    dec = STATE / "decisions" / f"{rid}.json"
    _write(pend, {"rid": rid, "sid": sid, "tool": tool, "input_key": _input_key(tin), "ts": now, "pid": os.getpid(),
                  "buttons": tool not in QUESTION_TOOLS, **d})
    try:
        while time.time() - now < WAIT_CAP:
            if dec.exists():
                answer = _read(dec)
                behavior = answer.get("behavior")
                if behavior == "allow":
                    out = {"behavior": "allow"}
                elif behavior == "deny":
                    out = {"behavior": "deny", "message": "Denied from the Kindle."}
                else:
                    return None
                return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": out}})
            if not pend.exists():   # answered in VS Code (or the turn moved on)
                return None
            time.sleep(POLL)
        return None
    finally:
        for f in (pend, dec):
            try:
                f.unlink()
            except OSError:
                pass


def statusline(data: dict) -> str:
    sid = _safe_id(data.get("session_id", ""))
    keep = {k: data.get(k) for k in ("rate_limits", "context_window", "cost", "model") if data.get(k) is not None}
    keep["ts"] = time.time()
    _write(STATE / "status" / f"{sid}.json", keep)
    bits = []
    cw = data.get("context_window") or {}
    if isinstance(cw.get("used_percentage"), (int, float)):
        bits.append(f"ctx {cw['used_percentage']:.0f}%")
    five = (data.get("rate_limits") or {}).get("five_hour") or {}
    if isinstance(five.get("used_percentage"), (int, float)):
        bits.append(f"5h {five['used_percentage']:.0f}%")
    model = (data.get("model") or {}).get("display_name")
    return " · ".join(([model] if model else []) + bits)


def main(argv: list[str]) -> int:
    try:
        raw = sys.stdin.buffer.read(4_000_000).decode("utf-8", "replace")
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            return 0
        if argv[:1] == ["statusline"]:
            print(statusline(data))
            return 0
        out = handle(data)
        if out:
            sys.stdout.write(out)
            sys.stdout.flush()
    except Exception:   # fail open: never get in Claude's way
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
