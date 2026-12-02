"""FPS and frame pacing from PresentMon (Intel, MIT licence; github.com/GameTechDev/PresentMon).

PresentMon streams one CSV row per presented frame (ETW based, so it needs an elevated
shell or membership of the "Performance Log Users" group). We read its stdout, keep the
last minute of frames, pick the process that is actually rendering, and derive:
  fps          average over the last `fps_window` seconds
  low1 / low01 1% and 0.1% low FPS (from the 99th / 99.9th percentile frame time, last 30 s)
  jitter       mean |frame_time[i] - frame_time[i-1]| in ms (lower = smoother)
  stutters     frames slower than 2x the median in the last 30 s
  series       recent frame times (ms) for the graph
Works with PresentMon 1.x and 2.x CSV (column names are matched case-insensitively).
"""
from __future__ import annotations

import atexit
import csv
import statistics
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass

from .log import log

IGNORE = {"dwm.exe", "explorer.exe", "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe",
          "textinputhost.exe", "applicationframehost.exe", "lockapp.exe", "presentmon.exe", "presentmon-x64.exe",
          "msedgewebview2.exe", "widgets.exe", "nvcontainer.exe", "radeonsoftware.exe", "amdrsserv.exe",
          "<unknown>", "code.exe", "claude.exe", "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe",
          "opera.exe", "discord.exe", "spotify.exe", "slack.exe", "teams.exe", "ms-teams.exe", "steam.exe",
          "steamwebhelper.exe", "epicgameslauncher.exe", "taskmgr.exe", "windowsterminal.exe", "conhost.exe",
          "msiafterburner.exe", "rtss.exe", "hwinfo64.exe", "librehardwaremonitor.exe", "cinebench.exe",
          "lm studio.exe", "obs64.exe", "mpc-hc64.exe", "vlc.exe", "notepad.exe", "powertoys.exe",
          "zebar.exe", "docker desktop.exe"}
FT_COLUMNS = ("msbetweenpresents", "frametime", "msbetweendisplaychange")
PROC_COLUMNS = ("application", "processname")


@dataclass
class FrameStats:
    process: str
    fps: float
    avg_ms: float
    low1: float
    low01: float
    jitter_ms: float
    stutters: int
    series: list[float]  # recent frame times, ms (max per time bucket so spikes stay visible)
    stale: bool = False  # the game stopped presenting (alt-tabbed / paused): these are the last known values
    age_s: float = 0.0


def percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = min(len(sorted_vals) - 1, max(0, int(round(p / 100.0 * (len(sorted_vals) - 1)))))
    return sorted_vals[k]


def _trailing(frames: list[tuple[float, float]], span_ms: float) -> list[float]:
    """Frame times (ms, oldest first) covering the most recent `span_ms` of rendering. Measured in frame time, not
    arrival time, so bursty reads from PresentMon's pipe do not skew the windows."""
    out: list[float] = []
    total = 0.0
    for _t, ms in reversed(frames):
        out.append(ms)
        total += ms
        if total >= span_ms:
            break
    out.reverse()
    return out


def _bucket_max(vals: list[float], n: int) -> list[float]:
    if len(vals) <= n:
        return vals
    per = len(vals) / n
    return [max(vals[int(i * per):max(int(i * per) + 1, int((i + 1) * per))]) for i in range(n)]


class FrameMonitor:
    def __init__(self, exe: str | None, args: list[str] | None = None, fps_window: float = 2.0,
                 pacing_window: float = 30.0, series_len: int = 240, ignore: set[str] | None = None,
                 only: set[str] | None = None, hold_seconds: float = 300.0, graph_window: float = 10.0) -> None:
        self.exe = exe
        # A private ETW session name: PresentMon allows ONE session per name, and --stop_existing_session on the
        # default name kills any other PresentMon user's session (RTSS Overlay Editor, Adrenalin) and vice versa.
        self.args = args or ["--output_stdout", "--no_console_stats", "--session_name", "inkdock_pm", "--stop_existing_session"]
        self.fps_window, self.pacing_window, self.series_len = fps_window, pacing_window, series_len
        self.hold_seconds, self.graph_window = hold_seconds, graph_window
        self.ignore = {x.lower() for x in IGNORE | set(ignore or ())}
        self.only = {x.lower() for x in only} if only else None  # if set, ONLY these exes count as the game
        self.frames: deque[tuple[float, float, str, str]] = deque()  # (arrival t, frame ms, process, swapchain)
        self.lock = threading.Lock()
        self._cols: tuple[int, int, int] | None = None
        self._last: tuple[FrameStats, float] | None = None
        self.error = "" if exe else "PresentMon not configured ([pc] presentmon)"
        self._proc: subprocess.Popen | None = None
        self._stop = True
        self._thread: threading.Thread | None = None

    # -- parsing ---------------------------------------------------------------
    def feed(self, line: str, now: float | None = None) -> None:
        line = line.strip()
        if not line:
            return
        row = next(csv.reader([line]), [])
        if self._cols is None or (row and row[0].strip().lower() in PROC_COLUMNS and len(row) > 3 and not _is_number(row[1])):
            low = [c.strip().lower() for c in row]
            p = next((low.index(c) for c in PROC_COLUMNS if c in low), -1)
            f = next((low.index(c) for c in FT_COLUMNS if c in low), -1)
            if p >= 0 and f >= 0:
                self._cols = (p, f, low.index("swapchainaddress") if "swapchainaddress" in low else -1)
            return
        p, f, sc = self._cols
        if len(row) <= max(p, f) or not _is_number(row[f]):
            return
        ms = float(row[f])
        if ms <= 0 or ms > 5000:
            return
        t = time.monotonic() if now is None else now
        with self.lock:
            self.frames.append((t, ms, row[p].strip(), row[sc].strip() if 0 <= sc < len(row) else ""))
            while self.frames and t - self.frames[0][0] > 60:
                self.frames.popleft()

    def _counts(self, proc: str) -> bool:
        p = proc.lower()
        return p in self.only if self.only else p not in self.ignore

    # -- stats -------------------------------------------------------------------
    def stats(self, now: float | None = None) -> FrameStats | None:
        now = time.monotonic() if now is None else now
        with self.lock:
            frames = list(self.frames)
        recent = [fr for fr in frames if now - fr[0] <= self.fps_window and self._counts(fr[2])]
        if recent:
            counts: dict[tuple[str, str], int] = {}
            for _, _, proc, sc in recent:
                counts[(proc, sc)] = counts.get((proc, sc), 0) + 1
            # one swap chain only: a game also presents UI/overlay swap chains, and mixing them corrupts pacing
            key = max(counts, key=counts.get)  # type: ignore[arg-type]
            mine = [(t, ms) for t, ms, p, sc in frames if (p, sc) == key]
            win = _trailing(mine, self.fps_window * 1000)
            pace = _trailing(mine, self.pacing_window * 1000)
            if len(win) >= 3 and len(pace) >= 10:
                avg = statistics.fmean(win)
                srt = sorted(pace)
                med = statistics.median(srt)
                diffs = [abs(a - b) for a, b in zip(pace[1:], pace[:-1])]
                graph = _trailing(mine, self.graph_window * 1000)
                fs = FrameStats(
                    process=key[0], fps=1000.0 / avg, avg_ms=avg,
                    low1=1000.0 / max(percentile(srt, 99.0), 0.001), low01=1000.0 / max(percentile(srt, 99.9), 0.001),
                    jitter_ms=statistics.fmean(diffs) if diffs else 0.0,
                    stutters=sum(1 for v in pace if v > 2 * med), series=_bucket_max(graph, self.series_len))
                self._last = (fs, now)
                return fs
        if self._last and now - self._last[1] <= self.hold_seconds:  # game stopped presenting: keep showing it, marked
            fs, t = self._last
            return FrameStats(fs.process, fs.fps, fs.avg_ms, fs.low1, fs.low01, fs.jitter_ms, fs.stutters, fs.series,
                              stale=True, age_s=now - t)
        return None

    # -- process management -------------------------------------------------------
    def start(self) -> None:
        """Idempotent: (re)start streaming. Pair with stop() when nobody is looking."""
        if not self.exe or (self._thread and self._thread.is_alive() and not self._stop):
            return
        self._stop = False
        if not getattr(self, "_atexit", False):
            atexit.register(self.stop)  # never leave an ETW trace running after the host exits
            self._atexit = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="presentmon")
        self._thread.start()

    def stop(self) -> None:
        """Terminate PresentMon (it costs CPU while tracing) and drop old frames."""
        self._stop = True
        p = self._proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass
        with self.lock:
            self.frames.clear()

    GIVE_UP_AFTER = 5       # quick failures in a row before retries slow to once an hour
    GIVE_UP_BACKOFF = 3600

    def _pause(self, seconds: float) -> None:
        """Sleep in short steps so stop() is honoured promptly even during the hour-long back-off."""
        end = time.monotonic() + seconds
        while not self._stop and time.monotonic() < end:
            time.sleep(min(1.0, max(0.0, end - time.monotonic())))

    def _run(self) -> None:
        backoff = 5
        quick_fails = 0
        while not self._stop:
            try:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
                self._proc = subprocess.Popen([self.exe, *self.args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                              text=True, encoding="utf-8", errors="replace", bufsize=1, creationflags=flags)
                self._cols = None
                self.error = ""
                assert self._proc.stdout is not None
                started = time.monotonic()
                for line in self._proc.stdout:
                    if self._cols is None and "access" in line.lower() and "denied" in line.lower():
                        self.error = "PresentMon needs admin or the 'Performance Log Users' group"
                    self.feed(line)
                self._proc.wait()
                if self._stop:
                    return
                if not self.error:
                    self.error = f"PresentMon exited ({self._proc.returncode})"
                if time.monotonic() - started > 60:
                    backoff, quick_fails = 5, 0
                else:
                    quick_fails += 1
            except OSError as e:
                self.error = f"cannot start PresentMon: {e}"
                quick_fails += 1
            if self._stop:
                return
            if quick_fails == self.GIVE_UP_AFTER:
                log("frames:", self.error, f"(failed {quick_fails} times in a row; trying again only every hour)")
            elif quick_fails < self.GIVE_UP_AFTER:
                log("frames:", self.error)
            if quick_fails >= self.GIVE_UP_AFTER:
                backoff = self.GIVE_UP_BACKOFF
            self._pause(backoff)
            backoff = min(backoff * 2, 120) if quick_fails < self.GIVE_UP_AFTER else self.GIVE_UP_BACKOFF


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False
