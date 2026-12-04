"""Is anyone at the computers? The Kindle rests (slow repaints, frontlight down, no cleanup flashes) when nobody is.

Signals, cheapest first:
  * this computer's keyboard/mouse idle time: Windows GetLastInputInfo, macOS HIDIdleTime from `ioreg -c IOHIDSystem`
    (sampled by one background thread every SAMPLE_SECONDS, never on a Kindle request);
  * a touch on the Kindle itself (a tap that navigates, a bus stop, a menu refresh): the host is told through the request;
  * the other computer's idle time, through the cloud-synced folder (`presence-<host>.json`: one epoch, written at most every
    SHARE_EVERY seconds while someone is active there), so working at the Mac keeps the PC's Kindle awake and vice versa;
  * a game presenting frames (the hub passes it in): a controller does not count as keyboard/mouse input.

States: "" (active), "away" (idle for `away_after`), "sleep" (idle for `sleep_after`). Nothing here is logged per sample; only state
changes are logged, with the idle time rounded to the second.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from .log import log

DEFAULTS = {
    "enabled": True,
    "away_after": 300,       # s without input before the Kindle rests
    "sleep_after": 1800,     # s without input before it rests deeper
    "away_refresh": 300,     # s between pictures while away
    "sleep_refresh": 1800,   # s between pictures while asleep
    "share": True,           # tell the other computer (through the synced folder) when someone is active here
    "media_counts": True,    # music playing on this computer (the now-playing card) counts as someone being around
}
SAMPLE_SECONDS = 5
SHARE_EVERY = 60             # s between writes of this computer's "last active" stamp to the synced folder (only while active)
PEER_READ_EVERY = 30         # s between reads of the other computer's stamp
PEER_MAX_FUTURE = 300        # a stamp further ahead of this clock than this is ignored (clock skew / garbage)


def settings(cfg: dict) -> dict:
    raw = cfg.get("presence", {}) if isinstance(cfg.get("presence", {}), dict) else {}
    out = dict(DEFAULTS)
    for k, v in raw.items():
        if k not in DEFAULTS:
            continue
        if isinstance(DEFAULTS[k], bool):
            if isinstance(v, bool):
                out[k] = v
        elif isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            out[k] = int(v)
    out["sleep_after"] = max(out["sleep_after"], out["away_after"])
    out["away_refresh"] = max(5, min(out["away_refresh"], 3600))
    out["sleep_refresh"] = max(out["away_refresh"], min(out["sleep_refresh"], 3600))
    return out


# -- this computer's input idle time ----------------------------------------------------------------------------------
def _idle_windows() -> float | None:
    import ctypes
    from ctypes import wintypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000.0   # both wrap at 2^32 ms (~49.7 days)


_HID_RE = re.compile(r'"HIDIdleTime"\s*=\s*(\d+)')


def parse_hid_idle(text: str) -> float | None:
    """Seconds from `ioreg -c IOHIDSystem` output (HIDIdleTime is in nanoseconds), or None."""
    m = _HID_RE.search(text or "")
    return int(m.group(1)) / 1e9 if m else None


def _idle_mac() -> float | None:
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem", "-d", "4"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_hid_idle(out)


def idle_seconds() -> float | None:
    """Seconds since the last keyboard/mouse input on this computer, or None when it cannot be told (then: always active)."""
    try:
        if sys.platform == "win32":
            return _idle_windows()
        if sys.platform == "darwin":
            return _idle_mac()
    except Exception:
        return None
    return None


class Presence:
    """One per hub. `state()` is cheap (no I/O): it reads what the sampler thread last saw."""

    def __init__(self, cfg: dict, *, host: str, sync_dir=None, idle_fn=None, clock=time.time, enabled: bool | None = None):
        self.cfg, self.host = cfg, host if host in ("pc", "mac") else "pc"
        self._sync_dir = sync_dir                 # callable -> Path | None (the synced folder may appear later)
        self._idle_fn = idle_fn or idle_seconds
        self._clock = clock
        self._forced_enabled = enabled
        self.local_active = clock()               # epoch of the last input seen here (start-up counts as "just now")
        self.touched = clock()                    # epoch of the last touch on the Kindle
        self.extra_active = 0.0                   # epoch of the last other sign of life (a game presenting frames)
        self.peer_active = 0.0                    # epoch from the other computer's stamp
        self._peer_read = 0.0
        self._shared = 0.0
        self._thread: threading.Thread | None = None
        self._last_state = ""
        self._lock = threading.Lock()

    # -- inputs --
    def opts(self) -> dict:
        return settings(self.cfg)

    def enabled(self) -> bool:
        return self.opts()["enabled"] if self._forced_enabled is None else self._forced_enabled

    def touch(self) -> None:
        """Someone touched the Kindle: it is being looked at."""
        self.touched = self._clock()

    def note_active(self, when: float | None = None) -> None:
        """Another sign of life (a game rendering): counts like input."""
        self.extra_active = max(self.extra_active, when if when is not None else self._clock())

    def sample(self) -> None:
        """One reading of this computer's idle time (+ the peer's stamp, + sharing ours). Runs on the sampler thread."""
        now = self._clock()
        idle = self._idle_fn()
        if idle is not None and idle >= 0:
            self.local_active = max(self.local_active, now - idle)
        elif idle is None:
            self.local_active = now   # cannot tell: never rest because of it
        opts = self.opts()
        d = self._sync_dir() if callable(self._sync_dir) else None
        if d is None:
            return
        d = Path(d)
        if opts["share"] and now - self.local_active < opts["away_after"] and now - self._shared >= SHARE_EVERY:
            self._shared = now
            try:
                tmp = d / f".presence-{self.host}.json.tmp"
                tmp.write_text(json.dumps({"active": int(self.local_active)}), encoding="utf-8")
                tmp.replace(d / f"presence-{self.host}.json")
            except OSError:
                pass
        if now - self._peer_read >= PEER_READ_EVERY:
            self._peer_read = now
            self.peer_active = read_peer(d, "mac" if self.host == "pc" else "pc", now) if opts["share"] else 0.0

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._loop, daemon=True, name="presence")
            self._thread.start()

    def _loop(self) -> None:
        while True:
            try:
                self.sample()
            except Exception as e:
                log(f"presence: sample failed ({type(e).__name__})")
            time.sleep(SAMPLE_SECONDS)

    # -- output --
    def last_active(self) -> float:
        return max(self.local_active, self.touched, self.extra_active, self.peer_active)

    def idle(self) -> float:
        return max(0.0, self._clock() - self.last_active())

    def state(self) -> str:
        """'' (someone is here), 'away' or 'sleep'."""
        if not self.enabled():
            return ""
        opts, idle = self.opts(), self.idle()
        st = "sleep" if idle >= opts["sleep_after"] else "away" if idle >= opts["away_after"] else ""
        if st != self._last_state:
            log(f"presence: {self._last_state or 'active'} -> {st or 'active'} (idle {int(idle)} s)")
            self._last_state = st
        return st

    def refresh_floor(self, st: str) -> int:
        opts = self.opts()
        return opts["sleep_refresh"] if st == "sleep" else opts["away_refresh"] if st == "away" else 0


def read_peer(d: Path, peer: str, now: float) -> float:
    """The other computer's last-active epoch from the synced folder, or 0.0 for missing/garbage/implausible."""
    try:
        data = json.loads((d / f"presence-{peer}.json").read_text(encoding="utf-8"))
        t = float(data.get("active", 0))
    except (OSError, ValueError, AttributeError, TypeError):
        return 0.0
    return t if 0 < t <= now + PEER_MAX_FUTURE else 0.0
