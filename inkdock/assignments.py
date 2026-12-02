"""Canvas LMS assignments, read from the personal calendar feed every Canvas user has.

No API token and no installed app are needed: Canvas > Calendar > "Calendar Feed" gives a private .ics URL. Put that URL in
`secrets/canvas_feed` (one line; git-ignored) or, less safely, in `[assignments] feed` of config.toml. Anyone holding the URL can
read your calendar, so it is never logged, never put into an error message and never drawn on a picture.

The feed lists due dates only: there is no "submitted" flag and no grade in it, so the view shows what is due next and never claims
that something is overdue or missing.

Feed layout assumed (the usual Canvas one, checked against one school's instance): one VEVENT per assignment with
UID `event-assignment-<id>`, DTSTART = the due time, SUMMARY = "<name> [<course>]". Course calendar events use other UIDs and are
skipped unless `include_events = true` (they are normally already in your Calendar).
"""
from __future__ import annotations

import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

from . import config, smart
from .calendar_src import _clean

MAX_BYTES = 8 * 1024 * 1024

DEFAULTS = {
    "feed": "",                          # the URL itself (prefer feed_file: config.toml is easier to share by accident)
    "feed_file": "secrets/canvas_feed",  # a file holding the URL on its first non-comment line
    "poll_seconds": 300,                 # how often the feed is fetched while the Kindle shows the view
    "quiet_start": "03:00",              # overnight, nobody looks and nothing is due: fetch rarely and repaint rarely
    "quiet_end": "06:30",
    "quiet_poll_seconds": 3600,
    "quiet_refresh_seconds": 1800,       # how long the Kindle waits between repaints in the quiet hours
    "days_ahead": 30,
    "lookback_hours": 6,                 # keep an item this long after it was due (greyed out), so a glance still shows what just passed
    "include_events": False,
    "exclude_courses": [],               # case-insensitive substrings of the course name to hide
}


class FeedError(RuntimeError):
    """A failure whose message is safe to show on the screen and in the logs (it never contains the feed URL)."""


@dataclass
class Assignment:
    title: str
    course: str          # short label such as "MATH 1000"
    due: datetime        # timezone-aware, display timezone
    all_day: bool = False


@dataclass
class AssignmentData:
    items: list[Assignment]
    fetched: float = field(default_factory=time.time)   # epoch seconds of the last successful fetch

    @property
    def age(self) -> float:
        return time.time() - self.fetched


def opts(cfg: dict) -> dict:
    return {**DEFAULTS, **cfg.get("assignments", {})}


def feed_source(cfg: dict) -> str:
    """The configured feed URL (or local .ics path), or '' when none is set."""
    o = opts(cfg)
    if str(o["feed"]).strip():
        return str(o["feed"]).strip()
    try:
        for line in config.resolve(str(o["feed_file"])).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line
    except OSError:
        pass
    from . import syncdir   # no feed on this machine: use the one in the cloud-synced folder, if any
    return syncdir.read_feed_line(syncdir.folder(cfg))


_conf_cache: dict[str, tuple[float, bool]] = {}
CONFIGURED_TTL = 60.0


def configured(cfg: dict) -> bool:
    """Whether a feed is set. Reading it can touch a cloud-synced file, and a request asks 2-3 times, so the answer is kept for a minute."""
    key = repr((cfg.get("assignments"), cfg.get("sync"), cfg.get("calendar", {}).get("snapshot")))
    hit = _conf_cache.get(key)
    now = time.monotonic()
    if hit and now - hit[0] < CONFIGURED_TTL:
        return hit[1]
    value = bool(feed_source(cfg))
    _conf_cache[key] = (now, value)
    return value


# ---- schedule (shared by the hub and the view) -------------------------------------------------

def in_quiet_hours(cfg: dict, now: datetime) -> bool:
    o = opts(cfg)
    return smart.in_night_window(now, str(o["quiet_start"]), str(o["quiet_end"]))


def quiet_end_label(cfg: dict, h24: bool) -> str:
    """'6:30 AM' (or '06:30'): when the overnight quiet hours end."""
    end = str(opts(cfg)["quiet_end"])
    try:
        hh, mm = (int(x) for x in end.split(":")[:2])
    except ValueError:
        return end
    if h24:
        return f"{hh:02d}:{mm:02d}"
    return f"{hh % 12 or 12}{'' if mm == 0 else f':{mm:02d}'} {'AM' if hh < 12 else 'PM'}"


def poll_seconds(cfg: dict, now: datetime) -> int:
    o = opts(cfg)
    normal = max(60, int(o["poll_seconds"]))
    return max(normal, int(o["quiet_poll_seconds"])) if in_quiet_hours(cfg, now) else normal


def refresh_seconds(cfg: dict, now: datetime, normal: int) -> int:
    """Seconds the Kindle waits before asking for this view again."""
    return max(normal, int(opts(cfg)["quiet_refresh_seconds"])) if in_quiet_hours(cfg, now) else normal


# ---- parsing -----------------------------------------------------------------------------------

_SUMMARY = re.compile(r"^(.*?)\s*\[([^\[\]]*)\]\s*$")
_CODE = re.compile(r"\b([A-Za-z]{2,8})[ \-_.]?(\d{3,4}[A-Za-z]?)\b")


def short_course(raw: str) -> str:
    """'MATH 1000 Autumn 2026 (12345)' -> 'MATH 1000'; anything without a course code is cut to 14 characters."""
    m = _CODE.search(raw)
    return f"{m.group(1).upper()} {m.group(2).upper()}" if m else raw.strip()[:14]


def split_summary(summary: str) -> tuple[str, str, str]:
    """'Problem set 3 [MATH 1000 Autumn 2026]' -> ('Problem set 3', 'MATH 1000', the raw course text)."""
    m = _SUMMARY.match(summary)
    if not m:
        return summary, "", ""
    return m.group(1).strip() or summary, short_course(m.group(2)), m.group(2)


def _tz(cfg: dict):
    return config.zone(cfg)


def parse(raw: bytes, cfg: dict, now: datetime | None = None) -> list[Assignment]:
    """Turn the feed into upcoming assignments, soonest first."""
    import icalendar

    o = opts(cfg)
    tz = _tz(cfg)
    now = now or datetime.now(tz)
    lo = now - timedelta(hours=float(o["lookback_hours"]))
    hi = now + timedelta(days=int(o["days_ahead"]))
    hidden = [str(c).lower() for c in o["exclude_courses"] if str(c).strip()]
    try:
        cal = icalendar.Calendar.from_ical(raw)
    except Exception:
        raise FeedError("Canvas feed is not a calendar (check the URL)") from None
    out: dict[tuple, Assignment] = {}
    for comp in cal.walk("VEVENT"):
        if "assignment" not in str(comp.get("UID", "")).lower() and not o["include_events"]:
            continue
        start = comp.get("DTSTART")
        if start is None:
            continue
        s = start.dt
        all_day = not isinstance(s, datetime)
        if all_day:   # no time of day: due that day, so it sorts after the timed items of the same date
            due = datetime.combine(s, dtime(23, 59), tz)
        else:
            due = s.astimezone(tz) if s.tzinfo else s.replace(tzinfo=tz)
        if not lo <= due <= hi:
            continue
        title, course, raw_course = split_summary(_clean(comp.get("SUMMARY", "")) or "(untitled)")
        if any(h in raw_course.lower() for h in hidden):
            continue
        out[(title, course, due)] = Assignment(title, course, due, all_day)   # overrides can repeat an item
    return sorted(out.values(), key=lambda a: (a.due, a.title.lower()))


# ---- fetching ----------------------------------------------------------------------------------

def _read(src: str) -> bytes:
    if src.startswith("webcal://"):
        src = "https://" + src[len("webcal://"):]
    if src.startswith("http://"):
        raise FeedError("Canvas feed must be an https:// URL")
    if src.startswith("https://"):
        from . import net
        try:
            return net.fetch(src, MAX_BYTES, 20, headers={"User-Agent": "inkdock/1.0"})
        except ValueError as e:
            if "too large" in str(e):
                raise FeedError("Canvas feed is too large") from None
            raise
    return Path(src).expanduser().read_bytes()   # a saved .ics file (testing, or a feed exported by hand)


def _load(cfg: dict) -> bytes:
    """The raw feed. Raises FeedError with a screen-safe message; the URL never appears in it."""
    src = feed_source(cfg)
    if not src:
        raise FeedError("Canvas feed not configured")
    try:
        return _read(src)
    except FeedError:
        raise
    except urllib.error.HTTPError as e:
        raise FeedError(f"Canvas feed answered HTTP {e.code}" + (" (check the URL)" if e.code in (401, 403, 404) else "")) from None
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        raise FeedError("Canvas feed unreachable") from None


def fetch(cfg: dict, now: datetime | None = None) -> AssignmentData:
    return AssignmentData(parse(_load(cfg), cfg, now))


def diagnose(cfg: dict) -> str:
    """Counts only (no titles, no URL): what `python -m inkdock check-assignments` prints."""
    import icalendar

    try:
        raw = _load(cfg)
    except FeedError as e:
        return str(e) + (": put the Canvas calendar-feed URL on one line in secrets/canvas_feed" if not feed_source(cfg) else "")
    try:
        cal = icalendar.Calendar.from_ical(raw)
    except Exception:
        return "the feed was fetched but is not a calendar (wrong URL?)"
    uids = [str(c.get("UID", "")) for c in cal.walk("VEVENT")]
    kinds: dict[str, int] = {}
    for u in uids:
        kind = re.sub(r"[-_]?\d.*$", "", u) or "other"
        kinds[kind] = kinds.get(kind, 0) + 1
    upcoming = parse(raw, cfg)
    lines = [f"{len(uids)} calendar entries in the feed; by UID kind: " + ", ".join(f"{k} x{n}" for k, n in sorted(kinds.items())),
             f"{len(upcoming)} assignments in the window ({opts(cfg)['days_ahead']} days ahead, {opts(cfg)['lookback_hours']} h back)"]
    if uids and not any("assignment" in u.lower() for u in uids):
        lines.append("no UID mentions 'assignment': set include_events = true under [assignments], or tell the developer the kinds above")
    return "\n".join(lines)
