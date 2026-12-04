"""Calendar events and reminders.

Sources (config [calendar] source):
  eventkit  Apple Calendar + Reminders on this Mac (read-only, no credentials)
  ics       an iCloud public-calendar link or .ics file (events only)
  snapshot  a JSON file written by `inkdock export-calendar` on the Mac, read on another
            machine (e.g. the Windows PC) through a folder you already sync (OneDrive,
            iCloud Drive). No network link between the machines is needed.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config

HERE = Path(__file__).resolve().parent
CACHE = HERE.parent / ".cache"
SNAPSHOT_MAX_AGE = 6 * 3600  # older snapshots still render, but the panel says so
LIVE_CACHE_MAX_AGE = 330.0   # the Mac server reuses the exporter's EventKit reading this long instead of spawning its own helper
SNAPSHOT_REWRITE_AFTER = 3600.0   # an unchanged snapshot is still re-stamped this often (the reading computer warns at SNAPSHOT_MAX_AGE)


@dataclass
class Event:
    title: str
    start: datetime  # timezone-aware, display timezone
    end: datetime
    all_day: bool
    calendar: str = ""
    location: str = ""


@dataclass
class Reminder:
    title: str
    due: datetime | None
    has_time: bool
    list: str = ""
    priority: int = 0  # EventKit: 0 none, 1 high ... 9 low


@dataclass
class CalendarData:
    events: list[Event]
    reminders: list[Reminder]
    note: str = ""  # e.g. "calendar snapshot is 9h old"


def _clean(t) -> str:
    """Titles/locations from real calendars contain newlines, tabs and odd spacing; flatten to one line."""
    return " ".join(str(t or "").split())


def _tz(cfg: dict) -> ZoneInfo:
    return config.zone(cfg)  # type: ignore[return-value]


# ---- EventKit ---------------------------------------------------------------

def _eventkit_app() -> Path:
    """The Swift helper wrapped in a tiny app bundle. macOS gives Calendar/Reminders access per app identity and only prompts for
    apps started through LaunchServices, so the helper runs via `open` (works the same from Terminal and from a launchd agent)."""
    src, plist, app = HERE / "eventkit_events.swift", HERE / "eventkit_Info.plist", CACHE / "InkDockCalendar.app"
    exe = app / "Contents" / "MacOS" / "eventkit_events"
    if not exe.exists() or exe.stat().st_mtime < max(src.stat().st_mtime, plist.stat().st_mtime):
        (app / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
        # Built under a name of its own and moved into place: the exporter and the server can both notice a new source after a `git pull`.
        tmp = exe.with_suffix(f".{os.getpid()}.tmp")
        try:
            subprocess.run(["swiftc", "-O", str(src), "-o", str(tmp)], check=True, capture_output=True, text=True, timeout=300)
            os.replace(tmp, exe)
        finally:
            tmp.unlink(missing_ok=True)
        (app / "Contents" / "Info.plist").write_text(plist.read_text().replace(
            "<key>CFBundleName</key>", "<key>CFBundleExecutable</key><string>eventkit_events</string>"
            "<key>CFBundlePackageType</key><string>APPL</string><key>LSUIElement</key><true/><key>CFBundleName</key>", 1))
        subprocess.run(["codesign", "--force", "--deep", "-s", "-", str(app)], capture_output=True, text=True)
    return app


def _run_eventkit(*args: str, timeout: int = 240) -> tuple[str, str]:
    """Run the helper through LaunchServices; returns (stdout, stderr). `open` does not pass the helper's exit code on."""
    import tempfile
    app = _eventkit_app()
    with tempfile.TemporaryDirectory() as d:
        out, err = Path(d, "out"), Path(d, "err")
        out.touch(); err.touch()
        subprocess.run(["open", "-W", "-n", "-g", "-a", str(app), "--stdout", str(out), "--stderr", str(err), "--args", *args],
                       capture_output=True, text=True, timeout=timeout)
        return out.read_text(), err.read_text()


def eventkit_selftest() -> str:
    o, e = _run_eventkit("--selftest")
    return (o + e).strip()


def _from_raw(raw: dict, tz: ZoneInfo) -> CalendarData:
    evs = [Event(_clean(r["title"]), datetime.fromtimestamp(r["start"], tz), datetime.fromtimestamp(r["end"], tz),
                 bool(r["all_day"]), _clean(r.get("calendar", "")), _clean(r.get("location", ""))) for r in raw.get("events", [])]
    rems = [Reminder(_clean(r["title"]), datetime.fromtimestamp(r["due"], tz) if r.get("due") is not None else None,
                     bool(r.get("has_time")), _clean(r.get("list", "")), int(r.get("priority", 0) or 0))
            for r in raw.get("reminders", [])]
    data = CalendarData(evs, rems)
    access = raw.get("access")     # written by newer helpers; absent (an older helper or snapshot) means "no news", not "denied"
    if isinstance(access, dict):
        lost = [name for key, name in (("events", "Calendar"), ("reminders", "Reminders")) if access.get(key) is False]
        if lost:
            data.note = f"{' and '.join(lost)} access was lost on the computer that reads them (System Settings > Privacy & Security)"
    return data


def _fetch_eventkit_raw(start: datetime, end: datetime) -> dict:
    o, e = _run_eventkit(str(start.timestamp()), str(end.timestamp()))
    if not o.strip():
        raise RuntimeError(e.strip() or "eventkit helper printed nothing")
    return json.loads(o)


# ---- ICS --------------------------------------------------------------------

def _read_ics(src: str) -> bytes:
    if src.startswith("webcal://"):
        src = "https://" + src[len("webcal://"):]
    if src.startswith("https://"):
        from . import net
        return net.fetch(src, 16_000_000, 30, headers={"User-Agent": "inkdock/1.0"})
    if src.startswith("http://"):
        raise ValueError("refusing plain-http calendar URL; use https:// or webcal://")
    return Path(src).expanduser().read_bytes()


def _fetch_ics(cfg: dict, start: datetime, end: datetime) -> list[Event]:
    import icalendar
    import recurring_ical_events

    tz = _tz(cfg)
    cal = icalendar.Calendar.from_ical(_read_ics(cfg["calendar"]["ics"]))
    out = []
    for comp in recurring_ical_events.of(cal).between(start, end):
        s, e = comp.get("DTSTART").dt, comp.get("DTEND").dt if comp.get("DTEND") else None
        all_day = not isinstance(s, datetime)
        if all_day:
            s = datetime.combine(s, dtime.min, tz)
            e = datetime.combine(e, dtime.min, tz) if e else s + timedelta(days=1)
        else:
            s = s.astimezone(tz) if s.tzinfo else s.replace(tzinfo=tz)
            e = (e.astimezone(tz) if e.tzinfo else e.replace(tzinfo=tz)) if e else s
        out.append(Event(_clean(comp.get("SUMMARY", "(no title)")), s, e, all_day, "", _clean(comp.get("LOCATION", ""))))
    return out


# ---- snapshot (export on the Mac, import anywhere) --------------------------

def _live_cache_path() -> Path:
    return CACHE / "calendar-live.json"


def _write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    os.replace(tmp, path)


def _live_cache_raw(start: datetime, end: datetime) -> dict | None:
    """The exporter's last EventKit reading when it is young enough and covers [start, end); otherwise None (run the helper)."""
    try:
        raw = json.loads(_live_cache_path().read_text(encoding="utf-8"))
        age = time.time() - float(raw["generated"])
        lo, hi = raw["window"]
        from . import mac_collect
        limit = mac_collect.BATTERY_EXPORT_EVERY + 60 if mac_collect.on_battery() else LIVE_CACHE_MAX_AGE   # the exporter is slower on battery
        if 0 <= age < limit and float(lo) <= start.timestamp() and end.timestamp() <= float(hi) and isinstance(raw.get("events"), list):
            return raw
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def export_snapshot(cfg: dict, path: Path, days: int = 78) -> int:
    """See export_snapshot_status; returns only the item count."""
    return export_snapshot_status(cfg, path, days)[0]


def export_snapshot_status(cfg: dict, path: Path, days: int = 78) -> tuple[int, bool]:
    """Mac only: write events (from 8 days ago, for `days` days) and reminders to a JSON file, atomically. Starting 8 days back gives the
    reading computer every earlier day of the current week, and the same window the Mac's own view uses. Returns (items, wrote).
    The synced file (an iCloud upload, then a re-parse on the other computer) is rewritten only when events, reminders or access changed, or
    when it is an hour old; the local live cache beside the repo is refreshed every time."""
    tz = _tz(cfg)
    start = datetime.combine(datetime.now(tz).date() - timedelta(days=8), dtime.min, tz)
    end = start + timedelta(days=days)
    raw = _fetch_eventkit_raw(start, end)
    if isinstance(raw.get("access"), dict) and raw["access"].get("events") is False:
        raise RuntimeError("Calendar access was lost: keeping the previous snapshot instead of publishing an empty one")
    now = time.time()
    raw["generated"] = now
    n = len(raw.get("events", [])) + len(raw.get("reminders", []))
    try:
        _write_json(_live_cache_path(), {**raw, "window": [start.timestamp(), end.timestamp()]})
    except OSError:
        pass                                    # only an optimisation: the server falls back to running the helper itself
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
        unchanged = (isinstance(old, dict) and all(old.get(k) == raw.get(k) for k in ("events", "reminders", "access"))
                     and 0 <= now - float(old.get("generated", 0)) < SNAPSHOT_REWRITE_AFTER)
    except (OSError, ValueError, TypeError):
        unchanged = False
    if unchanged:
        return n, False
    _write_json(path, raw)
    return n, True


def _read_snapshot(cfg: dict) -> CalendarData:
    p = config.resolve(cfg["calendar"]["snapshot"])
    # A file synced through iCloud/OneDrive can be empty, half-written or a not-yet-downloaded placeholder for a moment:
    # retry briefly, then let the caller keep its last good copy and try again soon.
    raw, last = None, None
    for attempt in range(3):
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            break
        except (ValueError, OSError) as e:
            last = e
            if attempt < 2:
                time.sleep(1.0)
    if raw is None:
        raise RuntimeError(f"calendar snapshot not readable yet (still syncing?): {type(last).__name__}")
    data = _from_raw(raw, _tz(cfg))
    age = time.time() - float(raw.get("generated", p.stat().st_mtime))
    if age > SNAPSHOT_MAX_AGE:
        data.note = (data.note + "; " if data.note else "") + f"calendar snapshot is {int(age // 3600)}h old"
    return data


# ---- public API -------------------------------------------------------------

def fetch(cfg: dict, first_day: date, ndays: int) -> CalendarData:
    tz = _tz(cfg)
    start = datetime.combine(first_day, dtime.min, tz)
    end = start + timedelta(days=ndays)
    ccfg = cfg.get("calendar", {})
    source = ccfg.get("source", "eventkit")
    if source == "ics":
        data = CalendarData(_fetch_ics(cfg, start, end), [])
    elif source == "snapshot":
        data = _read_snapshot(cfg)
        data.events = [e for e in data.events if e.end > start and e.start < end]
    else:
        cached = _live_cache_raw(start, end)
        if cached is not None:
            data = _from_raw(cached, tz)
            data.events = [e for e in data.events if e.end > start and e.start < end]
        else:
            data = _from_raw(_fetch_eventkit_raw(start, end), tz)
    return _filtered(cfg, data)


def _filtered(cfg: dict, data: CalendarData) -> CalendarData:
    ccfg = cfg.get("calendar", {})
    include, exclude = set(ccfg.get("include", [])), set(ccfg.get("exclude", []))
    data.events = [e for e in data.events if (not include or e.calendar in include) and e.calendar not in exclude]
    rinc, rexc = set(ccfg.get("reminder_lists", [])), set(ccfg.get("exclude_reminder_lists", []))
    data.reminders = [r for r in data.reminders if (not rinc or r.list in rinc) and r.list not in rexc]
    return data


# ---- peer: the Mac answers the PC directly over Tailscale (inkdock/peer.py) --------------------------

PEER_REFRESH_AFTER = 60.0     # the Mac re-reads EventKit in the background when its live cache is older than this
PEER_MAX_AGE = 1800.0         # an older live cache is not offered at all (the PC then reads the synced snapshot)
_peer_lock = threading.Lock()
_peer_busy = False


def peer_raw(cfg: dict) -> dict | None:
    """Mac only: the newest EventKit reading for the other computer, or None. Never waits for EventKit: a cache older than
    PEER_REFRESH_AFTER is still answered while ONE background re-read refreshes it for the next ask."""
    global _peer_busy
    if sys.platform != "darwin":
        return None
    try:
        raw = json.loads(_live_cache_path().read_text(encoding="utf-8"))
        age = time.time() - float(raw["generated"])
    except (OSError, ValueError, KeyError, TypeError):
        raw, age = None, float("inf")
    if age > PEER_REFRESH_AFTER:
        with _peer_lock:
            start = not _peer_busy
            _peer_busy = True
        if start:
            threading.Thread(target=_peer_refresh, args=(cfg,), daemon=True, name="peer-calendar").start()
    if raw is None or not 0 <= age <= PEER_MAX_AGE or not isinstance(raw.get("events"), list):
        return None
    if isinstance(raw.get("access"), dict) and raw["access"].get("events") is False:
        return None
    return {k: raw[k] for k in ("events", "reminders", "access", "generated") if k in raw}


def _peer_refresh(cfg: dict) -> None:
    global _peer_busy
    try:
        tz = _tz(cfg)
        start = datetime.combine(datetime.now(tz).date() - timedelta(days=8), dtime.min, tz)
        end = start + timedelta(days=78)
        raw = _fetch_eventkit_raw(start, end)
        if not (isinstance(raw.get("access"), dict) and raw["access"].get("events") is False):
            raw["generated"] = time.time()
            _write_json(_live_cache_path(), {**raw, "window": [start.timestamp(), end.timestamp()]})
    except Exception:
        pass   # the next ask tries again; the PC meanwhile keeps reading the synced snapshot
    finally:
        with _peer_lock:
            _peer_busy = False


def from_peer(cfg: dict, raw: dict, first_day: date, ndays: int) -> CalendarData:
    """The PC: the Mac's answer turned into the same CalendarData the snapshot gives, with the same filters."""
    tz = _tz(cfg)
    start = datetime.combine(first_day, dtime.min, tz)
    end = start + timedelta(days=ndays)
    data = _from_raw(raw, tz)
    data.events = [e for e in data.events if e.end > start and e.start < end]
    return _filtered(cfg, data)


def events_by_day(events: list[Event], first_day: date, ndays: int) -> dict[date, list[Event]]:
    """Bucket events by local day; multi-day events appear on each day they cover."""
    days: dict[date, list[Event]] = {first_day + timedelta(days=i): [] for i in range(ndays)}
    for ev in events:
        last = (ev.end - timedelta(seconds=1)).date() if ev.end > ev.start else ev.start.date()
        d = ev.start.date()
        while d <= last:
            if d in days:
                days[d].append(ev)
            d += timedelta(days=1)
    for lst in days.values():
        lst.sort(key=lambda e: (not e.all_day, e.start, e.title))
    return days


def sort_reminders(rems: list[Reminder], today: date) -> list[Reminder]:
    """Overdue first, then by due date/time, then undated; priority breaks ties."""
    def key(r: Reminder):
        undated = r.due is None
        return (undated, r.due.date() if r.due else today, (r.due.time() if r.due and r.has_time else dtime.min),
                r.priority or 99, r.title.lower())
    return sorted(rems, key=key)
