"""Helpers shared by the weather, calendar, bus, assignment, performance and Mac views."""
from __future__ import annotations

import sys

from .canvas import DARK, LIGHT, MID, dotted_line, fit, font, tw
from .modes import Ctx, M, fmt_time



def temp_unit(ctx: Ctx) -> str:
    return ctx.units.get("temperature", "fahrenheit")


def wind_unit(ctx: Ctx) -> str:
    return ctx.units.get("wind", "mph")


def unavailable(d, ctx: Ctx, what: str) -> None:
    W, H = ctx.size
    label = f"{what} unavailable"
    source = ctx.cfg.get("calendar", {}).get("source")
    if what == "Calendar" and (source or ("eventkit" if sys.platform == "darwin" else "none")) == "none":
        label = "Calendar not configured on this host"
    d.text((W // 2, H // 2), label, font=font(44, "light"), fill=MID, anchor="mm")


def footer(d, ctx: Ctx, extra: list[str] | None = None) -> None:
    W, H = ctx.size
    bits = list(extra or []) + ctx.notes
    if ctx.stamp:  # offline frames are snapshots: say when
        bits.append("updated " + fmt_time(ctx.now, ctx.h24) + ctx.now.strftime("  %a %b ") + str(ctx.now.day))
    if ctx.cal and ctx.cal.note:
        bits.append(ctx.cal.note)
    if bits:
        d.text((W - M, H - 14), fit(d, "  ·  ".join(bits), font(20), W - 2 * M), font=font(20), fill=DARK, anchor="rs")


def source_tag(d, ctx: Ctx, host: str) -> None:
    """A quiet, fixed label for the machine supplying a Performance screen."""
    W, _ = ctx.size
    d.text((W - M, 14), f"{host.upper()} STATS", font=font(18, "medium"), fill=MID, anchor="rt")


def hhmm(s: str | None, h24: bool) -> str:
    """'06:52' -> '6:52a' (or unchanged for 24 h)."""
    if not s:
        return "–"
    if h24:
        return s
    try:
        hh, mm = int(s[:2]), s[3:5]
    except ValueError:
        return s
    return f"{hh % 12 or 12}:{mm}{'a' if hh < 12 else 'p'}"


def section(d, x, y, w, title, right: str = "") -> int:
    d.text((x, y), title, font=font(22, "medium"), fill=MID)
    end = x + w - (tw(d, right, font(20)) + 14 if right else 0)
    dotted_line(d, (x + tw(d, title, font(22, "medium")) + 16, y + 15), (end, y + 15), fill=LIGHT)
    if right:
        d.text((x + w, y + 14), right, font=font(20), fill=DARK, anchor="rm")
    return y + 44
