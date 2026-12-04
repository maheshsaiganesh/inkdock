"""Performance and Clock modes (PC telemetry), landscape and portrait layouts."""
from __future__ import annotations

import os
import sys

import psutil
from PIL import Image

from . import modes_mac, modes_media, weather as wx
from .calendar_src import events_by_day
from .canvas import BLACK, DARK, LIGHT, MID, dotted_rrect, fit, font, new_canvas, tw
from .icons import draw_icon
from .modes import Ctx, fmt_time, grid
from .modes_common import footer, performance_source_control, source_tag
from .widgets import panel_bars, panel_line, panel_net, panel_pacing, panel_tile


def _no_data(d, ctx: Ctx) -> None:
    W, H = ctx.size
    d.text((W // 2, H // 2 - 20), "PC data unavailable", font=font(44, "light"), fill=MID, anchor="mm")
    d.text((W // 2, H // 2 + 36), "Is the PC server running and reachable?", font=font(26), fill=LIGHT, anchor="mm")


def _game(fs) -> str:
    if fs is None:
        return "no game"
    return fs.process.replace(".exe", "") + ("  ·  paused" if fs.stale else "")


def _t(v, suffix="°") -> str:
    return "–" if v is None else f"{v:.0f}{suffix}"


def performance(ctx: Ctx) -> Image.Image:
    """Two slots change with what the PC is doing. slot A: FPS (game) / busiest apps (idle); slot B: Frame Pacing (game) / now
    playing (idle). Everything else stays where it is, so the screen never rearranges itself."""
    if ctx.mac is not None:
        return modes_mac.performance(ctx)
    W, H = ctx.size
    img, d = new_canvas(W, H)
    s, h = ctx.sample, ctx.hist
    if s is None or h is None:
        _no_data(d, ctx)
        return img
    if not ctx.perf_sources_available:
        source_tag(d, ctx, "PC")
    unit = ctx.cfg.get("pc", {}).get("net_unit", "mbps")

    if ctx.landscape:
        c = grid(W, H, 4, [1, 1, 0.8])
        panels = dict(cput=c(0, 0), slotA=c(1, 0, 2), gput=c(3, 0), cpu=c(0, 1, 2), gpu=c(2, 1, 2),
                      net=c(0, 2), ram=c(1, 2), slotB=c(2, 2, 2))
    else:
        c = grid(W, H, 2, [0.13, 0.17, 0.2, 0.15, 0.15])
        panels = dict(cpu=c(0, 0), gpu=c(1, 0), cput=c(0, 1), gput=c(1, 1), slotA=c(0, 2, 2), fpsL=c(0, 2), fpsR=c(1, 2),
                      net=c(0, 3), ram=c(1, 3), slotB=c(0, 4, 2))

    mins = max(1, int(len(h["cpu_util"]) * ctx.cfg.get("pc", {}).get("sample_seconds", 2) / 60))
    panel_line(d, panels["cpu"], f"CPU  ·  {mins} min", f"{s.cpu_util:.0f}%", h["cpu_util"])
    panel_line(d, panels["gpu"], f"GPU  ·  {mins} min", _t(s.gpu_util, "%"), h["gpu_util"])
    panel_tile(d, panels["cput"], "CPU TEMP", _t(s.cpu_temp, ""), "°C",
               f"now {_t(s.cpu_temp_now)}  ·  30 s avg" if s.cpu_temp_now is not None else "30 s avg")
    panel_tile(d, panels["gput"], "GPU TEMP", _t(s.gpu_temp, ""), "°C",
               f"hot spot {_t(s.gpu_hotspot)}  ·  30 s avg" if s.gpu_hotspot is not None else "30 s avg")
    if ctx.fps_idle:
        _idle_panels(img, d, ctx, panels["slotA"], panels["slotB"])
    else:
        _game_panels(img, d, ctx, panels)
    panel_net(d, panels["net"], s.net_down_kbs, s.net_up_kbs, h["down"], h["up"], unit)
    panel_bars(d, panels["ram"], "RAM", f"{s.ram_pct:.0f}%", h["ram"])
    footer(d, ctx)
    performance_source_control(d, ctx)
    return img


def _game_panels(img, d, ctx: Ctx, panels) -> None:
    fs = ctx.frames
    fps = lambda box: panel_tile(d, box, "FPS", f"{fs.fps:.0f}" if fs else "–", "", _game(fs), weight="light")
    if ctx.landscape:
        fps(panels["slotA"])
    elif modes_media.has_track(ctx.media):      # portrait: FPS needs only half a row; the song shares it
        fps(panels["fpsL"])
        modes_media.draw_media_strip(img, d, panels["fpsR"], ctx.media)
    elif ctx.top_procs:
        fps(panels["fpsL"])
        panel_top(d, panels["fpsR"], ctx.top_procs)
    else:
        fps(panels["slotA"])
    panel_pacing(d, panels["slotB"], fs, "")


def _disk() -> tuple[float, float] | None:
    """(free GB, total GB) of the system drive."""
    try:
        u = psutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\" if sys.platform == "win32" else "/")
    except (OSError, ValueError):
        return None
    return u.free / 1e9, u.total / 1e9


def _mem(b: int, short: bool = False) -> str:
    mb = b / 1048576
    unit = ("G", "M") if short else (" GB", " MB")
    return f"{mb / 1024:.1f}{unit[0]}" if mb >= 1024 else f"{mb:.0f}{unit[1]}"


def panel_top(d, box, items) -> None:
    """The 3 busiest apps: name with a thin CPU bar, then CPU share and memory. Text is sized to the room the panel has."""
    dotted_rrect(d, box)
    x0, y0, x1, y1 = box
    short = x1 - x0 < 450   # a narrow panel gets compact memory figures (2.7G) so app names keep their room
    d.text((x0 + 22, y0 + 38), "TOP APPS", font=font(28, "medium"), fill=DARK, anchor="lm")
    rh = (y1 - y0 - 76 - 14) / 3
    nf = font(max(24, min(38, int(rh * 0.46))))
    vf = font(max(20, min(30, int(rh * 0.38))), "medium")
    mem_w = max(tw(d, _mem(999 << 20, short), vf), tw(d, _mem(int(9.9 * 1024) << 20, short), vf))
    cpu_w = tw(d, "<1%", vf)
    mx, cx = x1 - 22, x1 - 22 - mem_w - 18
    d.text((cx, y0 + 38), "CPU", font=font(20), fill=DARK, anchor="rm")
    d.text((mx, y0 + 38), "RAM", font=font(20), fill=DARK, anchor="rm")
    items = items[:3]
    scale = max(5.0, max((c for _, c, _ in items), default=0.0))   # a quiet machine does not stretch noise into full bars
    room = cx - cpu_w - (x0 + 22) - 16
    for i, (name, cpu, rss) in enumerate(items):
        cy = int(y0 + 76 + rh * (i + 0.5))
        d.text((x0 + 22, cy - 8), fit(d, name, nf, room), font=nf, fill=BLACK, anchor="lm")
        d.text((cx, cy - 8), "<1%" if cpu < 1 else f"{cpu:.0f}%", font=vf, fill=BLACK, anchor="rm")
        d.text((mx, cy - 8), _mem(rss, short), font=vf, fill=DARK, anchor="rm")
        d.rectangle([x0 + 22, cy + 16, x0 + 22 + max(3, int(room * cpu / scale)), cy + 21], fill=MID)


def _idle_panels(img, d, ctx: Ctx, tile, wide) -> None:
    """No game has been rendering for a while: FPS and Frame Pacing would only say 'no game', so show what is useful instead.
    Slot A = the busiest apps (else outside temperature, else free disk space); slot B = what is playing (else the next calendar
    event, else today's forecast, else the machine's own parts)."""
    w = ctx.weather
    if ctx.top_procs:
        panel_top(d, tile, ctx.top_procs)
    elif w is not None:
        tu = ctx.units.get("temperature", "fahrenheit")
        num = wx.temp(w.current.temp_c, tu).replace("°", "")
        panel_tile(d, tile, "OUTSIDE", num, "°F" if tu == "fahrenheit" else "°C", w.current.desc, weight="light")
    elif (disk := _disk()) is not None:
        panel_tile(d, tile, "DISK FREE", f"{disk[0]:.0f}", "GB", f"of {disk[1]:.0f} GB", weight="light")
    else:
        panel_tile(d, tile, "RAM", f"{ctx.sample.ram_pct:.0f}", "%", f"{ctx.sample.ram_used_gb:.0f} / {ctx.sample.ram_total_gb:.0f} GB", weight="light")
    if modes_media.has_track(ctx.media):
        modes_media.draw_media_strip(img, d, wide, ctx.media)
        return
    if _next_up(d, ctx, wide):
        return
    today = w.days[0] if w is not None and w.days else None
    dotted_rrect(d, wide)
    x0, y0, x1, y1 = wide
    if today is not None:
        tu = ctx.units.get("temperature", "fahrenheit")
        d.text((x0 + 22, y0 + 34), "TODAY", font=font(26, "medium"), fill=DARK, anchor="lm")
        draw_icon(d, today.kind, x0 + 110, (y0 + y1) // 2 + 20, 120)
        tx = x0 + 210
        d.text((tx, (y0 + y1) // 2 - 4), fit(d, f"{wx.temp(today.hi_c, tu)} / {wx.temp(today.lo_c, tu)}", font(64, "light"), x1 - tx - 22),
               font=font(64, "light"), fill=BLACK, anchor="lm")
        sub = today.desc + ("" if today.pop is None else f"  ·  {today.pop:.0f}% rain")
        d.text((tx, (y0 + y1) // 2 + 54), fit(d, sub, font(28), x1 - tx - 22), font=font(28), fill=DARK, anchor="lm")
        return
    s = ctx.sample
    d.text((x0 + 22, y0 + 34), "THIS PC", font=font(26, "medium"), fill=DARK, anchor="lm")
    d.text((x0 + 22, (y0 + y1) // 2 - 6), fit(d, s.cpu_name, font(36, "medium"), x1 - x0 - 44), font=font(36, "medium"), fill=BLACK, anchor="lm")
    d.text((x0 + 22, (y0 + y1) // 2 + 44), fit(d, s.gpu_name, font(30), x1 - x0 - 44), font=font(30), fill=DARK, anchor="lm")
    disk = _disk()
    d.text((x0 + 22, y1 - 24), f"RAM {s.ram_used_gb:.0f} / {s.ram_total_gb:.0f} GB" + (f"  ·  disk {disk[0]:.0f} GB free" if disk else ""),
           font=font(24), fill=DARK, anchor="ls")


def _next_up(d, ctx: Ctx, box) -> bool:
    """Draw the next calendar event in `box` (the empty lower half when there is no PC telemetry, or the freed panels when no
    game is running). False when there is nothing to show, so the caller can pick something else."""
    if ctx.cal is None:
        return False
    now, today = ctx.now, ctx.now.date()
    days = events_by_day(ctx.cal.events, today, 2)
    nxt = next((e for dd in sorted(days) for e in days[dd] if e.end >= now), None)
    if nxt is None:
        return False
    dotted_rrect(d, box)
    x0, y0, x1, y1 = box
    d.text((x0 + 22, y0 + 34), "NEXT UP", font=font(26, "medium"), fill=DARK, anchor="lm")
    d.text((x0 + 22, y0 + 100), fit(d, nxt.title, font(48, "medium"), x1 - x0 - 44), font=font(48, "medium"), fill=BLACK, anchor="lm")
    if nxt.all_day:
        when = "all day" + ("" if nxt.start.date() <= today else "  ·  tomorrow")
    else:
        when = fmt_time(nxt.start, ctx.h24) + ("" if nxt.start.date() == today else "  ·  tomorrow")
        if nxt.location:
            when += "  ·  " + nxt.location
    d.text((x0 + 22, y0 + 152), fit(d, when, font(28), x1 - x0 - 44), font=font(28), fill=DARK, anchor="lm")
    return True
