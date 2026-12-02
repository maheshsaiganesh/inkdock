"""Settings and the Canvas feed shared between computers through a cloud-synced folder (iCloud Drive / OneDrive ...).

The folder is `[sync] dir` in config.toml, or, when that is unset, the folder holding `[calendar] snapshot`. Inside it:
  calendar.json         written by the Mac (`export-calendar`), read by the PC
  canvas_feed           the Canvas calendar-feed URL (one line); used when this machine has no secrets/canvas_feed of its own
  shared.toml           optional: config sections both machines share (see SHARED_SECTIONS); a machine's own config.toml wins per key
  shared-settings.json  control-panel changes ({key: {"v": value, "t": epoch}}); the newest change per key wins on every machine

Cloud sync is slow and can replace a file mid-read, so every read here tolerates a missing, empty or half-written file by returning
"nothing new". Machine-specific settings never travel: [pc], [server], [wired], [sync], [nowplaying] and the snapshot/source/feed keys."""
from __future__ import annotations

import json
import math
import os
import secrets
import sys
import threading
import time
import tomllib
from pathlib import Path

from . import config

SHARED_SECTIONS = ("location", "units", "weather", "calendar", "bus", "display", "assignments", "refresh", "smart", "carousel")
LOCAL_ONLY_KEYS = {"calendar": {"source", "snapshot", "ics"}, "assignments": {"feed", "feed_file"},
                   "smart": {"gpu_threshold", "gpu_start_seconds", "game_stop_seconds"}}   # PC game detection: the Mac has no PresentMon/GPU load to tune
LOCAL_ONLY_PREFIXES = ("wired.", "pc.", "server.", "sync.", "nowplaying.")
MAX_FUTURE_STAMP = 86400   # seconds ahead of this clock a setting's edit time may be before it is ignored
UNREADABLE_GRACE = 600   # seconds a garbage shared-settings.json is left alone in case the cloud client is still writing it
_seen: dict[str, tuple] = {}
_lock = threading.Lock()


def folder(cfg: dict) -> Path | None:
    d = str(cfg.get("sync", {}).get("dir", "")).strip()
    if d:
        return config.resolve(d)       # relative paths mean "from the project", whatever folder the process was started in
    snap = str(cfg.get("calendar", {}).get("snapshot", "")).strip()
    return config.resolve(snap).parent if snap else None


def travels(key: str) -> bool:
    sec, _, name = key.partition(".")
    return not key.startswith(LOCAL_ONLY_PREFIXES) and name not in LOCAL_ONLY_KEYS.get(sec, ())


def read_feed_line(d: Path | None) -> str:
    """The first non-comment line of <folder>/canvas_feed, or ''."""
    if d is None:
        return ""
    try:
        for line in (d / "canvas_feed").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                # Only a web feed travels through the shared folder: another computer's file must never make this one read a local path.
                return line if line.lower().startswith(("https://", "webcal://")) else ""
    except OSError:
        pass
    return ""


def merge_shared_toml(user: dict) -> dict:
    """Return `user` with <folder>/shared.toml underneath it for the shared sections (user's own keys win)."""
    d = folder(user)
    if d is None:
        return user
    try:
        shared = tomllib.loads((d / "shared.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return user
    out = dict(user)
    for sec in SHARED_SECTIONS:
        section = shared.get(sec, {})
        if not isinstance(section, dict):
            print(f"shared.toml: [{sec}] is not a section; skipped", file=sys.stderr, flush=True)
            continue
        base = {k: v for k, v in section.items() if k not in LOCAL_ONLY_KEYS.get(sec, ())}
        if base:
            out[sec] = {**base, **user.get(sec, {})}
    return out


def _stamp(ent) -> float:
    """The edit time of a shared entry. Anything that is not a finite number counts as 0 (never newer than anything)."""
    t = ent.get("t") if isinstance(ent, dict) else None
    if not (isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t)):
        return 0.0
    return float(t) if t <= time.time() + MAX_FUTURE_STAMP else 0.0   # a far-future stamp would win every later edit for good


def _read_settings(d: Path) -> dict | None:
    """The shared settings: {} when the file is truly absent, None when it exists but cannot be trusted right now (half-synced, garbage,
    or evicted by iCloud to a `.shared-settings.json.icloud` placeholder). None must never be written over: it would wipe every other key."""
    try:
        raw = json.loads((d / "shared-settings.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None if (d / ".shared-settings.json.icloud").exists() else {}
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _write_settings(d: Path, data: dict) -> None:
    """Atomic, with a temporary name unique to this process so two computers syncing one folder cannot share it (no hostname: this is a shared folder)."""
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".shared-settings.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, d / "shared-settings.json")
    finally:
        tmp.unlink(missing_ok=True)


def push(cfg: dict, key: str, value, t: float | None = None) -> None:
    """Record a control-panel change for the other computers. Never raises: a missing folder just means 'local only'.
    An unreadable file is left alone; the caller's recorded edit time lets a later pull() write the change back."""
    d = folder(cfg)
    if d is None or not travels(key):
        return
    try:
        with _lock:
            data = _read_settings(d)
            if data is None:
                return
            data[key] = {"v": value, "t": time.time() if t is None else t}
            _write_settings(d, data)
    except OSError:
        pass


def pull(cfg: dict, set_key, local_times: dict[str, float] | None = None, get_key=None) -> list[str]:
    """Apply newer shared changes via set_key(key, value), which returns False to refuse a value. Returns the keys applied. Cheap when
    nothing changed. `local_times` (key -> edit time) is updated in place: an entry only wins if it is newer than what this machine has.
    With `get_key`, local changes the shared file lacks (it was offline or unreadable when they were saved) are written back, keeping their
    original times. Wall clocks decide "newer", so two machines whose clocks disagree can still pick the wrong one."""
    d = folder(cfg)
    if d is None:
        return []
    times = {} if local_times is None else local_times
    path = d / "shared-settings.json"

    def signature():
        try:
            st = path.stat()
        except OSError:
            return None, None
        return (st.st_mtime_ns << 1) ^ st.st_size, st.st_mtime

    def mark(sig):               # a local save moves the second part, so healing is not skipped after one
        return sig, (None if local_times is None else max(times.values(), default=0.0))
    sig, mtime = signature()
    if _seen.get(str(d)) == mark(sig):
        return []
    data = _read_settings(d)
    if data is None:
        if mtime is None or time.time() - mtime < UNREADABLE_GRACE:
            return []                 # half-synced or evicted: look again next time (signature not recorded)
        data = {}                     # still garbage long after any sync would have finished: only write-back can repair it
    changed = []
    for key, ent in data.items():
        if travels(key) and isinstance(ent, dict) and "v" in ent:
            t = _stamp(ent)
            if t > times.get(key, 0.0) and set_key(key, ent["v"]) is not False:
                times[key] = t
                changed.append(key)
    if get_key is not None:
        lost = {}
        for key, t in times.items():
            if travels(key) and t > (_stamp(data[key]) if key in data else -1.0):
                value = get_key(key)
                if value is not None:
                    lost[key] = {"v": value, "t": t}
        if lost and d.is_dir():       # is_dir: a cloud folder that is not there right now is not recreated
            try:
                with _lock:
                    fresh = _read_settings(d)
                    if fresh is None and mtime is not None and time.time() - mtime >= UNREADABLE_GRACE:
                        fresh = {}
                    if fresh is None:
                        return changed
                    fresh.update({k: e for k, e in lost.items() if e["t"] > (_stamp(fresh[k]) if k in fresh else -1.0)})
                    _write_settings(d, fresh)
            except OSError:
                return changed        # signature not recorded: try again next time
    _seen[str(d)] = mark(signature()[0])
    return changed
