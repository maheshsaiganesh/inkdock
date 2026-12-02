"""Agenda (events + reminders), Week and Day views, landscape and portrait."""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta

from PIL import Image

from . import weather as wx
from .calendar_src import Event, Reminder, events_by_day, sort_reminders
from .canvas import BLACK, DARK, LIGHT, MID, PALE, WHITE, dotted_line, fit, font, new_canvas, tw
from .icons import draw_icon
from .modes import Ctx, M, fmt_time
from .modes_common import footer, section, temp_unit, unavailable


REM_ROW, REM_HEAD = 66, 34          # px per reminder row / per due-date group heading


def _pick(evs: list[Event], cap: int, now: datetime, today: bool) -> list[Event]:
    """Events to draw in `cap` rows. On overflow one row is kept for '+N more' and FINISHED events are dropped first, so the
    list never hides what is still ahead while keeping what is already over."""
    if len(evs) <= cap:
        return list(evs)
    k = max(1, cap - 1)

    def past(e: Event) -> bool:
        return today and not e.all_day and e.end < now

    live = [e for e in evs if not past(e)]
    done = [e for e in evs if past(e)]
    keep = live[:k]
    room = k - len(keep)
    if room > 0:
        keep += done[-room:]
    ids = {id(e) for e in keep}
    return [e for e in evs if id(e) in ids]


def _share(needs: list[int], total: int) -> list[int]:
    """Split `total` pixels between sections: nobody gets more than they need, spare space goes to whoever still wants it."""
    out = [0] * len(needs)
    left = total
    active = [i for i, n in enumerate(needs) if n > 0]
    while active and left > 0:
        share = left // len(active)
        if share <= 0:
            break
        nxt = []
        for i in active:
            give = min(share, needs[i] - out[i])
            out[i] += give
            left -= give
            if out[i] < needs[i]:
                nxt.append(i)
        active = nxt
    return out


def _rem_due_label(r: Reminder, today: date, h24: bool) -> tuple[str, bool]:
    if r.due is None:
        return "", False
    dd = r.due.date()
    t = fmt_time(r.due, h24) if r.has_time else ""
    if dd < today:
        return "Overdue", True
    if dd == today:
        return ("Today " + t).strip(), False
    if dd == today + timedelta(days=1):
        return ("Tomorrow " + t).strip(), False
    return (r.due.strftime("%a") + " " + t).strip(), False


def _rem_group(r: Reminder, today: date) -> str:
    if r.due is None:
        return "NO DATE"
    dd = r.due.date()
    return "OVERDUE" if dd < today else "TODAY" if dd == today else "TOMORROW" if dd == today + timedelta(days=1) else "THIS WEEK"


def _rem_groups(rems: list[Reminder], today: date) -> list[tuple[str, list[Reminder]]]:
    order = ("OVERDUE", "TODAY", "TOMORROW", "THIS WEEK", "NO DATE")
    out = {g: [] for g in order}
    for r in rems:
        out[_rem_group(r, today)].append(r)
    return [(g, out[g]) for g in order if out[g]]


def _rem_priority(r: Reminder) -> str:
    return "High" if r.priority and r.priority <= 4 else "Medium" if r.priority == 5 else ""


def _rem_when(r: Reminder, today: date, h24: bool) -> tuple[str, bool]:
    """Short text for the right-hand column and whether it is an overdue pill: '3 d late', '5p', 'Fri 3p', 'Today'."""
    if r.due is None:
        return "", False
    dd, t = r.due.date(), (fmt_time(r.due, h24) if r.has_time else "")
    if dd < today:
        n = (today - dd).days
        return (f"{n} d late" if n > 1 else "yesterday"), True
    if dd == today:
        return t or "Today", False
    if dd == today + timedelta(days=1):
        return t or "Tomorrow", False
    return (r.due.strftime("%a") + " " + t).strip(), False


def _reminder_panel(d, x, y, w, max_y, rems: list[Reminder], ctx: Ctx, cols: int = 1) -> int:
    """Reminders grouped by when they are due, flowing down `cols` columns. Each row: circle (with ! when high priority), title, list +
    priority underneath, and the due time on the right (overdue ones as a black 'N d late' pill, the way ALL DAY events are marked).
    Space is shared between the groups so a long overdue list cannot push today's items off the screen; what does not fit is counted in
    '+ N more' (undated ones only get rows once every dated group is fully shown, otherwise they are summarised in one line)."""
    f_n, f_s, f_r = font(28, "regular"), font(20, "regular"), font(22, "medium")
    if not rems:
        d.text((x + 4, y + 8), "All clear", font=font(26, "light"), fill=MID)
        return y + 50
    today = ctx.now.date()
    groups = _rem_groups(rems, today)
    gap = 56
    colw = (w - gap * (cols - 1)) // cols
    col_h = max_y - y
    capacity = col_h * cols - (REM_ROW * (cols - 1))      # a column break can waste up to one row
    quota = {g: 0 for g, _ in groups}
    sizes = {g: len(items) for g, items in groups}

    def height() -> int:
        return (sum(REM_HEAD + quota[g] * REM_ROW + (30 if quota[g] < sizes[g] else 0) for g, _ in groups if quota[g] > 0)
                + (34 if any(quota[g] == 0 for g, _ in groups) else 0))

    priority = [g for g in ("TODAY", "OVERDUE", "TOMORROW", "THIS WEEK", "NO DATE") if g in quota]
    grew = True
    while grew:                                  # hand out rows one at a time, most urgent group first, while they fit
        grew = False
        for g in priority:
            if g == "NO DATE" and any(quota[o] < sizes[o] for o in quota if o != "NO DATE"):
                continue
            if quota[g] < sizes[g]:
                quota[g] += 1
                if height() > capacity:
                    quota[g] -= 1
                else:
                    grew = True

    # lines in reading order: ("head", text) / ("row", reminder) / ("more", n) / ("hidden", text)
    lines: list[tuple] = []
    hidden = []
    for g, items in groups:
        n = quota[g]
        if n <= 0:
            hidden.append(f"{len(items)} {g.lower()}")
            continue
        lines.append(("head", g, len(items)))
        lines += [("row", r) for r in items[:n]]
        if n < len(items):
            lines.append(("more", len(items) - n))
    if hidden:
        lines.append(("hidden", "+ " + "  ·  ".join(hidden)))

    def lh(ln) -> int:
        return REM_HEAD if ln[0] == "head" else REM_ROW if ln[0] == "row" else 30 if ln[0] == "more" else 34

    # distribute into columns (a heading never ends a column; a group that continues gets its heading again)
    columns: list[list[tuple]] = [[] for _ in range(cols)]
    ci, used, cur = 0, 0, None
    for i, ln in enumerate(lines):
        need = lh(ln) + (REM_ROW if ln[0] == "head" else 0)
        if used + need > col_h and ci < cols - 1 and columns[ci]:
            ci, used = ci + 1, 0
            if ln[0] in ("row", "more") and cur is not None:
                columns[ci].append(("head", cur[0] + " (cont.)", cur[1])); used += REM_HEAD
        if ln[0] == "head":
            cur = (ln[1], ln[2])
        columns[ci].append(ln)
        used += lh(ln)

    rwid = 128                                    # right-hand column of each reminder row
    end_y = y
    for c, col in enumerate(columns):
        cx = x + c * (colw + gap)
        if c:
            d.line([cx - gap // 2, y, cx - gap // 2, max_y], fill=LIGHT, width=1)
        cy = y
        for ln in col:
            if ln[0] == "head":
                label = f"{ln[1]}  ·  {ln[2]}"
                if cy > y:
                    cy += 8                       # air between groups
                d.text((cx, cy), label, font=font(19, "medium"), fill=MID)
                dotted_line(d, (cx + tw(d, label, font(19, "medium")) + 14, cy + 13), (cx + colw, cy + 13), fill=LIGHT)
            elif ln[0] == "row":
                r = ln[1]
                when, pill = _rem_when(r, today, ctx.h24)
                d.ellipse([cx + 2, cy + 12, cx + 26, cy + 36], outline=BLACK, width=3)
                if _rem_priority(r) == "High":
                    d.text((cx + 14, cy + 25), "!", font=font(20, "bold"), fill=BLACK, anchor="mm")
                room = colw - 42 - (rwid if when else 0)
                d.text((cx + 42, cy + 6), fit(d, r.title, f_n, room), font=f_n, fill=BLACK)
                sub = "  ·  ".join(p for p in (r.list if r.list and r.list != "Reminders" else "", _rem_priority(r)) if p)
                if r.due is not None and r.due.date() < today:
                    sub = "  ·  ".join(p for p in (sub, "due " + r.due.strftime("%a %b ") + str(r.due.day)) if p)
                if sub:
                    d.text((cx + 42, cy + 38), fit(d, sub, f_s, room), font=f_s, fill=DARK)
                if when:
                    if pill:
                        pw = tw(d, when, f_r) + 24
                        d.rounded_rectangle([cx + colw - pw, cy + 8, cx + colw, cy + 44], radius=8, fill=BLACK)
                        d.text((cx + colw - pw // 2, cy + 26), when, font=f_r, fill=WHITE, anchor="mm")
                    else:
                        d.text((cx + colw, cy + 26), when, font=f_r, fill=DARK, anchor="rm")
            elif ln[0] == "more":
                d.text((cx + 4, cy), f"+ {ln[1]} more", font=font(20), fill=DARK)
            else:
                d.text((cx + 4, cy + 4), ln[1], font=font(20), fill=DARK)
            cy += lh(ln)
        end_y = max(end_y, cy)
    return end_y


def _rem_summary(rems: list[Reminder], today: date) -> str:
    late = sum(1 for r in rems if r.due is not None and r.due.date() < today)
    return f"{len(rems)} open" + (f"  ·  {late} overdue" if late else "") if rems else ""


def agenda(ctx: Ctx) -> Image.Image:
    """The Reminders screen (the calendar tab's 4th view): the whole screen is reminders, grouped by due date. Events live in Day/Week/Month."""
    W, H = ctx.size
    img, d = new_canvas(W, H)
    now = ctx.now
    if ctx.cal is None:
        unavailable(d, ctx, "Reminders")
        return img
    today = now.date()
    rems = sort_reminders(ctx.cal.reminders, today)
    # reminders due after next week are noise on a glance screen; undated ones go last
    rems = [r for r in rems if r.due is None or r.due.date() <= today + timedelta(days=7)]
    open_all = sort_reminders(ctx.cal.reminders, today)

    d.text((M + 4, M - 6), "Reminders", font=font(74, "medium"), fill=BLACK)
    summary = _rem_summary(open_all, today)
    d.text((M + 8, M + 82), f"{now.strftime('%A')}, {now.strftime('%B')} {now.day}" + (f"   ·   {summary}" if summary else ""),
           font=font(34, "light"), fill=DARK)
    if ctx.weather:
        wcur = ctx.weather.current
        draw_icon(d, wcur.kind, W - M - 150, M + 50, 110, night=not wcur.is_day)
        d.text((W - M - 80, M + 50), wx.temp(wcur.temp_c, temp_unit(ctx)), font=font(54, "light"), fill=BLACK, anchor="lm")
    top = M + 150
    d.line([M, top - 14, W - M, top - 14], fill=BLACK, width=2)
    _reminder_panel(d, M, top + 6, W - 2 * M, H - M - 44, rems, ctx, cols=2 if ctx.landscape else 1)
    footer(d, ctx)
    return img


def week(ctx: Ctx) -> Image.Image:
    W, H = ctx.size
    img, d = new_canvas(W, H)
    now = ctx.now
    if ctx.cal is None:
        unavailable(d, ctx, "Calendar")
        return img
    mode = ctx.cfg.get("calendar", {}).get("week_start", "today")
    today = now.date()
    first = today - timedelta(days=today.weekday()) if mode == "monday" else (
        today - timedelta(days=(today.weekday() + 1) % 7) if mode == "sunday" else today)
    by_day = events_by_day(ctx.cal.events, first, 7)
    wdays = {x.day: x for x in (ctx.weather.days if ctx.weather else [])}
    f_ev, f_evb = font(21 if ctx.landscape else 24, "regular"), font(21 if ctx.landscape else 24, "medium")

    def day_events(x, y, w, ymax, day):
        evs = by_day[day]
        lh = 30 if ctx.landscape else 32
        per = (2 * lh - 4) if ctx.landscape else lh    # landscape timed events take two lines (time, then title)
        nlines = max(1, int((ymax - y) // per))
        shown = _pick(evs, nlines, now, day == today)
        for ev in shown:
            past = day == today and not ev.all_day and ev.end < now
            col = MID if past else BLACK
            if ev.all_day:
                t = fit(d, ev.title, f_evb, w - 16)
                d.rounded_rectangle([x, y + 1, x + tw(d, t, f_evb) + 14, y + lh - 4], radius=6, fill=MID if past else BLACK)
                d.text((x + 7, y + 1), t, font=f_evb, fill=WHITE)
            elif ctx.landscape:
                d.text((x, y), fmt_time(ev.start, ctx.h24), font=f_evb, fill=col)
                y += lh - 6
                d.text((x, y), fit(d, ev.title, f_ev, w), font=f_ev, fill=col)
                y += 2
            else:
                t = fmt_time(ev.start, ctx.h24)
                d.text((x, y), t, font=f_evb, fill=col)
                tx = x + max(92, tw(d, t, f_evb) + 12)
                d.text((tx, y), fit(d, ev.title, f_ev, w - (tx - x)), font=f_ev, fill=col)
            y += lh
        if len(evs) > len(shown):
            d.text((x, y), f"+ {len(evs) - len(shown)} more", font=f_ev, fill=DARK)

    if ctx.landscape:
        cw = (W - 2 * M) / 7
        for i in range(7):
            day = first + timedelta(days=i)
            x0 = int(M + cw * i)
            is_today = day == today
            box = (x0 + 4, M, int(x0 + cw - 4), M + 150)
            if is_today:
                d.rounded_rectangle(box, radius=14, fill=BLACK)
            fg = WHITE if is_today else BLACK
            d.text(((box[0] + box[2]) // 2, M + 34), day.strftime("%a").upper(), font=font(24, "medium"), fill=fg, anchor="mm")
            d.text(((box[0] + box[2]) // 2, M + 92), str(day.day), font=font(64, "light"), fill=fg, anchor="mm")
            wd = wdays.get(day)
            if wd:
                d.text(((box[0] + box[2]) // 2, M + 134), f"{wx.temp(wd.hi_c, temp_unit(ctx))} / {wx.temp(wd.lo_c, temp_unit(ctx))}",
                       font=font(20, "regular"), fill=fg if is_today else DARK, anchor="mm")
                draw_icon(d, wd.kind, (box[0] + box[2]) // 2, M + 190, 70)
            if i:
                dotted_line(d, (x0, M + 230), (x0, H - M), fill=LIGHT)
            day_events(x0 + 12, M + 240, int(cw - 24), H - M, day)
    else:
        rows = 7
        y0, y1 = M, H - 44
        rh = (y1 - y0) // rows
        for i in range(rows):
            day = first + timedelta(days=i)
            ry = y0 + i * rh
            is_today = day == today
            if is_today:
                d.rounded_rectangle([M, ry + 6, M + 150, ry + rh - 6], radius=14, fill=BLACK)
            fg = WHITE if is_today else BLACK
            d.text((M + 75, ry + 38), day.strftime("%a").upper(), font=font(30, "medium"), fill=fg, anchor="mm")
            d.text((M + 75, ry + 82), str(day.day), font=font(44, "light"), fill=fg, anchor="mm")
            day_events(M + 176, ry + 12, W - 2 * M - 176 - 170, ry + rh - 6, day)
            wd = wdays.get(day)
            if wd:
                cx = W - M - 120
                draw_icon(d, wd.kind, cx, ry + rh // 2 - 6, 70)
                d.text((cx + 46, ry + rh // 2 - 20), wx.temp(wd.hi_c, temp_unit(ctx)), font=font(28, "medium"), fill=BLACK, anchor="lm")
                d.text((cx + 46, ry + rh // 2 + 16), wx.temp(wd.lo_c, temp_unit(ctx)), font=font(24), fill=MID, anchor="lm")
            dotted_line(d, (M, ry + rh), (W - M, ry + rh), fill=LIGHT)
    footer(d, ctx)
    return img


def _lanes(evs: list[Event], min_minutes: int = 0) -> list[tuple[Event, int, int]]:
    """Side-by-side lane assignment for overlapping events: (event, lane, lanes_in_cluster).
    `min_minutes` is the shortest extent an event is DRAWN with, so short back-to-back events that would visually
    overlap are put in separate lanes."""
    def eend(e: Event) -> datetime:
        return max(e.end, e.start + timedelta(minutes=min_minutes))

    out: list[tuple[Event, int, int]] = []
    cluster: list[tuple[Event, int]] = []
    ends: list[datetime] = []
    cluster_end = None

    def flush():
        n = max(1, len(ends))
        out.extend((e, ln, n) for e, ln in cluster)

    for ev in sorted(evs, key=lambda e: (e.start, e.end)):
        if cluster_end is not None and ev.start >= cluster_end:
            flush()
            cluster, ends, cluster_end = [], [], None
        lane = next((i for i, en in enumerate(ends) if en <= ev.start), None)
        if lane is None:
            ends.append(eend(ev))
            lane = len(ends) - 1
        else:
            ends[lane] = eend(ev)
        cluster.append((ev, lane))
        cluster_end = max(cluster_end, eend(ev)) if cluster_end else eend(ev)
    if cluster:
        flush()
    return out


def _hour_label(h: int, h24: bool) -> str:
    if h24:
        return f"{h % 24:02d}:00"
    return f"{(h % 12) or 12}{'a' if h % 24 < 12 else 'p'}"


def timeline(d, box, evs: list[Event], ctx: Ctx, day: date, h0: int, h1: int) -> None:
    x0, y0, x1, y1 = box
    hh = (y1 - y0) / (h1 - h0)
    lx = x0 + 74
    for h in range(h0, h1 + 1):
        y = int(y0 + (h - h0) * hh)
        d.text((x0, y), _hour_label(h, ctx.h24), font=font(20, "regular"), fill=DARK, anchor="lm")
        dotted_line(d, (lx, y), (x1, y), fill=LIGHT)
    tz = ctx.now.tzinfo
    base = datetime.combine(day, datetime.min.time(), tz)

    def ypos(dt: datetime) -> float:
        return y0 + ((dt - base).total_seconds() / 3600.0 - h0) * hh

    min_min = max(30, math.ceil(38 * 60 / hh))   # an event is drawn at least 38 px tall
    for ev, lane, n in _lanes(evs, min_min):
        top, bot = max(y0, ypos(ev.start)), min(y1, ypos(max(ev.end, ev.start + timedelta(minutes=min_min))))
        if bot - top < 38:
            bot = min(y1, top + 38)
        lw = (x1 - lx - 6) / n
        bx0, bx1 = int(lx + 6 + lane * lw), int(lx + 6 + (lane + 1) * lw - 6)
        past = day == ctx.now.date() and ev.end < ctx.now
        d.rounded_rectangle([bx0, int(top) + 2, bx1, int(bot) - 2], radius=10, fill=WHITE if past else PALE,
                            outline=MID if past else BLACK, width=2)
        col = MID if past else BLACK
        d.text((bx0 + 12, int(top) + 8), fit(d, ev.title, font(24, "medium"), bx1 - bx0 - 24), font=font(24, "medium"), fill=col)
        if bot - top >= 66:
            sub = f"{fmt_time(ev.start, ctx.h24)} – {fmt_time(ev.end, ctx.h24)}" + (f"  ·  {ev.location}" if ev.location else "")
            d.text((bx0 + 12, int(top) + 40), fit(d, sub, font(19), bx1 - bx0 - 24), font=font(19), fill=DARK if not past else MID)
    now = ctx.now
    if day == now.date() and h0 <= now.hour + now.minute / 60 <= h1:
        yn = int(ypos(now))
        d.line([lx - 6, yn, x1, yn], fill=BLACK, width=3)
        d.ellipse([lx - 14, yn - 7, lx, yn + 7], fill=BLACK)


def _day_side(d, x, y, w, max_y, ctx: Ctx, today: date, rems: list[Reminder]) -> None:
    """Day view side panel: the day's assignments first, then as many reminders as the remaining space holds."""
    items = sorted((a for a in (ctx.assign.items if ctx.assign else []) if a.due.date() == today), key=lambda a: a.due)
    if ctx.assign is not None or items:
        y = section(d, x, y, w, "ASSIGNMENTS DUE", f"{len(items)}" if items else "")
        if not items:
            d.text((x + 4, y + 2), "None due today", font=font(24, "light"), fill=MID)
            y += 44
        else:
            row = 80
            room = max(1, (max_y - y - 150) // row)   # keep ~150 px for reminders
            shown = items if len(items) <= room else items[: max(1, room - 1)]
            for a in shown:
                t = "all day" if a.all_day else fmt_time(a.due, ctx.h24)
                d.text((x + 4, y + 2), fit(d, a.title, font(26, "regular"), w - 8), font=font(26, "regular"), fill=MID if a.due < ctx.now and not a.all_day else BLACK)
                d.text((x + 4, y + 38), fit(d, "  ·  ".join(p for p in (a.course, t) if p), font(20), w - 8), font=font(20), fill=DARK)
                y += row
                dotted_line(d, (x + 4, y - 12), (x + w, y - 12), fill=LIGHT)
            if len(items) > len(shown):
                d.text((x + 4, y), f"+ {len(items) - len(shown)} more", font=font(22), fill=DARK)
                y += 34
            y += 8
    y = section(d, x, y, w, "REMINDERS")
    if not rems:
        d.text((x + 4, y + 2), "All clear", font=font(24, "light"), fill=MID)
        return
    row, f_n = 44, font(24, "regular")
    room = max(0, (max_y - y) // row)
    if room <= 0:
        return
    shown = rems if len(rems) <= room else rems[: max(1, room - 1)]
    for r in shown:
        label, overdue = _rem_due_label(r, today, ctx.h24)
        d.ellipse([x + 2, y + 8, x + 22, y + 28], outline=BLACK, width=3)
        tail = f"  {label}" if label else ""
        tx = x + 36
        title = fit(d, r.title, f_n, w - 36 - (tw(d, tail, font(18)) if tail else 0))
        d.text((tx, y + 4), title, font=f_n, fill=BLACK)
        if tail:
            d.text((tx + tw(d, title, f_n), y + 10), tail, font=font(18), fill=BLACK if overdue else DARK)
        y += row
    if len(rems) > len(shown):
        d.text((x + 4, y + 2), f"+ {len(rems) - len(shown)} more", font=font(22), fill=DARK)


def day(ctx: Ctx) -> Image.Image:
    W, H = ctx.size
    img, d = new_canvas(W, H)
    if ctx.cal is None:
        unavailable(d, ctx, "Calendar")
        return img
    now = ctx.now
    today = now.date()
    evs = events_by_day(ctx.cal.events, today, 1)[today]
    allday = [e for e in evs if e.all_day]
    timed = [e for e in evs if not e.all_day]
    rems = [r for r in sort_reminders(ctx.cal.reminders, today) if r.due is None or r.due.date() <= today]

    d.text((M + 4, M - 6), now.strftime("%A"), font=font(74, "medium"), fill=BLACK)
    d.text((M + 8, M + 82), f"{now.strftime('%B')} {now.day}", font=font(34, "light"), fill=DARK)
    if ctx.weather:
        wc = ctx.weather.current
        draw_icon(d, wc.kind, W - M - 150, M + 50, 110, night=not wc.is_day)
        d.text((W - M - 80, M + 50), wx.temp(wc.temp_c, temp_unit(ctx)), font=font(54, "light"), fill=BLACK, anchor="lm")
    y = M + 150
    d.line([M, y - 12, W - M, y - 12], fill=BLACK, width=2)
    # all-day pills
    px, drawn = M, 0
    for e in allday[:4]:
        t = fit(d, e.title, font(22, "medium"), 360)
        w_ = tw(d, t, font(22, "medium")) + 28
        if px + w_ > W - M - 90 and drawn < len(allday):   # keep room for the "+N" pill
            break
        d.rounded_rectangle([px, y, px + w_, y + 38], radius=10, fill=BLACK)
        d.text((px + 14, y + 19), t, font=font(22, "medium"), fill=WHITE, anchor="lm")
        px += w_ + 10
        drawn += 1
    if len(allday) > drawn:
        more = f"+{len(allday) - drawn}"
        w_ = tw(d, more, font(22, "medium")) + 28
        d.rounded_rectangle([px, y, px + w_, y + 38], radius=10, outline=BLACK, width=2, fill=WHITE)
        d.text((px + 14, y + 19), more, font=font(22, "medium"), fill=BLACK, anchor="lm")
    if allday:
        y += 54

    cfg = ctx.cfg.get("calendar", {})
    h0 = min([int(cfg.get("day_start", 7))] + [e.start.hour for e in timed if e.start.date() == today])
    h1 = max([int(cfg.get("day_end", 21))] + [min(24, e.end.hour + (1 if e.end.minute else 0)) for e in timed if e.end.date() == today])
    h0, h1 = max(0, h0), min(24, max(h1, h0 + 6))
    if ctx.landscape:
        tw_ = int((W - 2 * M) * 0.64)
        timeline(d, (M, y + 12, M + tw_, H - M), timed, ctx, today, h0, h1)
        rx = M + tw_ + 50
        d.line([rx - 25, y, rx - 25, H - M], fill=LIGHT, width=1)
        _day_side(d, rx, y, W - M - rx, H - M - 10, ctx, today, rems)
    else:
        side_h = int((H - y) * 0.36)
        timeline(d, (M, y + 12, W - M, H - M - side_h), timed, ctx, today, h0, h1)
        _day_side(d, M, H - M - side_h + 18, W - 2 * M, H - M, ctx, today, rems)
    footer(d, ctx)
    return img
