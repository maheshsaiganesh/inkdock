"""`python -m inkdock claude-setup`: add (or with --remove, take out) the Claude view's hooks in Claude Code's user settings.

Claude Code reads ~/.claude/settings.json in the terminal and in the VS Code extension alike. This adds one command hook per event
(scripts/claude_hook.py; every event but PermissionRequest runs async, so it never slows Claude down) and, when no status line is
configured yet, a status line that also records context and plan usage. Existing settings are kept; a timestamped backup is written
first; running it twice changes nothing. Our entries are recognised by the script name, so --remove takes out only those.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "claude_hook.py"
MARK = "claude_hook.py"
ASYNC_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Notification", "Stop", "StopFailure", "SessionEnd")
WAIT_TIMEOUT = 3600   # seconds Claude Code lets the PermissionRequest hook wait for a Kindle answer (its own prompt is up meanwhile)


def _quote(p: str) -> str:
    return f'"{p}"' if os.name == "nt" else shlex.quote(p)


def command(python: str | None = None, mode: str = "hook") -> str:
    return f"{_quote(python or sys.executable)} {_quote(str(SCRIPT))} {mode}"


def _ours(entry) -> bool:
    return isinstance(entry, dict) and any(MARK in str(h.get("command", "")) for h in entry.get("hooks", []) if isinstance(h, dict))


def merged(settings: dict, python: str | None = None, statusline: bool = True) -> dict:
    out = json.loads(json.dumps(settings))
    hooks = out.setdefault("hooks", {})
    cmd = command(python)
    for ev in ASYNC_EVENTS + ("PermissionRequest",):
        entries = [e for e in hooks.get(ev, []) if not _ours(e)]
        h = {"type": "command", "command": cmd}
        h.update({"timeout": WAIT_TIMEOUT} if ev == "PermissionRequest" else {"async": True, "timeout": 30})
        entries.append({"hooks": [h]} if ev not in ("PostToolUse", "PostToolUseFailure", "PermissionRequest") else {"matcher": "*", "hooks": [h]})
        hooks[ev] = entries
    if statusline and ("statusLine" not in out or MARK in str(out.get("statusLine", {}).get("command", ""))):
        out["statusLine"] = {"type": "command", "command": command(python, "statusline")}
    return out


def removed(settings: dict) -> dict:
    out = json.loads(json.dumps(settings))
    hooks = out.get("hooks", {})
    for ev in list(hooks):
        hooks[ev] = [e for e in hooks[ev] if not _ours(e)]
        if not hooks[ev]:
            del hooks[ev]
    if not hooks:
        out.pop("hooks", None)
    if MARK in str(out.get("statusLine", {}).get("command", "")):
        del out["statusLine"]
    return out


def run(remove: bool = False, settings_path: Path | None = None, statusline: bool = True) -> int:
    path = settings_path or Path.home() / ".claude" / "settings.json"
    try:
        current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError) as e:
        print(f"cannot read {path}: {type(e).__name__}; nothing changed")
        return 1
    new = removed(current) if remove else merged(current, statusline=statusline)
    if new == current:
        print("Claude Code settings already " + ("without" if remove else "have") + " the Kindle hooks; nothing changed")
        return 0
    if path.exists():
        backup = path.with_name(f"{path.name}.inkdock-backup-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(path, backup)
        print(f"backup: {backup}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".inkdock-tmp")
    tmp.write_text(json.dumps(new, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    if not remove:
        (ROOT / ".cache" / "claude").mkdir(parents=True, exist_ok=True, mode=0o700)   # the server shows the view once this exists
    print(("removed the Kindle hooks from " if remove else "added the Kindle hooks to ") + str(path))
    print("Claude Code picks this up in new sessions (and usually in running ones within a few seconds).")
    return 0
