"""Owns the data sources and renders any (mode, orientation) on demand.

Lightweight by design: nothing runs unless the Kindle is asking. Each source refreshes lazily, only
for the modes that use it, in a single background thread; PC sampling and PresentMon stop 5 minutes (PC_IDLE_STOP)
after the last performance request, so an undocked Kindle costs the host ~nothing.
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

from . import (activity, assignments as assign_src, bus as bus_src, calendar_src, canvas, claude_state, codex_state, config, frames, models, mac_collect, metrics, mock, modes_assign, modes_common as modes_ui, presence as presence_src, modes_bus, modes_cal,
               modes_calendar, modes_claude, modes_weather, modes_perf, nowplaying, pc_collect, procs, screen as screen_src, smart, syncdir, weather as wx)
from .canvas import log
from .modes import Ctx

# One row per view: (renderer, seconds until the Kindle asks again (it clamps to its own MIN/MAX), seconds a frame stays cached,
# data sources it reads, pre-rendered in the background because a tap can land on it and it ticks slowly or not at all).
VIEWS = {
    "performance": (modes_perf.performance, 5, 2, ("pc",), False),    # live stats: every 5 s (4 s while a PC is busy); the Mac reading is kept warm, so each costs only a render
    "weather": (modes_weather.weather, 60, 30, ("weather", "media"), True),   # repainted every minute (a partial paint on the Kindle) so its large clock is right
    "bus": (modes_bus.bus, 30, 20, ("bus", "weather"), True),
    "assignments": (modes_assign.assignments, 300, 60, ("assign",), False),   # only the views the carousel visits are pre-rendered (a tap can land on them)
    "agenda": (modes_calendar.agenda, 300, 60, ("cal", "weather"), False),
    "week": (modes_calendar.week, 900, 60, ("cal", "weather"), False),
    "day": (modes_calendar.day, 300, 60, ("cal", "weather", "assign"), False),
    "calendar": (modes_cal.calendar, 300, 30, ("cal", "weather", "assign"), True),
    "claude": (modes_claude.claude, 10, 60, (), False),   # shared Claude/Codex view; cached by selected provider's display key
    "screen": (screen_src.view, 10, 0, (), False),   # the PC's display (two fingers held 3 s on the Kindle; never in the carousel or Auto). The change watch repaints it within ~1-3 s of a change; 10 s is the fallback
    "auto": (None, 3, 0, (), False),
}
MODES = {m: v[0] for m, v in VIEWS.items()}
REFRESH = {m: v[1] for m, v in VIEWS.items()}
TTL = {m: v[2] for m, v in VIEWS.items()}
NEEDS = {m: v[3] for m, v in VIEWS.items()}
PRERENDER_MODES = tuple(m for m, v in VIEWS.items() if v[4])   # views a tap can land on that tick slowly, or not at all
LEGACY_MODES = {"nowplaying": "weather", "clock": "weather", "month": "calendar"}   # request names older Kindle scripts still send: answered with the view that replaced them
SCREEN_CACHE = 60     # seconds a mirror frame is reused while its change counter and zoom stay the same
MEDIA_CACHE = {"playing": 2, "paused": 10}     # seconds the server holds a weather frame that shows a track
AUTO_POLL = 30         # seconds between the Kindle's checks while on Auto ([smart] auto_poll_seconds, at least 5): a game or song is noticed within one poll
MEDIA_WAIT = 1.5       # seconds a request waits for the FIRST media lookup only (8 s for every lookup while the Mac pushes frames);
                       # afterwards a request uses the last answer at once and the lookup it started lands on the next poll (a tap
                       # used to wait 0.6-1.5 s here for AppleScript on every view change)
MEDIA_WAIT_STAMP = 8.0
MEDIA_STUCK = 30.0     # a lookup running this long is given up on: one more may start (bounds thread growth)
MEDIA_REFRESH = {"playing": 3, "paused": 15}   # seconds until the Kindle asks again (it clamps to its own MIN_REFRESH)
SOURCE_TTL = {"weather": 1200, "cal": 300, "bus": 25, "assign": 300}   # seconds between refreshes while in demand
PRERENDER_EVERY = {"bus": 15, "calendar": 20}                # seconds between background re-renders of a view (default 30)
PRERENDER_LOOP = 15                          # seconds between prerender passes (each renders only what is old AND whose data or minute changed)
BATTERY_AUTO_POLL = 60      # on a Mac's battery: the Kindle's Auto check, at the soonest
BATTERY_MEDIA_REFRESH = 15  # on a Mac's battery: how often a playing track is refreshed
PRERENDER_IDLE = 600                         # stop pre-rendering this long after the last Kindle request
CLAUDE_PENDING_REFRESH = 10   # while a permission request is up (a Kindle with the change watch is told about changes at once anyway)
CLAUDE_WATCH_MAX = 30         # longest a change-watch request is held open (the Kindle asks for 25 s)
PERFORMANCE_OVERRIDE_SECONDS = 20 * 60          # a Kindle source-button choice temporarily overrides Auto for 20 minutes
WATCH_MAX = 90                # ... allowed per request: a resting Kindle (X-InkDock-Rest) holds one longer, fewer wake-ups
BUS_PICK_SECONDS = 40      # a tapped bus stop stays up this long unless tapped again
BUS_PICK_REFRESH = 10      # while one is up the Kindle asks again quickly (predictions tick, and it must notice the timeout)
PC_IDLE_STOP = 300                            # stop sampling this long after the last PC-mode request
MAC_SAMPLE_TTL = 4                            # a Mac reading costs ~0.35 s now; live views want it fresh, a push still shares it between orientations
MAC_SAMPLE_STALE = 30                         # a reading older than this is not shown while a new one is taken: the request waits (as it always did)
MAC_WARM_IDLE = 300                           # keep the Mac reading warm in the background until the Kindle has been quiet this long
INTERACTIVE_WINDOW = 120                       # a panel pin keeps a docked wireless Kindle responsive briefly, then returns to its normal cadence
PEER_CAL_TTL = 60                              # seconds between calendar reads while the Mac answers directly
CLIENT_UPDATE_WINDOW = 600                     # a panel-requested client update is offered only for this short authenticated-pull window


_POOL = None


def _dc(cls, d: dict):
    """A dataclass from the other computer's JSON: unknown keys are dropped (a newer peer), missing ones fail (an older one)."""
    names = {f.name for f in dataclasses.fields(cls)}
    return cls(**{k: v for k, v in d.items() if k in names})


def _pool():
    global _POOL
    if _POOL is None:
        from concurrent.futures import ThreadPoolExecutor
        _POOL = ThreadPoolExecutor(2, thread_name_prefix="inkdock-io")
    return _POOL


def _number(value, default, name: str, kind=float):
    """A number from the config, or `default` with a log line (the name only): a typo in the shared folder must not stop the server."""
    try:
        return kind(value)
    except (TypeError, ValueError, OverflowError):
        log(f"config: {name} is not a number; ignored")
        return default


class Hub:
    def __init__(self, cfg: dict, use_mock: bool = False, host: str | None = None) -> None:
        if use_mock:   # synthetic buses live on made-up coordinates: use their stops and routes, not the configured ones
            cfg = {**cfg, "bus": {"stops": ["s1", "s2"], "routes": ["R1", "R2", "R3", "R4"]}}
        self.cfg, self.mock = cfg, use_mock
        # Which computer's stats Performance shows: a Mac draws its own one-shot snapshot (static frames are pushed
        # over USB), a PC streams live samples. Defaults to the machine this runs on.
        self.host = host or ("mac" if sys.platform == "darwin" else "pc")
        self._mac: tuple[float, mac_collect.MacSample] | None = None
        self._mac_busy = False                         # one background Mac reading at a time
        self._mac_lock = threading.Lock()              # guards _mac_busy only (never held while sampling)
        self._mac_demand = 0.0                         # monotonic time of the Kindle's latest request (keeps the warm loop alive)
        self._mac_warm_thread: threading.Thread | None = None
        # No game rendering for this long: Performance swaps its FPS and Frame Pacing panels for something useful.
        self.fps_idle_after = float(cfg.get("pc", {}).get("fps_idle_seconds", 180))
        self._fps_active = time.monotonic()   # last moment a game was presenting frames (start-up counts as "just now")
        # Accept a pre-update Kindle profile's old slot while its bundle is refreshed.
        self.modes = list(MODES) + list(LEGACY_MODES)
        self.cal_view = self._load_cal_view()
        self.refresh = {**REFRESH, **{k: n for k, v in cfg.get("refresh", {}).items() if k in MODES and (n := _number(v, None, f"refresh.{k}", int)) is not None}}
        self.lock = threading.Lock()
        # performance repaints fast while the PC is busy (a game rendering, GPU/CPU load) and slowly when idle,
        # which keeps the e-ink quick when it matters and spares it when nothing is changing
        self.perf_active = int(cfg.get("refresh", {}).get("performance_active", 4))
        self._busy_pc = False
        self._top: tuple[float, list] | None = None   # (monotonic time, procs.top result): refreshed in the background (R03)
        self._top_running = False
        self._game_lock = threading.Lock()
        self.cache: dict[tuple[str, bool, bool], tuple[float, bytes]] = {}
        self.pinned: tuple[str, float] | None = None   # (mode, monotonic deadline) set from the control panel
        self.interactive_until = 0.0                    # short wireless fast-poll window after a panel command
        self.client_update_until = 0.0                   # a Kindle may pull the fixed client file during this window
        self.last_client = ""                          # the Kindle script's version from its User-Agent ("" = an older script that sends none)
        self.last_req: tuple | None = None             # (time, asked, shown, landscape, flip) of the Kindle's latest request
        self.sample = self.hist = None
        self.weather: wx.Weather | None = None
        self.weather_err = ""
        self.cal: calendar_src.CalendarData | None = None
        self.cal_err = ""
        self._cal_snapshot_stamp: tuple[int, int] | None = None
        self.media = None
        self.media_checked = 0.0
        self.media_wait = MEDIA_WAIT
        self._media_busy: float | None = None    # when the running media lookup started, or None
        self._media_seq = self._media_applied = 0
        self._media_answered = False             # True once any lookup has finished (ok or not): from then on requests never wait
        self._auto_shown: dict[tuple[bool, bool], tuple] = {}   # (landscape, flip) -> (cache key, png, when, media signature): what Auto last showed
        self._auto_media_playing = False
        # The other computer (inkdock/peer.py): its stats for Performance, and on a PC the Mac's calendar
        from . import peer as peer_mod
        self.peer = peer_mod.PeerLink(cfg)
        self.picker = activity.SourcePicker()
        self._perf_override_lock = threading.Lock()
        self._perf_override: tuple[str, float] | None = None   # (pc|mac, monotonic expiry); never persisted
        self._perf_sources_available = False
        self._perf_current = self.host
        self.last_peer = 0.0                     # time.time() of the other computer's latest request (keeps a woken server up)
        self._cal_from_peer = False              # the last calendar came straight from the Mac
        self._remote_busy = False                # Performance shows the other computer's PC stats, and it is busy (game, load)
        self._auto_game = smart.GameHysteresis(float(cfg.get("smart", {}).get("gpu_threshold", 35)),
                                                float(cfg.get("smart", {}).get("gpu_start_seconds", 30)),
                                                float(cfg.get("smart", {}).get("game_stop_seconds", 60)))
        self._last = {"weather": 0.0, "cal": 0.0, "bus": 0.0, "assign": 0.0}
        self._gen = {"weather": 0, "cal": 0, "bus": 0, "assign": 0}   # bumped when a source's data really changed (R13)
        self._pre_sig: dict = {}                                       # frame key -> what the last prerender was drawn from
        self._deadline = threading.local()                             # per request thread: when its total wait budget runs out (R18)
        self._shared_thread: threading.Thread | None = None
        bcfg = cfg.get("bus", {})
        SOURCE_TTL["bus"] = max(10, int(bcfg.get("poll_seconds", SOURCE_TTL["bus"])))
        api = str(bcfg.get("api") or "")
        if api and not api.lower().startswith("https://"):    # [bus] api can arrive through the shared folder: never fetch file:// or plain http
            log("config: [bus] api must start with https://; the bus view stays off")
            api = ""
        self.bus_client = (bus_src.BusClient(bcfg.get("routes", []), bcfg.get("stops", []), api)
                           if bcfg.get("routes") and bcfg.get("stops") and api and not use_mock else None)
        self.bus_data = None
        self.assign_data: assign_src.AssignmentData | None = None
        self.assign_err = ""
        self._bus_pick: tuple[str, float] | None = None   # (stop unit key, monotonic deadline)
        pre = cfg.get("prerender", {})
        self.prerender_on = bool(pre.get("enabled", True)) and not use_mock
        self.prerender_modes = [m for m in pre.get("modes", PRERENDER_MODES) if m in PRERENDER_MODES]
        ccfg = cfg.get("claude", {})
        self.claude = claude_state.ClaudeState(config.resolve(ccfg["dir"]) if ccfg.get("dir") else None)
        self.claude_enabled = bool(ccfg.get("enabled", True))
        xcfg = cfg.get("codex", {})
        self.codex = codex_state.CodexState(config.resolve(xcfg["dir"]) if xcfg.get("dir") else None)
        self.task_provider = "claude"
        self.task_scroll = {"title": 0, "reading": 0}   # Claude view: how far each too-long section is scrolled (lines / px)
        self._task_scroll_for = ""                       # what that belongs to: a new task, reply or request starts at the top
        self.watch_max = WATCH_MAX
        # Nobody at either computer for a while: the Kindle rests (slow repaints, frontlight down, no cleanup flashes); see presence.py
        self.presence = presence_src.Presence(cfg, host=self.host, sync_dir=lambda: syncdir.folder(self.cfg),
                                              enabled=False if use_mock else None)
        self.rest_shown = ""                            # "" | away | sleep: what the latest Kindle response said (X-InkDock-Rest)
        self.screen = screen_src.Screen(cfg, grab=screen_src.mock_grab if use_mock else screen_src._grab)
        self.tap_result = threading.local()   # per request thread: hit | close | miss for the tap that request carried
        self._demand: dict[tuple[bool, bool], float] = {}   # (landscape, flip) the Kindle asked for -> monotonic time
        self._pre_thread: threading.Thread | None = None
        self._busy: dict[str, threading.Thread] = {}
        pc = cfg.get("pc", {})
        self.pc_on = bool(pc.get("enabled", sys.platform == "win32")) and not use_mock
        self.collector = pc_collect.Collector(lhm_url=pc.get("lhm_url", "http://127.0.0.1:8085/data.json"), sensors=pc.get("sensors", "auto"),
                                                sample_seconds=float(pc.get("sample_seconds", 2)),
                                                gpu_index=int(pc.get("gpu", 1)) - 1) if self.pc_on else None
        pm = pc.get("presentmon", "")
        self.frames = frames.FrameMonitor(pm or None, pc.get("presentmon_args") or None, ignore=set(pc.get("fps_ignore", [])),
                                          only=set(pc.get("fps_only", []))) if self.pc_on else None
        self._pc_demand = 0.0
        self.stamp = False
        self._pc_thread: threading.Thread | None = None
        canvas.set_landscape_rotation(cfg.get("display", {}).get("landscape_rotation", 90))
        canvas.set_panel(*models.panel(cfg))
        loc = cfg.get("location", {})
        self.have_loc = bool(_number(loc.get("latitude", 0), 0.0, "location.latitude") or _number(loc.get("longitude", 0), 0.0, "location.longitude"))

    def on_battery(self) -> bool:
        """A Mac on its battery slows its optional work: no prerendering, Auto checks >= 60 s, tracks refreshed every 15 s. Always False on Windows."""
        return mac_collect.on_battery()

    def set_pin(self, mode: str | None, minutes: float = 10) -> bool:
        """Pin a view locally; a peer command uses this same deliberately small operation.

        The fast-poll marker is intentionally short and is sent only to a Kindle that is
        already fetching from this host.  It never changes an undocked Kindle's cadence.
        """
        if mode is None:
            self.pinned, self.interactive_until = None, 0.0
            self.invalidate()
            return True
        if mode not in MODES or mode == "auto" or not isinstance(minutes, (int, float)) or isinstance(minutes, bool) or minutes != minutes or not 1 <= minutes <= 240:
            return False
        now = time.monotonic()
        self.pinned = (mode, now + 60 * min(240, max(1, float(minutes))))
        self.interactive_until = max(self.interactive_until, now + INTERACTIVE_WINDOW)
        self.invalidate()
        return True

    def interactive(self) -> bool:
        """Whether the next response should ask a docked wireless Kindle to poll quickly."""
        return self.interactive_until > time.monotonic()

    def request_wireless_refresh(self) -> None:
        """Queue fresh data for the Kindle's next pull, without polling while it is away.

        The Kindle deliberately has no inbound network service.  A panel action therefore
        cannot push into it; it makes every source due for its next authenticated pull and
        briefly asks a docked wireless client to use its quick follow-up cadence.  In
        particular this must not start PC sampling until the Kindle actually asks.
        """
        self.invalidate()
        for name in self._last:
            self._last[name] = 0.0
        self._mac = None
        self.interactive_until = max(self.interactive_until, time.monotonic() + INTERACTIVE_WINDOW)

    def request_client_update(self) -> None:
        """Offer the fixed Kindle client file on the next authenticated wireless pull.

        This deliberately uses the existing outbound, pinned HTTPS path. It is not a
        general file service and it never wakes a Kindle that is away.
        """
        self.request_wireless_refresh()
        self.client_update_until = max(self.client_update_until, time.monotonic() + CLIENT_UPDATE_WINDOW)

    def client_update_pending(self) -> bool:
        return self.client_update_until > time.monotonic()

    def client_update(self) -> tuple[bytes, str] | None:
        """The sole remote-update payload: a bounded, reviewable POSIX client script."""
        try:
            data = (config.ROOT / "kindle" / "inkdock" / "inkdock.sh").read_bytes()
        except OSError:
            return None
        if not (1024 <= len(data) <= 1_000_000) or not data.startswith(b"#!/bin/sh\n"):
            return None
        return data, hashlib.sha256(data).hexdigest()

    def start(self) -> None:
        """Nothing to start: every source is demand-driven (kept for the CLI's call)."""

    # -- PC sampling: only while something is looking ---------------------------------
    def _pc_loop(self) -> None:
        every = float(self.cfg.get("pc", {}).get("sample_seconds", 2))
        while time.monotonic() - self._pc_demand < PC_IDLE_STOP:
            try:
                s = self.collector.sample()
                with self.lock:
                    self.sample = s
                    self.hist = {k: list(v) for k, v in self.collector.history.items()}
                self._feed_game()   # every sample, not only per Kindle request: a game is noticed within ~30 s (R22)
            except Exception:
                log("pc sample failed:\n" + traceback.format_exc())
            time.sleep(every)
        if self.frames:
            self.frames.stop()
        log("pc sampling idle: stopped")

    def _pc_demanded(self) -> None:
        self._pc_demand = time.monotonic()
        if not self.pc_on:
            return
        if self.frames:
            self.frames.start()
        if not (self._pc_thread and self._pc_thread.is_alive()):
            self._pc_thread = threading.Thread(target=self._pc_loop, daemon=True, name="pc")
            self._pc_thread.start()
            end = time.monotonic() + 4.0  # first request after idle: wait for the first sample, not an empty frame
            while self.sample is None and time.monotonic() < end:
                time.sleep(0.1)
            if self.frames and self.frames.exe and not self.frames.error:
                time.sleep(2.0)  # PresentMon needs a moment to attach before FPS is known (skipped when it is unconfigured or failing)

    def _feed_game(self, gpu_override: float | None = None) -> bool:
        """Feed the game hysteresis with the newest FPS/GPU evidence. Safe from the sampling thread and from request threads."""
        with self.lock:
            sample = self.sample
        fs = self.frames.stats() if self.frames else None
        gpu = gpu_override if gpu_override is not None else (sample.gpu_util if sample else None)
        with self._game_lock:
            return self._auto_game.update(time.monotonic(), fs.fps if fs and not fs.stale else None, gpu)

    TOP_APPS_EVERY = 30.0

    def _top_apps(self) -> list | None:
        """Busiest apps for the idle Performance slot. procs.top() costs ~1 s of CPU, so a single background thread refreshes it at most
        every TOP_APPS_EVERY seconds and requests only ever read the last result (None until the first scan finishes)."""
        now = time.monotonic()
        with self.lock:
            last = self._top
            due = not self._top_running and (last is None or now - last[0] >= self.TOP_APPS_EVERY)
            if due:
                self._top_running = True

        if due:
            def scan() -> None:
                try:
                    result = procs.top(3)
                    with self.lock:
                        self._top = (time.monotonic(), result)
                except Exception:
                    log("top processes failed: " + traceback.format_exc())
                    with self.lock:
                        self._top = (time.monotonic(), (last[1] if last else []))
                finally:
                    with self.lock:
                        self._top_running = False
            threading.Thread(target=scan, daemon=True, name="top-apps").start()
        return last[1] if last else None

    def _mac_sample(self) -> mac_collect.MacSample:
        """This Mac's reading for Performance. A fresh one (<= MAC_SAMPLE_TTL) is used as is. An older one is still shown while ONE new
        reading is taken in the background, so a tap onto Performance no longer waits 0.35-1 s for it. The request waits only when there
        is no reading yet, when it is older than MAC_SAMPLE_STALE, or when frames are pushed over USB (they must be current)."""
        have = self._mac
        now = time.monotonic()
        if have is not None and now - have[0] <= MAC_SAMPLE_TTL:
            return have[1]
        if have is None or self.stamp or now - have[0] > MAC_SAMPLE_STALE:
            self._mac = (time.monotonic(), mac_collect.sample())
            return self._mac[1]
        self._mac_refresh()
        return have[1]

    def _mac_refresh(self) -> None:
        with self._mac_lock:
            if self._mac_busy:
                return
            self._mac_busy = True

        def run() -> None:
            try:
                self._mac = (time.monotonic(), mac_collect.sample())
            except Exception:
                log("mac sample failed:\n" + traceback.format_exc())
            finally:
                with self._mac_lock:
                    self._mac_busy = False
        threading.Thread(target=run, daemon=True, name="mac-sample").start()

    def _mac_warm(self) -> None:
        """While the Kindle is in use (a request within MAC_WARM_IDLE) and Performance is one of its views, keep this Mac's reading at most
        MAC_SAMPLE_TTL old in the background, so a tap onto Performance only renders. Never on battery, never for pushed frames, and
        only once Performance has been drawn (a first reading exists): a Kindle that never shows it costs no sampling."""
        if self.host != "mac" or self.mock or self.stamp or self._mac is None:
            return
        self._mac_demand = time.monotonic()
        if self._mac_warm_thread and self._mac_warm_thread.is_alive():
            return
        self._mac_warm_thread = threading.Thread(target=self._mac_warm_loop, daemon=True, name="mac-warm")
        self._mac_warm_thread.start()

    def _mac_warm_loop(self) -> None:
        while time.monotonic() - self._mac_demand < MAC_WARM_IDLE:
            try:
                if not self.on_battery() and "performance" in self.carousel():
                    have = self._mac
                    if have is None or time.monotonic() - have[0] >= MAC_SAMPLE_TTL - 1:
                        self._mac = (time.monotonic(), mac_collect.sample())
            except Exception:
                log("mac warm sample failed:\n" + traceback.format_exc())
            time.sleep(1.0)

    # -- weather / calendar: lazy, single-flight ---------------------------------------
    def _cal_source(self) -> str:
        src = self.cfg.get("calendar", {}).get("source") or ("eventkit" if sys.platform == "darwin" else "none")
        if src == "none" and self._peer_calendar_on():
            return "peer"        # a PC with no calendar of its own asks the Mac
        return src

    def _peer_calendar_on(self) -> bool:
        """A PC reads the calendar from the Mac directly when peering is on (the synced snapshot stays the fallback)."""
        return self.host == "pc" and not self.mock and self.peer.enabled

    def _calendar_snapshot_path(self) -> Path:
        snapshot = Path(self.cfg.get("calendar", {}).get("snapshot", "")).expanduser()
        if not snapshot.is_absolute():
            snapshot = Path(__file__).resolve().parent.parent / snapshot
        return snapshot

    def _calendar_snapshot_stamp(self) -> tuple[int, int] | None:
        try:
            path = self._calendar_snapshot_path()
            if not path.is_file():
                return None
            stat = path.stat()
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return None

    def invalidate(self) -> None:
        """Drop every cached frame AND what Auto last showed: a changed setting or pin must reach the Kindle at the next poll, not after the
        same-bytes timer (up to 10 minutes) has run out."""
        self.cache.clear()
        self._auto_shown.clear()

    WAKE_JUMP = 60.0   # seconds the wall clock may gain over the monotonic clock before the machine is assumed to have slept

    def _wake_check(self) -> None:
        """time.monotonic() stops while a Mac sleeps, so every TTL here would still think the old picture and data are fresh. A wall clock
        that gained more than WAKE_JUMP seconds over the monotonic clock means a sleep (or a big clock step): drop the frames and make
        every source due again. Backward jumps are ignored."""
        wall, mono = time.time(), time.monotonic()
        ref = getattr(self, "_wake_ref", None)
        self._wake_ref = (wall, mono)
        if ref is None or (wall - ref[0]) - (mono - ref[1]) <= self.WAKE_JUMP:
            return
        log("woke from sleep (or the clock stepped): refreshing pictures and data")
        self.invalidate()
        for name in self._last:
            self._last[name] = 0.0
        self._mac = None

    def _media_sig(self) -> tuple:
        """What the weather view shows about the music: a change repaints Auto at once, nothing else does."""
        with self.lock:
            m = self.media
        return (getattr(m, "title", ""), getattr(m, "artist", ""), bool(getattr(m, "playing", False))) if m is not None else ()

    def _invalidate_calendar_frames(self) -> None:
        for mode in ("agenda", "week", "day"):
            for landscape in (False, True):
                for flip in (False, True):
                    self.cache.pop((mode, landscape, flip), None)
        for key in [k for k in list(self.cache) if isinstance(k[0], str) and k[0].startswith("calendar|")]:   # the Calendar tab's own frames
            self.cache.pop(key, None)

    def _gens(self, mode: str) -> tuple:
        """Change counters of the data sources a view draws from: Auto repaints as soon as one moves."""
        return tuple(self._gen[s] for s in NEEDS.get(mode, ()) if s in self._gen)

    def note_client(self, version: str) -> None:
        self.last_client = version

    def calendar_available(self) -> bool:
        """Whether the Kindle should visit the calendar tab. A Canvas feed alone is enough: the tab holds the only route to Assignments."""
        return self._calendar_data_available() or (not self.mock and assign_src.configured(self.cfg))

    def _calendar_data_available(self) -> bool:
        """Whether usable calendar data is cached; probe configured sources asynchronously to recover later."""
        if self.mock:
            return True
        calendar_cfg = self.cfg.get("calendar", {})
        source = self._cal_source()
        if source == "none":
            return False
        if source == "eventkit" and sys.platform != "darwin":
            return False
        if source == "snapshot":
            stamp = self._calendar_snapshot_stamp()
            if stamp is None:
                # iCloud/OneDrive briefly remove or replace a file while syncing it: keep showing the last good copy.
                with self.lock:
                    return self.cal is not None
            # Snapshot exports are replaced by the Mac host. Invalidate the source TTL when
            # that file changes so its next Kindle request picks up the new calendar data.
            if stamp != self._cal_snapshot_stamp:
                self._last["cal"] = 0.0
                self._invalidate_calendar_frames()
        elif source == "ics":
            if not calendar_cfg.get("ics"):
                return False
        elif source not in ("eventkit", "peer"):
            return False
        # Let the 5-minute single-flight cache discover new snapshots or recover from transient
        # EventKit/ICS failures, even while the Kindle is currently showing a non-calendar mode.
        self._ensure("cal", 0.0)
        with self.lock:
            return self.cal is not None

    def _fetch_weather(self) -> None:
        if not self.have_loc:
            self.weather_err = "set [location] in config.toml"
            return
        try:
            w = wx.fetch(self.cfg)
            with self.lock:
                self.weather, self.weather_err = w, ""
                self._gen["weather"] += 1
        except Exception as e:
            self.weather_err = f"weather fetch failed: {e}"
            log(self.weather_err)
            self._last["weather"] = time.monotonic() - SOURCE_TTL["weather"] + 180  # retry in 3 min

    def _fetch_cal(self) -> None:
        source = self._cal_source()
        snapshot_stamp = self._calendar_snapshot_stamp() if source == "snapshot" else None
        if source == "none":
            self.cal_err = "calendar not configured"
            return
        try:
            today = datetime.now(config.zone(self.cfg)).date()
            cfg = {**self.cfg, "calendar": {**self.cfg.get("calendar", {}), "source": source}}
            raw = self.peer.ask("calendar", timeout=8.0) if source in ("peer", "snapshot") and self._peer_calendar_on() else None
            self._cal_from_peer = raw is not None
            if raw is not None:
                data = calendar_src.from_peer(cfg, raw, today - timedelta(days=8), 70)
            elif source == "peer":
                raise RuntimeError("the Mac is not answering (asleep?)")
            else:
                data = calendar_src.fetch(cfg, today - timedelta(days=8), 70)
            with self.lock:
                old = self.cal
                changed = old is None or (old.events, old.reminders, old.note) != (data.events, data.reminders, data.note)
                self.cal, self.cal_err = data, ""
                if changed:
                    self._gen["cal"] += 1
                if source == "snapshot":
                    self._cal_snapshot_stamp = snapshot_stamp
            if changed:
                self._invalidate_calendar_frames()
        except Exception as e:
            self.cal_err = f"calendar update failed: {type(e).__name__ if isinstance(e, OSError) else e}"   # an OSError message holds a file path
            log(self.cal_err)
            if source == "snapshot":
                self._cal_snapshot_stamp = snapshot_stamp
            self._last["cal"] = time.monotonic() - SOURCE_TTL["cal"] + 90

    def _fetch_bus(self) -> None:
        if self.bus_client is None:
            return
        try:
            data = self.bus_client.refresh()
            with self.lock:
                self.bus_data = data
                self._gen["bus"] += 1
        except Exception:
            log("bus update failed:\n" + traceback.format_exc())

    def _fetch_assign(self) -> None:
        if not assign_src.configured(self.cfg):
            return
        try:
            data = assign_src.fetch(self.cfg, self._now())
            with self.lock:
                old = self.assign_data
                changed = old is None or old.items != data.items
                self.assign_data, self.assign_err = data, ""
                if changed:
                    self._gen["assign"] += 1
            if changed:
                for landscape in (False, True):
                    for flip in (False, True):
                        self.cache.pop(("assignments", landscape, flip), None)
        except assign_src.FeedError as e:   # the message is URL-free by construction
            self.assign_err = str(e)
            log(f"assignments update failed: {e}")
            self._last["assign"] = time.monotonic() - self._ttl("assign") + 90   # retry in 90 s
        except Exception as e:
            self.assign_err = "Canvas update failed"
            log(f"assignments update failed: {type(e).__name__}")
            self._last["assign"] = time.monotonic() - self._ttl("assign") + 90

    def _ttl(self, name: str) -> int:
        """Seconds between refreshes of a source. The bus API is asked far less often in the `[bus]` quiet hours (default
        00:00-05:00, once an hour): nobody uses the view then, and the endpoint is unofficial."""
        ttl = SOURCE_TTL[name]
        if name == "cal" and self._cal_from_peer:
            return PEER_CAL_TTL   # straight from the Mac is cheap and fresh: ask more often than the synced file is read
        if name == "assign":   # quiet hours (default 03:00-06:30): the feed is fetched hourly instead of every few minutes
            return assign_src.poll_seconds(self.cfg, self._now())
        if name == "bus":
            q = self.cfg.get("bus", {})
            if smart.in_night_window(self._now(), str(q.get("quiet_start", "00:00")), str(q.get("quiet_end", "05:00"))):
                return max(ttl, int(q.get("quiet_poll_seconds", 3600)))
        return ttl

    REQUEST_BUDGET = 6.0     # seconds one Kindle request may spend waiting for slow sources in total (the Kindle gives up after 12)
    BUS_DUE_WAIT = 2.0       # a due bus poll is waited for this long so the frame carries the round the request started

    def _ensure(self, name: str, wait_first: float, due_wait: float = 0.0) -> None:
        now = time.monotonic()
        th = self._busy.get(name)
        if (th and th.is_alive()) or (self._last[name] and now - self._last[name] < self._ttl(name)):
            return
        first = self._last[name] == 0.0
        self._last[name] = now
        metrics.inc("fetch." + name)
        th = threading.Thread(target={"weather": self._fetch_weather, "cal": self._fetch_cal, "bus": self._fetch_bus,
                                      "assign": self._fetch_assign}[name],
                              daemon=True, name=name)
        self._busy[name] = th
        th.start()
        wait = wait_first if first else due_wait   # first request: wait a little so the frame isn't empty (EventKit may be slow)
        if wait > 0:
            deadline = getattr(self._deadline, "value", None)
            if deadline is not None:
                wait = min(wait, max(0.0, deadline - time.monotonic()))
            th.join(wait)

    def _media(self):
        """The current track. One lookup at a time runs in the background (a hung media session must not hold a thread per request or block
        the Kindle's fetch). Only the very first lookup is waited for (briefly); after that a request answers at once with the last
        answer and the lookup it started serves the next poll. Pushed (stamp) frames are static, so they still wait for a fresh answer."""
        if self.mock:
            return mock.playback()
        now = time.monotonic()
        done = None
        with self.lock:
            due = now - self.media_checked >= 3
            busy = self._media_busy
            if due and (busy is None or now - busy > MEDIA_STUCK):
                if busy is not None:
                    log("media lookup has been stuck for over 30 s; starting another")
                self.media_checked = self._media_busy = now
                self._media_seq += 1
                done = threading.Event()
                threading.Thread(target=self._media_lookup, args=(self._media_seq, now, done), daemon=True, name="media").start()
        if done is not None and (self.stamp or not self._media_answered):
            done.wait(MEDIA_WAIT_STAMP if self.stamp else self.media_wait)
        with self.lock:
            return self.media

    def _media_lookup(self, seq: int, started: float, done: threading.Event) -> None:
        try:
            result, ok = nowplaying.fetch(self.cfg), True
        except Exception:
            result, ok = None, False      # a failed lookup keeps the previous answer; only a real "nothing playing" clears it
        with self.lock:
            if ok and seq > self._media_applied:
                self.media, self._media_applied = result, seq
            if self._media_busy == started:
                self._media_busy = None
            self._media_answered = True
        done.set()

    def _auto_mode(self) -> str:
        """Resolve auto per Kindle request; no independent classifier or media polling thread."""
        if self.pinned and self.pinned[1] > time.monotonic() and self.pinned[0] in MODES:
            return self.pinned[0]
        snap = self._claude_snap()
        if snap is not None and snap.active:   # Claude Code is being worked with on this computer: its view comes first
            return "claude"
        codex = self._codex_snap()
        if codex is not None and codex.active:
            return "claude"
        if self.pc_on:
            self._pc_demanded()
        with self.lock:
            sample = self.sample
        gpu = sample.gpu_util if sample else None
        if gpu is None and self.host == "mac" and not self.mock and self.cfg.get("smart", {}).get("mac_game_detect", True):
            from . import mac_sensors   # no FPS source on macOS: sustained GPU load (>=35 % for 30 s) is the game signal
            gpu = mac_sensors.gpu_util()
        game = self._feed_game(gpu)
        cfg = self.cfg.get("smart", {})
        now = self._now()
        media = self._media() if cfg.get("show_now_playing", True) and not game else None
        idle = list(cfg.get("idle_modes", ["agenda", "weather"]))
        if self.bus_client is None and not self.mock:   # the bus view needs [bus] in config.toml
            idle = [m for m in idle if m != "bus"]
        if not self.mock and not assign_src.configured(self.cfg):   # the assignments view needs a Canvas feed
            idle = [m for m in idle if m != "assignments"]
        period = max(60, int(cfg.get("idle_rotation_seconds", 900)))
        slot = int(time.time() // period)
        if not cfg.get("enabled", True):
            game = False
            media = None
        self._auto_media_playing = bool(media and media.playing)
        chosen = smart.choose_mode(game=game, playing=bool(media and media.playing),
                                   show_now_playing=bool(cfg.get("show_now_playing", True)), idle_modes=idle,
                                   idle_slot=slot)
        if chosen == "assignments":
            self._ensure("assign", 4.0)
            with self.lock:
                if self.assign_data is None and not self.mock:
                    chosen = "weather"
        if chosen in {"calendar", "agenda", "day", "week"}:
            cal_source = self._cal_source()
            if cal_source == "none":
                idle_without_calendar = [m for m in idle if m == "weather"]
                chosen = idle_without_calendar[slot % len(idle_without_calendar)] if idle_without_calendar else "weather"
            elif cal_source == "eventkit" and sys.platform != "darwin":
                return "weather"
            elif cal_source == "snapshot":
                if self._calendar_snapshot_stamp() is None and self.cal is None:   # not yet synced; a cached copy is kept
                    return "weather"
            elif cal_source == "ics" and not self.cfg.get("calendar", {}).get("ics"):
                return "weather"
            if chosen in {"calendar", "agenda"}:
                self._ensure("cal", 4.0)
                with self.lock:
                    cal = self.cal
                if cal is None:
                    chosen = "weather"
            elif chosen in {"day", "week"}:
                self._ensure("cal", 4.0)
                with self.lock:
                    cal = self.cal
                if cal is None:
                    chosen = "weather"
        return chosen

    # -- rendering -----------------------------------------------------------------------
    def _now(self) -> datetime:
        return datetime.now(config.zone(self.cfg))

    def utc_offset(self) -> int:
        """Seconds east of UTC in the configured zone right now (DST included). Sent to the Kindle (X-InkDock-Utc-Offset), whose own
        clock is UTC, so its night dimming follows the local time of day."""
        off = self._now().utcoffset()
        return int(off.total_seconds()) if off is not None else 0

    def _ctx(self, mode: str, landscape: bool, passive: bool = False) -> Ctx:
        """`passive` (background pre-rendering) only reads what is already cached: it never starts a fetch, never wakes the PC
        sampler and never queries the media session, so pre-rendering adds no API or sensor traffic of its own."""
        ensure = (lambda name, wait: None) if passive else self._ensure
        now = self._now()
        if mode == "claude":
            claude, codex, provider, both = self._task_sources()
            if claude is None and codex is None and self.mock:
                claude, provider = mock.claude(), "claude"
            chosen = claude if provider == "claude" else codex_state.CodexState.as_claude_snapshot(codex)
            if chosen is not None:
                chosen.task_switch = both
            return Ctx(self.cfg, now, landscape, claude=chosen, task_provider=provider, task_switch=both,
                       task_scroll=self._scroll_for(chosen, provider))
        if mode == "screen":
            return Ctx(self.cfg, now, landscape, screen=self.screen)
        if self.mock:
            s, h, fs = mock.pc_sample()
            tz = now.tzinfo     # the same zone _now() uses, so mock events land on the right hours
            mac = mock.mac_sample() if self.host == "mac" and mode == "performance" else None
            return Ctx(self.cfg, now, landscape, s, h, fs, "", mock.weather(now.date()), mock.calendar(now.date(), tz),
                       mock.playback() if mode in ("weather", "performance") or mac is not None else None, stamp=self.stamp, mac=mac,
                       bus=mock.bus() if mode == "bus" else None, bus_pick=self._current_pick(), cal_view=self.cal_view,
                       assign=mock.assignments(now, tz) if mode in ("assignments", "day", "calendar") else None)
        label = ""
        shown = self.host
        if mode == "performance" and not passive:
            shown, label, remote = self._perf_choice()
            self._remote_busy = False
            if remote is not None:
                ctx = self._remote_perf_ctx(remote, landscape, now, label)
                if ctx is not None:
                    return ctx
                label = ""
        if self.host == "mac" and mode == "performance":   # this Mac's own stats
            fut = _pool().submit(self._media)    # the osascript track lookup (~0.6 s) runs while the stats are sampled
            mac = self._mac_sample()
            return Ctx(self.cfg, now, landscape, stamp=self.stamp, mac=mac, media=fut.result(), source_label=label,
                       **self._performance_ctx_fields(shown))
        needs = NEEDS[mode]
        if self.pc_on and ("pc" in needs or mode == "auto") and not passive:
            self._pc_demanded()  # any request keeps PC sampling and the FPS history alive while the Kindle is connected
        if "weather" in needs:
            ensure("weather", 12.0)
        if "cal" in needs:
            ensure("cal", 10.0)
        if "bus" in needs:
            ensure("bus", 8.0)
        if "assign" in needs:
            ensure("assign", 8.0)
        media = (self.media if passive else self._media()) if "media" in needs else None
        with self.lock:
            s, h, w, c = self.sample, copy.copy(self.hist), self.weather, self.cal
            bus_data = self.bus_data
            assign_data = self.assign_data
        notes = []
        if "weather" in needs and self.weather_err and w is None:
            notes.append(self.weather_err)
        elif "weather" in needs and w and (datetime.now(w.fetched_at.tzinfo) - w.fetched_at) > timedelta(minutes=90):
            notes.append("weather data is stale")
        if "cal" in needs and self.cal_err and self._cal_source() != "none":
            notes.append(self.cal_err + (" (showing older data)" if c else ""))
        if "assign" in needs and self.assign_err and assign_src.configured(self.cfg):
            notes.append(self.assign_err + (" (showing older data)" if assign_data else ""))
        if "pc" in needs and self.pc_on and s is not None and not s.sensors_ok:
            notes.append("No sensor source: start MSI Afterburner (temps and GPU load unavailable)")
        if "pc" in needs and self.pc_on and s is not None and s.sensors_ok and s.gpu_util is None and self.collector.source == "afterburner":
            notes.append("GPU load unavailable")
        if "pc" in needs and self.pc_on and s is not None and (time.time() - s.t) > 30:
            notes.append("PC sampling stalled")
        fs, hint = (self.frames.stats(), self.frames.error) if self.frames and "pc" in needs else (None, "")
        fps_idle, top_procs = False, None
        if mode == "performance":
            if fs is not None and not fs.stale:
                self._fps_active = time.monotonic()
                self.presence.note_active()   # a game presenting frames: someone is playing (a controller is no keyboard/mouse input)
            fps_idle = time.monotonic() - self._fps_active >= self.fps_idle_after
            media = self._media()   # idle: bottom-right; portrait while gaming: beside the FPS tile
            if fps_idle:   # the freed panels show the weather, what is playing and the next calendar event
                self._ensure("weather", 12.0)
                self._ensure("cal", 10.0)
                with self.lock:
                    w, c = self.weather, self.cal
            if fps_idle or (not landscape and not (media is not None and getattr(media, "title", ""))):
                top_procs = self._top_apps()   # the idle slot, or the portrait game row's fallback when nothing is playing
        if mode == "performance":   # a passive prerender of another view must not overwrite the Performance refresh decision
            self._busy_pc = bool((fs is not None and not fs.stale) or (s is not None and ((s.gpu_util or 0) >= 15 or s.cpu_util >= 30)))
        if mode == "performance" and hint:
            notes.append(hint)
        return Ctx(self.cfg, now, landscape, s, h, fs, hint, w, c, media, notes, stamp=self.stamp, fps_idle=fps_idle,
                   top_procs=top_procs, bus=bus_data, bus_pick=self._current_pick(), cal_view=self.cal_view, assign=assign_data,
                   source_label=label, **(self._performance_ctx_fields(shown) if mode == "performance" else {}))

    # -- Performance from either computer (inkdock/activity.py, inkdock/peer.py) ------------------
    def perf_source(self) -> str:
        v = str((self.cfg.get("performance") or {}).get("source", "auto"))
        return v if v in activity.SOURCES else "auto"

    def _perf_override_state(self) -> tuple[str, int]:
        """The temporary Kindle choice and whole minutes left, or ('', 0) after its 20-minute window."""
        now = time.monotonic()
        with self._perf_override_lock:
            if self._perf_override is None:
                return "", 0
            source, until = self._perf_override
            if until <= now:
                self._perf_override = None
                return "", 0
            return source, max(1, int((until - now + 59) // 60)) * 60

    def _performance_ctx_fields(self, source: str) -> dict:
        override, seconds = self._perf_override_state()
        return {"perf_sources_available": self._perf_sources_available and not self.mock,
                "perf_source": source if source in ("pc", "mac") else self.host,
                "perf_source_setting": self.perf_source(),
                "perf_override_seconds": seconds if override else 0}

    def set_perf_source(self, source: str, relay: bool = True) -> bool:
        """Set the persistent Auto / PC / Mac Performance choice from the control panel."""
        if source not in activity.SOURCES:
            return False
        self.cfg.setdefault("performance", {})["source"] = source
        with self._perf_override_lock:
            self._perf_override = None
        if not self.mock:
            try:
                from . import gui
                gui._persist("performance.source", source)   # saved here and in the shared folder
            except Exception as e:
                log(f"performance source: not saved ({type(e).__name__})")
            if relay:
                from . import peer as peer_mod
                peer_mod.relay_source(self.cfg, source)       # the other computer agrees at once
        self.invalidate()
        return True

    def set_perf_override(self, source: str, seconds: int = PERFORMANCE_OVERRIDE_SECONDS, relay: bool = True) -> bool:
        """Temporarily select one Performance source from the Kindle; Auto resumes after `seconds`."""
        if source not in ("pc", "mac") or isinstance(seconds, bool) or not isinstance(seconds, int) or not 60 <= seconds <= 3600:
            return False
        with self._perf_override_lock:
            self._perf_override = (source, time.monotonic() + seconds)
        self.invalidate()       # Auto may currently be reusing its last identical frame; make the chosen source show now.
        if relay and not self.mock:
            from . import peer as peer_mod
            peer_mod.relay_source_override(self.cfg, source, seconds)
        return True

    def performance_source_tap(self, landscape: bool, tx: int, ty: int) -> str:
        """A tap on the visible PC or Mac button starts a temporary override; taps elsewhere do nothing."""
        if not self._perf_sources_available or not self.peer.enabled:
            self.tap_result.value = "miss"
            return "miss"
        source = modes_ui.performance_source_at(landscape, tx, ty)
        if source is None or not self.set_perf_override(source):
            self.tap_result.value = "miss"
            return "miss"
        self.tap_result.value = "hit"
        return "hit"

    def _local_activity(self) -> activity.Activity:
        """This computer's activity. Its own sampling keeps running even while the other computer's stats are shown, or a game started
        here would go unnoticed."""
        game = self._auto_game.active
        if self.host == "pc" and self.pc_on and not self.mock:
            self._pc_demanded()                      # feeds the game hysteresis from the sampling thread
            game = self._auto_game.active
        elif self.host == "mac" and not self.mock and self.cfg.get("smart", {}).get("mac_game_detect", True):
            game = self._feed_game(self._mac_sample().gpu_util)
        return activity.Activity(self.host, activity.idle_seconds(), game)

    def _perf_choice(self) -> tuple[str, str, dict | None]:
        """(computer to show, corner label suffix, the other computer's reading when it is the one shown)."""
        if self.mock or not self.peer.enabled:
            self._perf_sources_available = False
            self._perf_current = self.host
            return self.host, "", None
        remote = self.peer.sample(activity.PEER_FRESH)
        ract = None
        a = (remote or {}).get("activity") if isinstance(remote, dict) else None
        remote_host = ""
        if isinstance(remote, dict) and remote.get("host") in ("pc", "mac") and remote.get("host") != self.host:
            expected = "mac" if self.host == "pc" else "pc"
            remote_value = remote.get(expected)
            valid_reading = isinstance(remote_value, dict) if expected == "mac" else (
                isinstance(remote_value, dict) and isinstance(remote_value.get("sample"), dict))
            if valid_reading:
                remote_host = expected
        if isinstance(a, dict) and a.get("host") == remote_host:
            idle = a.get("idle_s")
            ract = activity.Activity(remote_host, float(idle) if isinstance(idle, (int, float)) and not isinstance(idle, bool) else None,
                                     bool(a.get("game")))
        local = self._local_activity()
        local_ready = False
        if remote_host:
            if self.host == "mac":
                self._mac_sample()
                local_ready = True
            else:
                with self.lock:
                    local_ready = self.sample is not None
        self._perf_sources_available = bool(remote_host and local_ready and ract is not None)
        override, _ = self._perf_override_state()
        setting = override or self.perf_source()
        host, label = self.picker.choose(setting, time.monotonic(), local, ract)
        self._perf_current = host
        return host, label, (remote if host != self.host and ract is not None else None)

    def performance_source_hotspot(self, landscape: bool) -> str | None:
        if not self._perf_sources_available or not self.peer.enabled:
            return None
        return ",".join(str(v) for v in modes_ui.performance_source_zone(landscape))

    def _remote_perf_ctx(self, remote: dict, landscape: bool, now: datetime, label: str) -> Ctx | None:
        """Performance drawn from the other computer's reading, with this computer's weather, calendar and music around it."""
        try:
            if isinstance(remote.get("mac"), dict):
                d = dict(remote["mac"])
                d["top"] = [tuple(x) for x in d.get("top") or []]
                mac = _dc(mac_collect.MacSample, d)
                return Ctx(self.cfg, now, landscape, mac=mac, media=self._media(), source_label=label,
                           **self._performance_ctx_fields("mac"))
            pc = remote.get("pc")
            if not isinstance(pc, dict):
                return None
            s = _dc(pc_collect.Sample, pc["sample"])
            hist = {k: list(v) for k, v in (pc.get("hist") or {}).items() if isinstance(v, list)}
            fs = _dc(frames.FrameStats, pc["frames"]) if isinstance(pc.get("frames"), dict) else None
            fps_idle = bool(pc.get("fps_idle"))
            media = self._media()
            w = c = None
            if fps_idle:
                self._ensure("weather", 12.0)
                self._ensure("cal", 10.0)
            with self.lock:
                w, c = self.weather, self.cal
            self._remote_busy = bool((fs is not None and not fs.stale) or (s.gpu_util or 0) >= 15 or s.cpu_util >= 30)   # repaint fast while it plays
            top = [tuple(x) for x in pc.get("top_procs") or []] or None
            top_procs = top if fps_idle or (not landscape and not (media is not None and getattr(media, "title", ""))) else None
            hint = str(pc.get("hint") or "")
            notes = ["No sensor source on the PC: start MSI Afterburner"] if not s.sensors_ok else []
            if hint:
                notes.append(hint)
            return Ctx(self.cfg, now, landscape, s, hist, fs, hint, w, c, media, notes, fps_idle=fps_idle, top_procs=top_procs,
                       source_label=label, **self._performance_ctx_fields("pc"))
        except (KeyError, TypeError, ValueError) as e:
            log(f"performance: unusable reading from the other computer ({type(e).__name__})")
            return None

    def note_peer(self) -> None:
        self.last_peer = time.time()

    def peer_ping(self) -> dict:
        """Answers `ping` on the peer path: this computer is up (the other one tells its Kindle it can switch here)."""
        return {"v": 1, "host": self.host}

    PEER_PING_EVERY = 45.0    # s between checks that the other computer answers (only while a Kindle is asking)
    PEER_PING_FRESH = 150.0   # s a successful check counts

    def computers(self) -> dict | None:
        """{"pc": up, "mac": up}: this computer, and the other one if it answered a ping lately ([peer] set up). Sent to the Kindle with
        every picture (X-InkDock-Computers), where the Control Center offers PC / Mac. Never waits: the check runs in the background."""
        other = "mac" if self.host == "pc" else "pc"
        out = {self.host: True, other: False}
        if self.mock or not self.peer.enabled:
            return out
        now = time.monotonic()
        last_ok = getattr(self, "_peer_ok_at", 0.0)
        out[other] = bool(last_ok) and now - last_ok < self.PEER_PING_FRESH
        if now - getattr(self, "_peer_ping_at", -1e9) >= self.PEER_PING_EVERY and not getattr(self, "_peer_pinging", False):
            self._peer_ping_at, self._peer_pinging = now, True

            def check() -> None:
                try:
                    got = self.peer.ask("ping", timeout=4.0)
                    if isinstance(got, dict) and got.get("host") == other:
                        self._peer_ok_at = time.monotonic()
                finally:
                    self._peer_pinging = False
            threading.Thread(target=check, daemon=True, name="peer-ping").start()
        return out

    def peer_sample(self) -> dict | None:
        """This computer's stats and activity, for the other computer's Performance (answers `sample` on the peer path)."""
        act = {"host": self.host, "idle_s": activity.idle_seconds(), "game": False}
        out: dict = {"v": 1, "host": self.host, "t": time.time()}
        if self.host == "mac":
            if self.mock:
                return None
            mac = self._mac_sample()
            self._mac_warm()
            if self.cfg.get("smart", {}).get("mac_game_detect", True):
                act["game"] = self._feed_game(mac.gpu_util)
            out["mac"] = dataclasses.asdict(mac)
        else:
            if not self.pc_on or self.mock:
                return None
            self._pc_demanded()
            with self.lock:
                s, h = self.sample, copy.copy(self.hist)
            if s is None:
                return None
            fs, hint = (self.frames.stats(), self.frames.error) if self.frames else (None, "")
            if fs is not None and not fs.stale:
                self._fps_active = time.monotonic()
            act["game"] = self._feed_game()
            out["pc"] = {"sample": dataclasses.asdict(s), "hist": {k: list(v) for k, v in (h or {}).items()},
                         "frames": dataclasses.asdict(fs) if fs is not None else None, "hint": hint or "",
                         "fps_idle": time.monotonic() - self._fps_active >= self.fps_idle_after, "top_procs": self._top_apps()}
        out["activity"] = act
        return out

    def peer_calendar(self) -> dict | None:
        """The Mac's calendar for the PC (answers `calendar` on the peer path); None on a PC."""
        if self.host != "mac" or self.mock:
            return None
        return calendar_src.peer_raw(self.cfg)

    def frame(self, mode: str, landscape: bool, flip: bool = False, preview: bool = False) -> tuple[bytes, int]:
        png, refresh, _ = self.frame_response(mode, landscape, flip, preview=preview)
        return png, refresh

    # -- bus view: tapping a stop on the map ---------------------------------------------
    # -- the Kindle's carousel (which views the tap-left/right cycle visits, in what order): edited in the control panel -------------------
    # Every view the Kindle script accepts in its carousel (inkdock.sh checks X-InkDock-Carousel against the same list). Claude / Codex
    # switched on is always in the cycle; off, it is still put after Auto while an agent is working. Reminders / Week / Day are the
    # Calendar tab's views on their own. The ones added later start switched off, so an existing carousel stays as it was.
    CAROUSEL_ALL = ("auto", "performance", "weather", "bus", "calendar", "claude", "agenda", "week", "day")
    CAROUSEL_DEFAULT_ON = ("auto", "performance", "weather", "bus", "calendar")

    def carousel_items(self) -> list[dict]:
        """Every selectable view in the saved order, each with whether it is on. Unknown/missing entries are repaired."""
        c = self.cfg.get("carousel", {})
        order = [m for m in c.get("order", []) if m in self.CAROUSEL_ALL]
        order += [m for m in self.CAROUSEL_ALL if m not in order]
        on = c.get("enabled")
        on = set(self.CAROUSEL_DEFAULT_ON) if on is None else {m for m in on if m in self.CAROUSEL_ALL}
        return [{"id": m, "enabled": m in on} for m in order]

    def carousel(self) -> list[str]:
        """The enabled views, in order. Sent to the Kindle with every picture (X-InkDock-Carousel); never empty."""
        out = [i["id"] for i in self.carousel_items() if i["enabled"]]
        if self.bus_client is None and not self.mock:
            out = [m for m in out if m != "bus"]          # the bus view needs [bus] in config.toml
        if "claude" in out and not self.claude_live() and not bool(self.cfg.get("codex", {}).get("enabled", True)):
            out = [m for m in out if m != "claude"]       # both agents switched off in the panel: nothing to show there
        snap = self._claude_snap()
        if snap is not None and snap.active and "claude" not in out:   # only while Claude Code is being worked with here
            out.insert(out.index("auto") + 1 if "auto" in out else 0, "claude")
        codex = self._codex_snap()
        if codex is not None and codex.active and "claude" not in out:
            out.insert(out.index("auto") + 1 if "auto" in out else 0, "claude")
        return out or ["auto"]

    # -- the Claude view: Claude Code's state on this computer, and answers to its permission requests --------------------
    def claude_live(self) -> bool:
        """The view exists once the hook has written anything (python -m inkdock claude-setup), or with --mock."""
        enabled = self.claude_enabled and bool(self.cfg.get("claude", {}).get("enabled", True))   # the panel's switch applies at once
        return enabled and (self.mock or self.claude.dir.is_dir())

    def _claude_snap(self):
        if not self.claude_live():
            return None
        if self.mock:   # synthetic data takes part in Auto/the carousel only when asked for (INKDOCK_CLAUDE_MOCK or [claude] mock_state)
            import os
            state = os.environ.get("INKDOCK_CLAUDE_MOCK") or self.cfg.get("claude", {}).get("mock_state")
            if not state:
                return None
            return mock.claude(pending=state == "approval", answered={"allowed": "allow", "denied": "deny"}.get(state))
        return self.claude.snapshot()

    def _codex_snap(self):
        if not bool(self.cfg.get("codex", {}).get("enabled", True)):
            return None
        return self.codex.snapshot()

    def _task_sources(self):
        """Return current local Claude and Codex sessions and the selected shared-view source."""
        claude, codex = self._claude_snap(), self._codex_snap()
        ca, xa = bool(claude and claude.active), bool(codex and codex.active)
        if ca and xa:
            provider = self.task_provider if self.task_provider in {"claude", "codex"} else "claude"
        elif ca:
            provider = "claude"
        elif xa:
            provider = "codex"
        else:
            provider = self.task_provider
        self.task_provider = provider
        return claude, codex, provider, ca and xa

    def _task_display(self):
        claude, codex, provider, both = self._task_sources()
        snap = claude if provider == "claude" else codex_state.CodexState.as_claude_snapshot(codex)
        if snap is not None:
            snap.task_switch = both
        source, raw = (self.claude, claude) if provider == "claude" else (self.codex, codex)
        return snap, raw, provider, both, source.display_key(raw)

    @staticmethod
    def _page_owner(snap, provider: str) -> str:
        """What the Claude view's scroll positions belong to: the session, its task, its reply and the request on screen."""
        f = snap.focus if snap is not None else None
        bits = [provider]
        if f is not None:
            bits += [f.sid, f.prompt, f.message, len(f.reply or []), sum(len(p) for p in (f.reply or []))]
        bits += [r.rid for r in (snap.mine if snap is not None else [])]
        return repr(bits)

    def _scroll_for(self, snap, provider: str) -> dict:
        """The scroll positions for `snap`; back to the top of each section when the content changed."""
        owner = self._page_owner(snap, provider)
        if owner != self._task_scroll_for:
            self._task_scroll_for = owner
            self.task_scroll = {"title": 0, "reading": 0}
        return dict(self.task_scroll)

    def claude_scroll(self, landscape: bool, tx: int, ty: int, dy: int) -> str:
        """A vertical drag on the Kindle that started at (tx, ty) and moved dy (per-mille of the screen height): the section under
        its start follows the finger (drag up = read further down), clamped at both ends. "miss" if it did not start on one."""
        snap, _raw, provider, both, _key = self._task_display()
        section = modes_claude.scroll_at(snap, landscape, tx, ty, both)
        if section is None:
            self.tap_result.value = "miss"
            return "miss"
        lim = modes_claude.scroll_limits(snap, landscape, both)
        cur = self._scroll_for(snap, provider)
        px = -dy * (1072 if landscape else 1448) // 1000
        if section == "title":
            step = lim["title_step"]
            lines = (abs(px) + step // 2) // step or 1
            new = cur["title"] + (lines if px > 0 else -lines)
        else:
            new = cur["reading"] + px
        self.task_scroll = {**cur, section: max(0, min(new, lim[section]))}
        self.invalidate()
        self.tap_result.value = "hit"
        return "hit"

    def _claude_takeover(self, snap) -> bool:
        return bool(snap.pending) or bool(snap.answered and time.time() - snap.answered[2] < claude_state.ANSWER_SHOWN)

    def claude_tap(self, landscape: bool, tx: int, ty: int) -> str:
        """A tap in the view's zone: an Other sessions row shows that session; a button answers the request that was ON SCREEN
        (never a newer one the Kindle has not shown yet); anything else is an ordinary tap ("miss")."""
        claude, _codex, provider, both = self._task_sources()
        if both:
            selected = modes_claude.provider_at(landscape, tx, ty, bool(claude and claude.answered))
            if selected:
                self.task_provider = selected
                self.invalidate()
                self.tap_result.value = "hit"
                return "hit"
        if provider != "claude":
            self.tap_result.value = "miss"
            return "miss"
        sid = modes_claude.row_at(self.claude.shown_rows.get(landscape, []), landscape, tx, ty)
        if sid:
            ok = not self.mock and self.claude.choose(sid)
            log("claude: the Kindle switched to another session" + ("" if ok else " (ignored)"))
            self.tap_result.value = "hit"
            return "hit"
        button = modes_claude.button_at(landscape, tx, ty)
        if button is None:
            self.tap_result.value = "miss"
            return "miss"
        rid = self.claude.shown_rid.get(landscape)
        ok = bool(rid) and not self.mock and self.claude.decide(rid, button)
        log(f"claude: the Kindle answered {button}" + ("" if ok else " (that request was no longer waiting; ignored)"))
        self.tap_result.value = "hit"
        return "hit"

    def stream_ok(self) -> bool:
        """The screen mirror may be streamed (/stream): it is on and `[screen] stream` is not switched off."""
        o = screen_src.settings(self.cfg)
        return o["enabled"] and o["stream"]

    def touch_request(self) -> None:
        """A live stream counts as the Kindle asking (the wired supervisor's idle exit looks at last_req)."""
        if self.last_req is not None:
            self.last_req = (time.time(),) + tuple(self.last_req[1:])

    def watch_sig(self, mode: str) -> str:
        """A short code that changes when the picture for `mode` must change because of Claude (or, on the screen mirror, because the
        display changed, or, on a resting Kindle, because someone came back): the Kindle's change watch waits on it."""
        inner = self._watch_inner(mode)
        if not self.rest_shown:
            return inner
        st = self.rest_state(self.last_req[2] if self.last_req else "")
        return "r" + hashlib.sha256(f"{inner}|{st}".encode()).hexdigest()[:15]

    def _watch_inner(self, mode: str) -> str:
        snap = self._claude_snap()
        codex = self._codex_snap()
        if mode == "screen" and screen_src.settings(self.cfg)["enabled"]:
            claude = self.claude.takeover_key(snap, auto=False) if snap is not None else ""
            code = self.screen.sig() + claude
            return "s" + hashlib.sha256(code.encode()).hexdigest()[:15]
        if mode == "claude" or (mode == "auto" and ((codex is not None and codex.active) or (snap is not None and snap.active))
                                 and not (self.pinned and self.pinned[1] > time.monotonic())):
            _display, _raw, provider, both, key = self._task_display()
            return ("x" if provider == "codex" else "c") + key + ("s" if both else "")
        if snap is None:
            return ""
        pinned = self.pinned and self.pinned[1] > time.monotonic()
        if mode == "claude" or self._claude_takeover(snap) or (mode == "auto" and snap.active and not pinned):
            return "c" + self.claude.display_key(snap)
        return "t" + self.claude.takeover_key(snap, auto=mode == "auto" and not pinned)

    # -- Calendar tab: which of day/week/agenda/assignments is showing (remembered across restarts) --------------------
    CAL_VIEW_FILE = Path(__file__).resolve().parent.parent / ".cache" / "calendar-view"

    def _load_cal_view(self) -> str:
        try:
            v = self.CAL_VIEW_FILE.read_text().strip()
        except OSError:
            v = ""
        return v if v in modes_cal.VIEWS else "day"

    def cal_tap(self, landscape: bool, tx: int, ty: int) -> str:
        """A tap on the toggle bar (per-mille of the screen) selects the view under the finger; anywhere else is an ordinary tap."""
        view = modes_cal.segment_at(landscape, tx, ty)
        if view is None:
            self.tap_result.value = "miss"
            return "miss"
        self.set_cal_view(view)
        self.tap_result.value = "hit"
        return "hit"

    def set_cal_view(self, view: str) -> None:
        if view in modes_cal.VIEWS and view != self.cal_view:
            self.cal_view = view
            try:
                self.CAL_VIEW_FILE.parent.mkdir(exist_ok=True)
                self.CAL_VIEW_FILE.write_text(view)
            except OSError:
                pass

    def _current_pick(self) -> str | None:
        pick = self._bus_pick
        if pick and time.monotonic() < pick[1]:
            return pick[0]
        self._bus_pick = None
        return None

    def _bus_snapshot(self):
        with self.lock:
            data = self.bus_data
        return mock.bus() if self.mock else data

    def bus_tap(self, landscape: bool, tx: int, ty: int) -> str:
        """A tap at (tx, ty), per-mille of the screen, selects the stop unit under it; the same unit again (or empty map) closes it."""
        data = self._bus_snapshot()
        hit = modes_bus.hit_cluster(Ctx(self.cfg, self._now(), landscape, bus=data), data, tx, ty)
        cur = self._current_pick()
        if hit is None or hit.key == cur:
            self._bus_pick = None
            result = "close" if cur else "miss"   # miss: nothing to select or close, so the Kindle treats it as an ordinary tap
        else:
            self._bus_pick = (hit.key, time.monotonic() + BUS_PICK_SECONDS)
            result = "hit"
        self.tap_result.value = result
        return result

    def hotspot(self, mode: str, landscape: bool) -> str | None:
        """'x0,y0,x1,y1' (per-mille of the screen) of the area where a tap goes to the host (bus stops, calendar toggle, Claude
        buttons, screen-mirror zoom); a tap elsewhere is an ordinary tap."""
        if mode == "screen":
            return ",".join(str(v) for v in screen_src.zone(landscape))
        if mode == "performance":
            return self.performance_source_hotspot(landscape)
        if mode == "calendar":
            return ",".join(str(v) for v in modes_cal.zone(landscape))
        if mode == "claude":
            snap, _raw, _provider, both, _key = self._task_display()
            z = modes_claude.zone(landscape, snap, include_switch=both) if snap is not None or both else None
            return ",".join(str(v) for v in z) if z else None
        if mode != "bus":
            return None
        data = self._bus_snapshot()
        zone = modes_bus.map_zone(Ctx(self.cfg, self._now(), landscape, bus=data), data)
        return ",".join(str(v) for v in zone) if zone else None

    def _pull_shared_settings(self) -> None:
        """Pick up control-panel changes made on the other computer through the synced folder (checked at most every 15 s)."""
        now = time.monotonic()
        if now - getattr(self, "_shared_checked", 0.0) < 15 or self.mock:
            return
        self._shared_checked = now
        if self._shared_thread and self._shared_thread.is_alive():
            return

        def pull() -> None:   # reading an evicted cloud file can block for seconds: never on a Kindle request
            try:
                from . import gui
                gui.pull_shared(self.cfg, self)
            except Exception as e:
                log(f"shared settings: {type(e).__name__}")
        self._shared_thread = threading.Thread(target=pull, daemon=True, name="shared-settings")
        self._shared_thread.start()

    def frame_response(self, mode: str, landscape: bool, flip: bool = False, tap: tuple[int, int] | None = None,
                       preview: bool = False, gesture: tuple | None = None, cycled: bool = False) -> tuple[bytes, int, str]:
        """preview=True is the control panel looking: it shows the requested view and does not count as the Kindle asking.
        cycled=True: the Kindle stepped to this view by itself (its timed carousel, or Auto again after a pause), so it is no touch."""
        if not preview:
            self._note_demand(landscape, flip)
            self._mac_warm()
            metrics.inc("frames_served")
        self._wake_check()
        self._deadline.value = time.monotonic() + self.REQUEST_BUDGET
        self._pull_shared_settings()
        self.tap_result.value = None
        effective = self._auto_mode() if mode == "auto" else LEGACY_MODES.get(mode, mode)
        if not preview and self.pinned and self.pinned[1] > time.monotonic() and self.pinned[0] in MODES:
            effective = self.pinned[0]     # a pin overrides the Kindle's tap navigation until it expires or is cleared
        claude_snap = self._claude_snap()
        codex_snap = self._codex_snap()
        if not preview and claude_snap is not None and self._claude_takeover(claude_snap):
            effective = "claude"           # a permission request (or the answer just given) shows on whatever view the Kindle is on
        elif not preview and mode == "auto" and codex_snap is not None and codex_snap.active:
            effective = "claude"
        # A request for another view than the last one is a tap (or a carousel step): someone is looking at the screen and waiting, so it
        # gets whatever is ready instead of waiting for a due source poll. The next regular poll (seconds later) carries the new data.
        navigated = not preview and (self.last_req is None or self.last_req[1] != mode)
        if not preview:
            self.last_req = (time.time(), mode, effective, landscape, flip)
            self.presence.start()
            if (navigated and not cycled) or tap is not None or gesture is not None:
                self.presence.touch()   # a tap on the Kindle (or the first request after a start): someone is looking at it
        report_mode = effective
        if effective == "bus" and tap is not None:
            self.bus_tap(landscape, *tap)
        if effective == "calendar" and tap is not None:
            self.cal_tap(landscape, *tap)
        if effective == "claude" and tap is not None and gesture is not None and gesture[0] == "m":
            self.claude_scroll(landscape, tap[0], tap[1], gesture[2])   # a vertical drag on the task or the reply: scroll it
        elif effective == "claude" and tap is not None:
            self.claude_tap(landscape, *tap)
        if effective == "performance" and tap is not None:
            self.performance_source_tap(landscape, *tap)
        if effective == "screen" and tap is not None:
            self.tap_result.value = self.screen.tap(Ctx(self.cfg, self._now(), landscape).size, *tap)
        elif effective == "screen" and gesture is not None:   # a pinch or a drag on the Kindle
            self.tap_result.value = self.screen.gesture(Ctx(self.cfg, self._now(), landscape).size, gesture)
        elif not preview and effective != "screen" and self.screen.zoom is not None:
            self.screen.zoom, self.screen.factor = None, 1.0   # left the mirror: it opens on the whole display next time
        pick = self._current_pick() if effective == "bus" else None
        key = (effective if pick is None else f"bus|{pick}", landscape, flip)
        if effective == "calendar":
            key = (f"calendar|{self.cal_view}", landscape, flip)
        if effective == "screen":
            if screen_src.settings(self.cfg)["enabled"]:
                self.screen.sig()   # moves the change counter if the display changed (reuses the last grab)
            key = (f"screen|{self.screen.render_key()}", landscape, flip)
        if effective == "claude":
            snap, _raw, provider, both, display_key = self._task_display()
            sc = self._scroll_for(snap, provider)
            key = (f"claude|{provider}|{display_key}|{int(both)}|{sc['title']}.{sc['reading']}", landscape, flip)
            if not preview:
                if provider == "claude":
                    self.claude.shown_rid[landscape] = snap.mine[0].rid if snap and snap.mine and snap.mine[0].buttons else None
                    self.claude.shown_rows[landscape] = modes_claude.other_rows(snap, landscape)
                else:
                    self.claude.shown_rid[landscape] = None
                    self.claude.shown_rows[landscape] = []
        now = time.monotonic()
        hit = self.cache.get(key)
        # The weather view carries the now-playing card. Whenever a track is showing it must follow the music, however the
        # Kindle got here (auto OR a pinned Weather view): fast while playing, a gentler pace while paused.
        pace = self._media_pace() if effective == "weather" or (effective == "performance" and self._fps_idle_now()) else ""
        if mode == "nowplaying" or (mode == "auto" and effective == "weather" and self._auto_media_playing):
            pace = "playing"
        if pace == "paused":
            pace = ""   # a paused track has no cadence of its own: it is polled like nothing playing, and repaints only when it changes (R07)
        cache_ttl = MEDIA_CACHE.get(pace, TTL[effective])
        if effective == "screen":
            cache_ttl = SCREEN_CACHE   # keyed by the change counter: an unchanged display is not rendered again for the fallback refresh
        refresh = MEDIA_REFRESH.get(pace) or self._refresh_for(effective, automatic=mode == "auto")
        battery = self.on_battery()
        if battery and pace == "playing":
            refresh = max(refresh, BATTERY_MEDIA_REFRESH)
        if pick is not None:
            refresh, cache_ttl = min(refresh, BUS_PICK_REFRESH), min(cache_ttl, 8)
        if effective == "claude" and self._claude_snap() is not None and (self._claude_snap().pending or self._claude_snap().answered):
            refresh = min(refresh, CLAUDE_PENDING_REFRESH)
        # Auto checks back often so a game or a song is noticed within one poll, but the picture only changes when the chosen view
        # changes or is due: until then the SAME bytes go out and the Kindle sees no difference and does not repaint.
        auto_poll = None
        if effective == "bus" and not self.mock:
            self._ensure("bus", 0.0, due_wait=0.0 if navigated and tap is None else self.BUS_DUE_WAIT)   # a due poll is waited for (briefly) on a refresh or a stop tap
        sig = (self._media_sig() if effective == "weather" else (), self._gens(effective))
        if mode in ("auto", "weather") and not pace and pick is None and tap is None and not preview:   # tapped Weather polls for songs too
            smart_cfg = self.cfg.get("smart", {})
            poll = max(5, _number(smart_cfg.get("auto_poll_seconds", AUTO_POLL), AUTO_POLL, "smart.auto_poll_seconds", int))
            if battery:
                poll = max(poll, BATTERY_AUTO_POLL)
            if poll < refresh:
                auto_poll = poll
        if auto_poll is not None:
            shown = self._auto_shown.get((landscape, flip))
            if shown and shown[0] == key and shown[3] != sig:
                hit = None   # the track changed since this view was last painted: render it now, whatever the cache holds
        newer_bus = effective == "bus" and self.bus_data is not None and self.bus_data.age < now - hit[0] if hit else False
        if hit and cache_ttl and now - hit[0] < cache_ttl and not newer_bus:
            if not self.mock:   # a pre-rendered frame must not starve the data sources: polling continues while the view is watched
                for src in ("weather", "cal", "bus", "assign"):
                    if src in NEEDS.get(effective, ()):
                        self._ensure(src, 0.0)
            png = hit[1]
        else:
            png = canvas.finish(MODES[effective](self._ctx(effective, landscape)), flip)
            metrics.inc("renders")
            if effective == "screen":   # one mirror frame per orientation is kept, not one per change
                for k in [k for k in self.cache if isinstance(k[0], str) and k[0].startswith("screen|") and k[1:] == key[1:]]:
                    del self.cache[k]
            self.cache[key] = (now, png)
        if auto_poll is not None:
            shown = self._auto_shown.get((landscape, flip))
            if shown and shown[0] == key and now - shown[2] < refresh and shown[3] == sig:
                png = shown[1]
            else:
                self._auto_shown[(landscape, flip)] = (key, png, now, sig)
            return png, self._rested(auto_poll, effective, pace, preview), report_mode
        return png, self._rested(refresh, effective, pace, preview, keep=pick is not None or tap is not None or gesture is not None), report_mode

    def kindle_touched(self) -> None:
        """The Kindle says it was touched while resting (u=1): someone is there."""
        self.presence.touch()

    def rest_state(self, effective: str = "", pace: str = "") -> str:
        """'' | away | sleep for a picture of `effective`: views someone is answering or steering never rest."""
        if effective in ("claude", "screen") or self.interactive() or self._busy_pc:
            return ""
        if pace == "playing" and presence_src.settings(self.cfg)["media_counts"]:
            return ""
        return self.presence.state()

    def _rested(self, refresh: int, effective: str, pace: str, preview: bool, keep: bool = False) -> int:
        """The refresh to send, slowed while nobody is at the computers; remembers the state for X-InkDock-Rest."""
        if preview:
            return refresh
        st = "" if keep else self.rest_state(effective, pace)
        self.rest_shown = st
        return max(refresh, self.presence.refresh_floor(st)) if st else refresh

    # -- background pre-rendering ----------------------------------------------------------
    def _note_demand(self, landscape: bool, flip: bool) -> None:
        if not self.prerender_on or self.on_battery():
            return
        self._demand[(landscape, flip)] = time.monotonic()
        if not (self._pre_thread and self._pre_thread.is_alive()):
            self._pre_thread = threading.Thread(target=self._prerender_loop, daemon=True, name="prerender")
            self._pre_thread.start()

    def _prerender_loop(self) -> None:
        while True:
            now = time.monotonic()
            active = [k for k, t in list(self._demand.items()) if now - t < PRERENDER_IDLE]
            if not active or self.on_battery():   # on battery the loop ends; the next request on the charger starts it again
                return
            for landscape, flip in active:
                self._prerender_once(landscape, flip)
            time.sleep(PRERENDER_LOOP)

    def _prerender_once(self, landscape: bool, flip: bool) -> int:
        """Render, from cached data only, every view a tap may land on whose stored frame is getting old; returns how many.
        A tap then gets a ready picture instead of waiting for a render. Views whose data has not arrived yet are left alone."""
        done = 0
        for mode in self.prerender_modes:
            with self.lock:
                have = {"weather": self.weather, "bus": self.bus_data, "assignments": self.assign_data}.get(mode, self.cal)
            if have is None or (mode == "bus" and self.bus_client is None and not self.mock):
                continue
            if mode == "weather" and getattr(self.media, "title", ""):
                continue   # a track on the weather view repaints on its own fast schedule
            key = (f"calendar|{self.cal_view}" if mode == "calendar" else mode, landscape, flip)   # (the key frame_response looks up)
            hit = self.cache.get(key)
            if hit and time.monotonic() - hit[0] < PRERENDER_EVERY.get(mode, 30):
                continue
            sig = (int(time.time() // 60), self._gens(mode), self.cal_view if mode == "calendar" else None)
            if hit and self._pre_sig.get(key) == sig:
                self.cache[key] = (time.monotonic(), hit[1])   # nothing it is drawn from changed (same minute, same data): still current
                continue
            try:
                self.cache[key] = (time.monotonic(), canvas.finish(MODES[mode](self._ctx(mode, landscape, passive=True)), flip))
                self._pre_sig[key] = sig
                metrics.inc("prerenders")
                done += 1
            except Exception:
                log(f"prerender {mode} failed:\n" + traceback.format_exc())
        return done

    def _fps_idle_now(self) -> bool:
        return self.pc_on and not self.mock and time.monotonic() - self._fps_active >= self.fps_idle_after

    def _media_pace(self) -> str:
        """'playing' / 'paused' while a track is shown on the weather view, else '' (nothing to follow)."""
        media = self._media()
        if media is None or not getattr(media, "title", ""):
            return ""
        return "playing" if media.playing else "paused"

    def _refresh_for(self, mode: str, *, automatic: bool = False) -> int:
        if automatic and mode == "weather" and self._auto_media_playing:
            return 3
        if mode == "performance" and not self.mock and ((self.pc_on and self._busy_pc) or self._remote_busy):
            return self.perf_active
        if mode == "assignments":   # repainting an unchanged list all night wears the panel for nothing
            return assign_src.refresh_seconds(self.cfg, self._now(), self.refresh[mode])
        return self.refresh[mode]
