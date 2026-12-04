"""Faceplate-style panels shared by the modes: line / bar-history / value tile / pacing / network."""
from __future__ import annotations

from .canvas import (BLACK, DARK, LIGHT, MID, RULE, bar_history, brackets, dotted_line, dotted_rrect, font, fit,
                     line_graph, tw)
from .frames import FrameStats


def fmt_rate(kbs: float, unit: str = "mbps") -> tuple[str, str]:
    """(number, unit) for a KB/s reading. 'mbps' = megabits/s (how ISPs quote it), 'mbs' = megabytes/s."""
    if unit == "mbs":
        v = kbs / 1024
        return (f"{v:.1f}" if v < 100 else f"{v:.0f}"), "MB/s"
    v = kbs * 8 / 1000
    return (f"{v:.1f}" if v < 100 else f"{v:.0f}"), "Mb/s"


LABEL_PX = 40   # panel / data-name labels
HDR = 76        # content starts below the label row


def _label(d, box, text, size=LABEL_PX):
    d.text((box[0] + 22, box[1] + 38), text, font=font(size, "medium"), fill=DARK, anchor="lm")


def _value(d, box, text):
    d.text((box[2] - 22, box[1] + 38), text, font=font(36, "medium"), fill=BLACK, anchor="rm")


def panel_line(d, box, label, value, series, lo=0.0, hi=100.0, *, fill_under=False):
    dotted_rrect(d, box)
    _label(d, box, label)
    _value(d, box, value)
    gx0, gy0, gx1, gy1 = box[0] + 24, box[1] + HDR, box[2] - 24, box[3] - 22
    dotted_line(d, (gx0, (gy0 + gy1) // 2), (gx1, (gy0 + gy1) // 2), fill=RULE)
    line_graph(d, (gx0, gy0, gx1, gy1), list(series), lo, hi, width=3, fill_under=fill_under)


def panel_bars(d, box, label, value, series, hi=100.0):
    dotted_rrect(d, box)
    _label(d, box, label)
    _value(d, box, value)
    bar_history(d, (box[0] + 24, box[1] + HDR, box[2] - 24, box[3] - 22), list(series)[-90:], hi)


def fit_font(d, text, max_w, max_size, weight="light", min_size=20):
    size = max_size
    while size > min_size and tw(d, text, font(size, weight)) > max_w:
        size -= 4
    return font(size, weight)


def panel_tile(d, box, label, value, unit="", sub="", *, weight="light", sub_fill=DARK):
    """Value centred between corner brackets, small label top-left, optional sub-line."""
    dotted_rrect(d, box)
    _label(d, box, label)
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    inner = (x0 + int(w * 0.10), y0 + max(int(h * 0.30), HDR - 4), x1 - int(w * 0.10), y1 - int(h * (0.26 if sub else 0.12)))
    brackets(d, inner, size=max(12, h // 22), width=3)
    iw, ih = inner[2] - inner[0], inner[3] - inner[1]
    uf = font(max(20, min(34, ih // 4)), "regular")
    uw = tw(d, unit, uf) + 8 if unit else 0
    vf = fit_font(d, value, iw - 36 - uw, int(min(ih * 0.82, 130)), weight)
    total = tw(d, value, vf) + uw
    cx, cy = (inner[0] + inner[2]) // 2, (inner[1] + inner[3]) // 2
    d.text((cx - total // 2, cy), value, font=vf, fill=BLACK, anchor="lm")
    if unit:
        d.text((cx - total // 2 + tw(d, value, vf) + 8, cy + vf.size // 3), unit, font=uf, fill=DARK, anchor="lm")
    if sub:
        d.text((cx, y1 - int(h * 0.12)), fit(d, sub, font(22), w - 30), font=font(22), fill=sub_fill, anchor="mm")


def panel_pacing(d, box, fs: FrameStats | None, hint: str = ""):
    dotted_rrect(d, box)
    _label(d, box, "FRAME PACING" + ("  \u00b7  paused" if fs is not None and fs.stale else ""))
    x0, y0, x1, y1 = box
    if fs is None:
        d.text(((x0 + x1) // 2, (y0 + y1) // 2), "no game detected" if not hint else hint, font=font(28, "regular"),
               fill=DARK, anchor="mm")
        if hint:
            d.text(((x0 + x1) // 2, (y0 + y1) // 2 + 40), "", font=font(20), fill=LIGHT, anchor="mm")
        return
    _value(d, box, f"{fs.avg_ms:.1f} ms")
    stats = f"1% low {fs.low1:.0f}   ·   0.1% low {fs.low01:.0f}   ·   jitter {fs.jitter_ms:.1f} ms   ·   stutters {fs.stutters}"
    d.text((x0 + 22, y1 - 20), fit(d, stats, font(22), x1 - x0 - 44), font=font(22), fill=DARK, anchor="ls")
    gx0, gy0, gx1, gy1 = x0 + 24, y0 + HDR, x1 - 24, y1 - 56
    s = fs.series
    if len(s) >= 2:
        med = sorted(s)[len(s) // 2]
        hi = max(med * 3.0, 8.0)
        ty = gy1 - (gy1 - gy0 - 2) * med / hi
        dotted_line(d, (gx0, int(ty)), (gx1, int(ty)), fill=MID)  # median frame time
        line_graph(d, (gx0, gy0, gx1, gy1), s, 0.0, hi, width=2)


def arrow(d, x, y, size, up: bool, fill=BLACK):
    s = size
    pts = [(x, y + s), (x + s, y + s), (x + s // 2, y)] if up else [(x, y), (x + s, y), (x + s // 2, y + s)]
    d.polygon(pts, fill=fill)


def panel_net(d, box, down_kbs, up_kbs, hist_down, hist_up, unit="mbps"):
    dotted_rrect(d, box)
    _label(d, box, "NETWORK")
    x0, y0, x1, y1 = box
    rows_h = (y1 - y0 - HDR - 10) // 2
    for i, (up, kbs, hist) in enumerate(((False, down_kbs, hist_down), (True, up_kbs, hist_up))):
        ry = y0 + HDR - 4 + i * rows_h
        rh = rows_h - 4
        num, u = fmt_rate(kbs, unit)
        arrow(d, x0 + 22, ry + rh // 2 - 11, 22, up)
        vf = font(max(30, min(60, int(rh * 0.62))), "light")
        d.text((x0 + 56, ry + rh // 2), num, font=vf, fill=BLACK, anchor="lm")
        d.text((x0 + 56 + tw(d, num, vf) + 8, ry + rh // 2 + 8), u, font=font(20), fill=DARK, anchor="lm")
        gx0 = x0 + 56 + tw(d, num, vf) + 8 + tw(d, u, font(20)) + 20
        if x1 - 22 - gx0 > 60:
            vals = list(hist)[-60:]
            hi = max([v for v in vals if v is not None] + [100.0])
            line_graph(d, (gx0, ry + 8, x1 - 22, ry + rh - 4), vals, 0, hi, width=2)
