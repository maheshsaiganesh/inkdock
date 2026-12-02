"""Render the README gallery (docs/images/) from synthetic data only.

    python scripts/make_screenshots.py            # writes docs/images/*.png
    python scripts/make_screenshots.py --cover art.jpg --track "Title" --artist "Artist" --album "Album"
    python scripts/make_screenshots.py --bus-config my-bus.json --bus-stops 305 605 --bus-bounds 39.994 -83.020 40.0015 -82.998
        (the bus shot from a LIVE transit API instead of the synthetic map: my-bus.json holds your [bus] section as JSON,
         {"api": ..., "routes": [...]}; it is read, never copied, and the map backdrop is OpenStreetMap)

Every picture comes from the real view code with `--mock` data (inkdock/mock.py): made-up stats, events, buses, songs and Claude
sessions. Nothing private on this computer is read: the values that would come from it (memory in the Claude view, the screen
mirror's capture) are replaced below; clocks and dates show the moment you run it. The e-ink frame is tinted like paper and set,
pixel for pixel, in a drawn Kindle Paperwhite 3.
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from datetime import date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from inkdock import config, menu, mock, nowplaying, screen   # noqa: E402
from inkdock.hub import Hub   # noqa: E402

OUT = ROOT / "docs" / "images"
PAPER, INK = "#ecebe4", "#1d1d1b"
REAL_WEATHER, REAL_MAC, REAL_CLAUDE = mock.weather, mock.mac_sample, mock.claude


def cover_art() -> bytes:
    """A made-up album cover: rings and a sun, nothing from any real record."""
    s = 480
    im = Image.new("L", (s, s), 236)
    d = ImageDraw.Draw(im)
    for i in range(14, 0, -1):
        r = i * 26
        d.ellipse((s / 2 - r, s * 0.62 - r, s / 2 + r, s * 0.62 + r), fill=int(40 + 14 * (i % 2) + i * 9))
    d.rectangle((0, int(s * 0.62), s, s), fill=30)
    for i in range(9):
        y = int(s * 0.66 + i * i * 2.4)
        d.line((0, y, s, y), fill=200, width=2)
    d.ellipse((s / 2 - 70, s * 0.62 - 70, s / 2 + 70, s * 0.62 + 70), fill=250)
    out = io.BytesIO()
    im.convert("RGB").save(out, format="PNG")
    return out.getvalue()


TRACK = {"title": "Paper Lanterns", "artist": "The Quiet Hours", "album": "Northern Lights", "cover": None}


def playback():
    art = Path(TRACK["cover"]).read_bytes() if TRACK["cover"] else cover_art()
    return nowplaying.Playback(TRACK["title"], TRACK["artist"], TRACK["album"], art, True, "Music")


def calendar(today: date | None = None, tz: str = "UTC"):
    """The gallery's calendar: a busy student week made of easter eggs. Every day is filled the way a real term week is
    (classes, labs, meetings, due dates, a few personal things), so the views show what they look like in use."""
    from inkdock.calendar_src import CalendarData, Event, Reminder
    z = tz if isinstance(tz, tzinfo) else ZoneInfo(tz or "UTC")
    today = today or datetime.now(z).date()
    monday = today - timedelta(days=today.weekday())

    def at(day, h, m=0):
        return datetime(day.year, day.month, day.day, h, m, tzinfo=z)

    evs = []

    def ev(wd, h, m, title, dur=1.0, week=0):
        st = at(monday + timedelta(days=wd + 7 * week), h, m)
        evs.append(Event(title, st, st + timedelta(hours=dur), False, "mock"))

    def allday(wd, title, n=1, week=0):
        st = datetime.combine(monday + timedelta(days=wd + 7 * week), datetime.min.time(), z)
        evs.append(Event(title, st, st + timedelta(days=n), True, "mock"))

    for week in (-1, 0, 1):
        for wd in (0, 2, 4):   # Mon / Wed / Fri lectures
            ev(wd, 9, 10, "DADA 3000 Defence Against the Dark Arts", 0.92, week)
            ev(wd, 10, 20, "POTN 2100 Advanced Potions", 0.92, week)
            ev(wd, 15, 0, "TIME 1985 Intro to Time Travel", 0.92, week)
        for wd in (1, 3):      # Tue / Thu
            ev(wd, 11, 10, "XENO 1701 Klingon for Beginners", 1.33, week)
        ev(1, 13, 0, "PHYS 1955 Flux Capacitor Lab", 4.0, week)
        ev(3, 12, 40, "HERB 1010 Mandrake Repotting", 0.92, week)
        ev(0, 12, 0, "Volunteering at the Hobbiton food bank", 2.0, week)
        ev(0, 18, 25, "Jedi Council (weekly)", 1.0, week)
        ev(6, 13, 0, "Volunteering at the Ministry of Magic", 3.0, week)
        for wd in range(5):
            ev(wd, 7, 0, "Training with Mr. Miyagi (wax on, wax off)", 0.75, week)
        for wd in (1, 3):
            ev(wd, 16, 0, "Office hours with Professor Dumbledore", 1.0, week)
        for wd in (0, 2):
            ev(wd, 20, 30, "Study group, Room of Requirement", 1.5, week)
        ev(3, 18, 0, "D&D campaign: Tomb of Horrors", 3.0, week)
        ev(5, 14, 0, "Farmers market on Tatooine", 1.5, week)
        ev(6, 18, 0, "Weekly call home (ET)", 1.0, week)
    ev(1, 19, 0, "Fellowship meeting, Rivendell 366", 2.0)
    ev(2, 11, 30, "Rebel Alliance cohort briefing (virtual)", 1.0)
    ev(2, 16, 30, "Starfleet student advisory board", 1.0)
    ev(2, 19, 0, "Call with Mission Control", 0.5)
    ev(2, 22, 0, "Message the mothership", 0.5)
    ev(3, 17, 0, "In-lab quiz: Polyjuice Potion", 0.0)
    ev(4, 14, 30, "Galactic credit workshop", 0.75)
    ev(4, 19, 30, "Movie night: the one with the blue pill", 2.5)
    ev(5, 9, 0, "Second breakfast", 1.0)
    ev(5, 11, 0, "Quidditch practice", 2.0)
    ev(5, 20, 0, "Dinner at the Restaurant at the End of the Universe", 2.0)
    ev(6, 10, 4, "Clock tower lightning strike (bring the DeLorean)", 0.5)
    allday(0, "Reading: Hitchhiker's Guide, chapter 42")
    allday(1, "Lab 12: Lightsaber optics")
    allday(1, "Participation: Kessel Run in 12 parsecs")
    allday(2, "Group work 12: Death Star exhaust port review")
    allday(3, "Homework 12: Tribble population model")
    allday(3, "Tutorials 12 (not graded)")
    allday(5, "Towel Day")
    allday(6, "Problem set: the Infinite Improbability Drive")

    def rem(off, h, m, title, lst="Reminders", prio=0):
        due = None if off is None else at(today + timedelta(days=off), h, m)
        return Reminder(title, due, off is not None and h is not None, lst, prio)

    rems = [rem(-11, 10, 15, "Final project: build a better mousetrap", "Things To Do"),
            rem(-2, 8, 0, "Study for Advanced Potions"), rem(-2, 9, 0, "Return the TARDIS key"),
            rem(-2, 9, 0, "Review the Marauder's Map"),
            rem(0, 11, 0, "Ask about the Aperture Science research group", "Things To Do"),
            rem(0, 12, 30, "Mail the owl to Hogwarts", "Things To Do"), rem(0, 12, 30, "Recharge the lightsaber", "Things To Do"),
            rem(0, 13, 0, "Answer the ringing phone booth", "Things To Do"),
            rem(0, 13, 15, "Read the Necronomicon (chapter 3 only)", "Things To Do"),
            rem(0, 17, 0, "Feed the Tamagotchi", prio=1), rem(1, 9, 15, "Mission briefing reminder"),
            rem(4, 10, 0, "ID badge and uniform for the Enterprise"), rem(4, 18, 0, "Send the Fellowship a meeting reminder"),
            rem(4, 20, 0, "ET phone home"), rem(44, 9, 0, "Apply for the summer internship at Wonka Industries", "Things To Do"),
            rem(75, 22, 0, "Cancel the free trial of Wookiee+", "Long Term", 1),
            rem(None, 0, 0, "Bring a towel", "Things To Do"), rem(None, 0, 0, "Find out what the fox says"),
            rem(None, 0, 0, "Water Groot"), rem(None, 0, 0, "Practise the Konami code")]
    return CalendarData(evs, rems)


def assignments(now: datetime, tz: str = "UTC"):
    from inkdock.assignments import Assignment, AssignmentData
    z = tz if isinstance(tz, tzinfo) else ZoneInfo(tz or "UTC")
    now = now.astimezone(z)
    day0 = datetime.combine(now.date(), datetime.min.time(), z)

    def at(off, h, m=0):
        return day0 + timedelta(days=off, hours=h, minutes=m)

    items = [Assignment("Boggart practical", "DADA 3000", now - timedelta(hours=2)),
             Assignment("Polyjuice potion lab report", "POTN 2100", now + timedelta(hours=1, minutes=30)),
             Assignment("Problem set 42: life, the universe and everything", "MATH 4200", at(0, 23, 59)),
             Assignment("Group work 12: Death Star exhaust port review", "PHYS 1955", at(0, 23, 59)),
             Assignment("Essay: is the cake a lie?", "PHIL 1100", at(1, 23, 59)),
             Assignment("Klingon vocabulary quiz", "XENO 1701", at(1, 11)),
             Assignment("Flux capacitor design review (1.21 GW)", "PHYS 1955", at(2, 9)),
             Assignment("Homework 12: Tribble population model", "MATH 4200", at(2, 23, 59)),
             Assignment("Tutorials 12 (not graded)", "PHYS 1955", at(2, 23, 59)),
             Assignment("Kobayashi Maru debrief", "STRT 1701", at(3, 23, 59), True),
             Assignment("Herbology: repot the Mandrakes (earmuffs!)", "HERB 1010", at(4, 17)),
             Assignment("Reading: Hitchhiker's Guide, chapter 42", "LITR 4200", at(4, 23, 59)),
             Assignment("Konami code sight-reading", "MUSC 1986", at(5, 12)),
             Assignment("Reflection 5: what is the Matrix?", "PHIL 1100", at(6, 23, 59)),
             Assignment("Reflection 6: there is no spoon", "PHIL 1100", at(6, 23, 59)),
             Assignment("Final project choice: text adventure (Zork)", "CSE 1980", at(7, 23, 59)),
             Assignment("Final project reflection", "CSE 1980", at(7, 23, 59)),
             Assignment("Group project: build a better mousetrap", "ENGR 1181", at(9, 23, 59))]
    return AssignmentData(sorted(items, key=lambda a: a.due), datetime.now().timestamp())


def live_bus(args):
    """BusData from a real transit API (--bus-config), centred where --bus-bounds says, with --bus-stops as A and B."""
    from inkdock import bus
    b = json.loads(Path(args.bus_config).read_text(encoding="utf-8"))
    real = {**b, "stops": [str(x) for x in args.bus_stops], "map_bounds": [float(x) for x in args.bus_bounds],
            "backdrop": True, "backdrop_strength": float(b.get("backdrop_strength", 0.9))}
    data = bus.BusClient(real["routes"], real["stops"], real["api"]).refresh()
    if not data.routes or data.error:
        raise SystemExit(f"--bus-config: the transit API gave no usable data ({data.error or 'no routes'})")
    print(f"  live bus data: {len(data.routes)} routes, {len(data.vehicles)} buses")
    return real, data


def weather():
    w = REAL_WEATHER()
    w.provider = "open-meteo"
    return w


def mac_sample():
    s = REAL_MAC()
    for k, v in (("gpu_util", 37.0), ("gpu_name", "GPU")):
        if hasattr(s, k):
            setattr(s, k, v)
    return s


def upright(png: bytes, landscape: bool) -> Image.Image:
    im = Image.open(io.BytesIO(png)).convert("L")
    return im.rotate(-90, expand=True) if landscape else im


# A Kindle Paperwhite 3 (7th gen) front, in screen pixels (the 6" 300 ppi panel is 1072 x 1448 px = 90.6 x 122.4 mm, ~11.8 px/mm; the
# device is 117 x 169 mm): a matte black bezel with the screen recessed below it, ~13 mm sides, ~14.5 mm top, a ~32 mm chin with the
# wordmark, ~9 mm corner radius.
PW3 = {"side": 156, "top": 171, "chin": 380, "radius": 106, "lip": 10}
SS = 3   # the body is drawn at 3x and scaled down, so its edges are smooth; the screen itself is pasted 1:1 (never resampled)
_TEMPLATES: dict = {}


def device(landscape: bool, sw: int = 1072, sh: int = 1448):
    """(body with its shadow, recess shade, screen box (x, y, w, h)) for an upright frame. Landscape: the device turned clockwise
    (chin on the left), the way the dashboard rotates its pictures. Cached: the clips reuse it for every frame."""
    key = (landscape, sw, sh)
    if key in _TEMPLATES:
        return _TEMPLATES[key]
    from inkdock.canvas import font
    k = sw / 1072
    side, top, chin, rad, lip = (int(PW3[n] * k) for n in ("side", "top", "chin", "radius", "lip"))
    W, H = sw + 2 * side, sh + top + chin
    body = Image.new("RGBA", (W * SS, H * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(body)
    d.rounded_rectangle((0, 0, W * SS - 1, H * SS - 1), radius=rad * SS, fill=(40, 40, 43, 255))              # the rim
    e = 4 * SS
    d.rounded_rectangle((e, e, W * SS - 1 - e, H * SS - 1 - e), radius=(rad - 4) * SS, fill=(25, 25, 27, 255))   # the matte bezel
    sx, sy, ex, ey = side * SS, top * SS, (side + sw) * SS, (top + sh) * SS
    for i in range(lip * SS, 0, -1):   # the bezel slopes down to the recessed screen: lit from the top, darker towards the panel
        t = i / (lip * SS)
        d.rectangle((sx - i, sy - i, ex + i, ey + i), outline=(int(10 + 22 * t), int(10 + 22 * t), int(11 + 23 * t), 255))
    d.text((W * SS // 2, (top + sh + chin // 2) * SS), "kindle", font=font(int(44 * k) * SS, "light"), fill=(110, 110, 114, 255), anchor="mm")
    body = body.resize((W, H), Image.LANCZOS)
    box = (side, top, sw, sh)
    if landscape:
        body = body.rotate(-90, expand=True)
        box = (H - top - sh, side, sh, sw)
    bw, bh = box[2], box[3]
    # the panel sits below the bezel: a soft shadow along its top and left edges (one alpha mask, the larger of the two at the corner)
    ramp = [max(0, 16 - i) / 16 for i in range(bw + bh)]
    top_a = Image.new("L", (1, bh)); top_a.putdata([int(52 * ramp[i]) for i in range(bh)])
    left_a = Image.new("L", (bw, 1)); left_a.putdata([int(30 * ramp[i]) for i in range(bw)])
    alpha = ImageChops.lighter(top_a.resize((bw, bh)), left_a.resize((bw, bh)))
    shade = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    shade.putalpha(alpha)
    pad = int(0.07 * min(body.size))
    out = Image.new("RGBA", (body.width + 2 * pad, body.height + 2 * pad), (0, 0, 0, 0))
    shadow = Image.new("RGBA", out.size, (0, 0, 0, 0))
    shadow.paste((0, 0, 0, 105), (pad, pad + pad // 3), body.getchannel("A"))
    out.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(pad / 2.4)))
    out.alpha_composite(body, (pad, pad))
    _TEMPLATES[key] = (out, shade, (box[0] + pad, box[1] + pad, bw, bh))
    return _TEMPLATES[key]


def paper(frame: Image.Image) -> Image.Image:
    """The e-ink frame (16 greys) tinted like the panel's paper."""
    return ImageOps.colorize(frame.convert("L"), black=INK, white=PAPER).convert("RGBA")


def kindle(frame: Image.Image, scale: float = 1.0) -> Image.Image:
    """Set an e-ink frame, pixel for pixel, in a drawn Kindle Paperwhite 3, tinted like paper, with a soft shadow."""
    body, shade, (x, y, w, h) = device(frame.width > frame.height, *sorted(frame.size))
    out = body.copy()
    screen_img = paper(frame)
    screen_img.alpha_composite(shade)
    out.alpha_composite(screen_img, (x, y))
    if scale != 1.0:
        out = out.resize((round(out.width * scale), round(out.height * scale)), Image.LANCZOS)
    return out


def save(img: Image.Image, name: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / name
    img.save(p, optimize=True)
    print(f"  {p.relative_to(ROOT)}  {img.size[0]}x{img.size[1]}")


def gallery_config() -> dict:
    cfg = config.load(ROOT / "config.example.toml")
    cfg["location"].update({"name": "Home", "latitude": 1.0, "longitude": 1.0, "timezone": "UTC"})
    return cfg


def data_patches() -> list:
    """Everything the gallery (and the demo clips) show comes from these: made-up data, nothing read from this computer."""
    fake_mem = SimpleNamespace(percent=58.0, total=32 * 2**30, used=18.6 * 2**30, available=13.4 * 2**30)
    fake_swap = SimpleNamespace(percent=12.0, total=4 * 2**30, used=0.5 * 2**30)
    return [patch.object(mock, "playback", playback), patch.object(mock, "weather", lambda *a, **k: weather()),
            patch.object(mock, "mac_sample", mac_sample), patch.object(mock, "calendar", calendar),
            patch.object(mock, "assignments", assignments),
            patch("inkdock.modes_claude.psutil.virtual_memory", lambda: fake_mem),
            patch("inkdock.modes_claude.psutil.swap_memory", lambda: fake_swap)]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cover", help="album art (jpg/png) for the now-playing card")
    ap.add_argument("--track"); ap.add_argument("--artist"); ap.add_argument("--album")
    ap.add_argument("--bus-config", help="JSON file with your [bus] section (api, routes): the bus shot uses live data")
    ap.add_argument("--bus-stops", nargs=2, default=None, help="the two stop ids shown as A and B")
    ap.add_argument("--bus-bounds", nargs=4, default=None, help="map window: south west north east (degrees)")
    args = ap.parse_args()
    if args.bus_config and not (args.bus_stops and args.bus_bounds):
        ap.error("--bus-config needs --bus-stops and --bus-bounds")
    TRACK.update({k: v for k, v in (("cover", args.cover), ("title", args.track), ("artist", args.artist), ("album", args.album)) if v})
    cfg = gallery_config()
    patches = data_patches()
    live = live_bus(args) if args.bus_config else None   # fetched before anything is patched
    for p in patches:
        p.start()
    try:
        pc = Hub(cfg, use_mock=True, host="pc")
        mac = Hub(cfg, use_mock=True, host="mac")

        def shot(hub, mode, landscape=True):
            png, _ = hub.frame(mode, landscape, False)
            return upright(png, landscape)

        save(kindle(shot(pc, "performance")), "hero-performance.png")
        gallery = [("performance", pc, True, "performance-pc"), ("performance", mac, False, "performance-mac"),
                   ("weather", pc, True, "weather"), ("calendar", pc, True, "calendar-week"),
                   ("day", pc, False, "calendar-day"), ("agenda", pc, True, "reminders"),
                   ("assignments", pc, True, "assignments"), ("bus", pc, True, "bus"),
                   ("claude", pc, True, "claude"), ("screen", pc, True, "screen-mirror"), ("week", pc, False, "week-portrait")]
        for mode, hub, land, name in gallery:
            if mode == "bus" and live:
                continue
            if mode == "screen":   # the mirror's own notice on a Mac; its (synthetic) capture is what a PC shows
                with patch.object(screen.sys, "platform", "win32"):
                    save(kindle(shot(hub, mode, land)), f"{name}.png")
                continue
            save(kindle(shot(hub, mode, land)), f"{name}.png")
        if live:
            real, data = live
            bh = Hub(cfg, use_mock=True, host="pc")
            bh.cfg = {**bh.cfg, "bus": real}
            with patch.object(mock, "bus", lambda: data):
                save(kindle(shot(bh, "bus", True)), "bus.png")
        with patch.object(mock, "claude", lambda *a, **k: REAL_CLAUDE(pending=True)):
            save(kindle(shot(Hub(cfg, use_mock=True, host="pc"), "claude")), "claude-approval.png")
        save(kindle(upright(menu.render(True, 12, False, False), True)), "control-center.png")
    finally:
        for p in reversed(patches):
            p.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
