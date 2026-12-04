"""Bus view: clock, weather, today's calendar, a schematic route map with live buses and the next arrivals at your stops."""
from __future__ import annotations

import math
from dataclasses import dataclass

from PIL import Image, ImageDraw

from . import basemap, weather as wx
from .bus import _angle_gap, _probe, DEAD_AFTER, STALE_AFTER, BusData, Cluster, bearing_at, clusters, compass, name_heading, plain_name, snap8, stop_headings
from . import smart
from .canvas import BLACK, DARK, LIGHT, MID, WHITE, dotted_rrect, fit, font, new_canvas, tw, RULE
from .icons import draw_icon
from .modes import GAP, M, Ctx
from .modes_common import footer
from .widgets import fit_font

# route i is drawn with STYLES[i % 4]: (gray, width, dash as (on, off) or False). The first route sits on top.
STYLES = [(BLACK, 5, False), (MID, 6, False), (DARK, 3, (12, 8)), (BLACK, 3, (3, 6))]


def _bus_cfg(ctx: Ctx) -> dict:
    return ctx.cfg.get("bus", {})


def _quiet_until(ctx: Ctx) -> str | None:
    """The end of the overnight quiet hours ('5 AM', '05:00') while one is on, else None: the bus API is polled hourly then, so the
    numbers are old on purpose and the view says so instead of showing stale buses."""
    cfg = _bus_cfg(ctx)
    start, end = str(cfg.get("quiet_start", "00:00")), str(cfg.get("quiet_end", "05:00"))
    if not smart.in_night_window(ctx.now, start, end):
        return None
    try:
        hh, mm = (int(x) for x in end.split(":")[:2])
    except ValueError:
        return end
    if ctx.h24:
        return f"{hh:02d}:{mm:02d}"
    return f"{hh % 12 or 12}{'' if mm == 0 else f':{mm:02d}'} {'AM' if hh < 12 else 'PM'}"


def _split(box, horizontal: bool, fracs: list[float]) -> list[tuple[int, int, int, int]]:
    """Cut `box` into len(fracs) cells separated by GAP, left to right (horizontal) or top to bottom."""
    x0, y0, x1, y1 = box
    n, tot = len(fracs), float(sum(fracs))
    avail = ((x1 - x0) if horizontal else (y1 - y0)) - GAP * (n - 1)
    pos = x0 if horizontal else y0
    out = []
    for f in fracs:
        sz = avail * f / tot
        out.append((int(pos), y0, int(pos + sz), y1) if horizontal else (x0, int(pos), x1, int(pos + sz)))
        pos += sz + GAP
    return out


# ============================================================================ small blocks

PAD = 24   # inner left margin shared by every block, so the clock, the weather and the arrival panels line up


def _clock(d, box, ctx: Ctx) -> None:
    """Time and date in a dotted panel (the same frame as the arrival panels), everything left-aligned on PAD."""
    dotted_rrect(d, box)
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    now = ctx.now
    hour = now.strftime("%H") if ctx.h24 else str(now.hour % 12 or 12)
    t = f"{hour}:{now.strftime('%M')}"
    ap = "" if ctx.h24 else now.strftime("%p")
    wide = w >= 3.2 * h
    apf = font(max(20, int(h * 0.15)), "regular")
    tf = fit_font(d, t, w - 2 * PAD - (tw(d, ap, apf) + 12 if ap else 0) - (int(w * 0.25) if wide else 0),
                  int(h * (0.62 if not wide else 0.7)), "light", 36)
    ty = y0 + int(h * (0.44 if not wide else 0.5))
    d.text((x0 + PAD, ty), t, font=tf, fill=BLACK, anchor="lm")
    if ap:
        d.text((x0 + PAD + tw(d, t, tf) + 12, ty + tf.size // 4), ap, font=apf, fill=DARK, anchor="lm")
    date = f"{now.strftime('%a')}, {now.strftime('%b')} {now.day}"
    df = font(max(20, int(h * (0.16 if not wide else 0.2))), "regular")
    if wide:   # short, wide panel: the date goes to the right of the time instead of under it
        d.text((x1 - PAD, ty), date, font=df, fill=DARK, anchor="rm")
    else:
        d.text((x0 + PAD + 2, y0 + int(h * 0.84)), date, font=df, fill=DARK, anchor="lm")


def _weather(d, box, ctx: Ctx) -> None:
    """Conditions in a dotted panel, left-aligned on the same margin as the clock: icon and temperature, then the words."""
    dotted_rrect(d, box)
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    w = ctx.weather
    if w is None:
        d.text((x0 + PAD, (y0 + y1) // 2), "weather unavailable", font=font(22), fill=MID, anchor="lm")
        return
    cur, today = w.current, (w.days[0] if w.days else None)
    tu = ctx.units.get("temperature", "fahrenheit")
    hilo = f"H {wx.temp(today.hi_c, tu)}  L {wx.temp(today.lo_c, tu)}" if today else ""
    if today and today.pop is not None:
        hilo += f"  ·  rain {today.pop:.0f}%"
    wide = bw >= 3.2 * bh
    if wide:   # short, wide panel: icon + temperature on the left, the two text lines to their right
        isz = int(bh * 0.62)
        cy = (y0 + y1) // 2
        draw_icon(d, cur.kind, x0 + PAD + isz // 2, cy, isz, night=not cur.is_day)
        tx = x0 + PAD + isz + 14
        tf = font(int(bh * 0.6), "regular")
        d.text((tx, cy), wx.temp(cur.temp_c, tu), font=tf, fill=BLACK, anchor="lm")
        cx = tx + tw(d, wx.temp(cur.temp_c, tu), tf) + 26
        sf = font(max(22, int(bh * 0.24)), "regular")
        room = x1 - PAD - cx
        d.text((cx, cy - int(bh * 0.17)), fit(d, cur.desc, sf, room), font=sf, fill=BLACK, anchor="lm")
        line = hilo if tw(d, hilo, sf) <= room else hilo.split("  ·")[0]   # the rain chance is the first thing to give way
        d.text((cx, cy + int(bh * 0.19)), fit(d, line, sf, room), font=sf, fill=BLACK, anchor="lm")
        return
    isz = int(min(bh * 0.40, 70))
    cy = y0 + int(bh * 0.30)
    draw_icon(d, cur.kind, x0 + PAD + isz // 2, cy, isz, night=not cur.is_day)
    tf = font(int(bh * 0.44), "regular")
    d.text((x0 + PAD + isz + 16, cy), wx.temp(cur.temp_c, tu), font=tf, fill=BLACK, anchor="lm")
    sf = font(max(22, int(bh * 0.155)), "regular")
    d.text((x0 + PAD + 2, y0 + int(bh * 0.68)), fit(d, cur.desc, sf, bw - 2 * PAD), font=sf, fill=BLACK, anchor="lm")
    d.text((x0 + PAD + 2, y0 + int(bh * 0.88)), fit(d, hilo, sf, bw - 2 * PAD), font=sf, fill=BLACK, anchor="lm")


# ============================================================================ arrivals

def _tag(d, cx: int, cy: int, letter: str, r: int = 17, invert: bool = False) -> None:
    d.rounded_rectangle([cx - r, cy - r, cx + r, cy + r], radius=7, fill=WHITE if invert else BLACK)
    d.text((cx, cy + 1), letter, font=font(int(r * 1.15), "bold"), fill=BLACK if invert else WHITE, anchor="mm")


def _arrow_tag(d, cx: int, cy: int, bearing: float | None, r: int = 19, invert: bool = False) -> None:
    """A tile with an arrow along the direction of travel (north is up); a plain bar when the heading is unknown.
    Black on white normally, `invert` for use on a black band."""
    bg, fg = (WHITE, BLACK) if invert else (BLACK, WHITE)
    d.rounded_rectangle([cx - r, cy - r, cx + r, cy + r], radius=7, fill=bg)
    if bearing is None:
        d.line([cx - r * 0.45, cy, cx + r * 0.45, cy], fill=fg, width=4)
        return
    a = math.radians(bearing)
    ux, uy = math.sin(a), -math.cos(a)
    nx, ny = -uy, ux
    tip, tail, head = r * 0.78, r * 0.62, r * 0.46
    d.line([cx - ux * tail, cy - uy * tail, cx + ux * (tip - head * 0.6), cy + uy * (tip - head * 0.6)], fill=fg, width=4)
    d.polygon([(cx + ux * tip, cy + uy * tip), (cx + ux * (tip - head) + nx * head * 0.62, cy + uy * (tip - head) + ny * head * 0.62),
               (cx + ux * (tip - head) - nx * head * 0.62, cy + uy * (tip - head) - ny * head * 0.62)], fill=fg)


def _stop_name(data: BusData | None, sid: str) -> str:
    if data:
        for r in data.routes.values():
            for s in r.stops:
                if s.id == sid:
                    return s.name
    return f"Stop {sid}"


def _stop_bearing(data: BusData | None, sid: str) -> float | None:
    """Direction of travel at a stop. A name such as "Example Arena (Westbound)" says it outright; otherwise it comes from the
    pattern its buses run (the most common one when several do)."""
    if data is None:
        return None
    hint = name_heading(_stop_name(data, sid))
    if hint is not None:
        return hint
    heads = stop_headings(data, list(data.routes)).get(sid)   # from the routes' own lines (also when no bus is due)
    if not heads:
        return None   # a loop or turnaround, or not on any line: no direction to show
    items = data.arrivals.get(sid, [])
    for a in sorted(items, key=lambda a: -sum(1 for b in items if b.pattern == a.pattern)):
        r, st = data.routes.get(a.route), next((s for rt in data.routes.values() for s in rt.stops if s.id == sid), None)
        if r and st:
            # Only a pattern whose line runs THROUGH the stop says which way the stop faces. The API also lists buses of the
            # opposite direction under a stop (their line is ~10 m away on the other side of the street): not evidence.
            paths = [p for p, i in zip(r.paths, r.pattern_ids) if i == a.pattern]
            probes = [x for x in (_probe(p, st.lat, st.lon) for p in paths) if x and x[0] <= 3.0]
            if probes:
                # ... and only when the route's other patterns do not also run through here the opposite way (a two-way street drawn once):
                # then a listed bus of either direction would flip the arrow, so leave it to the side-of-the-street rule in stop_headings.
                others = [x for p, i in zip(r.paths, r.pattern_ids) if i != a.pattern
                          for x in [_probe(p, st.lat, st.lon)] if x and x[0] <= 3.0 and _angle_gap(x[2], probes[0][2]) > 150.0]
                if not others:
                    return snap8(probes[0][2])
    return heads[0]


def _arrivals(d, box, ctx: Ctx, data: BusData | None, sid: str, letter: str | None, bearing: float | None = None,
              arrow: bool = False) -> None:
    dotted_rrect(d, box)
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if arrow:   # a tapped stop unit: a black header band, so it can't be mistaken for the default panels
        d.rounded_rectangle([x0, y0, x1, y0 + 84], radius=18, fill=BLACK)
        d.rectangle([x0, y0 + 40, x1, y0 + 84], fill=BLACK)
        _tag(d, x0 + 38, y0 + 42, letter or "", 19, invert=True)
    else:
        _tag(d, x0 + 36, y0 + 38, letter or "")
    # title: the stop's name WITHOUT its "(Eastbound)" suffix (the direction is the line underneath, with an arrow), shrunk to
    # fit before it is ever cut off
    nx = x0 + 70
    ar = 15   # radius of the small direction arrow at the right end of the header
    room = w - 70 - 16 - (2 * ar + 10 if bearing is not None else 0)
    title = plain_name(_stop_name(data, sid))
    name_f = fit_font(d, title, room, 30 if w >= 400 else 26, "medium", 20)
    two_lines = bearing is not None
    d.text((nx, y0 + (32 if two_lines else 38)), fit(d, title, name_f, room), font=name_f, fill=WHITE if arrow else BLACK, anchor="lm")
    if two_lines:
        _arrow_tag(d, x1 - 18 - ar, y0 + 42 if arrow else y0 + 40, bearing, ar, invert=arrow)
        d.text((nx, y0 + 62), "heading " + compass(bearing), font=font(21), fill=LIGHT if arrow else DARK, anchor="lm")
    top = y0 + (92 if (arrow or two_lines) else 76)
    age = data.age if data else 1e9
    items = (data.arrivals.get(sid, []) if data and age < DEAD_AFTER else [])
    msg = None
    quiet = _quiet_until(ctx)
    if quiet and (data is None or age >= STALE_AFTER):
        msg = f"Updates paused until {quiet}"
    elif data is None or age >= DEAD_AFTER:
        msg = "No live data"
    elif not data.running:
        msg = "No buses running"
    elif not items:
        msg = "No buses expected"
    if msg:
        d.text((x0 + w // 2, (top + y1) // 2), fit(d, msg, font(30, "light"), w - 30), font=font(30, "light"), fill=MID, anchor="mm")
        return
    narrow = w < 520
    row = max(46, min(76, (y1 - top - 10) // 4))
    row = min(row, 64) if arrow else row
    n = min(4, max(1, (y1 - top - 6) // row))   # the 4 nearest buses by ETA (the list is sorted soonest first)
    bf, df = font(22 if narrow else 24, "bold"), font(22 if narrow else 26, "regular")
    nf, uf = font(36 if narrow else 44, "medium"), font(20, "regular")
    bw = 66 if narrow else 78
    for i, a in enumerate(items[:n]):
        cy = top + i * row + row // 2
        d.rounded_rectangle([x0 + 20, cy - 19, x0 + 20 + bw, cy + 19], radius=9, fill=BLACK)
        d.text((x0 + 20 + bw // 2, cy + 1), a.route, font=bf, fill=WHITE, anchor="mm")
        big, unit = a.label(age)
        ub = tw(d, unit, uf) + 8 if unit else 0
        right = x1 - 22
        d.text((right - ub, cy), big, font=nf, fill=BLACK, anchor="rm")
        if unit:
            d.text((right, cy + 8), unit, font=uf, fill=DARK, anchor="rm")
        dx = x0 + 20 + bw + 16
        d.text((dx, cy), fit(d, a.destination, df, right - ub - tw(d, big, nf) - 20 - dx), font=df, fill=BLACK, anchor="lm")
        if i < min(n, len(items)) - 1:
            d.line([x0 + 20, cy + row // 2, x1 - 20, cy + row // 2], fill=RULE, width=1)


# ============================================================================ map

def _dashed(d, pts, fill, width, on=11, off=8) -> None:
    run, drawing = 0.0, True
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        seg = math.hypot(bx - ax, by - ay)
        if seg == 0:
            continue
        pos = 0.0
        while pos < seg:
            step = min((on if drawing else off) - run, seg - pos)
            if drawing:
                p0 = (ax + (bx - ax) * pos / seg, ay + (by - ay) * pos / seg)
                p1 = (ax + (bx - ax) * (pos + step) / seg, ay + (by - ay) * (pos + step) / seg)
                d.line([p0, p1], fill=fill, width=width)
            pos += step
            run += step
            if run >= (on if drawing else off) - 1e-6:
                drawing, run = not drawing, 0.0


def _heading_arrow(d, x: float, y: float, bearing: float, dist: float = 17.0, size: float = 11.0) -> None:
    """A small solid arrowhead `dist` px from a stop, pointing the way its buses travel (white halo so it reads on the map)."""
    a = math.radians(bearing)
    ux, uy = math.sin(a), -math.cos(a)
    nx, ny = -uy, ux
    cx, cy = x + ux * dist, y + uy * dist
    for grow, fill in ((2.5, WHITE), (0, BLACK)):
        tip, back, side = size + grow, size * 0.7 + grow, size * 0.75 + grow
        d.polygon([(cx + ux * tip, cy + uy * tip), (cx - ux * back + nx * side, cy - uy * back + ny * side),
                   (cx - ux * back - nx * side, cy - uy * back - ny * side)], fill=fill)


def _bus_marker(d, x: float, y: float, heading: float, code: str) -> None:
    """A small black square carrying the route code, with an arrow on the side the bus is heading."""
    f = font(18, "bold")
    w, h = max(36, tw(d, code, f) + 12), 30
    a = math.radians(heading)
    ux, uy = math.sin(a), -math.cos(a)           # heading is clockwise from north, screen y points down
    nx, ny = -uy, ux
    half = min((w / 2) / abs(ux) if abs(ux) > 1e-6 else 1e9, (h / 2) / abs(uy) if abs(uy) > 1e-6 else 1e9)
    bx, by = x + ux * (half + 2), y + uy * (half + 2)            # arrow base centre, touching the square's edge
    for grow, fill in ((3, WHITE), (0, BLACK)):                   # white halo first, so it reads over route lines
        tip, side = 16 + grow, 10 + grow
        d.polygon([(bx + ux * tip, by + uy * tip), (bx - ux * grow + nx * side, by - uy * grow + ny * side),
                   (bx - ux * grow - nx * side, by - uy * grow - ny * side)], fill=fill)
        d.rounded_rectangle([x - w / 2 - grow, y - h / 2 - grow, x + w / 2 + grow, y + h / 2 + grow], radius=7 + grow, fill=fill)
    d.text((x, y + 1), code, font=f, fill=WHITE, anchor="mm")


@dataclass
class _Geo:
    """Where the map window sits: `proj` turns (lat, lon) into pixels INSIDE the map's inner rectangle `inner`."""
    routes: list
    proj: object
    inner: tuple
    lat0: float
    lon0: float
    m_lat: float
    m_lon: float
    sc: float
    cx: float
    cy: float


def _geometry(ctx: Ctx, box, data: BusData | None, my: list[tuple[str, str]], codes: list[str]) -> _Geo | None:
    """The map window for `box`. Your two stops can be only ~60 m apart, so a fixed `map_bounds` window (or, without
    one, `map_radius_m` around the stops) is fitted to the panel instead of the whole network."""
    x0, y0, x1, y1 = box
    routes = [data.routes[c] for c in codes if c in data.routes and data.routes[c].paths] if data else []
    if not routes:
        return None
    mine = {sid for sid, _ in my}
    focus = [(s.lat, s.lon) for r in routes for s in r.stops if s.id in mine]
    if not focus:
        focus = [p for r in routes for path in r.paths for p in path]
    bounds = _bus_cfg(ctx).get("map_bounds")   # [south, west, north, east]: a fixed window, the same on every frame
    if bounds and len(bounds) == 4:
        south, west, north, east = (float(v) for v in bounds)
        lat0, lon0 = (south + north) / 2, (west + east) / 2
        pts = [(south, west), (north, east)]
        radius, pad = 1e9, 6
    else:
        lat0 = sum(p[0] for p in focus) / len(focus)
        lon0 = sum(p[1] for p in focus) / len(focus)
        radius, pad = float(_bus_cfg(ctx).get("map_radius_m", 1400)), 46
    m_lat, m_lon = 111320.0, 111320.0 * math.cos(math.radians(lat0))

    def near(lat: float, lon: float) -> bool:
        return math.hypot((lat - lat0) * m_lat, (lon - lon0) * m_lon) <= radius

    if not (bounds and len(bounds) == 4):
        # fit the box to everything within `radius` metres of the stops (they can be only ~60 m apart, so the whole network
        # would shrink them to dots); lines running further out are clipped by the panel
        pts = [p for r in routes for path in r.paths for p in path if near(*p)] + focus
        pts += [(v.lat, v.lon) for v in (data.vehicles if data else []) if v.route in codes and near(v.lat, v.lon)]
    xs, ys = [(p[1] - lon0) * m_lon for p in pts], [(p[0] - lat0) * m_lat for p in pts]
    legend_h = 40
    ix0, iy0, ix1, iy1 = x0 + 3, y0 + 3, x1 - 3, y1 - 3 - legend_h
    iw, ih = ix1 - ix0, iy1 - iy0
    spanx, spany = max(60.0, max(xs) - min(xs)), max(60.0, max(ys) - min(ys))
    sc = min((iw - 2 * pad) / spanx, (ih - 2 * pad) / spany)   # pixels per metre
    cx = iw / 2 - (min(xs) + max(xs)) / 2 * sc
    cy = ih / 2 + (min(ys) + max(ys)) / 2 * sc

    def proj(lat: float, lon: float) -> tuple[float, float]:
        return cx + (lon - lon0) * m_lon * sc, cy - (lat - lat0) * m_lat * sc

    return _Geo(routes, proj, (ix0, iy0, ix1, iy1), lat0, lon0, m_lat, m_lon, sc, cx, cy)



def _map(img, d, box, ctx: Ctx, data: BusData | None, my: list[tuple[str, str]], codes: list[str],
         marks: list[tuple[str, str]] | None = None) -> None:
    """Routes, stops and buses on a faint street map; lines are clipped to the panel."""
    dotted_rrect(d, box)
    x0, y0, x1, y1 = box
    geo = _geometry(ctx, box, data, my, codes)
    if geo is None:
        d.text(((x0 + x1) // 2, (y0 + y1) // 2), "map unavailable", font=font(30, "light"), fill=MID, anchor="mm")
        return
    routes, proj = geo.routes, geo.proj
    lat0, lon0, m_lat, m_lon, sc, cx, cy = geo.lat0, geo.lon0, geo.m_lat, geo.m_lon, geo.sc, geo.cx, geo.cy
    ix0, iy0, ix1, iy1 = geo.inner
    iw, ih = ix1 - ix0, iy1 - iy0
    marks = my if marks is None else marks     # the lettered stops: normally yours, the tapped unit's when one is picked
    mine = {sid for sid, _ in marks}
    layer = Image.new("L", (iw, ih), WHITE)
    if _bus_cfg(ctx).get("backdrop", True) and not getattr(data, "synthetic", False):
        try:   # the corners of the layer in lat/lon (inverse of proj)
            bm = basemap.backdrop(lat0 - (0 - cy) / (m_lat * sc), lat0 - (ih - cy) / (m_lat * sc),
                                  lon0 + (0 - cx) / (m_lon * sc), lon0 + (iw - cx) / (m_lon * sc), (iw, ih),
                                  float(_bus_cfg(ctx).get("backdrop_strength", 0.9)))
        except Exception:
            bm = None
        if bm is not None:
            layer = bm
    ld = ImageDraw.Draw(layer)
    for i in reversed(range(len(routes))):
        gray, width, dashed = STYLES[i % len(STYLES)]
        for path in routes[i].paths:
            xy = [proj(la, lo) for la, lo in path]
            if dashed:
                _dashed(ld, xy, gray, width, *dashed)
            else:
                ld.line(xy, fill=gray, width=width, joint="curve")
    headings = stop_headings(data, codes) if data else {}
    seen: set[str] = set()
    for r in routes:
        for s in r.stops:
            if s.id in seen or s.id in mine:
                continue
            seen.add(s.id)
            sx, sy = proj(s.lat, s.lon)
            ld.ellipse([sx - 5, sy - 5, sx + 5, sy + 5], fill=WHITE, outline=BLACK, width=2)
            for b in headings.get(s.id, []):
                _heading_arrow(ld, sx, sy, b)
    shown = set(codes)
    quiet = _quiet_until(ctx) and (data is None or data.age >= STALE_AFTER)
    for v in ([] if quiet else (data.vehicles if data else [])):
        if v.route in shown:
            vx, vy = proj(v.lat, v.lon)
            if 16 < vx < iw - 16 and 16 < vy < ih - 16:
                _bus_marker(ld, vx, vy, v.heading, v.route)
    # my stops: pushed apart if they would overlap, so both letters stay readable
    pos: dict[str, tuple[float, float]] = {}
    for sid, _ in marks:
        for r in routes:
            st = next((s for s in r.stops if s.id == sid), None)
            if st:
                pos[sid] = proj(st.lat, st.lon)
                break
    ids = list(pos)
    for _ in range(8):   # keep every lettered marker clear of the others (3-4 stops of a tapped unit can sit within a few px)
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                (ax, ay), (bx, by) = pos[a], pos[b]
                dist = math.hypot(bx - ax, by - ay)
                if dist < 58:
                    ux, uy = ((bx - ax) / dist, (by - ay) / dist) if dist > 0.5 else (1.0, 0.0)
                    push = (58 - dist) / 2
                    pos[a], pos[b] = (ax - ux * push, ay - uy * push), (bx + ux * push, by + uy * push)
    for sid, letter in marks:
        if sid in pos:
            sx, sy = pos[sid]
            ld.ellipse([sx - 22, sy - 22, sx + 22, sy + 22], fill=WHITE, outline=BLACK, width=2)
            _tag(ld, int(sx), int(sy), letter, 14)
    # One arrow per lettered marker, the SAME direction the panel header shows. It sits AHEAD of the marker (so its point
    # always faces away from the circle, never into it); if another marker or arrow is in the way it slides to the left or
    # right of the line of travel, or further out, but never behind.
    placed: list[tuple[float, float]] = [pos[s] for s, _ in marks if s in pos]
    for sid, _ in marks:
        b = _stop_bearing(data, sid) if sid in pos else None
        if b is None:
            continue
        a = math.radians(b)
        ux, uy = math.sin(a), -math.cos(a)
        nx_, ny_ = -uy, ux
        best = None
        for ahead, side in ((40.0, 0.0), (36.0, 26.0), (36.0, -26.0), (54.0, 0.0), (48.0, 30.0), (48.0, -30.0)):
            cx_, cy_ = pos[sid][0] + ux * ahead + nx_ * side, pos[sid][1] + uy * ahead + ny_ * side
            gap = min([math.hypot(cx_ - px_, cy_ - py_) for px_, py_ in placed if (px_, py_) != pos[sid]] or [99.0])
            if best is None or gap > best[0] + 1.0:
                best = (gap, cx_, cy_)
            if gap >= 34.0:
                best = (gap, cx_, cy_)
                break
        _heading_arrow(ld, best[1], best[2], b, dist=0.0, size=13.0)
        placed.append((best[1], best[2]))
    img.paste(layer, (ix0, iy0))
    # legend: one line sample per route
    lx, ly = x0 + 24, y1 - 26
    f = font(20, "medium")
    for i, r in enumerate(routes):
        gray, width, dashed = STYLES[i % len(STYLES)]
        if dashed:
            _dashed(d, [(lx, ly), (lx + 40, ly)], gray, width, *dashed)
        else:
            d.line([lx, ly, lx + 40, ly], fill=gray, width=width)
        d.text((lx + 50, ly), r.code, font=f, fill=BLACK, anchor="lm")
        lx += 50 + tw(d, r.code, f) + 26
    if lx < x1 - 190:
        d.text((x1 - 24, ly), "buses live", font=f, fill=DARK, anchor="rm")


# ============================================================================ layouts

def _map_aspect(ctx: Ctx) -> float:
    """Width / height of the map window (from `map_bounds`), so the panel can be cut to fit it instead of showing blank margins."""
    bounds = _bus_cfg(ctx).get("map_bounds")
    if bounds and len(bounds) == 4:
        south, west, north, east = (float(v) for v in bounds)
        return max(0.5, min(3.0, (east - west) * math.cos(math.radians((south + north) / 2)) / max(1e-6, north - south)))
    return 1.4


def _layout(ctx: Ctx, nstops: int) -> dict:
    """The map takes the full width and as much height as its window needs; clock, weather and the arrivals share the rest."""
    W, H = ctx.size
    area = (M, M, W - M, H - M - 8)
    aw, ah = area[2] - area[0], area[3] - area[1]
    asp = _map_aspect(ctx)
    out: dict = {}
    if ctx.landscape:
        total = ah - GAP
        mh = min(0.66 * total, aw / asp)
        out["map"], bottom = _split(area, False, [mh, total - mh])
        info, *arr = _split(bottom, True, [0.8] + [1.0] * nstops)
        out["clock"], out["weather"] = _split(info, False, [0.5, 0.5])
        out["arr"] = arr
    else:
        total = ah - 2 * GAP
        head, arr_h = 112, 345            # a slim header and just enough for four arrival rows; everything else is map
        head_box, out["map"], arr = _split(area, False, [head, total - head - arr_h, arr_h])
        out["clock"], out["weather"] = _split(head_box, True, [0.5, 0.5])
        out["arr"] = _split(arr, True, [1.0] * nstops)
    return out


def bus(ctx: Ctx) -> Image.Image:
    W, H = ctx.size
    img, d = new_canvas(W, H)
    cfg = _bus_cfg(ctx)
    stops = [str(s) for s in cfg.get("stops", [])]
    codes = [str(c).upper() for c in (cfg.get("map_routes") or cfg.get("routes", []))]
    data: BusData | None = getattr(ctx, "bus", None)
    if not stops or not codes:
        d.text((W // 2, H // 2), "Set [bus] stops and routes in config.toml", font=font(40, "light"), fill=MID, anchor="mm")
        return img
    boxes = _layout(ctx, len(stops))
    letters = "ABCDEFGH"
    my = [(sid, letters[i]) for i, sid in enumerate(stops)]
    _clock(d, boxes["clock"], ctx)
    _weather(d, boxes["weather"], ctx)
    pick = next((c for c in clusters(data.routes, codes) if c.key == ctx.bus_pick), None) if data and ctx.bus_pick else None
    if pick is None:   # default: A and B are your two stops
        marks = my
        _map(img, d, boxes["map"], ctx, data, my, codes, marks)
        for box, (sid, letter) in zip(boxes["arr"], my):
            _arrivals(d, box, ctx, data, sid, letter, _stop_bearing(data, sid))
    else:   # a tapped stop unit: A, B, ... move to ITS stops, and its panels take over the arrivals area
        ab = boxes["arr"]
        union = (min(b[0] for b in ab), min(b[1] for b in ab), max(b[2] for b in ab), max(b[3] for b in ab))
        stops = sorted(pick.stops, key=lambda st: (_stop_bearing(data, st.id) or 0.0))[:4]
        marks = [(st.id, letters[i]) for i, st in enumerate(stops)]
        _map(img, d, boxes["map"], ctx, data, my, codes, marks)
        if len(stops) <= 2:
            cells = _split(union, True, [1.0] * len(stops))
        else:
            cells = [c for row in _split(union, False, [1.0, 1.0]) for c in _split(row, True, [1.0, 1.0])]
        for box, (sid, letter) in zip(cells, marks):
            _arrivals(d, box, ctx, data, sid, letter, _stop_bearing(data, sid), arrow=True)
    extra = [f"{pick.name} · tap the map to close"] if pick is not None else []
    quiet = _quiet_until(ctx)
    if quiet and (data is None or data.age >= STALE_AFTER):
        extra.append(f"bus updates paused until {quiet}")
    elif data is None:
        extra.append("bus data loading")
    elif data.error and data.fetched_at == 0.0:
        extra.append(data.error)
    elif data.age >= STALE_AFTER:
        extra.append(f"bus data {int(data.age // 60)} min old" + (" · offline" if data.error else ""))
    elif data.failed:
        extra.append("routes down: " + " ".join(data.failed))
    footer(d, ctx, extra)
    return img


# ============================================================================ tap zones

TAP_RADIUS = 80   # pixels: how far from a stop a fingertip may land and still select it


def _setup(ctx: Ctx):
    cfg = _bus_cfg(ctx)
    stops = [str(x) for x in cfg.get("stops", [])]
    codes = [str(c).upper() for c in (cfg.get("map_routes") or cfg.get("routes", []))]
    return stops, codes, [(sid, "ABCDEFGH"[i]) for i, sid in enumerate(stops)]


def map_zone(ctx: Ctx, data: BusData | None) -> tuple[int, int, int, int] | None:
    """The tappable map area as per-mille of the screen (x0, y0, x1, y1), or None when there is no map to tap."""
    stops, codes, my = _setup(ctx)
    if not stops or not codes:
        return None
    geo = _geometry(ctx, _layout(ctx, len(stops))["map"], data, my, codes)
    if geo is None:
        return None
    W, H = ctx.size
    x0, y0, x1, y1 = geo.inner
    return x0 * 1000 // W, y0 * 1000 // H, x1 * 1000 // W, y1 * 1000 // H


def stop_zones(ctx: Ctx, data: BusData | None) -> list[tuple[Cluster, float, float]]:
    """Every stop unit (stops within a fingertip of each other are one) that is visible in the map, with its pixel position
    in the frame. Each one is a tap zone; see `hit_cluster`."""
    stops, codes, my = _setup(ctx)
    if not stops or not codes or data is None:
        return []
    geo = _geometry(ctx, _layout(ctx, len(stops))["map"], data, my, codes)
    if geo is None:
        return []
    ix0, iy0, ix1, iy1 = geo.inner
    out = []
    for c in clusters(data.routes, codes):
        px, py = geo.proj(c.lat, c.lon)
        if 0 <= px <= ix1 - ix0 and 0 <= py <= iy1 - iy0:
            out.append((c, px + ix0, py + iy0))
    return out


def hit_cluster(ctx: Ctx, data: BusData | None, tx: int, ty: int) -> Cluster | None:
    """The stop unit under a tap given as per-mille of the screen. The nearest unit within TAP_RADIUS pixels of any of its
    stops wins, so every unit owns a zone around its stops and nothing is unreachable behind a neighbour."""
    W, H = ctx.size
    x, y = tx * W / 1000.0, ty * H / 1000.0
    stops, codes, my = _setup(ctx)
    best, best_d = None, float(TAP_RADIUS)
    geo = _geometry(ctx, _layout(ctx, len(stops))["map"], data, my, codes) if stops and codes else None
    if geo is None:
        return None
    ix0, iy0, ix1, iy1 = geo.inner
    for c, cx, cy in stop_zones(ctx, data):
        pts = [(cx, cy)] + [(geo.proj(s.lat, s.lon)[0] + ix0, geo.proj(s.lat, s.lon)[1] + iy0) for s in c.stops]
        dist = min(math.hypot(x - px, y - py) for px, py in pts)
        if dist < best_d:
            best, best_d = c, dist
    return best
