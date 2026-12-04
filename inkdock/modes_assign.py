"""Assignments view (Canvas due dates), landscape and portrait.

Upcoming items grouped by day (Today, Tomorrow, then weekday names, then dates), soonest first. Landscape flows the list into two
columns, portrait into one. Items due within 3 hours get an inverted time chip; items that were due a few hours ago stay on the list
greyed out. The feed carries no "submitted" flag, so nothing is ever called overdue or missing.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from PIL import Image

from . import assignments as src
from .assignments import Assignment
from .canvas import BLACK, DARK, LIGHT, MID, WHITE, brackets, fit, font, new_canvas, RULE
from .modes import Ctx, M, fmt_time
from .modes_common import footer, section

ROW = 66          # one assignment: time chip + title, then course and countdown
HDR = 44          # a day heading
MORE = 44         # the "+ N more" line
SOON = timedelta(hours=3)


def day_label(day: date, today: date) -> str:
    if day == today:
        return "TODAY"
    if day == today + timedelta(days=1):
        return "TOMORROW"
    if day == today - timedelta(days=1):
        return "YESTERDAY"
    if today < day < today + timedelta(days=7):
        return f"{day.strftime('%A').upper()}  ·  {day.strftime('%b').upper()} {day.day}"
    return f"{day.strftime('%a').upper()}  ·  {day.strftime('%b').upper()} {day.day}"


def countdown(due: datetime, now: datetime) -> str:
    """'in 3 h 20 min', '45 min ago', '' when it is days away (the day heading says that)."""
    secs = int((due - now).total_seconds())
    mins = abs(secs) // 60
    if mins >= 24 * 60:
        return ""
    text = f"{mins} min" if mins < 60 else (f"{mins // 60} h" + (f" {mins % 60} min" if mins % 60 and mins < 600 else ""))
    return f"in {text}" if secs >= 0 else f"{text} ago"


def build_rows(items: list[Assignment], today: date) -> list[tuple[str, object]]:
    """[('hdr', label), ('item', Assignment), ...] with a heading whenever the due date changes."""
    rows: list[tuple[str, object]] = []
    last = None
    for a in items:
        if a.due.date() != last:
            last = a.due.date()
            rows.append(("hdr", day_label(last, today)))
        rows.append(("item", a))
    return rows


def layout(rows, cols: int, top: int, bottom: int, reserve: int = 0):
    """Flow rows into `cols` columns. Returns ([(col, y, row)], hidden item count). A heading never ends a column on its own.
    `reserve` pixels are kept free at the bottom of the last column for the '+ N more' line."""
    placed, ci, y = [], 0, top
    for i, row in enumerate(rows):
        need = HDR + ROW if row[0] == "hdr" else ROW
        limit = bottom - (reserve if ci == cols - 1 else 0)
        if y + need > limit:
            if ci + 1 >= cols:
                return placed, sum(1 for r in rows[i:] if r[0] == "item")
            ci, y = ci + 1, top
        placed.append((ci, y, row))
        y += HDR if row[0] == "hdr" else ROW
    return placed, 0


def _draw_item(d, x, y, w, a: Assignment, ctx: Ctx) -> None:
    now = ctx.now
    past = a.due < now
    soon = not past and a.due - now <= SOON
    col = MID if past else BLACK
    if a.all_day:
        d.rounded_rectangle([x, y + 8, x + 118, y + 44], radius=8, fill=MID if past else BLACK)
        d.text((x + 59, y + 26), "ALL DAY", font=font(20, "medium"), fill=WHITE, anchor="mm")
    else:
        t = fmt_time(a.due, ctx.h24)
        if soon:
            d.rounded_rectangle([x, y + 6, x + 118, y + 46], radius=8, fill=BLACK)
            d.text((x + 59, y + 26), t, font=font(28, "medium"), fill=WHITE, anchor="mm")
        else:
            d.text((x + 2, y + 6), t, font=font(28, "medium"), fill=col)
    tx = x + 140
    d.text((tx, y + 6), fit(d, a.title, font(28, "medium" if soon else "regular"), w - 140), font=font(28, "medium" if soon else "regular"), fill=col)
    sub = "  ·  ".join(p for p in (a.course, countdown(a.due, now)) if p)
    if sub:
        d.text((tx, y + 38), fit(d, sub, font(20), w - 140), font=font(20), fill=MID if past else DARK)


def assignments(ctx: Ctx) -> Image.Image:
    W, H = ctx.size
    img, d = new_canvas(W, H)
    data = ctx.assign
    if data is None:
        label = "Assignments unavailable" if src.configured(ctx.cfg) else "Canvas feed not configured"
        d.text((W // 2, H // 2), label, font=font(44, "light"), fill=MID, anchor="mm")
        footer(d, ctx)
        return img
    now, today = ctx.now, ctx.now.date()
    items: list[Assignment] = list(data.items)
    horizon = now + timedelta(days=7)
    week = [a for a in items if now <= a.due <= horizon]
    next24 = sum(1 for a in items if now <= a.due <= now + timedelta(hours=24))

    d.text((M + 4, M - 6), "Assignments", font=font(74, "medium"), fill=BLACK)
    if week:
        sub = f"{len(week)} due in the next 7 days"
    elif items:
        sub = "Nothing due this week"
    else:
        sub = "Nothing due"
    d.text((M + 8, M + 88), sub, font=font(30, "light"), fill=DARK)
    # the count of what is due within a day, bracket-cornered like the stats tiles
    box = (W - M - 190, M + 6, W - M - 10, M + 116)
    brackets(d, box, size=14, width=3)
    cx = (box[0] + box[2]) // 2
    d.text((cx, M + 52), str(next24), font=font(60, "light"), fill=BLACK, anchor="mm")
    d.text((cx, M + 98), "NEXT 24 H", font=font(20, "medium"), fill=DARK, anchor="mm")
    top = M + 150
    d.line([M, top - 14, W - M, top - 14], fill=BLACK, width=2)

    extra = []
    if src.in_quiet_hours(ctx.cfg, now):
        extra.append(f"Canvas refreshes hourly until {src.quiet_end_label(ctx.cfg, ctx.h24)}")
    elif data.age > 3 * 3600:
        extra.append(f"Canvas data is {int(data.age // 3600)} h old")
    bottom = H - M - 30

    if not items:
        d.text((W // 2, (top + bottom) // 2), "Nothing due in the next "
               f"{src.opts(ctx.cfg)['days_ahead']} days", font=font(36, "light"), fill=MID, anchor="mm")
        footer(d, ctx, extra)
        return img

    cols = 2 if ctx.landscape else 1
    gap = 60
    cw = (W - 2 * M - (cols - 1) * gap) // cols
    rows = build_rows(items, today)
    placed, hidden = layout(rows, cols, top, bottom)
    if hidden:
        placed, hidden = layout(rows, cols, top, bottom, reserve=MORE)
    for ci in range(1, cols):
        xd = M + ci * (cw + gap) - gap // 2
        d.line([xd, top, xd, bottom], fill=RULE, width=1)
    for ci, y, (kind, val) in placed:
        x = M + ci * (cw + gap)
        if kind == "hdr":
            section(d, x, y, cw, str(val))
        else:
            _draw_item(d, x, y, cw, val, ctx)   # type: ignore[arg-type]
    if hidden:
        x = M + (cols - 1) * (cw + gap)
        d.text((x + 4, bottom - MORE + 8), f"+ {hidden} more", font=font(24), fill=DARK)
    footer(d, ctx, extra)
    return img
