"""Pure helpers for demand-driven automatic dashboard selection."""
from __future__ import annotations

from datetime import datetime, time as day_time


def in_night_window(now: datetime, start: str, end: str) -> bool:
    """Return whether local wall time is in [start, end), including midnight wrap."""
    try:
        a = day_time.fromisoformat(start)
        b = day_time.fromisoformat(end)
    except (TypeError, ValueError):
        return False
    current = now.timetz().replace(tzinfo=None)
    if a == b:
        return False
    return a <= current < b if a < b else current >= a or current < b


class GameHysteresis:
    """FPS activates immediately; GPU-only evidence must persist; release is delayed."""

    def __init__(self, gpu_threshold: float = 35, gpu_start_seconds: float = 30,
                 stop_seconds: float = 60) -> None:
        self.gpu_threshold = gpu_threshold
        self.gpu_start_seconds = gpu_start_seconds
        self.stop_seconds = stop_seconds
        self.active = False
        self._gpu_since: float | None = None
        self._quiet_since: float | None = None

    def update(self, now: float, fps: float | None, gpu: float | None) -> bool:
        fps_game = fps is not None and fps > 0
        gpu_game = gpu is not None and gpu >= self.gpu_threshold
        if fps_game:
            self.active = True
            self._gpu_since = None
            self._quiet_since = None
            return True
        if gpu_game:
            self._quiet_since = None
            if self._gpu_since is None:
                self._gpu_since = now
            if now - self._gpu_since >= self.gpu_start_seconds:
                self.active = True
            return self.active
        self._gpu_since = None
        if self.active:
            if self._quiet_since is None:
                self._quiet_since = now
            if now - self._quiet_since >= self.stop_seconds:
                self.active = False
                self._quiet_since = None
        return self.active


def choose_mode(*, game: bool, playing: bool, show_now_playing: bool,
                idle_modes: list[str], idle_slot: int = 0) -> str:
    """Priority: game, enabled playing metadata (shown on weather), then idle cycle."""
    if game:
        return "performance"
    if playing and show_now_playing:
        return "weather"
    safe = [m for m in idle_modes if m in {"calendar", "agenda", "weather", "bus", "assignments"}]
    return safe[idle_slot % len(safe)] if safe else "weather"
