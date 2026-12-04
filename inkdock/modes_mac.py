"""Performance mode for a Mac host: the PC layout's panel language, fed by a one-shot `MacSample` (static frame)."""
from __future__ import annotations

from PIL import Image

from .canvas import BLACK, DARK, LIGHT, MID, WHITE, dotted_rrect, fit, font, hbar, new_canvas, tw
from .mac_collect import MacSample
from .modes import Ctx, grid
from . import modes_media
from .modes_common import footer, performance_source_control, source_tag
from .widgets import HDR, _label, _value, arrow, panel_tile


def _dur(minutes: int | None) -> str:
    if minutes is None:
        return ""
    h, m = divmod(minutes, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _gb(v: float) -> str:
    return f"{v * 1024:.0f} MB" if v < 1 else f"{v:.1f} GB"


_SOURCES = {"spotify": "Spotify", "youtube": "YouTube", "music": "Music"}


def panel_now_playing(img, d, box, media, landscape: bool) -> None:
    """Cover art + title + artist in the panel style. Tall slot (landscape): art over text. Wide band (portrait): art left."""
    dotted_rrect(d, box)
    _label(d, box, "NOW PLAYING")
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if media is None or not getattr(media, "title", ""):
        d.text(((x0 + x1) // 2, (y0 + y1) // 2 + 20), "No media playing", font=font(34, "light"), fill=MID, anchor="mm")
        return
    source = _SOURCES.get(media.source, media.source.title() if media.source else "")
    state = "playing" if media.playing else "paused"
    _value(d, box, f"{source}  ·  {state}" if source else state)
    pad = 24
    title_f, artist_f = font(44 if landscape else 40, "medium"), font(30, "regular")

    def art_at(side: int, ax: int, ay: int) -> None:
        art = modes_media.dither_cover(media.image, (side, side))
        if art is not None:
            modes_media.paste_rounded(img, art.resize((side, side)) if art.size != (side, side) else art, (ax, ay))
            d.rounded_rectangle([ax, ay, ax + side, ay + side], modes_media.art_radius(side), outline=BLACK, width=2)
        else:   # no cover: a quiet placeholder with a music note
            d.rounded_rectangle([ax, ay, ax + side, ay + side], modes_media.art_radius(side), fill=LIGHT)
            cx, cy, u = ax + side // 2, ay + side // 2, side // 8
            d.line([cx + u, cy - 2 * u, cx + u, cy + u], fill=DARK, width=max(4, u // 3))
            d.line([cx + u, cy - 2 * u, cx + 2 * u + u // 2, cy - u], fill=DARK, width=max(4, u // 3))
            d.ellipse([cx - u, cy + u // 2, cx + u, cy + 2 * u], fill=DARK)

    if landscape:                      # tall slot: art on top, centred text below
        text_h = 2 * int(title_f.size * 1.2) + 14 + artist_f.size + 6
        side = max(80, min(w - 2 * pad, h - HDR - 18 - text_h))
        art_at(side, x0 + (w - side) // 2, y0 + HDR)
        y = y0 + HDR + side + 16
        for line in modes_media._wrap(d, media.title, title_f, w - 2 * pad, 2):
            d.text(((x0 + x1) // 2, y), line, font=title_f, fill=BLACK, anchor="mt")
            y += int(title_f.size * 1.2)
        if media.artist:
            d.text(((x0 + x1) // 2, y + 8), fit(d, media.artist, artist_f, w - 2 * pad), font=artist_f, fill=DARK, anchor="mt")
    else:                              # wide band: art left, text right, vertically centred
        side = max(80, h - HDR - 20)
        art_at(side, x0 + pad, y0 + HDR)
        tx, tw_ = x0 + pad + side + 28, w - 2 * pad - side - 28
        lines = modes_media._wrap(d, media.title, title_f, tw_, 2)
        block = len(lines) * int(title_f.size * 1.2) + (artist_f.size + 14 if media.artist else 0)
        y = y0 + HDR + max(0, (side - block) // 2)
        for line in lines:
            d.text((tx, y), line, font=title_f, fill=BLACK, anchor="la")
            y += int(title_f.size * 1.2)
        if media.artist:
            d.text((tx, y + 8), fit(d, media.artist, artist_f, tw_), font=artist_f, fill=DARK, anchor="la")


def panel_media(img, d, box, media, landscape: bool) -> None:
    """The slot's media preview: the SAME media card the PC's Weather view draws (modes_media.draw_media_card), inside this layout's
    panel frame with the source/state on the right. Nothing playing keeps the slot filled with a placeholder."""
    if not modes_media.has_track(media):
        panel_now_playing(img, d, box, None, landscape)
        return
    dotted_rrect(d, box)
    _label(d, box, "NOW PLAYING")
    source = _SOURCES.get(media.source, media.source.title() if media.source else "")
    state = "playing" if media.playing else "paused"
    _value(d, box, f"{source}  ·  {state}" if source else state)
    x0, y0, x1, y1 = box
    modes_media.draw_media_card(img, d, (x0 + 10, y0 + HDR - 6, x1 - 10, y1 - 8), media, frame=False)


def _row_label(d, x, y, text) -> None:
    d.text((x, y), text, font=font(26, "medium"), fill=DARK, anchor="lm")


def panel_memory(d, box, s: MacSample) -> None:
    dotted_rrect(d, box)
    _label(d, box, "MEMORY")
    _value(d, box, f"{s.ram_used_gb:.1f} / {s.ram_total_gb:.0f} GB")
    x0, y0, x1, y1 = box
    rows = [("RAM", s.ram_pct / 100, f"{s.ram_pct:.0f}%"),
            ("SWAP", s.swap_used_gb / max(s.swap_total_gb, 4.0), _gb(s.swap_used_gb)),
            ("PRESSURE", {"Normal": 0.15, "Warning": 0.6, "Critical": 1.0}.get(s.pressure, 0.15), s.pressure)]
    top, rh = y0 + HDR - 6, (y1 - y0 - HDR - 10) / 3
    bx0 = x0 + 22 + 140
    for i, (name, frac, txt) in enumerate(rows):
        cy = int(top + rh * (i + 0.5))
        _row_label(d, x0 + 22, cy, name)
        vf = font(26, "regular")
        vw = tw(d, txt, vf)
        d.text((x1 - 22, cy), txt, font=vf, fill=BLACK, anchor="rm")
        if x1 - 22 - vw - 16 - bx0 > 60:
            hbar(d, bx0, cy - 11, x1 - 22 - vw - 16 - bx0, 22, frac)


def _mem(mb: float) -> str:
    return f"{mb / 1024:.1f} GB" if mb >= 1024 else f"{mb:.0f} MB"


def panel_top(d, box, s: MacSample) -> None:
    dotted_rrect(d, box)
    _label(d, box, "TOP APPS")
    _value(d, box, "memory")
    x0, y0, x1, y1 = box
    top, rh = y0 + HDR - 6, (y1 - y0 - HDR - 10) / 3
    total = max(1.0, s.ram_total_gb * 1024)    # bars are a share of all RAM
    for i in range(3):
        cy = int(top + rh * (i + 0.5))
        if i >= len(s.top):
            d.text((x0 + 22, cy), "–", font=font(28, "light"), fill=LIGHT, anchor="lm")
            continue
        name, mb = s.top[i]
        d.text((x0 + 22, cy), str(i + 1), font=font(26, "medium"), fill=MID, anchor="lm")
        vf = font(28, "regular")
        vt = _mem(mb)
        d.text((x1 - 22, cy), vt, font=vf, fill=BLACK, anchor="rm")
        name_w = int((x1 - x0) * 0.36)
        d.text((x0 + 58, cy), fit(d, name, font(28, "regular"), name_w), font=font(28, "regular"), fill=BLACK, anchor="lm")
        bx0, bx1 = x0 + 58 + name_w + 12, x1 - 22 - tw(d, vt, vf) - 14
        if bx1 - bx0 > 50:
            hbar(d, bx0, cy - 10, bx1 - bx0, 20, mb / total)


def panel_net_total(d, box, s: MacSample) -> None:
    dotted_rrect(d, box)
    _label(d, box, "NETWORK")
    x0, y0, x1, y1 = box
    rows_h = (y1 - y0 - HDR - 10) // 2
    for i, (up, gb) in enumerate(((False, s.net_down_gb), (True, s.net_up_gb))):
        ry = y0 + HDR - 4 + i * rows_h
        rh = rows_h - 4
        arrow(d, x0 + 22, ry + rh // 2 - 11, 22, up)
        num, unit = (f"{gb:.1f}", "GB") if gb >= 1 else (f"{gb * 1024:.0f}", "MB")
        vf = font(max(30, min(60, int(rh * 0.62))), "light")
        d.text((x0 + 56, ry + rh // 2), num, font=vf, fill=BLACK, anchor="lm")
        d.text((x0 + 56 + tw(d, num, vf) + 8, ry + rh // 2 + 8), unit, font=font(20), fill=DARK, anchor="lm")
    d.text((x1 - 22, y1 - 16), "since boot", font=font(20), fill=DARK, anchor="rs")


def battery_icon(d, x, y, w, h, pct: float, charging: bool) -> None:
    """The macOS menu-bar battery: rounded outline, nub on the right, a fill that follows the level and a bolt when charging."""
    stroke = max(3, h // 18)
    nub_w, nub_h = max(6, h // 7), h * 2 // 5
    body_w = w - nub_w - 2
    r = h * 3 // 10
    d.rounded_rectangle([x, y, x + body_w, y + h], radius=r, outline=BLACK, width=stroke)
    d.rounded_rectangle([x + body_w + 2, y + (h - nub_h) // 2, x + body_w + 2 + nub_w, y + (h + nub_h) // 2],
                        radius=nub_w // 2, fill=BLACK)
    pad = stroke + max(2, h // 18)
    inner_w = body_w - 2 * pad
    fill_w = int(inner_w * max(0.0, min(1.0, pct / 100)))
    if fill_w > 0:
        d.rounded_rectangle([x + pad, y + pad, x + pad + max(fill_w, h // 4), y + h - pad],
                            radius=max(2, r - pad), fill=BLACK)
    if charging:   # white-filled, black-edged bolt so it reads on both the filled and the empty part
        cx, cy, u = x + body_w // 2, y + h // 2, h / 100
        pts = [(cx + 4 * u, cy - 40 * u), (cx - 22 * u, cy + 6 * u), (cx - 3 * u, cy + 6 * u),
               (cx - 8 * u, cy + 40 * u), (cx + 22 * u, cy - 8 * u), (cx + 3 * u, cy - 8 * u)]
        d.polygon(pts, fill=WHITE, outline=BLACK, width=max(2, h // 30))


def panel_battery(d, box, s: MacSample) -> None:
    dotted_rrect(d, box)
    _label(d, box, "BATTERY")
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    charging = s.batt_state in ("charging", "charged", "ac")
    pct = s.batt_pct or 0
    txt = f"{pct:.0f}%"
    area_y0, area_y1 = y0 + HDR - 6, y1 - int(h * 0.20)
    ih = min(int((area_y1 - area_y0) * 0.46), int(w * 0.22))
    iw = int(ih * 1.9)
    vf = font(max(40, min(86, int(ih * 1.05))), "light")
    gap = 18
    total = iw + gap + tw(d, txt, vf)
    if total > w - 40:   # narrow tile: icon over the number
        iy = area_y0 + 6
        battery_icon(d, (x0 + x1 - iw) // 2, iy, iw, ih, pct, charging)
        d.text(((x0 + x1) // 2, iy + ih + 10 + vf.size // 2), txt, font=vf, fill=BLACK, anchor="mm")
    else:
        cy = (area_y0 + area_y1) // 2
        sx = (x0 + x1 - total) // 2
        battery_icon(d, sx, cy - ih // 2, iw, ih, pct, charging)
        d.text((sx + iw + gap, cy), txt, font=vf, fill=BLACK, anchor="lm")
    d.text(((x0 + x1) // 2, y1 - int(h * 0.11)), fit(d, _battery_sub(s), font(22), w - 30), font=font(22), fill=DARK, anchor="mm")


def _charger(s: MacSample) -> tuple[str, str, str]:
    """(value, unit, sub-line) for the CHARGER tile: adapter rating when plugged in, else current power use."""
    if s.charger_w is not None or s.batt_state in ("charging", "charged", "ac"):
        value = f"{s.charger_w}" if s.charger_w else "–"
        state = {"charging": "charging", "charged": "fully charged"}.get(s.batt_state, "plugged in")
        extra = f"  ·  {s.power_in_w:.0f} W in" if s.power_in_w else ""
        return value, "W" if s.charger_w else "", state + extra
    if s.system_w:   # no charger: show what the Mac is using right now
        return f"{s.system_w:.1f}", "W", "on battery"
    return "–", "", "on battery"


def _battery_sub(s: MacSample) -> str:
    bits = []
    if s.batt_state == "charging":
        bits.append(f"{_dur(s.batt_minutes)} to full" if s.batt_minutes else "charging")   # the bolt already says charging
    elif s.batt_state in ("charged", "ac"):
        bits.append("plugged in")
    elif s.batt_minutes:
        bits.append(f"{_dur(s.batt_minutes)} left")
    else:
        bits.append("on battery")
    if s.batt_health is not None:
        bits.append(f"{s.batt_health:.0f}% health")
    return "  ·  ".join(bits)


def _cpu_gpu_tiles(d, p, s: MacSample) -> None:
    ncore = len(s.cores)
    panel_tile(d, p["cpu"], "CPU", f"{s.cpu_util:.0f}", "%", f"{ncore} cores · busiest {max(s.cores, default=0):.0f}%")
    if s.gpu_util is not None:
        panel_tile(d, p["gpu"], "GPU", f"{s.gpu_util:.0f}", "%", (s.chip or "Apple silicon"))
    else:
        panel_tile(d, p["gpu"], "GPU", "n/a", "", "not readable")
    if s.die_temp is not None:
        panel_tile(d, p["temp"], "TEMPERATURE", f"{s.die_temp:.0f}", "°C", f"processor · peak {s.die_temp_max:.0f}°")
    else:
        panel_tile(d, p["temp"], "THERMAL", s.thermal, "", "pressure level")
    spinning = [f for f in s.fans if f[0] >= f[1] + 0.1 * max(0.0, f[2] - f[1])]   # clearly above idle: the fans have actually kicked in
    if spinning:
        rpm = max(f[0] for f in s.fans)
        panel_tile(d, p["fan"], "FANS", f"{rpm:.0f}", "rpm", f"{len(s.fans)} fans · max {max(f[2] for f in s.fans):.0f}")
        return
    free, total = s.disk_free_gb, s.disk_total_gb
    big = free >= 1000
    panel_tile(d, p["fan"], "DISK", f"{free / 1000:.1f}" if big else f"{free:.0f}", "TB" if big else "GB",
               f"free of {total / 1000:.1f} TB" if total >= 1000 else f"free of {total:.0f} GB")


def performance(ctx: Ctx) -> Image.Image:
    W, H = ctx.size
    img, d = new_canvas(W, H)
    s: MacSample | None = ctx.mac
    if s is None:
        d.text((W // 2, H // 2), "Mac data unavailable", font=font(44, "light"), fill=MID, anchor="mm")
        return img
    if not ctx.perf_sources_available:
        source_tag(d, ctx, "Mac")

    if ctx.landscape:
        c = grid(W, H, 4, [1, 1, 1, 1])
        p = dict(cores=c(0, 0, 2, 2), cpu=c(2, 0), gpu=c(3, 0), temp=c(2, 1), batt=c(3, 1), time=c(0, 2), net=c(1, 2), mem=c(2, 2, 2),
                 chg=c(0, 3), fan=c(1, 3), top=c(2, 3, 2))
    else:
        c = grid(W, H, 2, [0.12, 0.12, 0.12, 0.22, 0.14, 0.14, 0.14])
        p = dict(batt=c(0, 0), chg=c(1, 0), cpu=c(0, 1), gpu=c(1, 1), temp=c(0, 2), fan=c(1, 2), cores=c(0, 3, 2), mem=c(0, 4, 2),
                 top=c(0, 5, 2), time=c(0, 6), net=c(1, 6))

    panel_media(img, d, p["cores"], ctx.media, ctx.landscape)
    if s.batt_pct is not None:
        panel_battery(d, p["batt"], s)
    else:
        panel_tile(d, p["batt"], "POWER", "AC", "", "no battery")
    value, unit, sub = _charger(s)
    panel_tile(d, p["chg"], "CHARGER", value, unit, sub)
    _cpu_gpu_tiles(d, p, s)
    panel_memory(d, p["mem"], s)
    panel_top(d, p["top"], s)
    now = ctx.now
    hour = now.strftime("%H") if ctx.h24 else str(now.hour % 12 or 12)
    panel_tile(d, p["time"], "TIME", f"{hour}:{now.strftime('%M')}", "" if ctx.h24 else now.strftime("%p"),
               f"{now.strftime('%A')}  ·  {now.strftime('%b')} {now.day}")
    panel_net_total(d, p["net"], s)
    footer(d, ctx)
    performance_source_control(d, ctx)
    return img
