"""The Claude view: what Claude Code is doing on this computer, with Allow / Deny for its permission requests.

Layout (reworked so long text fits): header (project · host · app · model, clock, status
pill); the current plan step with a segmented progress bar; tiles Memory / Working for / Other sessions (double width); then the bottom
area: Plan usage (or This task) while Claude works, or the reading panel when there is something to read (Claude's whole reply, or
the whole request, titled with its question, with the DENY / ALLOW bar under it). Built for a screen that is always a few seconds
behind: nothing on it changes every second.

The DENY / ALLOW buttons are the view's tap zone (`zone()`); the host maps a tap to a button with `button_at()`.
"""
from __future__ import annotations

import sys
import time
from datetime import datetime
from functools import lru_cache

import psutil
from PIL import Image, ImageFont

from .canvas import BLACK, DARK, LIGHT, MID, PALE, WHITE, brackets, dotted_rrect, fit, font, hbar, new_canvas, tw
from .modes import GAP, M, Ctx, fmt_time

PAD = 24     # inside every panel
SOFT = 102   # the lightest text on this view (was MID, 136: too faint on the panel)
SEP = 16     # either side of a separator dot
HEAD_Y = 54
STRIP_TOP = {True: 110, False: 140}     # landscape / portrait (portrait has a two-line header)
BAR_H = {True: 128, False: 140}         # the DENY / ALLOW bar at the bottom, under the request it answers
BTN_W = 240
_MONO = ("/System/Library/Fonts/Menlo.ttc", "C:/Windows/Fonts/consola.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
         "/usr/share/fonts/TTF/DejaVuSansMono.ttf")


@lru_cache(maxsize=32)
def mono(size: int):
    for p in _MONO:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return font(size)


_SUBST = {"→": "->", "←": "<-", "⇒": "=>", "✓": "ok", "✔": "ok", "✗": "x", "✘": "x", "≥": ">=", "≤": "<=", "≠": "!=", "…": "...",
          "•": "·", "▸": ">", "►": ">", "“": '"', "”": '"', "‘": "'", "’": "'"}


@lru_cache(maxsize=4096)
def _has_glyph(path: str, size: int, ch: str) -> bool:
    f = ImageFont.truetype(path, size) if path else font(size)
    if ch.isspace():
        return True
    blank = f.getmask("\U0010fffd").tobytes()
    return f.getmask(ch).tobytes() != blank


def safe(text: str, f) -> str:
    """Characters the font cannot draw (arrows, emoji, check marks: they come out as empty boxes) become ASCII or disappear."""
    path = getattr(f, "path", "") or ""
    size = getattr(f, "size", 28)
    out = []
    for ch in str(text):
        if ord(ch) < 128:
            out.append(ch)
            continue
        try:
            ok = _has_glyph(path, size, ch)
        except Exception:
            ok = False
        out.append(ch if ok else _SUBST.get(ch, ""))
    return "".join(out)


# ---- geometry shared by the renderer and the tap mapping ----------------------------------------------------------------
def _bar_box(landscape: bool) -> tuple[int, int, int, int]:
    W, H = (1448, 1072) if landscape else (1072, 1448)
    return M, H - M - BAR_H[landscape], W - M, H - M


def button_boxes(landscape: bool) -> dict:
    x0, y0, x1, y1 = _bar_box(landscape)
    p = 16
    if landscape:
        return {"deny": (x1 - 2 * BTN_W - GAP - p, y0 + p, x1 - BTN_W - GAP - p, y1 - p),
                "allow": (x1 - BTN_W - p, y0 + p, x1 - p, y1 - p)}
    bw = (x1 - x0 - 2 * p - GAP) // 2
    return {"deny": (x0 + p, y0 + p, x0 + p + bw, y1 - p),
            "allow": (x1 - p - bw, y0 + p, x1 - p, y1 - p)}


def provider_boxes(landscape: bool, answered: bool = False) -> dict[str, tuple[int, int, int, int]]:
    W = 1448 if landscape else 1072
    y = STRIP_TOP[landscape] + (144 if answered else 2)
    width, gap, height = 230, 14, 46
    x = (W - (width * 2 + gap)) // 2
    return {"claude": (x, y, x + width, y + height),
            "codex": (x + width + gap, y, x + 2 * width + gap, y + height)}


def provider_at(landscape: bool, tx: int, ty: int, answered: bool = False) -> str | None:
    W, H = (1448, 1072) if landscape else (1072, 1448)
    x, y = tx * W / 1000, ty * H / 1000
    return next((name for name, (x0, y0, x1, y1) in provider_boxes(landscape, answered).items()
                 if x0 <= x <= x1 and y0 <= y <= y1), None)


def zone(landscape: bool, snap=None, include_switch: bool = False) -> tuple[int, int, int, int] | None:
    """Where a tap goes to the host instead of changing the view, per-mille of the screen: the DENY / ALLOW buttons while the shown
    session has a request, and the Other sessions rows. A tap in it that hits neither is an ordinary tap after all (the host
    answers "miss"). None: nothing to tap."""
    W, H = (1448, 1072) if landscape else (1072, 1448)
    rects = []
    if include_switch:
        rects += list(provider_boxes(landscape, bool(snap and snap.answered)).values())
    if snap is None or (snap.mine and snap.mine[0].buttons):
        rects += list(button_boxes(landscape).values())
    rects += [box for _, box in other_rows(snap, landscape)] if snap is not None else []
    if not rects:
        return None
    x0 = max(0, min(v[0] for v in rects) - 10)
    y0 = max(0, min(v[1] for v in rects) - 10)
    x1 = min(W, max(v[2] for v in rects) + 10)
    y1 = min(H, max(v[3] for v in rects) + 10)
    return x0 * 1000 // W, y0 * 1000 // H, x1 * 1000 // W, y1 * 1000 // H


def row_at(rows: list, landscape: bool, tx: int, ty: int) -> str | None:
    """The session whose Other sessions row is under a tap at (tx, ty) per-mille, from `rows` = other_rows() of the shown picture."""
    W, H = (1448, 1072) if landscape else (1072, 1448)
    x, y = tx * W / 1000, ty * H / 1000
    for sid, (x0, y0, x1, y1) in rows:
        if x0 <= x <= x1 and y0 <= y <= y1:
            return sid
    return None


def button_at(landscape: bool, tx: int, ty: int) -> str | None:
    """'allow' / 'deny' for a tap at (tx, ty) per-mille, None between or outside the buttons."""
    W, H = (1448, 1072) if landscape else (1072, 1448)
    x, y = tx * W / 1000, ty * H / 1000
    for name, (x0, y0, x1, y1) in button_boxes(landscape).items():
        if x0 - 10 <= x <= x1 + 10 and y0 - 10 <= y <= y1 + 10:
            return name
    return None


# ---- small pieces --------------------------------------------------------------------------------------------------------
def fmt_tokens(n: int | None) -> str:
    if not n:
        return "0"
    if n < 1000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.0f}k"
    return f"{n / 1_000_000:.1f}M"


def _wrap(d, text: str, f, max_w: int, max_lines: int) -> list[str]:
    words, lines, cur = " ".join(safe(text, f).split()).split(" "), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if tw(d, t, f) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    lines = [fit(d, ln, f, max_w) for ln in lines]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = fit(d, lines[-1] + " …", f, max_w)
    return lines


def _wrap_all(d, text: str, f, max_w: int) -> list[str]:
    """Every line of `text` wrapped to max_w; a word too long for one line (a path, a URL) is broken across lines."""
    lines, cur = [], ""
    for w in safe(text, f).split():
        while tw(d, w, f) > max_w:   # break the long word where it stops fitting
            cut = max(1, len(w) - 1)
            while cut > 1 and tw(d, (cur + " " if cur else "") + w[:cut], f) > max_w:
                cut -= 1
            if cur and tw(d, cur + " " + w[:cut], f) > max_w:
                lines.append(cur); cur = ""; continue
            lines.append((cur + " " if cur else "") + w[:cut]); cur = ""; w = w[cut:]
        t = (cur + " " + w).strip()
        if tw(d, t, f) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur); cur = w
    if cur:
        lines.append(cur)
    return lines


def _reading(d, box, title, parts) -> None:
    """The reading panel: `parts` = [(text, mono)], each wrapped in full; the font steps down until it all fits, then the end is cut."""
    x0, y0, x1, y1 = box
    dotted_rrect(d, box)
    _title(d, box, title)
    top, bottom, w = y0 + 80, y1 - PAD + 4, x1 - x0 - 2 * PAD
    for size in (30, 28, 26, 24, 22):
        fonts = [(mono(size - 2) if m else font(size)) for _, m in parts]
        pitch, gap = int(size * 1.36), int(size * 0.6)
        wrapped = [_wrap_all(d, t, f, w) for (t, _), f in zip(parts, fonts)]
        need = sum(len(ls) for ls in wrapped) * pitch + gap * (len(parts) - 1)
        if top + need <= bottom:
            break
    y, room = top, max(1, (bottom - top) // pitch)
    used = 0
    for i, (ls, f) in enumerate(zip(wrapped, fonts)):
        fill = BLACK if parts[i][1] or i == 0 or not parts[0][1] else DARK
        for ln in ls:
            if used == room - 1 and (ls.index(ln) < len(ls) - 1 or i < len(wrapped) - 1) and used + 1 < sum(len(x) for x in wrapped):
                d.text((x0 + PAD, y), fit(d, ln + " \u2026", f, w), font=f, fill=fill, anchor="lt")
                return
            d.text((x0 + PAD, y), ln, font=f, fill=fill, anchor="lt")
            y += pitch; used += 1
        y += gap


def _reading_parts(snap, f):
    """(panel title, [(text, mono)]) for what there is to read now, or None (Claude is working: nothing to read)."""
    if snap.mine:
        req = snap.mine[0]
        parts = [(req.body, req.mono)] + ([(req.why, False)] if req.why and req.buttons else [])
        more = len(snap.mine) - 1
        return req.title + (f"   (+{more} more)" if more else ""), parts
    if f and f.shown_state == "your_turn" and (f.reply or f.message):
        paras = f.reply or [f.message]
        who = "Codex" if getattr(f, "provider", "") == "codex" else "Claude"
        return (f"{who} asked" if f.message.rstrip().endswith("?") else f"{who}'s reply"), [(p, False) for p in paras]
    return None


def _meta(d, x, y, items, f, fill=DARK, lead_dot=False) -> int:
    """Items separated by identical dots with identical gaps."""
    for i, it in enumerate(items):
        if i or lead_dot:
            x += SEP
            d.ellipse([x, y - 3, x + 6, y + 3], fill=SOFT)
            x += 6 + SEP
        d.text((x, y), it, font=f, fill=fill, anchor="lm")
        x += tw(d, it, f)
    return x


def _pill(d, xr, y, text, filled=True) -> int:
    f = font(30, "bold")
    w = tw(d, text, f) + 64
    box = [xr - w, y, xr, y + 54]
    if filled:
        d.rounded_rectangle(box, radius=27, fill=BLACK)
    else:
        d.rounded_rectangle(box, radius=27, outline=BLACK, width=4)
    c = WHITE if filled else BLACK
    d.ellipse([box[0] + 20, y + 20, box[0] + 34, y + 34], fill=c)
    d.text((box[0] + 44, y + 27), text, font=f, fill=c, anchor="lm")
    return box[0]


def _tag(d, xr, y, text, filled=False) -> int:
    f = font(22, "medium")
    w = tw(d, text, f) + 32
    if filled:
        d.rounded_rectangle([xr - w, y - 19, xr, y + 19], radius=19, fill=BLACK)
    else:
        d.rounded_rectangle([xr - w, y - 19, xr, y + 19], radius=19, outline=BLACK, width=2)
    d.text((xr - w // 2, y), text, font=f, fill=WHITE if filled else BLACK, anchor="mm")
    return xr - w


def _button(d, box, text, filled):
    if filled:
        d.rounded_rectangle(box, radius=20, fill=BLACK)
    else:
        d.rounded_rectangle(box, radius=20, outline=BLACK, width=4, fill=WHITE)
    d.text(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2), text, font=font(34, "bold"), fill=WHITE if filled else BLACK, anchor="mm")


def _title(d, box, text):
    d.text((box[0] + PAD, box[1] + 38), text, font=font(28, "medium"), fill=DARK, anchor="lm")


# ---- state helpers -------------------------------------------------------------------------------------------------------
def _status(snap) -> tuple[str, bool]:
    if snap.mine:
        return "NEEDS YOUR OK", True
    if snap.answered:
        return ("ALLOWED" if snap.answered[0] == "allow" else "DENIED"), False
    f = snap.focus
    if f is None:
        return "NO SESSION", False
    return {"working": ("WORKING", True), "approval": ("WORKING", True), "your_turn": ("YOUR TURN", False),
            "ended": ("ENDED", False)}.get(f.shown_state, ("IDLE", False))


def _step(f) -> tuple[str, str, list]:
    """(label, title, statuses for the bar). Without a plan the task (the last prompt) is the title."""
    todos = f.todos if f else []
    if todos:
        st = [t.get("status", "pending") for t in todos]
        if "in_progress" in st:
            i = st.index("in_progress")
        elif "pending" in st:
            i = st.index("pending")
        else:
            return f"ALL {len(todos)} STEPS DONE", (f.prompt or todos[-1].get("text", "")), st
        return f"STEP {i + 1} OF {len(todos)}", todos[i].get("text", ""), st
    return "TASK", (f.prompt if f and f.prompt else "Waiting for a task"), []


def _since(ctx: Ctx, ts: float) -> str:
    return fmt_time(datetime.fromtimestamp(ts, ctx.now.tzinfo), ctx.h24) if ts else "–"


# ---- sections ------------------------------------------------------------------------------------------------------------
def _header(d, ctx: Ctx, snap, W: int, landscape: bool) -> None:
    f = snap.focus
    provider = "Codex" if f and getattr(f, "provider", "") == "codex" else "Claude"
    name = (f.project if f and f.project else provider)
    meta = [m for m in ((f.host, f.app, pretty(f.model)) if f else ()) if m]
    label, filled = _status(snap)
    clock = fmt_time(ctx.now, ctx.h24)
    if landscape:
        pill_x = W - M - (tw(d, label, font(30, "bold")) + 64)
        right = pill_x - SEP - tw(d, clock, font(28)) - 2 * SEP
        nf = font(44, "bold")
        name = fit(d, name, nf, max(200, right - M - 40 - sum(tw(d, m, font(28)) + 2 * SEP + 6 for m in meta)))
        x = _meta(d, M, HEAD_Y, [name], nf, BLACK)
        if meta:
            _meta(d, x, HEAD_Y, meta, font(28), DARK, lead_dot=True)
        xl = _pill(d, W - M, HEAD_Y - 27, label, filled)
        d.text((xl - SEP, HEAD_Y), clock, font=font(28), fill=SOFT, anchor="rm")
    else:   # portrait: name + pill on the first line, the rest under it
        xl = _pill(d, W - M, 22, label, filled)
        nf = font(44, "bold")
        d.text((M, 49), fit(d, name, nf, xl - M - 30), font=nf, fill=BLACK, anchor="lm")
        x = _meta(d, M, 100, meta, font(28), DARK) if meta else M
        d.text((W - M, 100), clock, font=font(28), fill=SOFT, anchor="rm")


def pretty(model: str) -> str:
    from .claude_state import pretty_model
    return pretty_model(model)


def _strip(d, ctx: Ctx, snap, W: int, landscape: bool) -> int:
    """The short confirmation after a tap (the request itself is in the reading panel). Returns where the body starts."""
    if snap.answered:
        behavior, req, when = snap.answered
        x0, y0, x1 = M, STRIP_TOP[landscape], W - M
        y1 = y0 + 120
        d.rounded_rectangle((x0, y0, x1, y1), radius=22, outline=BLACK, width=4)
        at = fmt_time(datetime.fromtimestamp(when, ctx.now.tzinfo), ctx.h24)
        line = (f"Allowed at {at}  ·  Claude is continuing" if behavior == "allow" else f"Denied at {at}  ·  Claude was told no")
        d.text((x0 + PAD, y0 + 38), line, font=font(30, "bold"), fill=BLACK, anchor="lm")
        bf = mono(24) if req.mono else font(24)
        d.text((x0 + PAD, y0 + 84), fit(d, safe(" ".join(req.body.split()), bf), bf, x1 - x0 - 2 * PAD), font=bf, fill=DARK, anchor="lm")
        return y1 + 24
    return STRIP_TOP[landscape] if landscape else 150


def _action_bar(d, ctx: Ctx, snap, landscape: bool) -> None:
    """DENY / ALLOW under the request they answer (or, for a request without buttons, where to answer it)."""
    req = snap.mine[0]
    box = x0, y0, x1, y1 = _bar_box(landscape)
    d.rounded_rectangle(box, radius=22, outline=BLACK, width=4)
    more = len(snap.mine) - 1
    asked = "Asked " + fmt_time(datetime.fromtimestamp(req.ts, ctx.now.tzinfo), ctx.h24) if req.ts else ""
    if not req.buttons:
        d.text((x0 + PAD, (y0 + y1) // 2), fit(d, req.why or "Answer it on the computer", font(30, "bold"), x1 - x0 - 2 * PAD),
               font=font(30, "bold"), fill=BLACK, anchor="lm")
        return
    b = button_boxes(landscape)
    _button(d, b["deny"], "DENY", False)
    _button(d, b["allow"], "ALLOW", True)
    if landscape:
        tx1 = b["deny"][0] - GAP
        d.text((x0 + PAD, y0 + 46), fit(d, "Your answer", font(30, "bold"), tx1 - x0 - PAD), font=font(30, "bold"), fill=BLACK, anchor="lm")
        sub = "  ·  ".join(t for t in (asked, f"{more} more waiting" if more else "") if t)
        if sub:
            d.text((x0 + PAD, y0 + 88), fit(d, sub, font(24), tx1 - x0 - PAD), font=font(24), fill=DARK, anchor="lm")


def _steps_bar(d, x0, x1, y, statuses):
    n = len(statuses)
    if not n:
        return
    gap = 12 if n <= 12 else 6
    seg = (x1 - x0 - (n - 1) * gap) / n
    for i, st in enumerate(statuses):
        box = [int(x0 + i * (seg + gap)), y, int(x0 + i * (seg + gap) + seg), y + 30]
        if st == "completed":
            d.rounded_rectangle(box, radius=10, fill=BLACK)
        elif st == "in_progress":
            d.rounded_rectangle(box, radius=10, outline=BLACK, width=4)
        else:
            d.rounded_rectangle(box, radius=10, outline=LIGHT, width=3)


def _tile(d, box, title, value, unit="", sub="", corners=False):
    x0, y0, x1, y1 = box
    dotted_rrect(d, box)
    _title(d, box, title)
    vf, uf = font(96 if y1 - y0 > 200 else 80, "light"), font(30)
    cx, cy = (x0 + x1) // 2, (y0 + 76 + y1 - (52 if sub else PAD)) // 2
    if corners:   # the same corner brackets and value size as Working for, so the two tiles match
        inner = (x0 + PAD + 6, y0 + 70, x1 - PAD - 6, y1 - 56)
        brackets(d, inner, size=12, width=3)
        vf, cy = font(92 if y1 - y0 > 200 else 76, "light"), (inner[1] + inner[3]) // 2
    total = tw(d, value, vf) + (tw(d, unit, uf) + 8 if unit else 0)
    d.text((cx - total // 2, cy), value, font=vf, fill=BLACK, anchor="lm")
    if unit:
        d.text((cx - total // 2 + tw(d, value, vf) + 8, cy + 26), unit, font=uf, fill=DARK, anchor="lm")
    if sub:
        d.text((cx, y1 - 30), fit(d, sub, font(24), x1 - x0 - 2 * PAD), font=font(24), fill=DARK, anchor="mm")


def _memory(d, box):
    x0, y0, x1, y1 = box
    dotted_rrect(d, box)
    _title(d, box, "Memory")
    try:
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        rows = (("RAM", vm.percent / 100, f"{vm.percent:.0f}%"),
                ("Swap", (sw.percent / 100) if sw.total else 0.0, _bytes(sw.used)))
    except Exception:
        rows = (("RAM", 0.0, "–"), ("Swap", 0.0, "–"))
    pitch = (y1 - y0 - 76 - PAD) // 2
    roomy = pitch >= 66
    y = y0 + 76 + (18 if roomy else 12)
    for name, frac, val in rows:
        ty = y + (6 if roomy else 0)   # the label sits close to its bar (it read as floating halfway to the bar above)
        d.text((x0 + PAD, ty), name, font=font(26 if roomy else 24, "medium"), fill=DARK, anchor="lm")
        d.text((x1 - PAD, ty), val, font=font(26 if roomy else 24, "medium"), fill=BLACK, anchor="rm")
        hbar(d, x0 + PAD, y + (24 if roomy else 18), x1 - x0 - 2 * PAD, 26 if roomy else 20, frac)
        y += pitch


def _bytes(n: int) -> str:
    if n >= 1 << 30:
        return f"{n / (1 << 30):.1f} GB"
    return f"{n / (1 << 20):.0f} MB"


def _working_for(d, ctx: Ctx, box, f):
    """How long the CURRENT task has run (from the last prompt); once Claude has finished, how long it took."""
    x0, y0, x1, y1 = box
    dotted_rrect(d, box)
    start = (f.prompt_at or f.started) if f else 0
    done = bool(f and f.stopped_at and f.stopped_at >= start and f.shown_state != "working")
    _title(d, box, "Task took" if done else "Working for")
    end = f.stopped_at if done else time.time()
    mins = int(max(0, end - start) // 60) if start else 0
    value, unit = (str(mins), "min") if mins < 120 else (f"{mins / 60:.1f}", "h")
    inner = (x0 + PAD + 6, y0 + 70, x1 - PAD - 6, y1 - 56)
    brackets(d, inner, size=12, width=3)
    vf, uf = font(92 if y1 - y0 > 200 else 76, "light"), font(30)
    total = tw(d, value, vf) + tw(d, unit, uf) + 8
    cx, cy = (x0 + x1) // 2, (inner[1] + inner[3]) // 2
    d.text((cx - total // 2, cy), value, font=vf, fill=BLACK, anchor="lm")
    d.text((cx - total // 2 + tw(d, value, vf) + 8, cy + 24), unit, font=uf, fill=DARK, anchor="lm")
    n = f.task_tools if f and f.prompt_at else (f.tools if f else 0)
    sub = f"started {_since(ctx, start)}  ·  {n} action{'s' if n != 1 else ''}" if f else ""
    if f and tw(d, sub, font(22)) > x1 - x0 - 2 * PAD:
        sub = f"since {_since(ctx, start)} · {n} actions"
    d.text((cx, y1 - 28), fit(d, sub, font(22), x1 - x0 - 2 * PAD), font=font(22), fill=DARK, anchor="mm")


def _plan_usage(d, ctx: Ctx, box, f):
    x0, y0, x1, y1 = box
    dotted_rrect(d, box)
    lim = f.limits if f else None
    if not lim:   # plan usage is only reported where Claude Code runs its status line (the terminal): show this task instead
        _this_task(d, ctx, box, f)
        return
    _title(d, box, "Plan usage")
    room = y1 - y0 - 76 - 22
    note = room >= 2 * 80 + 50
    pitch = 96 if note else 76
    y = y0 + 76 + 22
    for key, name in (("five_hour", "5-hour"), ("seven_day", "Weekly")):
        if key not in lim:
            continue
        pct, resets = lim[key]
        when = ""
        if resets:
            dt = datetime.fromtimestamp(resets, ctx.now.tzinfo)
            when = "resets " + (fmt_time(dt, ctx.h24) if key == "five_hour" or dt.date() == ctx.now.date() else dt.strftime("%a ") + fmt_time(dt, ctx.h24))
        d.text((x0 + PAD, y), name, font=font(28, "medium"), fill=BLACK, anchor="lm")
        d.text((x1 - PAD, y), f"{pct:.0f}% used" + (f"  ·  {when}" if when else ""), font=font(24), fill=DARK, anchor="rm")
        hbar(d, x0 + PAD, y + 26, x1 - x0 - 2 * PAD, 26, pct / 100)
        y += pitch
    if note and "five_hour" in lim and f and f.started:
        pct, resets = lim["five_hour"]
        hours = max(0.05, (time.time() - max(f.started, (resets or 0) - 5 * 3600)) / 3600)
        rate = pct / hours
        if rate > 0 and pct < 100 and resets:
            out = time.time() + (100 - pct) / rate * 3600
            if out < resets:
                d.text((x0 + PAD, y1 - PAD), "At this pace the 5-hour limit runs out around "
                       + fmt_time(datetime.fromtimestamp(out, ctx.now.tzinfo), ctx.h24), font=font(22), fill=DARK, anchor="ls")


def _this_task(d, ctx: Ctx, box, f):
    """The files Claude changed for the current task (lines added / removed) and the last test run."""
    x0, y0, x1, y1 = box
    _title(d, box, "This task")
    if getattr(f, "provider", "") == "codex":
        actions = f.task_tools if f and f.prompt_at else (f.tools if f else 0)
        d.text((x0 + PAD, y0 + 112), f"Codex recorded {actions} actions in this task.",
               font=font(28), fill=BLACK, anchor="lt")
        d.text((x0 + PAD, y0 + 160), "File changes are not available here.",
               font=font(24), fill=SOFT, anchor="lt")
        return
    files = sorted((f.task_files if f else {}).items(), key=lambda kv: -(kv[1][0] + kv[1][1]))
    add = sum(v[0] for _, v in files)
    rem = sum(v[1] for _, v in files)
    if files:
        d.text((x1 - PAD, y0 + 38), f"+{add}  −{rem}", font=font(28, "medium"), fill=BLACK, anchor="rm")
    y = y0 + 92
    room = max(1, (y1 - PAD - 40 - y) // 42 + 1)
    if not files:
        d.text((x0 + PAD, y), "No files changed yet", font=font(28), fill=SOFT, anchor="lm")
    shown = files if len(files) <= room else files[: room - 1]
    for path, (a, r) in shown:
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        d.text((x0 + PAD, y), fit(d, name, mono(26), x1 - x0 - 2 * PAD - 140), font=mono(26), fill=BLACK, anchor="lm")
        d.text((x1 - PAD, y), f"+{a}" + (f" −{r}" if r else ""), font=font(24), fill=DARK, anchor="rm")
        y += 42
    if len(shown) < len(files):
        more = len(files) - len(shown)
        d.text((x0 + PAD, y), f"+{more} more file{'s' if more > 1 else ''}", font=font(24), fill=SOFT, anchor="lm")
    t = f.tests if f else None
    if t and (not f.prompt_at or float(t.get("at", 0)) >= f.prompt_at):
        msg = ("Tests passed" if t.get("ok") else "Tests failed")
        try:
            msg += " at " + _since(ctx, float(t.get("at", 0)))
        except (TypeError, ValueError, OSError):
            pass
        d.text((x0 + PAD, y1 - PAD), msg, font=font(24, "medium"), fill=BLACK, anchor="ls")


def _others(d, box, snap):
    """Other sessions, as a tile: project and state, as many as fit."""
    x0, y0, x1, y1 = box
    dotted_rrect(d, box)
    _title(d, box, "Other sessions")
    if not snap.others:
        d.text((x0 + PAD, y0 + 98), "None", font=font(28), fill=SOFT, anchor="lm")
        return
    y, nf = y0 + 98, font(28, "medium")
    for k, o in enumerate(snap.others):
        if y > y1 - 34:
            left = len(snap.others) - k
            d.text((x0 + PAD, y1 - 26), f"+{left} more", font=font(22), fill=SOFT, anchor="lm")
            break
        st = o.shown_state
        if st in ("your_turn", "approval"):
            xr = _tag(d, x1 - PAD, y, "waiting", filled=True)
        else:
            word = {"working": "working", "ended": "ended"}.get(st, "idle")
            d.text((x1 - PAD, y), word, font=font(24), fill=DARK, anchor="rm")
            xr = x1 - PAD - tw(d, word, font(24))
        d.text((x0 + PAD, y), fit(d, o.project or "?", nf, xr - x0 - PAD - 14), font=nf, fill=BLACK, anchor="lm")
        y += 54


# ---- the view ------------------------------------------------------------------------------------------------------------
def _layout(d, snap, landscape: bool, task_switch: bool | None = None) -> dict:
    """Where everything above the bottom area goes. Shared by the renderer and the tap mapping (other_rows), so a tap is
    always matched against the picture's own geometry."""
    W, H = (1448, 1072) if landscape else (1072, 1448)
    f = snap.focus
    top = (STRIP_TOP[landscape] + 144) if snap.answered else (STRIP_TOP[landscape] if landscape else 150)
    if (task_switch if task_switch is not None else getattr(snap, "task_switch", False)):
        top += 58
    mine = snap.mine
    compact = bool(mine or snap.answered)
    label, title, statuses = _step(f)
    reading = _reading_parts(snap, f)
    if f and f.shown_state == "your_turn" and f.message:
        # the reading panel holds the whole reply: the headline names the task it was working on instead
        who = "CODEX" if getattr(f, "provider", "") == "codex" else "CLAUDE"
        label = f"{who} ASKED" if f.message.rstrip().endswith("?") else f"{who} FINISHED"
        compact = compact or bool(reading)
    big = font(54 if landscape else 48, "medium") if not compact else font(38, "medium")
    lines = _wrap(d, title, big, W - 2 * M, 2 if compact or landscape else 3)
    y = top + 44 + len(lines) * int(big.size * 1.24)
    t0 = y + 14 + (30 if statuses else 0) + 36
    if landscape:
        th = 240 if not compact else 236
        cw = (W - 2 * M - 3 * GAP) // 4
        bx = [M + i * (cw + GAP) for i in range(4)]
        boxes = [(bx[0], t0, bx[0] + cw, t0 + th), (bx[1], t0, bx[1] + cw, t0 + th), (bx[2], t0, W - M, t0 + th)]
        b0 = t0 + th + GAP
    else:
        th = 230 if not compact else 220
        cw = (W - 2 * M - GAP) // 2
        boxes = [(M, t0, M + cw, t0 + th), (M + cw + GAP, t0, W - M, t0 + th), (M, t0 + th + GAP, W - M, t0 + 2 * th + GAP)]
        b0 = t0 + 2 * th + 2 * GAP
    return dict(W=W, H=H, top=top, label=label, title=title, statuses=statuses, reading=reading, big=big, lines=lines,
                y=y, boxes=boxes, b0=b0)


_MEASURE = None


def other_rows(snap, landscape: bool) -> list:
    """[(sid, (x0, y0, x1, y1))] of the Other sessions rows on the picture for `snap`: tapping one shows that session."""
    global _MEASURE
    if snap is None or (snap.focus is None and not snap.pending) or not snap.others:
        return []
    if _MEASURE is None:
        _MEASURE = new_canvas(8, 8)[1]
    x0, y0, x1, y1 = _layout(_MEASURE, snap, landscape)["boxes"][2]
    rows, y = [], y0 + 98
    for o in snap.others:
        if y > y1 - 34:
            break
        rows.append((o.sid, (x0, y - 27, x1, y + 27)))
        y += 54
    return rows


def claude(ctx: Ctx) -> Image.Image:
    W, H = ctx.size
    landscape = W > H
    img, d = new_canvas(W, H)
    snap = ctx.claude
    if snap is None or (snap.focus is None and not snap.pending):
        d.text((W // 2, H // 2 - 20), "No active coding task", font=font(44, "light"), fill=SOFT, anchor="mm")
        d.text((W // 2, H // 2 + 36), "This view appears while Claude or Codex is active", font=font(26), fill=MID, anchor="mm")
        return img
    f = snap.focus
    if ctx.task_switch:
        _provider_switch(d, landscape, ctx.task_provider, bool(snap.answered))
    _header(d, ctx, snap, W, landscape)
    _strip(d, ctx, snap, W, landscape)
    L = _layout(d, snap, landscape, ctx.task_switch)
    top, reading, boxes, b0 = L["top"], L["reading"], L["boxes"], L["b0"]
    d.text((M, top + 14), L["label"], font=font(26, "medium"), fill=DARK, anchor="lm")
    if f and f.tests and (not f.prompt_at or float(f.tests.get("at", 0) or 0) >= f.prompt_at):
        _tag(d, W - M, top + 14, "tests passed" if f.tests.get("ok") else "tests failed", filled=not f.tests.get("ok"))
    y = top + 44
    for ln in L["lines"]:
        d.text((M, y), ln, font=L["big"], fill=BLACK, anchor="lt")
        y += int(L["big"].size * 1.24)
    _steps_bar(d, M, W - M, y + 14, L["statuses"])
    _memory(d, boxes[0])
    _working_for(d, ctx, boxes[1], f)
    _others(d, boxes[2], snap)
    mine = snap.mine
    if reading:
        end = (_bar_box(landscape)[1] - GAP) if mine else H - M
        _reading(d, (M, b0, W - M, end), *reading)
        if mine:
            _action_bar(d, ctx, snap, landscape)
    else:
        _plan_usage(d, ctx, (M, b0, W - M, H - M), f)
    return img


def _provider_switch(d, landscape: bool, selected: str, answered: bool) -> None:
    for name, box in provider_boxes(landscape, answered).items():
        _button(d, box, name.upper(), name == selected)
