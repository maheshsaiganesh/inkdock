"""Helpers shared by the weather, calendar, bus, assignment, performance and Mac views."""
from __future__ import annotations

import sys

from .canvas import BLACK, DARK, LIGHT, MID, dotted_line, fit, font, tw, RULE
from .modes import Ctx, LANDSCAPE, M, PORTRAIT, fmt_time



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
    label = f"{host.upper()} STATS" + (f"  ·  {ctx.source_label}" if ctx.source_label else "")
    d.text((W - M, 14), label, font=font(18, "medium"), fill=MID, anchor="rt")


def performance_source_boxes(landscape: bool) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Return the PC, Mac, and combined tap boxes for the source selector in logical panel coordinates.

    Both buttons use the same computed width. They stay in the 36 px header above the Performance widgets in either orientation.
    """
    W, _ = LANDSCAPE if landscape else PORTRAIT
    button_w = max(126, int(round(W * 0.098)))
    gap = max(8, int(round(W * 0.008)))
    right = W - M
    mac = (right - button_w, 2, right, 32)
    pc = (mac[0] - gap - button_w, 2, mac[0] - gap, 32)
    return pc, mac, (pc[0], 2, mac[2], 32)


def performance_source_zone(landscape: bool) -> tuple[int, int, int, int]:
    """Combined source-button bounds as per-mille coordinates for X-InkDock-Hotspot."""
    W, H = LANDSCAPE if landscape else PORTRAIT
    _, _, (x0, y0, x1, y1) = performance_source_boxes(landscape)
    return x0 * 1000 // W, y0 * 1000 // H, (x1 * 1000 + W - 1) // W, (y1 * 1000 + H - 1) // H


def performance_source_at(landscape: bool, tx: int, ty: int) -> str | None:
    """Which source button a Kindle tap landed on; a tap in the narrow gap picks the nearer button."""
    W, H = LANDSCAPE if landscape else PORTRAIT
    x, y = tx * W // 1000, ty * H // 1000
    pc, mac, zone = performance_source_boxes(landscape)
    if not (zone[0] <= x <= zone[2] and zone[1] <= y <= zone[3]):
        return None
    return "pc" if x < (pc[2] + mac[0]) // 2 else "mac"


def performance_source_control(d, ctx: Ctx) -> None:
    """Draw the conditional PC/Mac selector in the reserved header strip above Performance widgets."""
    if not ctx.perf_sources_available:
        return
    W, _ = ctx.size
    pc, mac, _ = performance_source_boxes(ctx.landscape)
    status_w = max(180, int(round(W * 0.14)))
    left = pc[0] - status_w
    d.rectangle((left - 5, 0, W, 35), fill=255)
    if ctx.perf_override_seconds:
        mins = max(1, (ctx.perf_override_seconds + 59) // 60)
        status = f"{ctx.perf_source.upper()} · {mins}m"
    elif ctx.perf_source_setting == "auto":
        status = f"AUTO · USING {ctx.perf_source.upper()}"
    else:
        status = f"FIXED · {ctx.perf_source.upper()}"
    d.text((left, 17), fit(d, status, font(19 if ctx.landscape else 17, "medium"), status_w - 8),
           font=font(19 if ctx.landscape else 17, "medium"), fill=DARK, anchor="lm")
    for box, label, source in ((pc, "PC", "pc"), (mac, "MAC", "mac")):
        active = ctx.perf_source == source
        x0, y0, x1, y1 = box
        d.rounded_rectangle(box, radius=6, fill=255, outline=BLACK, width=2)
        d.text(((x0 + x1) // 2, (y0 + y1) // 2), label,
               font=font(21 if ctx.landscape else 18, "medium"), fill=BLACK, anchor="mm")
        if active:
            d.line((x0 + 16, y1 - 4, x1 - 16, y1 - 4), fill=BLACK, width=3)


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
    dotted_line(d, (x + tw(d, title, font(22, "medium")) + 16, y + 15), (end, y + 15), fill=RULE)
    if right:
        d.text((x + w, y + 14), right, font=font(20), fill=DARK, anchor="rm")
    return y + 44
