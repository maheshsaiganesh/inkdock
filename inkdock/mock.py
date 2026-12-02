"""Synthetic data so every mode can be rendered without live sources."""
from __future__ import annotations

import io
import math
import random
import time
from collections import deque
from datetime import date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from . import weather as wx
from .calendar_src import CalendarData, Event, Reminder
from .frames import FrameStats
from .mac_collect import MacSample
from .pc_collect import HISTORY, Sample


def weather(today: date | None = None) -> wx.Weather:
    today = today or date.today()
    kinds = ["partly", "rain", "cloudy", "clear", "snow", "thunder", "fog"]
    days = [wx.Day(today + timedelta(days=i), 16 - i, 5 + i, kinds[i], kinds[i].title(), [10, 60, 20, 0, 80, 90, 30][i],
                   "06:30", "17:00") for i in range(7)]
    return wx.Weather(wx.Current(21.0, 19.5, "partly", "Sunny intervals", 45, 35, True), days, "mock")


def calendar(today: date | None = None, tz: str = "UTC") -> CalendarData:
    z = tz if isinstance(tz, tzinfo) else ZoneInfo(tz or "UTC")
    today = today or datetime.now(z).date()

    def ev(off, h, m, title, dur=1.0):
        s = datetime(today.year, today.month, today.day, h, m, tzinfo=z) + timedelta(days=off)
        return Event(title, s, s + timedelta(hours=dur), False, "mock")

    def allday(off, n, title):
        s = datetime.combine(today + timedelta(days=off), datetime.min.time(), z)
        return Event(title, s, s + timedelta(days=n), True, "mock")

    def rem(off, h, title, **k):
        due = None if off is None else datetime.combine(today + timedelta(days=off), datetime.min.time(), z) + timedelta(hours=h or 0)
        return Reminder(title, due, bool(h), k.get("list", "Reminders"), k.get("prio", 0))

    evs = [ev(0, 9, 0, "Standup"), ev(0, 13, 30, "Thermodynamics lab section", 2), ev(0, 19, 0, "Dinner with Alex"),
           ev(1, 10, 0, "Lecture: Signals"), ev(1, 15, 0, "Office hours"), ev(3, 18, 30, "Club meeting"),
           ev(5, 11, 0, "Brunch"), ev(9, 14, 0, "Career fair", 3), allday(2, 2, "Reading week"), allday(6, 1, "Mom's birthday")]
    rems = [rem(-1, 0, "Submit lab report"), rem(0, 17, "Pick up package", prio=1), rem(0, 0, "Email advisor"),
            rem(2, 9, "Renew library books"), rem(4, 0, "Buy a gift"), rem(None, 0, "Plan spring break", list="Someday")]
    return CalendarData(evs, rems)


def assignments(now: datetime, tz: str = "UTC"):
    """Synthetic Canvas due dates around `now` (one just passed, one soon, a long title, an all-day one, a spread over three weeks)."""
    from .assignments import Assignment, AssignmentData
    z = tz if isinstance(tz, tzinfo) else ZoneInfo(tz or "UTC")
    now = now.astimezone(z)
    day0 = datetime.combine(now.date(), datetime.min.time(), z)

    def at(off, h, m=0):
        return day0 + timedelta(days=off, hours=h, minutes=m)

    items = [
        Assignment("Reading quiz 6", "MATH 1000", now - timedelta(hours=2, minutes=10)),
        Assignment("Lab 7 report", "PHYS 2000", now + timedelta(hours=1, minutes=30)),
        Assignment("Problem set 9", "CS 3000", at(0, 23, 59)),
        Assignment("Discussion post: how should we weigh privacy against convenience in campus data systems?", "ENGL 1100", at(1, 23, 59)),
        Assignment("Midterm project proposal", "CS 3000", at(2, 9)),
        Assignment("Reflection essay", "ENGL 1100", at(3, 23, 59), True),
        Assignment("Homework 12", "MATH 1000", at(4, 17)),
        Assignment("Lab 8 prelab", "PHYS 2000", at(5, 12)),
        Assignment("Quiz 10", "MATH 1000", at(6, 23, 59)),
        Assignment("Group presentation slides", "ENGL 1100", at(8, 8, 30)),
        Assignment("Problem set 10", "CS 3000", at(9, 23, 59)),
        Assignment("Final project milestone", "CS 3000", at(16, 23, 59)),
    ]
    return AssignmentData(sorted(items, key=lambda a: a.due), time.time())


def pc_sample() -> tuple[Sample, dict, FrameStats]:
    rnd = random.Random(7)
    s = Sample(t=time.time(), host="MOCK-PC", sensors_ok=True, cpu_name="Example 16-core CPU", cpu_util=34, cpu_temp=58.4,
               cpu_temp_now=61, gpu_name="Example GPU", gpu_util=96, gpu_temp=66.2, gpu_temp_now=67, gpu_hotspot=81,
               ram_pct=52, ram_used_gb=33.2, ram_total_gb=63.7, net_down_kbs=11800, net_up_kbs=1450)
    n = HISTORY
    hist = {
        "cpu_util": deque((35 + 25 * math.sin(i / 9) + rnd.random() * 12 for i in range(n)), maxlen=n),
        "gpu_util": deque((min(100, 80 + 18 * math.sin(i / 14) + rnd.random() * 6) for i in range(n)), maxlen=n),
        "cpu_temp": deque((55 + 5 * math.sin(i / 11) for i in range(n)), maxlen=n),
        "gpu_temp": deque((64 + 4 * math.sin(i / 13) for i in range(n)), maxlen=n),
        "ram": deque((50 + 4 * math.sin(i / 20) + rnd.random() for i in range(n)), maxlen=n),
        "down": deque((abs(math.sin(i / 7)) * 14000 + rnd.random() * 800 for i in range(n)), maxlen=n),
        "up": deque((abs(math.sin(i / 5)) * 1800 for i in range(n)), maxlen=n),
    }
    series = [max(3.0, rnd.gauss(6.94, 0.3)) for _ in range(240)]
    for i in (40, 130, 200):
        series[i] = 22.0
    fs = FrameStats("Cyberpunk2077.exe", 143.8, 6.95, 118.0, 44.0, 0.42, 3, series)
    return s, hist, fs


def mac_sample() -> MacSample:
    rnd = random.Random(11)
    cores = [min(100.0, max(2.0, rnd.gauss(m, 9))) for m in (62, 58, 47, 41, 33, 28, 22, 18, 15, 12, 9, 6)]
    return MacSample(
        t=time.time(), chip="Example SoC", cpu_util=sum(cores) / len(cores), cores=cores,
        ram_pct=71, ram_used_gb=13.7, ram_total_gb=18.0, pressure="Normal", swap_used_gb=0.4, swap_total_gb=2.0,
        batt_pct=82, batt_state="charging", batt_minutes=48, batt_cycles=211, batt_health=93,
        disk_free_gb=188, disk_total_gb=994, uptime_s=3 * 86400 + 5 * 3600, thermal="Nominal",
        net_down_gb=41.3, net_up_gb=3.6, top=[("Example Browser", 3100.0), ("Example Editor", 1480.0), ("Example Player", 410.0)],
        charger_w=96, power_in_w=61.0, system_w=14.0)



def bus():
    """Synthetic routes, stops and buses on made-up coordinates (a main street plus three branches)."""
    from .bus import Arrival, BusData, Route, Stop, Vehicle
    la, lo = 10.0, 20.0

    def pt(x, y):   # x, y in units of 1e-4 degree around an arbitrary origin
        return (la + y / 10000, lo + x / 10000)

    main = [pt(x * 10, 0) for x in range(0, 31, 5)]
    paths = {
        "R1": [main + [pt(300, 40), pt(300, 100)], [pt(306, 100), pt(306, 4)] + main[::-1]],
        "R2": [[pt(100, -90), pt(100, 0)] + main[2:], main[2:][::-1] + [pt(104, 0), pt(104, -90)]],
        "R3": [[pt(0, 120), pt(120, 120), pt(120, 6)] + main[3:], main[3:][::-1] + [pt(124, 120), pt(0, 124)]],
        "R4": [main + [pt(300, -60), pt(240, -100)], [pt(245, -103), pt(306, -60)] + main[::-1]],
    }
    stop_pts = {"s1": (120, 0), "s2": (210, 0), "s3": (30, 0), "s4": (290, 0), "s5": (120, 120),
                "s6": (100, -90), "s7": (300, 100), "s8": (240, -100)}
    names = {"s1": "Example Hall", "s2": "Sample Lab", "s3": "West Gate", "s4": "East Gate", "s5": "North Lot",
             "s6": "South Lot", "s7": "Stadium", "s8": "Park & Ride"}
    stops = [Stop(i, names[i], *pt(*xy)) for i, xy in stop_pts.items()]
    routes = {c: Route(c, stops, p) for c, p in paths.items()}
    veh = [Vehicle("1", "R1", *pt(170, 0), 90, 12, "Union via Main"), Vehicle("2", "R2", *pt(70, 0), 90, 9, "Central Campus"),
           Vehicle("3", "R3", *pt(120, 70), 180, 14, "North Campus"), Vehicle("4", "R4", *pt(275, -4), 270, 20, "South Campus"),
           Vehicle("5", "R1", *pt(306, 60), 180, 8, "Park & Ride")]
    arrivals = {"s1": [Arrival("R1", "Park & Ride via Main", 25, "DUE"), Arrival("R3", "Last pick up at West Gate", 300, "5"),
                       Arrival("R2", "Central Campus", 540, "9"), Arrival("R4", "South Campus", 960, "16"),
                       Arrival("R1", "Park & Ride via Main", 1500, "25")],
                "s2": [Arrival("R2", "Central Campus", 120, "2"), Arrival("R1", "Union via Main", 420, "7"),
                       Arrival("R3", "North Campus", 1260, "21")]}
    return BusData(routes, veh, arrivals, time.time(), synthetic=True)


def playback():
    """A wholly synthetic media item and generated cover; contains no listening data."""
    from PIL import Image
    from .nowplaying import Playback
    image = Image.new("RGB", (240, 240))
    px = image.load()
    for y in range(240):
        for x in range(240):
            v = int(255 * x / 239)
            px[x, y] = (v, v, v)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return Playback("Example Track", "Example Artist", "Synthetic Album", out.getvalue(), True, "mock")


def claude(pending: bool = False, answered: str | None = None):
    """A synthetic Claude Code session (the Claude view's --mock data)."""
    from .claude_state import Request, Session, Snapshot
    now = time.time()
    todos = [{"text": t, "status": s} for t, s in (
        ("Read the view registry and the tap hotspot code", "completed"), ("Design the hook bridge", "completed"),
        ("Write the hook script and the state reader", "completed"), ("Render the Claude view (landscape + portrait)", "in_progress"),
        ("Route approval taps through the hotspot", "pending"), ("Give the view top priority in auto", "pending"),
        ("Tests, docs page, restart the server", "pending"))]
    focus = Session(sid="mock", project="example-project", host="Mac", app="VS Code", state="working", last=now - 5,
                    started=now - 42 * 60, prompt="Add a status screen to the dashboard", todos=todos, step_since=now - 7 * 60,
                    tools=87, model="claude-opus-5-5", tests={"ok": True, "at": now - 60}, context_pct=61.0, context_left=78_000,
                    tokens=1_200_000, out_tokens=38_000,
                    limits={"five_hour": (64.0, now + 2 * 3600), "seven_day": (38.0, now + 3 * 86400)})
    others = [Session(sid="o1", project="bus-map", host="PC", app="VS Code", state="your_turn", last=now - 360, started=now - 3600),
              Session(sid="o2", project="notes", host="Mac", app="terminal", state="ended", last=now - 1800, started=now - 7200)]
    req = Request(rid="0123456789abcdef", sid="mock", tool="Bash", title="Run this command?",
                  body="rm -rf dist && python -m inkdock bundle auto --out dist && cmp dist/inkdock/inkdock.sh /Volumes/Kindle/inkdock/inkdock.sh",
                  why="Rebuild the Kindle bundle and compare the script with the copy on the Kindle", mono=True, buttons=True, ts=now - 42)
    done = (answered, req, now - 2) if answered else None
    return Snapshot(focus, others, [req] if pending else [], done)
