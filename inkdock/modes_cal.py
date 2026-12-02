"""One calendar tab with a Day / Week / Reminders / Assignments toggle.

The toggle is a segmented control drawn in the dashboard's dotted-panel style above whichever calendar view is chosen. The whole bar is the
tap "hotspot": the Kindle sends taps inside it to the host, which picks the segment under the finger (see Hub.cal_tap)."""
from __future__ import annotations

from dataclasses import replace

from PIL import Image

from .canvas import BLACK, DARK, WHITE, dotted_rrect, font, new_canvas
from .modes import M, Ctx
from . import modes_assign, modes_calendar

VIEWS = ("day", "week", "agenda", "assignments")
LABELS = {"day": "Day", "week": "Week", "agenda": "Reminders", "assignments": "Assignments"}
RENDER = {"day": modes_calendar.day, "week": modes_calendar.week, "agenda": modes_calendar.agenda, "assignments": modes_assign.assignments}
BAR_TOP, BAR_H, BELOW = 22, 70, 100      # px: bar top, bar height, where the chosen view starts (its own margin follows)


def bar_box(W: int) -> tuple[int, int, int, int]:
    return M, BAR_TOP, W - M, BAR_TOP + BAR_H


def zone(landscape: bool) -> tuple[int, int, int, int]:
    """The bar in per-mille of the screen (what the Kindle needs to route taps)."""
    W, H = Ctx({}, None, landscape).size
    x0, y0, x1, y1 = bar_box(W)
    return x0 * 1000 // W, y0 * 1000 // H, x1 * 1000 // W, y1 * 1000 // H


def segment_at(landscape: bool, tx: int, ty: int) -> str | None:
    """The view whose segment is under a tap at (tx, ty) per-mille; None when outside the bar."""
    x0, y0, x1, y1 = zone(landscape)
    if not (x0 <= tx <= x1 and y0 <= ty <= y1):
        return None
    i = min(len(VIEWS) - 1, max(0, (tx - x0) * len(VIEWS) // max(1, x1 - x0)))
    return VIEWS[i]


def _toggle(d, W: int, active: str) -> None:
    box = bar_box(W)
    dotted_rrect(d, box, radius=22)
    x0, y0, x1, y1 = box
    seg = (x1 - x0) / len(VIEWS)
    for i, v in enumerate(VIEWS):
        sx0, sx1 = x0 + int(i * seg) + 6, x0 + int((i + 1) * seg) - 6
        on = v == active
        if on:
            d.rounded_rectangle((sx0, y0 + 6, sx1, y1 - 6), radius=17, fill=BLACK)
        d.text(((sx0 + sx1) // 2, (y0 + y1) // 2), LABELS[v], font=font(30, "medium" if on else "regular"),
               fill=WHITE if on else DARK, anchor="mm")


def calendar(ctx: Ctx) -> Image.Image:
    W, H = ctx.size
    view = ctx.cal_view if ctx.cal_view in RENDER else "day"
    img, d = new_canvas(W, H)
    sub = RENDER[view](replace(ctx, size_override=(W, H - BELOW)))
    img.paste(sub, (0, BELOW))
    _toggle(d, W, view)
    return img
