"""The Weather view (with the now-playing card) and the forecast strip."""
from __future__ import annotations

import math

from PIL import Image

from . import modes_media, weather as wx
from .canvas import BLACK, DARK, MID, dotted_line, dotted_rrect, fit, font, new_canvas, tw
from .icons import draw_icon
from .modes import Ctx, M, grid
from .widgets import fit_font, panel_tile
from .modes_common import footer, hhmm, temp_unit, unavailable, wind_unit


def forecast_strip(d, box, days, n, ctx: Ctx, skip_today=True) -> None:
    x0, y0, x1, y1 = box
    days = [x for x in days if not (skip_today and x.day == ctx.now.date())][:n]
    if not days:
        return
    cw = (x1 - x0) / len(days)
    h = y1 - y0
    for i, dy in enumerate(days):
        cx = int(x0 + cw * (i + 0.5))
        d.text((cx, y0 + int(h * 0.10)), dy.day.strftime("%a"), font=font(24, "medium"), fill=DARK, anchor="mm")
        draw_icon(d, dy.kind, cx, y0 + int(h * 0.42), min(cw * 0.62, h * 0.38))
        d.text((cx, y0 + int(h * 0.74)), wx.temp(dy.hi_c, temp_unit(ctx)), font=font(28, "medium"), fill=BLACK, anchor="mm")
        d.text((cx, y0 + int(h * 0.90)), wx.temp(dy.lo_c, temp_unit(ctx)), font=font(24), fill=MID, anchor="mm")


def weather_hero(d, box, ctx: Ctx) -> None:
    """Shown in place of the (empty) now-playing card: big icon, conditions and the numbers the card never had room for."""
    w = ctx.weather
    cur, today = w.current, (w.days[0] if w.days else None)
    dotted_rrect(d, box)
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    cx = (x0 + x1) // 2
    isz = int(min(bw * 0.55, bh * 0.36))
    draw_icon(d, cur.kind, cx, y0 + 30 + isz // 2, isz, night=not cur.is_day)
    desc_y = y0 + 30 + isz + 34
    df = fit_font(d, cur.desc, bw - 60, 64, "medium", 30)
    d.text((cx, desc_y), cur.desc, font=df, fill=BLACK, anchor="mm")
    tu, wu = temp_unit(ctx), wind_unit(ctx)
    stats = [("FEELS LIKE", wx.temp(cur.feels_c, tu)),
             ("HUMIDITY", "–" if cur.humidity is None else f"{cur.humidity:.0f}%"),
             ("WIND", wx.wind(cur.wind_kmh, wu))]
    if today:
        stats += [("HIGH / LOW", f"{wx.temp(today.hi_c, tu)} / {wx.temp(today.lo_c, tu)}"),
                  ("RAIN", "–" if today.pop is None else f"{today.pop:.0f}%"),
                  ("SUN", f"{hhmm(today.sunrise, ctx.h24)} – {hhmm(today.sunset, ctx.h24)}")]
    cols = 3 if ctx.landscape else 2
    rows = math.ceil(len(stats) / cols)
    gy0, gy1 = desc_y + 44, y1 - 22
    rh = (gy1 - gy0) / max(1, rows)
    cw_ = (bw - 40) / cols
    lab_f, val_f = font(22, "medium"), font(34, "regular")
    for i, (lab, val) in enumerate(stats):
        r_, c_ = divmod(i, cols)
        sx = int(x0 + 20 + cw_ * (c_ + 0.5))
        sy = int(gy0 + rh * r_)
        d.text((sx, sy + int(rh * 0.28)), lab, font=lab_f, fill=DARK, anchor="mm")
        d.text((sx, sy + int(rh * 0.68)), fit(d, val, val_f, int(cw_ - 12)), font=val_f, fill=BLACK, anchor="mm")


def _media_active(media) -> bool:
    return bool(media is not None and getattr(media, "title", ""))


def _condition(d, cur, loc: str, x: int, top: int, icon: int, size: int) -> int:
    """Icon over the condition (and the place, if given), centred on a column starting at `x`; `top` is the icon's centre.
    Returns the column's right edge."""
    df = fit_font(d, cur.desc, 320, size, "medium", 20)
    lf = font(21)
    w = max(icon, tw(d, cur.desc, df), tw(d, fit(d, loc, lf, 320), lf) if loc else 0)
    cx = x + w // 2
    draw_icon(d, cur.kind, cx, top, icon, night=not cur.is_day)
    d.text((cx, top + icon // 2 + 30), cur.desc, font=df, fill=BLACK, anchor="mm")
    if loc:
        d.text((cx, top + icon // 2 + 30 + size // 2 + 22), fit(d, loc, lf, 320), font=lf, fill=DARK, anchor="mm")
    return x + w


def _day_stats(ctx: Ctx):
    cur, today = ctx.weather.current, (ctx.weather.days[0] if ctx.weather.days else None)
    rain = "–" if today is None or today.pop is None else f"{today.pop:.0f}%"
    items = [("RAIN ODDS", rain), ("WIND", wx.wind(cur.wind_kmh, wind_unit(ctx)))]   # chance of rain today (humidity moved to the temperature tile)
    if today:
        items += [("SUNRISE", hhmm(today.sunrise, ctx.h24)), ("SUNSET", hhmm(today.sunset, ctx.h24))]
    return items


def _stats_block(d, box, items, label_px: int, value_px: int) -> None:
    """Small 2-column grid of label/value pairs that fills the otherwise empty part of the date row."""
    x0, y0, x1, y1 = box
    if x1 - x0 < 140:
        return
    dotted_line(d, (x0 - 30, y0 + 4), (x0 - 30, y1 - 4))
    cols = 2 if x1 - x0 >= 260 else 1
    rows = max(1, -(-len(items) // cols))
    cw, rh = (x1 - x0) / cols, (y1 - y0) / rows
    lf, vf = font(label_px, "medium"), font(value_px, "regular")
    for i, (lab, val) in enumerate(items):
        r, c = divmod(i, cols)
        sx, sy = int(x0 + cw * c), int(y0 + rh * r)
        d.text((sx, sy + int(rh * 0.30)), lab, font=lf, fill=DARK, anchor="lm")
        d.text((sx, sy + int(rh * 0.70)), fit(d, val, vf, int(cw - 16)), font=vf, fill=BLACK, anchor="lm")


def weather(ctx: Ctx) -> Image.Image:
    W, H = ctx.size
    img, d = new_canvas(W, H)
    w = ctx.weather
    if w is None:
        modes_media.draw_media_card(img, d, (M, M, W - M, H - M - 48), ctx.media)
        footer(d, ctx, ["weather unavailable"])
        return img
    cur, today = w.current, (w.days[0] if w.days else None)
    tu = temp_unit(ctx)
    tnum = wx.temp(cur.temp_c, tu).replace("°", "")
    rain = f"{cur.humidity:.0f}% humidity" if cur.humidity is not None else ""
    feels = f"feels like {wx.temp(cur.feels_c, tu)}" if cur.feels_c is not None else ""
    temp_sub = "  ·  ".join(part for part in (rain, feels) if part)
    unit = "°F" if tu == "fahrenheit" else "°C"
    loc = ctx.cfg.get("location", {}).get("name", "")
    now = ctx.now
    time_hour = now.strftime("%H") if ctx.h24 else str(now.hour % 12 or 12)
    time_value = f"{time_hour}:{now.strftime('%M')}"
    time_unit = "" if ctx.h24 else now.strftime("%p")

    if ctx.landscape:
        c = grid(W, H, 3, [2.5, 0.8])
        ib = c(0, 0, 2)
        if _media_active(ctx.media):
            modes_media.draw_media_card(img, d, ib, ctx.media)
        else:
            weather_hero(d, ib, ctx)
        x0, y0, x1, y1 = c(2, 0)
        th = (y1 - y0 - 18) // 2
        panel_tile(d, (x0, y0, x1, y0 + th), "LOCAL TIME", time_value, time_unit)
        panel_tile(d, (x0, y0 + th + 18, x1, y1), "TEMPERATURE", tnum, unit, temp_sub, sub_fill=BLACK)
        b0, b1, b2 = c(0, 1), c(1, 1), c(2, 1)
        day_f, date_f = font(100, "medium"), font(28)
        date_s = f"{now.strftime('%b')} {now.day}, {now.year}"
        d.text((b0[0] + 8, b0[1] + 4), now.strftime("%a"), font=day_f, fill=BLACK)
        d.text((b0[0] + 12, b0[1] + 130), date_s, font=date_f, fill=DARK)
        # the condition sits right beside the date, not centred in the next column (that left a wide gap)
        gx = b0[0] + 12 + max(tw(d, now.strftime("%a"), day_f), tw(d, date_s, date_f)) + 70
        edge = _condition(d, cur, loc, gx, b0[1] + 62, 90, 32)
        _stats_block(d, (edge + 70, b0[1] + 22, b1[2] - 14, b0[3] - 22), _day_stats(ctx), 21, 36)
        dotted_rrect(d, b2)
        forecast_strip(d, (b2[0] + 10, b2[1] + 14, b2[2] - 10, b2[3] - 14), w.days, 3, ctx)
    else:
        c = grid(W, H, 2, [1.95, 0.67, 0.48, 0.97])
        ib = c(0, 0, 2)
        if _media_active(ctx.media):
            modes_media.draw_media_card(img, d, ib, ctx.media)
        else:
            weather_hero(d, ib, ctx)
        panel_tile(d, c(0, 1), "LOCAL TIME", time_value, time_unit)
        panel_tile(d, c(1, 1), "TEMPERATURE", tnum, unit, temp_sub, sub_fill=BLACK)
        r = c(0, 2, 2)
        d.text((r[0] + 8, r[1] + 4), now.strftime("%a"), font=font(72, "medium"), fill=BLACK)
        day_f, date_f = font(72, "medium"), font(22)
        date_s = f"{now.strftime('%b')} {now.day}, {now.year}"
        d.text((r[0] + 12, r[1] + 82), date_s, font=date_f, fill=DARK)
        left_w = max(tw(d, now.strftime("%a"), day_f), tw(d, date_s, date_f))
        if loc:
            left_w = max(left_w, min(tw(d, loc, font(20)), 230))
            d.text((r[0] + 12, r[1] + 120), fit(d, loc, font(20), left_w), font=font(20), fill=DARK)
        gx = r[0] + 12 + left_w + 60
        edge = _condition(d, cur, "", gx, r[1] + 42, 80, 28)
        _stats_block(d, (edge + 60, r[1] + 14, r[2] - 14, r[3] - 14), _day_stats(ctx), 20, 30)
        f = c(0, 3, 2)
        dotted_rrect(d, f)
        forecast_strip(d, (f[0] + 10, f[1] + 14, f[2] - 10, f[3] - 14), w.days, 5, ctx)
    footer(d, ctx, [f"weather: {w.provider}"])
    return img
