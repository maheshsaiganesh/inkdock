"""Which computer's Performance to show: how recently each one was used, and the rule that picks between them.

Both computers can serve the Kindle and either can draw the other's stats (inkdock/peer.py fetches them). `performance.source`
chooses: `pc`, `mac`, or `auto`, which follows what you are doing:

  1. a game running on exactly one computer -> that one (the same game signal Auto uses: frames being drawn, or sustained GPU load);
  2. otherwise the computer with the most recent keyboard or mouse input;
  3. a change of choice waits until the other computer has led for SWITCH_AFTER seconds, so a glance at the other screen does not flip it.

The other computer asleep or unreachable -> this one's stats, with a note saying so.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import sys
from dataclasses import dataclass

SOURCES = ("auto", "pc", "mac")
SWITCH_AFTER = 20.0      # seconds the other computer must lead before Auto switches to it
PEER_FRESH = 15.0        # a peer reading older than this counts as unreachable


@dataclass
class Activity:
    host: str                 # "pc" | "mac"
    idle_s: float | None      # seconds since the last keyboard/mouse input; None = unknown
    game: bool = False        # a game is running there (frames being drawn, or sustained GPU load)


def idle_seconds() -> float | None:
    """Seconds since this computer's last keyboard or mouse input, or None when it cannot be read.
    Game controllers do not count on Windows (GetLastInputInfo ignores XInput), which is why a running game wins first."""
    try:
        if sys.platform == "darwin":
            return _idle_mac()
        if sys.platform == "win32":
            return _idle_windows()
    except Exception:
        return None
    return None


_CG = None


def _idle_mac() -> float | None:
    global _CG
    if _CG is None:
        path = ctypes.util.find_library("CoreGraphics") or "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
        _CG = ctypes.CDLL(path)
        _CG.CGEventSourceSecondsSinceLastEventType.restype = ctypes.c_double
        _CG.CGEventSourceSecondsSinceLastEventType.argtypes = [ctypes.c_int32, ctypes.c_uint32]
    # kCGEventSourceStateCombinedSessionState = 0, kCGAnyInputEventType = ~0
    v = float(_CG.CGEventSourceSecondsSinceLastEventType(0, 0xFFFFFFFF))
    return v if v >= 0 else None


def _idle_windows() -> float | None:
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):   # type: ignore[attr-defined]
        return None
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF         # type: ignore[attr-defined]
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000.0


def _ahead(a: Activity, b: Activity) -> bool:
    """Is `a` the better source than `b` right now? A game beats no game; then the more recent input wins."""
    if a.game != b.game:
        return a.game
    ia = a.idle_s if a.idle_s is not None else float("inf")
    ib = b.idle_s if b.idle_s is not None else float("inf")
    return ia < ib


class SourcePicker:
    """Holds Auto's current choice and its hysteresis. `choose` returns (host to show, label suffix shown next to the source)."""

    def __init__(self, switch_after: float = SWITCH_AFTER) -> None:
        self.switch_after = switch_after
        self.current: str | None = None
        self._other_since: float | None = None
        self._setting: str | None = None

    def choose(self, setting: str, now: float, local: Activity, remote: Activity | None) -> tuple[str, str]:
        setting = setting if setting in SOURCES else "auto"
        if setting != self._setting:          # a new choice applies at once, and Auto starts over from the present
            self._setting, self.current, self._other_since = setting, None, None
        other = "mac" if local.host == "pc" else "pc"
        if setting != "auto":
            if setting == local.host:
                return local.host, ""
            if remote is not None and remote.host == setting:
                return setting, ""
            return local.host, f"{other.upper()} ASLEEP"
        if remote is None:
            self.current, self._other_since = local.host, None
            return local.host, f"AUTO · {other.upper()} ASLEEP"
        by_host = {local.host: local, remote.host: remote}
        best = local.host if not _ahead(remote, local) else remote.host
        if self.current not in by_host:
            self.current, self._other_since = best, None
        elif best != self.current:
            if self._other_since is None:
                self._other_since = now
            if now - self._other_since >= self.switch_after:
                self.current, self._other_since = best, None
        else:
            self._other_since = None
        return self.current, "AUTO"
