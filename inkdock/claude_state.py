"""What Claude Code is doing on this computer, for the Kindle's Claude view.

`scripts/claude_hook.py` (run by Claude Code's hooks) writes small JSON files under `.cache/claude/`:
sessions/<id>.json (state, task, plan), pending/<rid>.json (a permission request waiting for an answer), status/<id>.json
(context and plan usage from the status line). This module reads them, adds token counts from the session transcript, and
writes the Kindle's answers to decisions/<rid>.json, where the waiting hook picks them up.

Reading is cheap (a few small files, the transcript read incrementally) and throttled, so a Kindle request or the
long-poll watch can ask as often as it likes.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ACTIVE_SECONDS = 15 * 60      # a session counts as "being worked on" this long after its last event
WORKING_SECONDS = 120         # ... and as actively working (not idle) this long after one
OTHERS_SECONDS = 6 * 3600     # other sessions listed if they did anything in the last few hours
SNAPSHOT_EVERY = 0.4
CHOSEN_SECONDS = 20 * 60   # a session picked on the Kindle stays on screen this long (or until a new request comes from another)
ANSWER_SHOWN = 8       # seconds the "Allowed / Denied" confirmation stays up after a Kindle tap
TRANSCRIPT_CAP = 32 * 1024 * 1024   # a huge transcript is read from its last 32 MB only


@dataclass
class Request:
    rid: str
    sid: str
    tool: str
    title: str
    body: str
    why: str
    mono: bool
    buttons: bool
    ts: float


@dataclass
class Session:
    sid: str
    project: str
    host: str
    app: str
    state: str            # working | your_turn | approval | idle | ended
    last: float
    started: float
    prompt: str = ""
    message: str = ""
    todos: list = field(default_factory=list)
    step_since: float = 0.0
    tools: int = 0
    model: str = ""
    tests: dict | None = None
    context_pct: float | None = None
    context_left: int | None = None
    tokens: int = 0
    out_tokens: int = 0
    limits: dict | None = None     # {"five_hour": (pct, resets_at), "seven_day": (pct, resets_at)}
    prompt_at: float = 0.0         # when the current task (the last prompt) started
    stopped_at: float = 0.0        # when Claude last finished its turn (0 while working)
    task_tools: int = 0            # actions in the current task
    task_files: dict = field(default_factory=dict)   # path -> [lines added, lines removed] in the current task
    reply: list = field(default_factory=list)        # Claude's whole closing message, as cleaned paragraphs (the reading panel)

    @property
    def active(self) -> bool:
        return self.state != "ended" and time.time() - self.last < ACTIVE_SECONDS

    @property
    def shown_state(self) -> str:
        if self.state == "working" and time.time() - self.last > WORKING_SECONDS:
            return "idle"
        return self.state


@dataclass
class Snapshot:
    focus: Session | None
    others: list
    pending: list            # Requests for the focused session first, oldest first
    answered: tuple | None   # (behavior, Request, when) shortly after a Kindle tap

    @property
    def active(self) -> bool:
        return bool(self.pending) or (self.focus is not None and self.focus.active)

    @property
    def mine(self) -> list:
        """The requests of the session on screen (another session's request shows as "waiting" in Other sessions)."""
        return [r for r in self.pending if self.focus is None or r.sid == self.focus.sid]


_DROP_BLOCKS = re.compile(r"<(task-notification|ide_[a-z_]+|system-reminder|command-[a-z-]+|local-command-[a-z-]+|user-prompt-submit-hook)\b[^>]*>.*?(</\1>|$)",
                          re.S | re.I)
_TAGS = re.compile(r"</?[a-zA-Z][\w:-]*(\s[^<>]*)?>")


READ_LIMIT = 6000   # characters of a reply kept for the reading panel: about 8 pages there (it pages; it no longer cuts the end)


def clean_paragraphs(s: str, limit: int = READ_LIMIT) -> list[str]:
    """Claude's message for the reading panel: every paragraph cleaned like clean_text, at most `limit` characters in all.
    Code blocks and tables are dropped (they say little on a small screen); list items stay one paragraph each."""
    s = _DROP_BLOCKS.sub(" ", str(s or ""))
    s = _TAGS.sub(" ", s)
    s = re.sub(r"```.*?(```|$)", " ", s, flags=re.S)
    out, used = [], 0
    for block in re.split(r"\n\s*\n", s):
        if not block.strip() or re.fullmatch(r"[\s|:-]+", block):
            continue
        lines = block.splitlines()
        items = [ln for ln in lines if ln.strip()]
        listed = len(items) > 1 and all(re.match(r"\s*([-*+]|\d+[.)])\s+", ln) or ln.startswith("  ") for ln in items)
        for part in (items if listed else [block]):
            t = clean_text(part)
            if re.match(r"\s*([-*+]|\d+[.)])\s+", part) and t:
                t = "\u2022 " + t
            if not t or set(t) <= set("|-: "):
                continue
            if used + len(t) > limit:
                t = t[:max(0, limit - used)].rstrip()
                if t:
                    out.append(t + " \u2026")
                return out
            out.append(t)
            used += len(t)
    return out


def clean_text(s: str, *, first_paragraph: bool = False) -> str:
    """Plain words for the e-ink screen: no IDE context blocks or other tags the VS Code extension adds to prompts, no markdown
    syntax (**, `, #, list markers, [text](link), tables, code fences), one line. `first_paragraph`: only the first real paragraph
    (Claude's closing message can be pages long)."""
    s = _DROP_BLOCKS.sub(" ", str(s or ""))
    s = _TAGS.sub(" ", s)
    s = re.sub(r"```.*?(```|$)", " ", s, flags=re.S)                 # code blocks say nothing at a glance
    if first_paragraph:
        paras = [p for p in re.split(r"\n\s*\n", s) if p.strip() and not re.fullmatch(r"[\s|:-]+", p)]
        s = paras[0] if paras else s
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)                       # [text](link) -> text
    s = re.sub(r"^\s{0,3}(#{1,6}\s+|[-*+]\s+|\d+[.)]\s+|>\s?)", "", s, flags=re.M)
    s = re.sub(r"(\*\*|__|\*|`|~~)", "", s)
    s = s.replace("|", " ")
    return " ".join(s.split())


_CATALOG: dict = {"mtime": None, "windows": {}}


def context_window(model: str, used: int | None = None) -> int:
    """The model's input window: from Claude Code's own model catalog (~/.claude/cache/model-catalog), else 1M for a "[1m]" model or a
    context already past 200k, else 200k."""
    base = (model or "").replace("[1m]", "")
    try:
        files = sorted((Path.home() / ".claude" / "cache" / "model-catalog").glob("*.json"))
        stamp = tuple((f.name, f.stat().st_mtime) for f in files)
        if stamp != _CATALOG["mtime"]:
            windows = {}
            for f in files:
                cat = json.loads(f.read_text(encoding="utf-8"))
                for m in ((cat.get("catalog") or {}).get("config") or {}).get("models", []):
                    n = (m.get("runtime") or {}).get("max_input_tokens")
                    if isinstance(n, int) and m.get("id"):
                        windows[m["id"]] = n
            _CATALOG.update(mtime=stamp, windows=windows)
    except (OSError, ValueError, AttributeError):
        pass
    if base in _CATALOG["windows"]:
        return _CATALOG["windows"][base]
    if "[1m]" in (model or "") or (used or 0) > 200_000:
        return 1_000_000
    return 200_000


def pretty_model(m: str) -> str:
    """'claude-opus-5-5' -> 'Opus 5.5'; anything unexpected is shown as given (short)."""
    m = (m or "").strip()
    g = re.match(r"(?:claude-)?(opus|sonnet|haiku|fable)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?(\[1m\])?$", m, re.I)
    if g:
        return f"{g.group(1).title()} {g.group(2)}" + (f".{g.group(3)}" if g.group(3) else "")
    return m[:24]


class _Transcript:
    """Token totals of one transcript, read incrementally. Streamed messages repeat their usage per content block: deduplicated by id."""

    def __init__(self, path: str):
        self.path, self.pos, self.usage, self.model, self.last = path, 0, {}, "", None

    def update(self) -> None:
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return
        if size < self.pos:
            self.pos, self.usage = 0, {}
        if self.pos == 0 and size > TRANSCRIPT_CAP:
            self.pos = size - TRANSCRIPT_CAP
        if size == self.pos:
            return
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                chunk = f.read(size - self.pos)
        except OSError:
            return
        end = chunk.rfind(b"\n")
        if end < 0:
            return
        self.pos += end + 1
        for line in chunk[: end].split(b"\n"):
            if b'"usage"' not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            msg = rec.get("message") if isinstance(rec, dict) else None
            if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict) or rec.get("isSidechain"):
                continue
            u = msg["usage"]
            vals = tuple(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))
            self.usage[msg.get("id") or len(self.usage)] = vals
            self.last = vals
            if msg.get("model") and not str(msg["model"]).startswith("<"):
                self.model = str(msg["model"])

    def totals(self) -> tuple[int, int, int | None]:
        """(new tokens: input + cache writes + output, output tokens, the latest message's context size)."""
        tot = sum(v[0] + v[1] + v[3] for v in self.usage.values())   # new input + output; cached re-reads of the conversation are not counted
        out = sum(v[3] for v in self.usage.values())
        ctx = sum(self.last[:3]) if self.last else None
        return tot, out, ctx


class ClaudeState:
    def __init__(self, directory: Path | str | None = None):
        self.dir = Path(directory or os.environ.get("INKDOCK_CLAUDE_DIR") or ROOT / ".cache" / "claude")
        self.lock = threading.Lock()
        self._snap: Snapshot | None = None
        self._snap_at = 0.0
        self._transcripts: dict[str, _Transcript] = {}
        self._answered: tuple | None = None   # (behavior, Request, when)
        self._decided: set = set()            # requests answered from the Kindle (their files go when the hook reads the answer)
        self.chosen: tuple | None = None      # (sid, when) the session picked on the Kindle (Other sessions row)
        self.shown_rows: dict = {}            # landscape -> other_rows() of the picture last sent
        self.shown_rid: dict = {}             # (landscape, flip) -> rid the Kindle was last sent

    # -- reading --------------------------------------------------------------------------------------------------------
    def _json(self, p: Path) -> dict:
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _alive(pid) -> bool:
        """Is the hook process that asked still waiting? (Not os.kill(pid, 0): on Windows that TERMINATES the process.)"""
        try:
            pid = int(pid)
        except (ValueError, TypeError):
            return False
        if pid <= 0:
            return False
        import psutil
        return psutil.pid_exists(pid)

    def _requests(self) -> list:
        out = []
        d = self.dir / "pending"
        if not d.is_dir():
            return out
        for f in d.glob("*.json"):
            p = self._json(f)
            if p.get("rid") in self._decided:
                continue
            if not p.get("rid") or not self._alive(p.get("pid")):
                try:
                    f.unlink()   # the hook that asked is gone: Claude answered it some other way
                except OSError:
                    pass
                continue
            out.append(Request(str(p["rid"]), str(p.get("sid", "")), str(p.get("tool", "")), str(p.get("title", "Allow this?")),
                               str(p.get("body", "")), str(p.get("why", "")), bool(p.get("mono", True)), bool(p.get("buttons", True)),
                               float(p.get("ts", 0) or 0)))
        return sorted(out, key=lambda r: r.ts)

    def _session(self, d: dict) -> Session:
        s = Session(sid=str(d.get("sid", "")), project=str(d.get("project", "")), host=str(d.get("host", "")), app=str(d.get("app", "")),
                    state=str(d.get("state", "idle")), last=float(d.get("last", 0) or 0), started=float(d.get("started", 0) or 0),
                    prompt=clean_text(d.get("prompt", ""))[:1200], message=clean_text(d.get("message", ""), first_paragraph=True)[:600], reply=clean_paragraphs(d.get("message", "")),
                    todos=[t for t in d.get("todos", []) if isinstance(t, dict)], step_since=float(d.get("step_since", 0) or 0),
                    tools=int(d.get("tools", 0) or 0), model=str(d.get("model", "")),
                    tests=d.get("tests") if isinstance(d.get("tests"), dict) else None,
                    prompt_at=float(d.get("prompt_at", 0) or 0), stopped_at=float(d.get("stopped_at", 0) or 0),
                    task_tools=int(d.get("task_tools", 0) or 0),
                    task_files={k: v for k, v in (d.get("task_files") or {}).items() if isinstance(v, list) and len(v) == 2})
        tp = d.get("transcript")
        if tp:
            tr = self._transcripts.get(tp)
            if tr is None:
                tr = self._transcripts[tp] = _Transcript(tp)
            tr.update()
            s.tokens, s.out_tokens, ctx = tr.totals()
            s.model = tr.model or s.model
            status = self._json(self.dir / "status" / f"{s.sid}.json")
            cw = status.get("context_window") if isinstance(status.get("context_window"), dict) else {}
            window = cw.get("context_window_size") if isinstance(cw.get("context_window_size"), int) else context_window(s.model, ctx)
            if isinstance(cw.get("used_percentage"), (int, float)):
                s.context_pct = float(cw["used_percentage"])
                s.context_left = int(window * (100 - s.context_pct) / 100)
            elif ctx is not None:
                s.context_pct = min(100.0, 100.0 * ctx / window)
                s.context_left = max(0, window - ctx)
            rl = status.get("rate_limits") if isinstance(status.get("rate_limits"), dict) else {}
            lim = {}
            for k in ("five_hour", "seven_day"):
                w = rl.get(k)
                if isinstance(w, dict) and isinstance(w.get("used_percentage"), (int, float)):
                    lim[k] = (float(w["used_percentage"]), w.get("resets_at") if isinstance(w.get("resets_at"), (int, float)) else None)
            s.limits = lim or None
            if not s.model and isinstance(status.get("model"), dict):
                s.model = str(status["model"].get("id", ""))
        return s

    def snapshot(self) -> Snapshot:
        with self.lock:
            now = time.monotonic()
            if self._snap is not None and now - self._snap_at < SNAPSHOT_EVERY:
                return self._snap
            sessions = []
            sd = self.dir / "sessions"
            if sd.is_dir():
                for f in sd.glob("*.json"):
                    d = self._json(f)
                    if d and time.time() - float(d.get("last", 0) or 0) < OTHERS_SECONDS:
                        sessions.append(d)
            pending = self._requests()
            by_id = {}
            for d in sorted(sessions, key=lambda d: -float(d.get("last", 0) or 0)):
                by_id[str(d.get("sid"))] = d
            focus_id = pending[0].sid if pending and pending[0].sid in by_id else (next(iter(by_id)) if by_id else None)
            if self.chosen:
                sid, at = self.chosen
                if (sid not in by_id or time.time() - at > CHOSEN_SECONDS
                        or any(r.ts > at and r.sid != sid for r in pending)):   # a NEW request elsewhere still takes over
                    self.chosen = None
                else:
                    focus_id = sid
            focus = self._session(by_id[focus_id]) if focus_id else None
            others = [self._session_light(d) for k, d in by_id.items() if k != focus_id][:4]
            if focus is not None:
                pending = [r for r in pending if r.sid == focus.sid] + [r for r in pending if r.sid != focus.sid]
            answered = self._answered if self._answered and time.time() - self._answered[2] < ANSWER_SHOWN else None
            if answered and pending:
                answered = None   # a new request replaces the confirmation at once
            self._snap, self._snap_at = Snapshot(focus, others, pending, answered), now
            return self._snap

    def _session_light(self, d: dict) -> Session:
        return Session(sid=str(d.get("sid", "")), project=str(d.get("project", "")), host=str(d.get("host", "")), app=str(d.get("app", "")),
                       state=str(d.get("state", "idle")), last=float(d.get("last", 0) or 0), started=float(d.get("started", 0) or 0))

    def choose(self, sid: str) -> bool:
        """Show session `sid` (a tap on its Other sessions row) for CHOSEN_SECONDS, or until a new request arrives elsewhere."""
        with self.lock:
            if not re.fullmatch(r"[\w.-]{1,80}", sid or ""):
                return False
            self.chosen = (sid, time.time())
            self._snap = None
            return True

    # -- answering --------------------------------------------------------------------------------------------------------
    def decide(self, rid: str, behavior: str) -> bool:
        """The Kindle's answer to request `rid`. False if it is no longer waiting (answered elsewhere: the tap is ignored)."""
        if behavior not in ("allow", "deny") or not re.fullmatch(r"[0-9a-f]{16}", rid or ""):
            return False
        with self.lock:
            req = next((r for r in self._requests() if r.rid == rid), None)
            if req is None or not req.buttons:
                return False
            path = self.dir / "decisions" / f"{rid}.json"
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"behavior": behavior, "at": time.time(), "via": "kindle"}, f)
            os.replace(tmp, path)
            self._answered = (behavior, req, time.time())
            self._decided = {r for r in self._decided if (self.dir / "pending" / f"{r}.json").exists()} | {rid}
            self._snap = None
            return True

    # -- what decides a repaint -------------------------------------------------------------------------------------------
    def display_key(self, snap: Snapshot | None = None) -> str:
        """Changes only when the Claude view would look different (minute resolution for the clock-like numbers)."""
        s = snap or self.snapshot()
        f = s.focus
        bits = [int(time.time() // 60)]
        if f is not None:
            bits += [f.sid, f.project, f.shown_state, f.prompt[:80], f.message[:80], len(f.message), [(t.get("text"), t.get("status")) for t in f.todos],
                     bool(f.tests and f.tests.get("ok")), f.model]
        bits += [r.rid for r in s.pending]
        bits += [(o.sid, o.shown_state) for o in s.others]
        bits.append(s.answered[0] + s.answered[1].rid if s.answered else "")
        return hashlib.sha1(json.dumps(bits, default=str).encode()).hexdigest()[:12]

    def takeover_key(self, snap: Snapshot | None = None, auto: bool = False) -> str:
        """For a Kindle showing another view: changes when the Claude view must take over (a request) or, on Auto, when a session starts/ends."""
        s = snap or self.snapshot()
        bits = [r.rid for r in s.pending] + ([s.active] if auto else [])
        return hashlib.sha1(json.dumps(bits).encode()).hexdigest()[:12]
