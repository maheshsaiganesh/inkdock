"""Host-side tests (no hardware, no network, no Kindle): python -m unittest discover -s tests -v   (from the repo root)

Covers: frame statistics, Afterburner sensor matching, the wired supervisor (note / eject / keep / dirty / retry), the Mac watcher's
note-and-eject decisions, the menu renderer + layout, bundle output, and the privacy guard itself.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from io import BytesIO
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

os.environ["INKDOCK_CLAUDE_DIR"] = str(Path(tempfile.gettempdir()) / "inkdock-tests-no-claude-state")   # never the real .cache/claude
os.environ["CODEX_HOME"] = str(Path(tempfile.gettempdir()) / "inkdock-tests-no-codex-state")          # never inspect real Codex sessions
from inkdock import bundle, canvas, frames, menu, wired, smart  # noqa: E402
from inkdock.pc_collect import Afterburner, ab_pick  # noqa: E402
from inkdock import mac_collect, mock, modes_media, modes_perf  # noqa: E402
from inkdock.modes import Ctx  # noqa: E402

_saved_module_state: dict = {}
REAL_ON_BATTERY = mac_collect.on_battery   # setUpModule replaces it with "on the charger" so a laptop running the suite on battery gets the same cadences as CI


def setUpModule():
    """No test may reach the owner's real Kindle or settings. The panel's "resume" action once deleted inkdock/keep, wrote a note and really
    ejected a Kindle that happened to be mounted while the suite ran. A test that needs a drive passes its own stub or a made-up label."""
    from inkdock import gui
    real_drive = wired.kindle_drive
    _saved_module_state.update(kindle_drive=real_drive, store=gui.STORE, token=gui.TOKEN_FILE)
    wired.kindle_drive = lambda label="Kindle": None if label == "Kindle" else real_drive(label)
    d = Path(tempfile.mkdtemp())
    gui.STORE, gui.TOKEN_FILE = d / "gui-overrides.json", d / "gui-token"
    from inkdock import calendar_src            # the exporter's live EventKit cache must never leak between a real Mac's files and a test
    _saved_module_state["cal_cache"] = calendar_src.CACHE
    calendar_src.CACHE = Path(tempfile.mkdtemp())
    mac_collect.on_battery = lambda: False
    from inkdock import mac_sensors             # IOKit/SMC through ctypes: no test may touch real sensors (a virtual-machine CI runner segfaulted in the panel's status thread)
    _saved_module_state["sensors"] = (mac_sensors.gpu_util, mac_sensors.temperatures, mac_sensors.fans)
    mac_sensors.gpu_util, mac_sensors.temperatures, mac_sensors.fans = (lambda: None), (lambda: {}), (lambda: [])


def tearDownModule():
    from inkdock import gui
    wired.kindle_drive = _saved_module_state["kindle_drive"]
    gui.STORE, gui.TOKEN_FILE = _saved_module_state["store"], _saved_module_state["token"]
    from inkdock import calendar_src
    calendar_src.CACHE = _saved_module_state["cal_cache"]
    mac_collect.on_battery = REAL_ON_BATTERY
    from inkdock import mac_sensors
    mac_sensors.gpu_util, mac_sensors.temperatures, mac_sensors.fans = _saved_module_state["sensors"]


NO_FEED = {"feed_file": str(ROOT / "no-such-canvas-feed")}   # keeps calendar-availability tests independent of a machine's secrets/canvas_feed


class KindleScript(unittest.TestCase):
    def test_no_bashisms(self):
        """The stub suites run under `bash --posix`, which accepts some constructs BusyBox ash does not. Scan the script itself."""
        patterns = {"[[ ]]": r"(^|[\s;&|(])\[\[\s", "local": r"(^|[;&|{(]|\bdo\b|\bthen\b)\s*local\s", "process substitution": r"<\(|>\(", "${x//}": r"\$\{[^}]*//",
                    "${x:offset}": r"\$\{[A-Za-z_]\w*:(\s*[0-9]|\s+-[0-9])", "$'..'": r"\$'", "arrays": r"\b[A-Za-z_]\w*=\(", "function keyword": r"^\s*function\s",
                    "&> redirect": r"&>[^&]", "echo -e": r"\becho\s+-e\b", "source": r"^\s*source\s", "==": r"\[\s[^\]]*\s==\s"}
        bad, until = [], None
        for n, line in enumerate((ROOT / "kindle" / "inkdock" / "inkdock.sh").read_text(encoding="utf-8").splitlines(), 1):
            if until is not None:   # inside a quoted heredoc: Lua for luajit (grab_lua, painter_lua), never read by the shell
                until = None if line == until else until
                continue
            m = re.search(r"<<'(\w+)'", line)
            if m:
                until = m.group(1)
            code = line.split(" #")[0] if line.lstrip().startswith("#") is False else ""
            for name, rx in patterns.items():
                if code and re.search(rx, code):
                    bad.append(f"line {n}: {name}: {line.strip()[:70]}")
        self.assertEqual(bad, [])


class NoRealHardware(unittest.TestCase):
    def test_the_suite_cannot_find_a_real_kindle_or_real_panel_settings(self):
        from inkdock import config, gui
        self.assertIsNone(wired.kindle_drive())
        self.assertFalse(str(gui.STORE).startswith(str(config.ROOT)))
        self.assertFalse(str(gui.TOKEN_FILE).startswith(str(config.ROOT)))


class FrameStats(unittest.TestCase):
    def _monitor(self):
        fm = frames.FrameMonitor("x")
        fm.feed("Application,ProcessID,SwapChainAddress,FrameTime,CPUStartTime", 100.0)
        return fm

    def test_dominant_swapchain_only_and_stutter_count(self):
        fm, t = self._monitor(), 100.0
        for i in range(1000):  # game swap chain A at 8.33 ms (120 fps) with one 40 ms hitch; a UI swap chain B alongside
            fm.feed(f"Game.exe,1,0xA,{40.0 if i == 500 else 8.33},{i}", t + i * 0.0083)
            if i % 2 == 0:
                fm.feed(f"Game.exe,1,0xB,16.7,{i}", t + i * 0.0083)
        s = fm.stats(t + 8.3)
        self.assertAlmostEqual(s.fps, 120.0, delta=1.0)
        self.assertEqual(s.stutters, 1)
        self.assertEqual(len(s.series), 240)
        self.assertFalse(s.stale)

    def test_stale_hold_then_expiry(self):
        fm, t = self._monitor(), 100.0
        for i in range(1000):
            fm.feed(f"Game.exe,1,0xA,8.33,{i}", t + i * 0.0083)
        fm.stats(t + 8.3)
        held = fm.stats(t + 60)
        self.assertTrue(held.stale)
        self.assertIsNone(fm.stats(t + 9999))

    def test_ignored_apps_do_not_count_as_the_game(self):
        fm, t = self._monitor(), 100.0
        for i in range(500):
            fm.feed(f"Code.exe,1,0xA,4.1,{i}", t + i * 0.004)
        self.assertIsNone(fm.stats(t + 2.0))


class AfterburnerMatching(unittest.TestCase):
    def test_gpu_usage_must_not_match_ram_usage(self):
        # regression: "RAM usage" also carries GPU index 0, which once leaked into the GPU load reading
        entries = [("RAM usage", 29784.0, 0), ("GPU1 temperature", 51.0, 0), ("CPU temperature", 79.0, Afterburner.NO_GPU)]
        self.assertIsNone(ab_pick(entries, 0, "gpu", "usage"))
        self.assertEqual(ab_pick(entries, 0, "gpu", "temperature"), 51.0)
        self.assertEqual(ab_pick(entries, None, "cpu", "temperature"), 79.0)

    def test_no_data_sentinel_is_ignored(self):
        self.assertIsNone(ab_pick([("Framerate", None, Afterburner.NO_GPU)], None, "framerate"))


class SmartSelection(unittest.TestCase):
    def test_night_window_including_midnight(self):
        start, end = "22:00", "07:00"
        self.assertTrue(smart.in_night_window(datetime(2026, 1, 1, 23, 30, tzinfo=timezone.utc), start, end))
        self.assertTrue(smart.in_night_window(datetime(2026, 1, 2, 6, 59, tzinfo=timezone.utc), start, end))
        self.assertFalse(smart.in_night_window(datetime(2026, 1, 2, 7, 0, tzinfo=timezone.utc), start, end))
        self.assertFalse(smart.in_night_window(datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc), start, end))

    def test_game_hysteresis_fps_and_gpu_fallback(self):
        g = smart.GameHysteresis(40, 30, 60)
        self.assertFalse(g.update(0, None, 70))
        self.assertFalse(g.update(29, None, 70))
        self.assertTrue(g.update(30, None, 70))
        self.assertTrue(g.update(31, None, 10))
        self.assertTrue(g.update(90, None, 10))
        self.assertFalse(g.update(91, None, 10))
        self.assertTrue(g.update(92, 60, 0))

    def test_mode_priority_and_idle_rotation(self):
        choose = smart.choose_mode
        modes = ["agenda", "calendar", "weather"]
        self.assertEqual(choose(game=True, playing=True, show_now_playing=True, idle_modes=modes), "performance")
        self.assertEqual(choose(game=False, playing=True, show_now_playing=True, idle_modes=modes), "weather")
        self.assertEqual(choose(game=False, playing=False, show_now_playing=True, idle_modes=modes, idle_slot=1), "calendar")

    def test_weather_with_media_mock_renders_both_orientations_with_16_gray_art(self):
        from inkdock import hub, modes_media, mock
        cover = modes_media.dither_cover(mock.playback().image, (128, 128))
        self.assertEqual(set(cover.get_flattened_data()), {i * 17 for i in range(16)})
        self.assertNotIn("nowplaying", hub.MODES)
        self.assertNotIn("nowplaying", bundle.VALID_MODES)
        h = hub.Hub({"location": {"timezone": "UTC"}, "display": {"landscape_rotation": 90}}, use_mock=True)
        for landscape, size in ((True, (canvas.NATIVE_W, canvas.NATIVE_H)), (False, (canvas.NATIVE_W, canvas.NATIVE_H))):
            png, _ = h.frame("weather", landscape)
            image = Image.open(BytesIO(png))
            self.assertEqual(image.size, size)
            self.assertTrue(set(image.get_flattened_data()).issubset({i * 17 for i in range(16)}))

    def test_auto_mode_mock_resolves_without_live_sources(self):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "smart": {"night_start": "00:00", "night_end": "00:00"}}, use_mock=True)
        png, refresh, mode = h.frame_response("auto", False)
        self.assertEqual(mode, "weather")  # synthetic active media is integrated into the weather view
        self.assertGreater(len(png), 1000)
        self.assertEqual(refresh, 3)

    def _auto_hub(self, views, **smart_cfg):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "smart": smart_cfg}, use_mock=True)
        h.prerender_on = False
        h._auto_mode = lambda: views["now"]
        h._media_pace = lambda: ""
        h._media = lambda: None
        return h

    def test_auto_polls_often_but_returns_identical_bytes_until_the_view_is_due(self):
        import itertools
        from unittest.mock import patch
        from inkdock import hub
        n = itertools.count()
        views = {"now": "weather"}
        h = self._auto_hub(views)
        with patch.object(hub.canvas, "finish", lambda im, flip=False: b"\x89PNG" + str(next(n)).encode()):
            png1, refresh, mode = h.frame_response("auto", True)
            self.assertEqual((mode, refresh), ("weather", hub.AUTO_POLL))             # not 900: the Kindle checks back soon
            h.cache.clear()                                                           # a fresh render would differ ...
            png2, refresh, _ = h.frame_response("auto", True)
            self.assertEqual((png2, refresh), (png1, hub.AUTO_POLL))                  # ... but the same bytes go out: no repaint
            key, png, when, sig = h._auto_shown[(True, False)]
            h._auto_shown[(True, False)] = (key, png, when - h.refresh["weather"] - 1, sig)   # the view's own refresh has now passed
            h.cache.clear()
            png3, refresh, _ = h.frame_response("auto", True)
            self.assertNotEqual(png3, png1)
            self.assertEqual(refresh, hub.AUTO_POLL)
            self.assertNotEqual(h.frame_response("auto", False)[0], png3)             # another orientation has its own picture
            self.assertEqual(self._auto_hub(views, auto_poll_seconds=1).frame_response("auto", True)[1], 5)    # never below 5 s
            self.assertEqual(self._auto_hub(views, auto_poll_seconds="soon").frame_response("auto", True)[1], hub.AUTO_POLL)
            self.assertEqual(h.frame_response("weather", True)[1], hub.AUTO_POLL)            # tapped Weather polls for songs like Auto (E3)
            self.assertEqual(h.frame_response("agenda", True)[1], h.refresh["agenda"])       # other tapped views keep their own pace

    def test_auto_switches_within_one_poll_when_a_game_starts(self):
        from inkdock import hub
        views = {"now": "weather"}
        h = self._auto_hub(views)
        weather, refresh, _ = h.frame_response("auto", True)
        self.assertEqual(refresh, hub.AUTO_POLL)
        views["now"] = "performance"                                                  # the Kindle's very next poll sees the game
        perf, refresh, mode = h.frame_response("auto", True)
        self.assertEqual(mode, "performance")
        self.assertNotEqual(perf, weather)
        self.assertLessEqual(refresh, hub.AUTO_POLL)

    def test_legacy_clock_uses_the_normal_refresh_and_month_maps_to_calendar(self):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True)
        h.prerender_on = False
        h._media = lambda: None
        self.assertEqual(h.frame_response("clock", True)[1:], (h.refresh["weather"], "weather"))   # no longer forced to the 3 s music pace
        self.assertEqual(h.frame_response("nowplaying", True)[1:], (3, "weather"))
        self.assertIn("month", h.modes)
        h.cal_view = "day"
        self.assertEqual(h.frame_response("month", True)[2], "calendar")

    def test_legacy_nowplaying_request_aliases_to_weather(self):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True)
        png, refresh, mode = h.frame_response("nowplaying", False)
        self.assertGreater(len(png), 1000)
        self.assertEqual(mode, "weather")
        self.assertEqual(refresh, 3)

    def test_auto_falls_back_when_snapshot_is_missing(self):
        from inkdock import hub
        cfg = {"location": {"timezone": "UTC"}, "calendar": {"source": "snapshot", "snapshot": ".cache/no-calendar.json"},
               "smart": {"show_now_playing": False, "night_start": "00:00", "night_end": "00:00", "idle_modes": ["agenda"]}}
        self.assertEqual(hub.Hub(cfg, use_mock=True)._auto_mode(), "weather")

    def test_auto_skips_calendar_idle_views_when_calendar_is_not_configured(self):
        from inkdock import hub
        cfg = {"location": {"timezone": "UTC"}, "calendar": {"source": "none"},
               "smart": {"show_now_playing": False, "night_start": "00:00", "night_end": "00:00",
                         "idle_modes": ["agenda", "calendar"]}}
        self.assertEqual(hub.Hub(cfg, use_mock=True)._auto_mode(), "weather")

    def test_auto_falls_back_when_configured_calendar_fetch_has_no_data(self):
        from inkdock import hub
        cfg = {"pc": {"enabled": False}, "location": {"timezone": "UTC"},
               "calendar": {"source": "ics", "ics": "https://calendar.invalid/feed.ics"},
               "smart": {"show_now_playing": False, "night_start": "00:00", "night_end": "00:00",
                         "idle_modes": ["agenda"]}}
        h = hub.Hub(cfg)
        h._ensure = lambda name, wait_first: None
        self.assertEqual(h._auto_mode(), "weather")

    def test_calendar_availability_recovers_after_background_fetch(self):
        from unittest.mock import patch
        from inkdock import calendar_src, hub

        started, release = threading.Event(), threading.Event()
        cfg = {"pc": {"enabled": False}, "location": {"timezone": "UTC"}, "assignments": NO_FEED,
               "calendar": {"source": "ics", "ics": "https://calendar.invalid/feed.ics"}}
        h = hub.Hub(cfg)

        def delayed_fetch(*args, **kwargs):
            started.set()
            release.wait(2)
            return calendar_src.CalendarData([], [])

        with patch("inkdock.hub.calendar_src.fetch", side_effect=delayed_fetch):
            self.assertFalse(h.calendar_available())
            self.assertTrue(started.wait(2))
            release.set()
            deadline = time.monotonic() + 2
            while h.cal is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(h.calendar_available())

    def test_changed_calendar_snapshot_invalidates_source_cache(self):
        from unittest.mock import Mock
        from inkdock import hub

        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "calendar.json"
            snapshot.write_text('{"events":[]}', encoding="utf-8")
            h = hub.Hub({"location": {"timezone": "UTC"}, "assignments": NO_FEED,
                         "calendar": {"source": "snapshot", "snapshot": str(snapshot)}})
            h._cal_snapshot_stamp = h._calendar_snapshot_stamp()
            h._last["cal"] = time.monotonic()
            h._ensure = Mock()

            snapshot.write_text('{"events":[{"title":"updated"}]}', encoding="utf-8")
            self.assertFalse(h.calendar_available())
            self.assertEqual(h._last["cal"], 0.0)
            h._ensure.assert_called_once_with("cal", 0.0)


    def test_a_snapshot_that_vanishes_during_a_cloud_sync_keeps_the_last_good_calendar(self):
        from inkdock import calendar_src, hub

        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "calendar.json"
            snapshot.write_text('{"events":[]}', encoding="utf-8")
            h = hub.Hub({"pc": {"enabled": False}, "location": {"timezone": "UTC"}, "assignments": NO_FEED,
                         "calendar": {"source": "snapshot", "snapshot": str(snapshot)}})
            h.cal = calendar_src.CalendarData([], [])
            h._ensure = lambda *a, **k: None
            snapshot.unlink()                                   # iCloud replaces the file: briefly missing
            self.assertTrue(h.calendar_available())
            h.cal = None                                        # but never synced at all: fall back
            self.assertFalse(h.calendar_available())

    def test_a_half_synced_snapshot_is_retried_then_reported_not_crashed(self):
        from unittest.mock import patch
        from inkdock import calendar_src

        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "calendar.json"
            snapshot.write_text("", encoding="utf-8")           # empty placeholder
            cfg = {"location": {"timezone": "UTC"}, "calendar": {"source": "snapshot", "snapshot": str(snapshot)}}
            with patch("inkdock.calendar_src.time.sleep") as nap:
                with self.assertRaises(RuntimeError):
                    calendar_src._read_snapshot(cfg)
                self.assertEqual(nap.call_count, 2)
            snapshot.write_text('{"events":[]}', encoding="utf-8")
            self.assertEqual(calendar_src._read_snapshot(cfg).events, [])


class WiredSupervisor(unittest.TestCase):
    @staticmethod
    def _run(find, **kw):
        import inkdock.server as srv

        class _H:
            def serve_forever(self): time.sleep(3600)
            def shutdown(self): pass
            def server_close(self): pass

        real, srv.serve = srv.serve, (lambda *a, **k: _H())
        calls: list[str] = []
        base = dict(auto_eject=True, poll=0.2, settle=0.4, find=find, keep_fn=lambda d: False, dirty_fn=lambda d: False,
                    note=lambda d, h: calls.append("note"), eject_fn=lambda d: calls.append("eject"))
        base.update(kw)
        port = 18500 + (hash(str(sorted(kw))) % 300)
        threading.Thread(target=wired.run, args=(type("H", (), {"modes": ["performance"]})(), "tok", "127.0.0.1", port, "x", "x"),
                         kwargs=base, daemon=True).start()
        return calls, lambda: setattr(srv, "serve", real)

    def test_eject_once_per_mount_and_rearms(self):
        state = {"d": None}
        calls, restore = self._run(lambda: state["d"], eject_fn=lambda d: (calls.append("eject"), state.update(d=None)))
        time.sleep(0.2); state["d"] = "E:"; time.sleep(1.4)
        self.assertEqual(calls, ["note", "eject"])
        state["d"] = "E:"; time.sleep(1.4)
        self.assertEqual(calls, ["note", "eject", "note", "eject"])
        restore()

    def test_keep_file_and_dirty_flag_leave_the_drive_alone(self):
        for kw in (dict(keep_fn=lambda d: True), dict(dirty_fn=lambda d: True)):
            state = {"d": "E:"}
            calls, restore = self._run(lambda: state["d"], **kw)
            time.sleep(1.4)
            self.assertEqual(calls, [], kw)
            restore()

    def test_failed_eject_is_retried_once(self):
        real = wired.EJECT_WAIT
        wired.EJECT_WAIT = 0.6   # (8 s in real use) the time the supervisor gives an eject before it tries once more
        try:
            calls, restore = self._run(lambda: "E:")
            deadline = time.time() + 15   # a slow CI runner may need a while to start the supervisor thread
            while calls.count("eject") < 2 and time.time() < deadline:
                time.sleep(0.1)
            self.assertEqual(calls[:3], ["note", "eject", "eject"])
            restore()
        finally:
            wired.EJECT_WAIT = real

    def test_busy_drive_is_retried_with_a_fresh_note_until_it_ejects(self):
        state = {"d": "E:", "n": 0}

        def eject(d):
            state["n"] += 1
            if state["n"] >= 5:        # Windows is busy for the first rounds (indexer / antivirus), then lets go
                state["d"] = None
        real = (wired.RETRY_AFTER, wired.EJECT_WAIT)
        wired.RETRY_AFTER, wired.EJECT_WAIT = 0.3, 0.6
        try:
            calls, restore = self._run(lambda: state["d"], eject_fn=lambda d: (calls.append("eject"), eject(d)))
            time.sleep(8)
            self.assertEqual(calls.count("eject"), 5)
            self.assertEqual(calls.count("note"), 3)       # a fresh note per round (2 ejects per round), never an old one
            self.assertIsNone(state["d"])
            restore()
        finally:
            wired.RETRY_AFTER, wired.EJECT_WAIT = real

    def test_gives_up_after_the_retry_rounds(self):
        real = (wired.RETRY_AFTER, wired.EJECT_WAIT, wired.RETRY_ROUNDS)
        wired.RETRY_AFTER, wired.EJECT_WAIT, wired.RETRY_ROUNDS = 0.2, 0.4, 2
        try:
            calls, restore = self._run(lambda: "E:")
            time.sleep(7)
            self.assertEqual(calls.count("note"), 3)       # the first round + 2 retries, then it leaves the drive alone
            n = len(calls); time.sleep(2)
            self.assertEqual(len(calls), n)
            restore()
        finally:
            wired.RETRY_AFTER, wired.EJECT_WAIT, wired.RETRY_ROUNDS = real

    def test_a_denied_dirty_check_is_reported_once_and_not_read_as_clean(self):
        from unittest.mock import patch
        logged = []
        denied = type("R", (), {"stdout": "Error 5: Access is denied.", "stderr": "", "returncode": 1})()
        with patch.object(wired.sys, "platform", "win32"), patch.object(wired, "_fsctl_dirty", lambda d: None), \
             patch.object(wired, "_dirty_denied_logged", False), patch.object(wired, "log", logged.append), \
             patch.object(wired.subprocess, "run", lambda *a, **k: denied):
            self.assertFalse(wired.is_dirty("E:"))
            self.assertFalse(wired.is_dirty("E:"))
        self.assertEqual(len(logged), 1)
        self.assertIn("without elevation", logged[0])

    def test_a_direct_dirty_answer_is_used_before_fsutil(self):               # faked platform; the real query is unverified on a PC
        from unittest.mock import patch

        def no_fsutil(*a, **k):
            raise AssertionError("fsutil must not run when the direct query answered")
        for answer in (True, False):
            with patch.object(wired.sys, "platform", "win32"), patch.object(wired, "_fsctl_dirty", lambda d: answer), \
                 patch.object(wired.subprocess, "run", no_fsutil):
                self.assertEqual(wired.is_dirty("E:"), answer)

    def test_a_failing_drive_probe_does_not_stop_the_supervisor(self):
        calls: list[int] = []

        def find():
            calls.append(1)
            if len(calls) == 1:
                raise PermissionError("the volume went away mid-probe")
            raise KeyboardInterrupt        # the way a user stops the server; must still end run() normally

        from unittest.mock import patch
        with patch.object(wired, "ip_present", lambda ip: False):   # no Kindle network: no server is started, nothing is bound
            wired.run(type("H", (), {"modes": ["performance"]})(), "tok", "127.0.0.1", 18499, "x", "x",
                      auto_eject=True, poll=0.01, settle=0.0, find=find)
        self.assertEqual(len(calls), 2)

    def test_a_second_instance_lock_fails_then_succeeds_after_release(self):
        path = Path(tempfile.mkdtemp()) / "serve.lock"
        holder = wired._try_lock(path)                 # another "server" holds it
        self.assertIsNotNone(holder)
        try:
            self.assertFalse(wired.single_instance(wait=0.3, path=path))
        finally:
            wired._unlock(holder)
        try:
            self.assertTrue(wired.single_instance(wait=0.3, path=path))
            self.assertTrue(wired.single_instance(wait=0.3, path=path))   # asking again from the owner stays true
        finally:
            wired.release_instance()
        again = wired._try_lock(path)                  # released: free for the next server
        self.assertIsNotNone(again)
        wired._unlock(again)

    def test_note_is_written_atomically(self):
        d = Path(tempfile.mkdtemp()); (d / "inkdock").mkdir()
        wired.write_note(str(d), "pc")
        name, stamp = (d / "inkdock" / "host").read_text().split()
        self.assertEqual(name, "pc")
        self.assertLess(abs(time.time() - int(stamp)), 10)
        self.assertFalse((d / "inkdock" / ".host.tmp").exists())

    def test_macos_finds_and_ejects_the_kindle_volume(self):
        real = (wired.sys.platform, wired.subprocess.run, Path)
        calls: list[list[str]] = []
        try:
            wired.sys.platform = "darwin"
            wired.subprocess.run = lambda cmd, **k: (calls.append(cmd), type("R", (), {"returncode": 0})())[1]
            self.assertIn(wired.kindle_drive("NoSuchKindleVolume"), (None,))     # not mounted -> None
            self.assertFalse(wired.is_dirty("/Volumes/Kindle"))                  # no Windows fsutil on a Mac
            self.assertTrue(wired.eject("/Volumes/Kindle"))
            self.assertEqual(calls, [["diskutil", "eject", "/Volumes/Kindle"]])
        finally:
            wired.sys.platform, wired.subprocess.run = real[0], real[1]


class ServerRobustness(unittest.TestCase):
    class _P:
        modes = ["weather"]

        def frame(self, mode, landscape, flip=False):
            return b"png-bytes", 60

    def test_a_peer_that_never_finishes_tls_blocks_nobody(self):
        import http.client
        import socket
        import ssl
        from inkdock import certs, server as srv
        cert, key, _ = certs.make_cert(Path(tempfile.mkdtemp()), ["127.0.0.1"], 30)
        httpd = srv.serve(self._P(), "tok", "127.0.0.1", 0, str(cert), str(key))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        silent = socket.create_connection(("127.0.0.1", port))     # connects, then says nothing (a cable pulled mid-handshake)
        try:
            time.sleep(0.3)
            ctx = ssl.create_default_context(cafile=str(cert))
            c = http.client.HTTPSConnection("127.0.0.1", port, timeout=5, context=ctx)
            c.request("GET", "/frame.png?mode=weather&o=landscape", headers={"Authorization": "Bearer tok"})
            self.assertEqual(c.getresponse().status, 200)
            done = threading.Event()
            threading.Thread(target=lambda: (httpd.shutdown(), done.set()), daemon=True).start()
            self.assertTrue(done.wait(5), "shutdown() hung behind the silent peer")
        finally:
            silent.close()
            httpd.server_close()

    def test_the_panel_reads_the_kindle_scripts_version_from_the_repo_copy(self):
        from inkdock import gui
        v = gui._kindle_script_version()
        self.assertRegex(v, r"^[0-9a-z.-]{1,24}$")                   # INKDOCK_VERSION in kindle/inkdock/inkdock.sh, in the form the server accepts

    def test_client_version_is_sanitised_and_optional(self):
        import http.client
        from inkdock import server as srv

        class P(self._P):
            seen = []

            def note_client(self, version):
                self.seen.append(version)
        p = P()
        httpd = srv.serve(p, "tok", "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            for ua in ("inkdock/20261105", "inkdock/" + "x" * 30, "inkdock/a b;rm", None):
                c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                h = {"Authorization": "Bearer tok", "User-Agent": ua} if ua else {"Authorization": "Bearer tok"}
                c.request("GET", "/frame.png?mode=weather&o=landscape", headers=h)
                r = c.getresponse(); r.read()
                self.assertEqual(r.status, 200)
            self.assertEqual(p.seen[0], "20261105")
            self.assertEqual(p.seen[1:3], ["", ""])      # too long / bad characters: nothing kept
        finally:
            httpd.shutdown(); httpd.server_close()

    def test_every_picture_carries_the_server_time_for_the_kindle_clock(self):
        import http.client
        from inkdock import server as srv
        httpd = srv.serve(self._P(), "tok", "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
            c.request("GET", "/frame.png?mode=weather&o=landscape", headers={"Authorization": "Bearer tok"})
            r = c.getresponse(); r.read()
            self.assertEqual(r.status, 200)
            epoch = int(r.getheader("X-InkDock-Time"))
            self.assertLess(abs(epoch - time.time()), 5)
            text = r.getheader("X-InkDock-Time-Text")                       # UTC, in the one format BusyBox `date -u -s` always takes
            self.assertEqual(text, time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(epoch)))
            self.assertRegex(text, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
            self.assertIsNone(r.getheader("X-InkDock-Utc-Offset"))           # a provider without a zone sends none
        finally:
            httpd.shutdown(); httpd.server_close()

    def test_utc_offset_header_for_the_kindle_night_dimming(self):
        import http.client
        from inkdock import server as srv

        def get(off):
            class P(self._P):
                def utc_offset(self):
                    return off
            httpd = srv.serve(P(), "tok", "127.0.0.1", 0)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                c.request("GET", "/frame.png?mode=weather&o=landscape", headers={"Authorization": "Bearer tok"})
                r = c.getresponse(); r.read()
                etag = r.getheader("ETag")
                c.request("GET", "/frame.png?mode=weather&o=landscape", headers={"Authorization": "Bearer tok", "If-None-Match": etag})
                r2 = c.getresponse(); r2.read()
                return r.getheader("X-InkDock-Utc-Offset"), r2.status, r2.getheader("X-InkDock-Utc-Offset")
            finally:
                httpd.shutdown(); httpd.server_close()

        self.assertEqual(get(-18000), ("-18000", 304, "-18000"))   # on a 304 too: most fetches are unchanged pictures
        self.assertEqual(get(99999)[0], None)                       # implausible: not sent
        self.assertEqual(get(True)[0], None)

    def test_hub_utc_offset_follows_the_configured_zone(self):
        from inkdock.hub import Hub
        h = Hub.__new__(Hub)
        h.cfg = {"location": {"timezone": "America/New_York"}}
        self.assertIn(h.utc_offset(), (-18000, -14400))
        h.cfg = {"location": {"timezone": "UTC"}}
        self.assertEqual(h.utc_offset(), 0)

    def test_client_update_is_a_fixed_authenticated_payload_with_a_hash_marker(self):
        import hashlib
        import http.client
        from inkdock import server as srv

        class P(self._P):
            data = b"#!/bin/sh\n" + b"# approved Kindle client\n" * 64
            def client_update(self): return self.data, hashlib.sha256(self.data).hexdigest()
            def client_update_pending(self): return True
        p = P()
        httpd = srv.serve(p, "tok", "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def get(path, token):
                c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                c.request("GET", path, headers={"Authorization": "Bearer " + token})
                return c.getresponse()
            denied = get("/client/inkdock.sh", "wrong")
            self.assertEqual((denied.status, denied.read()), (404, b""))
            payload = get("/client/inkdock.sh", "tok")
            self.assertEqual((payload.status, payload.getheader("X-InkDock-Client-Sha256"), payload.read()),
                             (200, hashlib.sha256(p.data).hexdigest(), p.data))
            frame = get("/frame.png?mode=weather&o=landscape", "tok")
            self.assertEqual(frame.getheader("X-InkDock-Client-Update"), hashlib.sha256(p.data).hexdigest())
            frame.read()
        finally:
            httpd.shutdown(); httpd.server_close()

    def test_second_bind_is_refused(self):
        from inkdock import server as srv
        first = srv.serve(self._P(), "tok", "127.0.0.1", 0)
        try:
            with self.assertRaises(OSError):
                srv.serve(self._P(), "tok", "127.0.0.1", first.server_address[1])
        finally:
            first.server_close()

    def test_peer_pin_command_uses_the_separate_token_and_marks_a_fast_follow_up(self):
        import http.client
        import json
        from inkdock import server as srv

        class P(self._P):
            modes = ["weather", "calendar"]
            pinned = None
            def set_pin(self, mode, minutes=10):
                self.pinned = None if mode is None else (mode, minutes)
                return True
            def interactive(self): return self.pinned is not None
        p = P()
        httpd = srv.serve(p, "kindle-token", "127.0.0.1", 0, peer_token="p" * 40)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def post(token, body):
                c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                raw = json.dumps(body).encode()
                c.request("POST", "/peer-command", raw, {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                return c.getresponse()
            wrong = post("kindle-token", {"v": 1, "op": "pin", "mode": "weather", "minutes": 5})
            self.assertEqual((wrong.status, wrong.read()), (404, b""))
            ok = post("p" * 40, {"v": 1, "op": "pin", "mode": "weather", "minutes": 5})
            self.assertEqual((ok.status, ok.read(), p.pinned), (204, b"", ("weather", 5)))
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
            c.request("GET", "/frame.png?mode=weather&o=landscape", headers={"Authorization": "Bearer kindle-token"})
            self.assertEqual(c.getresponse().getheader("X-InkDock-Interactive"), "1")
            cleared = post("p" * 40, {"v": 1, "op": "unpin"})
            self.assertEqual((cleared.status, p.pinned), (204, None))
        finally:
            httpd.shutdown(); httpd.server_close()

    def test_peer_refresh_command_is_fixed_and_never_uses_the_kindle_token(self):
        import http.client
        import json
        from inkdock import server as srv

        class P(self._P):
            def __init__(self): self.refreshes = 0
            def request_wireless_refresh(self): self.refreshes += 1
        p = P()
        httpd = srv.serve(p, "kindle-token", "127.0.0.1", 0, peer_token="p" * 40)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def post(token, body):
                c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                c.request("POST", "/peer-command", json.dumps(body).encode(), {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                return c.getresponse()
            denied = post("kindle-token", {"v": 1, "op": "refresh"})
            self.assertEqual((denied.status, denied.read(), p.refreshes), (404, b"", 0))
            bad = post("p" * 40, {"v": 1, "op": "refresh", "extra": 1})
            self.assertEqual((bad.status, bad.read(), p.refreshes), (404, b"", 0))
            ok = post("p" * 40, {"v": 1, "op": "refresh"})
            self.assertEqual((ok.status, ok.read(), p.refreshes), (204, b"", 1))
        finally:
            httpd.shutdown(); httpd.server_close()

    def test_peer_client_update_command_is_fixed_and_never_uses_the_kindle_token(self):
        import http.client
        import json
        from inkdock import server as srv

        class P(self._P):
            def __init__(self): self.updates = 0
            def request_client_update(self): self.updates += 1
        p = P()
        httpd = srv.serve(p, "kindle-token", "127.0.0.1", 0, peer_token="p" * 40)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def post(token, body):
                c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                c.request("POST", "/peer-command", json.dumps(body).encode(), {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                return c.getresponse()
            denied = post("kindle-token", {"v": 1, "op": "client-update"})
            self.assertEqual((denied.status, denied.read(), p.updates), (404, b"", 0))
            bad = post("p" * 40, {"v": 1, "op": "client-update", "name": "anything"})
            self.assertEqual((bad.status, bad.read(), p.updates), (404, b"", 0))
            ok = post("p" * 40, {"v": 1, "op": "client-update"})
            self.assertEqual((ok.status, ok.read(), p.updates), (204, b"", 1))
        finally:
            httpd.shutdown(); httpd.server_close()

    def test_performance_source_tag_is_discreet_and_host_local(self):
        from datetime import datetime, timezone
        from PIL import Image, ImageChops
        from inkdock import mock, modes_perf
        from inkdock.modes import Ctx, LANDSCAPE, PORTRAIT
        sample, hist, _ = mock.pc_sample()
        for land, size in ((True, LANDSCAPE), (False, PORTRAIT)):
            im = modes_perf.performance(Ctx({"pc": {"net_unit": "mbps"}}, datetime.now(timezone.utc), land, sample, hist))
            self.assertEqual(im.size, size)
            corner = im.crop((size[0] - 250, 0, size[0], 32))
            self.assertIsNotNone(ImageChops.difference(corner, Image.new("L", corner.size, 255)).getbbox())

    def test_a_failed_connection_is_logged_once_without_details(self):
        from unittest.mock import patch
        from inkdock import server as srv
        srv._Srv._noted.clear()
        lines: list[str] = []
        s = srv._Srv.__new__(srv._Srv)
        with patch.object(srv, "log", lines.append):
            for _ in range(3):
                try:
                    raise TimeoutError("secret-looking detail")
                except TimeoutError:
                    s.handle_error(None, ("127.9.9.9", 5555))
        self.assertEqual(lines, ["connection from 127.9.9.9 failed: TimeoutError"])


class MacWatcher(unittest.TestCase):
    def _run(self, auto_conf, **kw):
        import inkdock.__main__ as m
        vol = Path(tempfile.mkdtemp()); (vol / "inkdock" / "inbox").mkdir(parents=True)
        if auto_conf:
            (vol / "inkdock" / "auto.conf").write_text("AUTO_PC=wired\n")
        if kw.pop("keep", False):
            (vol / "inkdock" / "keep").write_text("")
        ran: list[str] = []
        saved = (subprocess.run, m.cmd_push, m.time.sleep, m.__file__)
        subprocess.run, m.cmd_push, m.time.sleep = (lambda cmd, **k: ran.append(cmd[0])), (lambda ns: 0), (lambda s: None)
        (vol / "testroot").mkdir()
        m.__file__ = str(vol / "testroot" / "__main__.py")  # isolate the one-shot lock from any real watcher
        try:
            m.cmd_watch_kindle(argparse.Namespace(volume=str(vol), every=900, once=True, config=None,
                                                  eject=kw.get("eject", False), no_eject=kw.get("no_eject", False)))
        finally:
            subprocess.run, m.cmd_push, m.time.sleep, m.__file__ = saved
        note = (vol / "inkdock" / "host").read_text().split()[0] if (vol / "inkdock" / "host").exists() else None
        return note, "diskutil" in ran

    def test_the_watcher_stands_down_when_the_live_server_owns_the_kindle(self):
        import inkdock.__main__ as m
        from inkdock import gui

        class StillWatching(BaseException):
            pass

        def stop(_):
            raise StillWatching()
        d = Path(tempfile.mkdtemp())
        conf = d / "config.toml"
        args = argparse.Namespace(volume=str(d / "no-volume"), every=900, once=False, config=str(conf), eject=False, no_eject=False)
        saved = m.time.sleep, m.__file__, gui.STORE
        m.time.sleep, m.__file__, gui.STORE = stop, str(d / "__main__.py"), d / "o.json"
        (d / ".cache").mkdir()
        try:
            conf.write_text("[wired]\nauto_eject = true\n", encoding="utf-8")
            self.assertEqual(m.cmd_watch_kindle(args), 0)
            gui.STORE.write_text(json.dumps({"wired.auto_eject": False}), encoding="utf-8")   # the panel's switch wins, as it does for the server
            with self.assertRaises(StillWatching):
                m.cmd_watch_kindle(args)
            gui.STORE.unlink()
            conf.write_text("", encoding="utf-8")                              # static mode: the watcher keeps its job
            with self.assertRaises(StillWatching):
                m.cmd_watch_kindle(args)
        finally:
            m.time.sleep, m.__file__, gui.STORE = saved

    @unittest.skipIf(sys.platform == "win32", "a POSIX shell script; launchctl is faked here, real launchd is checked by hand")
    def test_the_installer_removes_the_watcher_when_the_live_server_is_installed(self):
        script = (ROOT / "scripts" / "install-mac-autostart.sh").read_text(encoding="utf-8")
        for variant, serve_agent, watcher_expected in ((["--exporter-only"], False, False), ([], True, False), ([], False, True)):
            d = Path(tempfile.mkdtemp())
            (d / "scripts").mkdir()
            (d / "scripts" / "install.sh").write_text(script, encoding="utf-8")
            (d / ".venv" / "bin").mkdir(parents=True); (d / ".venv" / "bin" / "python").write_text("")
            (d / ".venv" / "bin" / "python").chmod(0o755)
            stub = d / "stub"; stub.mkdir()
            (stub / "launchctl").write_text("#!/bin/sh\nexit 0\n"); (stub / "launchctl").chmod(0o755)
            agents = d / "home" / "Library" / "LaunchAgents"; agents.mkdir(parents=True)
            (agents / "com.inkdock.watch-kindle.plist").write_text("old")
            if serve_agent:
                (agents / "com.inkdock.serve-wired.plist").write_text("live")
            r = subprocess.run(["sh", str(d / "scripts" / "install.sh"), *variant], capture_output=True, text=True,
                               env={"HOME": str(d / "home"), "PATH": f"{stub}:/usr/bin:/bin", "INKDOCK_SYNC_OUT": str(d / "calendar.json")})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((agents / "com.inkdock.watch-kindle.plist").exists(), watcher_expected, variant)
            self.assertTrue((agents / "com.inkdock.export-calendar.plist").exists())
            if serve_agent:
                self.assertEqual((agents / "com.inkdock.serve-wired.plist").read_text(), "live")   # never touched

    @unittest.skipIf(sys.platform == "win32", "a POSIX shell script; launchctl is faked here, real launchd is checked by hand")
    def test_the_installer_can_install_the_live_agent_as_a_background_process(self):
        example = (ROOT / "scripts" / "com.inkdock.serve-wired.plist.example").read_text(encoding="utf-8")
        self.assertIn("<key>ProcessType</key><string>Background</string>", example)
        self.assertIn("<key>LowPriorityIO</key><true/>", example)
        d = Path(tempfile.mkdtemp())
        (d / "scripts").mkdir()
        (d / "scripts" / "install.sh").write_text((ROOT / "scripts" / "install-mac-autostart.sh").read_text(encoding="utf-8"), encoding="utf-8")
        (d / "scripts" / "com.inkdock.serve-wired.plist.example").write_text(example, encoding="utf-8")
        (d / ".venv" / "bin").mkdir(parents=True); (d / ".venv" / "bin" / "python").write_text("")
        (d / ".venv" / "bin" / "python").chmod(0o755)
        stub = d / "stub"; stub.mkdir()
        (stub / "launchctl").write_text("#!/bin/sh\necho \"$@\" >> \"$0.calls\"\nexit 0\n"); (stub / "launchctl").chmod(0o755)
        agents = d / "home" / "Library" / "LaunchAgents"; agents.mkdir(parents=True)
        (agents / "com.inkdock.watch-kindle.plist").write_text("old")
        r = subprocess.run(["sh", str(d / "scripts" / "install.sh"), "--live"], capture_output=True, text=True,
                           env={"HOME": str(d / "home"), "PATH": f"{stub}:/usr/bin:/bin", "INKDOCK_SYNC_OUT": str(d / "calendar.json")})
        self.assertEqual(r.returncode, 0, r.stderr)
        plist = (agents / "com.inkdock.serve-wired.plist").read_text(encoding="utf-8")
        self.assertIn("<key>ProcessType</key><string>Background</string>", plist)
        self.assertIn(f"<string>{d}/.venv/bin/python</string>", plist)
        self.assertNotIn("/path/to/repo", plist)
        self.assertFalse((agents / "com.inkdock.watch-kindle.plist").exists())          # the live server owns the Kindle
        self.assertTrue((agents / "com.inkdock.export-calendar.plist").exists())
        self.assertIn("com.inkdock.serve-wired", (stub / "launchctl.calls").read_text())

    @unittest.skipIf(sys.platform == "win32", "a POSIX shell script; git and launchctl are real/faked here, the Mac itself is checked by hand")
    def test_update_script_pulls_installs_checks_and_restarts_in_order(self):
        import shutil
        script = (ROOT / "scripts" / "update.sh").read_text(encoding="utf-8")
        self.assertTrue(os.access(ROOT / "scripts" / "update.sh", os.X_OK))
        env_git = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
                   "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin", "HOME": tempfile.mkdtemp()}

        def git(cwd, *a):
            return subprocess.run(["git", *a], cwd=cwd, env=env_git, capture_output=True, text=True, check=True).stdout.strip()

        for case in ("normal", "diverged", "broken-import"):
            d = Path(tempfile.mkdtemp())
            origin, clone, other = d / "origin.git", d / "clone", d / "other"
            git(d, "init", "-q", "--bare", "-b", "main", str(origin))
            git(d, "clone", "-q", str(origin), str(clone))
            (clone / "scripts").mkdir()
            (clone / "scripts" / "update.sh").write_text(script, encoding="utf-8")
            (clone / "scripts" / "update.sh").chmod(0o755)
            (clone / "requirements.txt").write_text("", encoding="utf-8")
            git(clone, "add", "-A"); git(clone, "commit", "-q", "-m", "one"); git(clone, "push", "-q", "origin", "HEAD:main")
            first = git(clone, "rev-parse", "HEAD")
            git(d, "clone", "-q", str(origin), str(other))
            (other / "new.txt").write_text("x", encoding="utf-8")
            git(other, "add", "-A"); git(other, "commit", "-q", "-m", "two"); git(other, "push", "-q", "origin", "HEAD:main")
            if case == "diverged":
                (clone / "local.txt").write_text("y", encoding="utf-8")
                git(clone, "add", "-A"); git(clone, "commit", "-q", "-m", "local only")
            calls = d / "calls.txt"
            py = clone / ".venv" / "bin" / "python"
            py.parent.mkdir(parents=True)
            py.write_text(f'#!/bin/sh\necho "py $@" >> "{calls}"\n[ "$1" = "-c" ] && [ "{case}" = "broken-import" ] && exit 1\nexit 0\n')
            py.chmod(0o755)
            stub = d / "stub"; stub.mkdir()
            (stub / "launchctl").write_text(f'#!/bin/sh\necho "launchctl $@" >> "{calls}"\nexit 0\n'); (stub / "launchctl").chmod(0o755)
            r = subprocess.run(["bash", str(clone / "scripts" / "update.sh")], capture_output=True, text=True, env={**env_git, "PATH": f"{stub}:{env_git['PATH']}"})
            log = calls.read_text() if calls.exists() else ""
            if case == "normal":
                self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
                order = [log.index(x) for x in ("py -m pip install", "py -m inkdock doctor", "py -c", "launchctl kickstart -k")]
                self.assertEqual(order, sorted(order))
                self.assertIn("com.inkdock.serve-wired", log)
                self.assertIn(f"git reset --hard {first}", r.stdout)             # the way back is printed
                self.assertTrue((clone / "new.txt").exists())
            elif case == "diverged":
                self.assertNotEqual(r.returncode, 0)                              # cannot fast-forward: nothing installed, nothing restarted
                self.assertEqual(log, "")
            else:
                self.assertEqual(r.returncode, 1)
                self.assertNotIn("launchctl", log)                                # the new code does not import: the running server is left alone
                self.assertIn("NOT restarting", r.stdout)
            shutil.rmtree(d, ignore_errors=True)

    def test_decisions(self):
        self.assertEqual(self._run(True), ("mac", True))                   # auto profile: leave the Mac note and eject
        self.assertEqual(self._run(True, no_eject=True), (None, False))    # explicit opt-out
        self.assertEqual(self._run(True, keep=True), (None, False))        # the Kindle's menu > USB drive: stay mounted
        self.assertEqual(self._run(False), (None, False))                  # old Kindle without the auto profile
        self.assertEqual(self._run(False, eject=True), (None, True))       # legacy --eject flag


class Menu(unittest.TestCase):
    def test_waiting_screen_shipped_and_away_goes_stale(self):
        for landscape, name in ((True, "landscape"), (False, "portrait")):
            for flip, sfx in ((False, ""), (True, "-f")):
                png = Image.open(BytesIO(menu.render_waiting(landscape, flip)))
                self.assertEqual(png.size, (1072, 1448))
        with tempfile.TemporaryDirectory() as t:
            menu.write_assets(Path(t))
            for n in ("waiting.landscape.png", "waiting.portrait-f.png"):
                self.assertTrue((Path(t) / "menu" / n).is_file(), n)
        self.assertIn("STALE_FRAME_MINUTES=30", Path(bundle.__file__).read_text())

    def test_no_signal_screen_is_shipped_for_every_orientation_and_flip(self):
        for landscape, name in ((True, "landscape"), (False, "portrait")):
            for flip, sfx in ((False, ""), (True, "-f")):
                self.assertEqual(Image.open(BytesIO(menu.render_lost(landscape, flip))).size, (1072, 1448))
        with tempfile.TemporaryDirectory() as t:
            menu.write_assets(Path(t))
            for n in ("lost.landscape.png", "lost.landscape-f.png", "lost.portrait.png", "lost.portrait-f.png"):
                self.assertTrue((Path(t) / "menu" / n).is_file(), n)   # the names inkdock.sh looks for: lost.<orientation><flip suffix>.png

    def test_layout_and_screens(self):
        lines = menu.layout_lines()
        self.assertEqual(len(lines), 24)  # 12 buttons (with PC / Mac) x 2 orientations (the brightness bar is display-only)
        self.assertEqual({ln.split()[1] for ln in lines} >= {"use_pc", "use_mac"}, True)
        self.assertIn("reconnect", {ln.split()[1] for ln in lines})   # Reconnect PC
        self.assertEqual({ln.split()[1] for ln in lines if ln.startswith('landscape')}, {ln.split()[1] for ln in lines if ln.startswith('portrait')})
        self.assertIn("flip", {ln.split()[1] for ln in lines})
        for ln in lines:
            o, name, x0, y0, x1, y1 = ln.split()
            self.assertLess(int(x0), int(x1)); self.assertLess(int(y0), int(y1)); self.assertLessEqual(int(x1), 1000); self.assertLessEqual(int(y1), 1000)
        out = Path(tempfile.mkdtemp())
        files = menu.write_assets(out)
        self.assertEqual(len(list((out / "menu").glob("*.png"))), 198)  # 136 menu screens (2 orientations x flipped or not x 17 brightness steps x airplane off/on) + 8 PC-button pieces (back / PC screen x 4) + 24 PC/Mac pieces (2 x showing/switch/retry x 4) + 4 waiting + 4 no-signal + 20 hop screens (mirror there/back, wireless, to the PC / Mac) + black/white (deep clean)
        # each PC-button piece covers exactly the button in the menu picture: pasted there, only the label differs
        for f in [*(out / "menu").glob("btn-*.png"), *(out / "menu").glob("use-*.png")]:
            m = re.fullmatch(r"(?:btn-(?:back|pcscreen)|use-(?:pc|mac)-(?:showing|switch|retry))\.(landscape|portrait)(-f)?\.x(\d+)\.y(\d+)\.png", f.name)
            self.assertIsNotNone(m, f.name)
            base = Image.open(out / "menu" / f"{m[1]}{m[2] or ''}.b0.a0.png").convert("L")
            piece = Image.open(f).convert("L")
            x, y = int(m[3]), int(m[4])
            self.assertLessEqual(x + piece.width, base.width); self.assertLessEqual(y + piece.height, base.height)
            under = base.crop((x, y, x + piece.width, y + piece.height))
            self.assertEqual(under.getpixel((0, 0)), piece.getpixel((0, 0)))     # white margin around the button on both
            self.assertNotEqual(list(under.getdata()), list(piece.getdata()))     # a different label
        self.assertTrue((out / "menu" / "landscape-f.b6.a1.png").exists())
        self.assertTrue((out / "menu.layout").exists())
        self.assertGreater(len(files), 140)

    def test_buttons_do_not_overlap(self):
        for landscape in (True, False):
            boxes = {k: v for k, v in menu._grid(landscape).items() if k != "bright_bar"}
            for a, (ax0, ay0, ax1, ay1) in boxes.items():
                for b, (bx0, by0, bx1, by1) in boxes.items():
                    if a < b:
                        self.assertTrue(ax1 <= bx0 or bx1 <= ax0 or ay1 <= by0 or by1 <= ay0, (landscape, a, b))

    def test_flipped_screens_are_the_upright_ones_turned_180(self):
        canvas.set_landscape_rotation(90)
        for landscape in (True, False):
            up = Image.open(BytesIO(menu.render(landscape, 6, False, False)))
            fl = Image.open(BytesIO(menu.render(landscape, 6, False, True)))
            self.assertTrue(fl.rotate(180).tobytes() == up.tobytes())
            self.assertFalse(fl.tobytes() == up.tobytes())

    def test_render_has_native_geometry(self):
        canvas.set_landscape_rotation(90)
        from io import BytesIO
        from PIL import Image
        for landscape in (True, False):
            img = Image.open(BytesIO(menu.render(landscape, 6, False)))
            self.assertEqual(img.size, (canvas.NATIVE_W, canvas.NATIVE_H))


class FlipAndIdlePanels(unittest.TestCase):
    def _hub(self, **pc):
        from inkdock import hub
        h = hub.Hub({"pc": {"enabled": False, **pc}, "location": {"timezone": "UTC"}}, host="pc")   # these tests are about the PC views, on any OS
        h._ensure = lambda name, wait_first: None
        return h

    def test_a_hung_media_lookup_does_not_block_a_frame_and_starts_only_one_thread(self):
        from unittest.mock import patch
        from inkdock import hub, nowplaying
        h = self._hub()
        h.media_wait = 0.05
        release, calls, logged = threading.Event(), [], []

        def fetch(cfg):
            calls.append(1)
            mine = len(calls)
            release.wait(5)
            if mine == 1 and not boom["on"]:
                return nowplaying.Playback(title="One", artist="A", album="B", image=None, playing=True, source="x")
            raise OSError("media session went away")
        boom = {"on": False}

        def settle():
            for t in [t for t in threading.enumerate() if t.name == "media"]:
                t.join(2)
        with patch.object(nowplaying, "fetch", fetch), patch.object(hub, "log", logged.append):
            for _ in range(4):
                self.assertIsNone(h._media())                                  # nothing known yet: answered at once, not after the hang
                h.media_checked = 0.0                                          # ... and "3 s later" it is due again, but one lookup is already running
            self.assertEqual(len(calls), 1)                                    # four due lookups, one thread: nobody waited on the hang
            h._media_busy -= hub.MEDIA_STUCK + 1                               # stuck for over 30 s: exactly one more may start
            h.media_checked = 0.0
            h._media()
            h.media_checked = 0.0
            h._media()
            self.assertEqual(len(calls), 2)
            self.assertEqual(len(logged), 1)
            release.set()
            for t in [t for t in threading.enumerate() if t.name == "media"]:
                t.join(2)
            self.assertEqual(h._media().title, "One")                          # the answer arrived; the failed second lookup did not undo it
            settle()                                                           # (requests no longer wait: let the lookup that call started finish)
            h.media_checked = 0.0
            boom["on"] = True
            h._media()
            for t in [t for t in threading.enumerate() if t.name == "media"]:
                t.join(2)
            self.assertEqual(h._media().title, "One")                          # a lookup that raises keeps the previous track
            settle()
            with patch.object(nowplaying, "fetch", lambda cfg: None):
                h.media_checked = 0.0
                h._media()
                for t in [t for t in threading.enumerate() if t.name == "media"]:
                    t.join(2)
                self.assertIsNone(h._media())                                  # but a genuine "nothing playing" clears it

    def test_only_the_first_media_lookup_is_waited_for(self):
        from unittest.mock import patch
        from inkdock import nowplaying
        h = self._hub()
        h.media_wait = 2.0
        gate = threading.Event()

        def slow(cfg):
            gate.wait(5)
            return nowplaying.Playback(title="Song", playing=True)
        with patch.object(nowplaying, "fetch", slow):
            t0 = time.monotonic()
            threading.Timer(0.3, gate.set).start()
            self.assertEqual(h._media().title, "Song")              # first lookup: waited for, so the first frame has the track
            self.assertGreaterEqual(time.monotonic() - t0, 0.25)
            gate.clear()
            h.media_checked = 0.0                                    # due again; the next lookup hangs
            t0 = time.monotonic()
            self.assertEqual(h._media().title, "Song")              # answered at once with the last track (a tap is not held up)
            self.assertLess(time.monotonic() - t0, 0.2)
            gate.set()
            for t in [t for t in threading.enumerate() if t.name == "media"]:
                t.join(2)

    def test_finish_flip_turns_the_finished_picture_180_both_orientations(self):
        for deg in (90, 270):
            canvas.set_landscape_rotation(deg)
            for size in ((canvas.NATIVE_H, canvas.NATIVE_W), (canvas.NATIVE_W, canvas.NATIVE_H)):
                img = Image.new("L", size, 255)
                img.paste(0, (20, 30, 200, 90))
                up = Image.open(BytesIO(canvas.finish(img)))
                fl = Image.open(BytesIO(canvas.finish(img, True)))
                self.assertEqual(fl.size, up.size)
                self.assertTrue(fl.rotate(180).tobytes() == up.tobytes(), (deg, size))
        canvas.set_landscape_rotation(90)

    def test_hub_caches_flipped_and_upright_frames_separately(self):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True)
        up, _ = h.frame("weather", True)
        fl, _ = h.frame("weather", True, True)
        self.assertNotEqual(up, fl)
        self.assertEqual(h.frame("weather", True, True)[0], fl)
        self.assertEqual(h.frame("weather", True)[0], up)

    def test_server_accepts_f_0_and_1_only(self):
        import http.client
        from inkdock import server as srv
        calls = []

        class P:
            modes = ["weather"]

            def frame(self, mode, landscape, flip=False):
                calls.append((mode, landscape, flip))
                return b"png-bytes", 60

        httpd = srv.serve(P(), "tok", "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def get(q):
                c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                c.request("GET", "/frame.png?" + q, headers={"Authorization": "Bearer tok"})
                return c.getresponse().status
            self.assertEqual(get("mode=weather&o=landscape"), 200)
            self.assertEqual(get("mode=weather&o=portrait&f=0"), 200)
            self.assertEqual(get("mode=weather&o=landscape&f=1"), 200)
            self.assertEqual(get("mode=weather&o=landscape&f=2"), 404)
            self.assertEqual(get("mode=weather&o=landscape&f=yes"), 404)
            self.assertEqual(calls, [("weather", True, False), ("weather", False, False), ("weather", True, True)])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_flip_inbox_completes_old_pushes_without_touching_them(self):
        import os
        from inkdock import __main__ as cli
        d = Path(tempfile.mkdtemp())
        img = Image.new("L", (canvas.NATIVE_W, canvas.NATIVE_H), 255)
        img.paste(0, (20, 30, 300, 90))
        img.save(d / "weather.portrait.png")
        before = (d / "weather.portrait.png").read_bytes()
        self.assertEqual(cli.cmd_flip_inbox(argparse.Namespace(dest=str(d))), 0)
        self.assertTrue(Image.open(d / "weather.portrait-f.png").rotate(180).tobytes() == img.tobytes())
        self.assertEqual((d / "weather.portrait.png").read_bytes(), before)
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["weather.portrait-f.png", "weather.portrait.png"])
        flipped = (d / "weather.portrait-f.png").stat().st_mtime_ns
        cli.cmd_flip_inbox(argparse.Namespace(dest=str(d)))                      # up to date: nothing rewritten, no "-f-f" files
        self.assertEqual((d / "weather.portrait-f.png").stat().st_mtime_ns, flipped)
        os.utime(d / "weather.portrait.png", (time.time() + 10, time.time() + 10))   # a newer upright frame replaces the stale flip
        cli.cmd_flip_inbox(argparse.Namespace(dest=str(d)))
        self.assertGreater((d / "weather.portrait-f.png").stat().st_mtime_ns, flipped)
        self.assertEqual(cli.cmd_flip_inbox(argparse.Namespace(dest=str(d / "nope"))), 1)

    def test_pinned_weather_view_follows_the_music_not_just_auto(self):
        from inkdock import hub, nowplaying
        h = self._hub()
        track = {"v": None}
        h._media = lambda: track["v"]
        mk = lambda title, playing: nowplaying.Playback(title=title, artist="A", album="B", image=None, playing=playing, source="x")
        _, refresh, _ = h.frame_response("weather", True)
        self.assertEqual(refresh, hub.AUTO_POLL)                                 # nothing playing: checks back for a song, repaints on the slow default
        track["v"] = mk("One", True)
        png1, refresh, mode = h.frame_response("weather", True)
        self.assertEqual((refresh, mode), (3, "weather"))                        # playing: the Kindle is told to come back in 3 s
        track["v"] = mk("Two", True)                                             # the track changes
        key = ("weather", True, False)
        self.assertEqual(self.cache_age(h, key) < 2, True)
        h.cache[key] = (h.cache[key][0] - 3, h.cache[key][1])                    # ...and 3 s later the next request re-renders
        png2, _, _ = h.frame_response("weather", True)
        self.assertNotEqual(png1, png2)
        track["v"] = mk("Two", False)
        self.assertEqual(h.frame_response("weather", True)[1], hub.AUTO_POLL)    # paused but still shown: polled like nothing playing (R07)
        track["v"] = None
        self.assertEqual(h.frame_response("weather", True)[1], hub.AUTO_POLL)
        self.assertEqual(h.frame_response("agenda", True)[1], h.refresh["agenda"])  # other views are untouched

    @staticmethod
    def cache_age(h, key):
        import time as _t
        return _t.monotonic() - h.cache[key][0]

    def test_only_the_two_slots_change_between_idle_and_game(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime(2026, 11, 2, 18, 0, tzinfo=ZoneInfo("UTC"))
        cfg = {"units": {}, "location": {"name": "X", "timezone": "UTC"}, "calendar": {}}
        s_, hist, fs = mock.pc_sample()
        apps = [("A", 9.0, 900 << 20), ("B", 5.0, 500 << 20), ("C", 2.0, 200 << 20)]
        for land in (True, False):
            W, H = (1448, 1072) if land else (1072, 1448)
            c = modes_perf.grid(W, H, 4, [1, 1, 0.8]) if land else modes_perf.grid(W, H, 2, [0.13, 0.17, 0.2, 0.15, 0.15])
            slot_a, slot_b = (c(1, 0, 2), c(2, 2, 2)) if land else (c(0, 2, 2), c(0, 4, 2))
            fixed = [c(0, 0), c(3, 0), c(0, 1, 2), c(2, 1, 2), c(0, 2), c(1, 2)] if land else                     [c(0, 0), c(1, 0), c(0, 1), c(1, 1), c(0, 3), c(1, 3)]   # temps, graphs, network, RAM never move

            def shot(**kw):
                ctx = Ctx(cfg, now, land, s_, hist, kw.pop("fs", None), "", None, None, kw.pop("media", None), top_procs=apps, **kw)
                im = Image.open(BytesIO(canvas.finish(modes_perf.performance(ctx))))
                return im.rotate(-90, expand=True) if land else im
            idle, game = shot(fps_idle=True, media=mock.playback()), shot(fs=fs, media=mock.playback())
            crop = lambda im, box: im.crop(tuple(int(v) for v in box)).tobytes()
            for i, box in enumerate(fixed):
                self.assertEqual(crop(idle, box), crop(game, box), (land, "fixed panel", i))
            self.assertNotEqual(crop(idle, slot_a), crop(game, slot_a))              # Top Apps <-> FPS
            self.assertNotEqual(crop(idle, slot_b), crop(game, slot_b))              # Now Playing <-> Frame Pacing

    def test_portrait_game_row_pairs_fps_with_now_playing(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime(2026, 11, 2, 18, 0, tzinfo=ZoneInfo("UTC"))
        cfg = {"units": {}, "location": {"name": "X", "timezone": "UTC"}, "calendar": {}}
        s_, hist, fs = mock.pc_sample()
        apps = [("A", 9.0, 900 << 20)]
        c = modes_perf.grid(1072, 1448, 2, [0.13, 0.17, 0.2, 0.15, 0.15])
        left, right = c(0, 2), c(1, 2)

        def shot(land, **kw):
            ctx = Ctx(cfg, now, land, s_, hist, fs, "", None, None, kw.pop("media", None), **kw)
            im = Image.open(BytesIO(canvas.finish(modes_perf.performance(ctx))))
            return im.rotate(-90, expand=True) if land else im
        crop = lambda im, box: im.crop(tuple(int(v) for v in box)).tobytes()
        none, song, apps_only = shot(False), shot(False, media=mock.playback()), shot(False, top_procs=apps)
        self.assertNotEqual(crop(none, right), crop(song, right))                       # a song fills the right half of the row
        self.assertNotEqual(crop(song, right), crop(apps_only, right))                  # no song: the busiest apps stand in
        self.assertNotEqual(crop(none, left), crop(song, left))                         # alone, FPS spans the row; shared, it is a half tile
        self.assertEqual(crop(song, left), crop(apps_only, left))                       # ...and the FPS half is the same whichever joins it
        # landscape keeps one wide FPS tile whatever is playing
        self.assertEqual(shot(True).tobytes(), shot(True, media=mock.playback()).tobytes())

    def test_top_apps_panel_is_always_three_rows(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime(2026, 11, 2, 18, 0, tzinfo=ZoneInfo("UTC"))
        cfg = {"units": {}, "location": {"name": "X", "timezone": "UTC"}, "calendar": {}}
        s_, hist, _ = mock.pc_sample()
        apps = [(f"App{i}", 20 - i, (3000 - i * 100) << 20) for i in range(6)]
        for land in (True, False):
            def shot(top):
                return canvas.finish(modes_perf.performance(Ctx(cfg, now, land, s_, hist, None, "", mock.weather(now.date()), None,
                                                                fps_idle=True, top_procs=top)))
            self.assertEqual(shot(apps), shot(apps[:3]))                             # only the busiest three are ever drawn
            self.assertNotEqual(shot(apps[:2]), shot(apps[:3]))
            self.assertNotEqual(shot(None), shot(apps[:3]))                          # no data: falls back to Outside, not an empty panel
        self.assertEqual(modes_perf._mem(2800 << 20), "2.7 GB")
        self.assertEqual(modes_perf._mem(2800 << 20, True), "2.7G")
        self.assertEqual(modes_perf._mem(36 << 20, True), "36M")

    def test_stats_view_gets_the_track_and_the_busiest_apps_from_the_hub(self):
        from inkdock import nowplaying
        h = self._hub()
        track = nowplaying.Playback(title="T", artist="A", album="B", image=None, playing=True, source="x")
        h._media = lambda: track
        ctx = h._ctx("performance", True)
        self.assertIs(ctx.media, track)                                      # always: portrait shows it beside FPS while gaming
        self.assertIsNone(ctx.top_procs)                                     # landscape + not idle: no process scan
        self.assertIsNone(h._ctx("performance", False).top_procs)            # portrait with a song: the song fills the row
        h._fps_active -= 181
        h._top_apps()                                                        # the scan runs in the background (R03): let it finish
        for t in threading.enumerate():
            if t.name == "top-apps":
                t.join(30)
        idle = h._ctx("performance", True)
        self.assertIs(idle.media, track)
        self.assertTrue(idle.top_procs and len(idle.top_procs) <= 3)         # idle: the slot's three busiest apps
        h._fps_active += 181
        h._media = lambda: None
        self.assertTrue(h._ctx("performance", False).top_procs)              # portrait, nothing playing: apps stand in beside FPS

    def test_idle_after_three_minutes_without_a_game(self):
        h = self._hub()
        self.assertFalse(h._ctx("performance", True).fps_idle)                   # just started: give a game time to appear
        h._fps_active -= 181
        self.assertTrue(h._ctx("performance", True).fps_idle)
        self.assertEqual(self._hub(fps_idle_seconds=30).fps_idle_after, 30)
        self.assertEqual(h.fps_idle_after, 180)

    def test_a_running_game_ends_idle_immediately(self):
        h = self._hub()
        h._fps_active -= 1000
        h.frames = type("F", (), {"stats": lambda self: frames.FrameStats("Game", 120, 8.3, 100, 90, 0.5, 0, [8.3] * 5), "error": ""})()
        self.assertFalse(h._ctx("performance", True).fps_idle)
        h.frames = type("F", (), {"stats": lambda self: frames.FrameStats("Game", 120, 8.3, 100, 90, 0.5, 0, [8.3] * 5, stale=True), "error": ""})()
        h._fps_active -= 181
        self.assertTrue(h._ctx("performance", True).fps_idle)                    # a paused/alt-tabbed game does not count as active

    def test_idle_layout_replaces_fps_and_pacing_with_other_info(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime(2026, 11, 2, 18, 0, tzinfo=ZoneInfo("UTC"))
        cfg = {"units": {}, "location": {"name": "X", "timezone": "UTC"}, "calendar": {}}
        s, hist, _ = mock.pc_sample()
        w, cal = mock.weather(now.date()), mock.calendar(now.date(), "UTC")
        for land in (True, False):
            def shot(**kw):
                return canvas.finish(modes_perf.performance(Ctx(cfg, now, land, s, hist, None, "", kw.pop("w", None), kw.pop("cal", None), **kw)))
            active = shot()
            variants = {"weather+calendar": shot(w=w, cal=cal, fps_idle=True), "weather": shot(w=w, fps_idle=True),
                        "calendar": shot(cal=cal, fps_idle=True), "nothing": shot(fps_idle=True),
                        "playing": shot(w=w, cal=cal, fps_idle=True, media=mock.playback())}
            for name, png in variants.items():
                self.assertEqual(Image.open(BytesIO(png)).size, (canvas.NATIVE_W, canvas.NATIVE_H))
                self.assertNotEqual(png, active, name)
            self.assertEqual(len(set(variants.values())), 5)


class CalendarSources(unittest.TestCase):
    def test_ics_recurring_events_expand_on_this_platform(self):
        from inkdock import calendar_src
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "feed.ics"
            f.write_bytes(b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\nBEGIN:VEVENT\r\nUID:one\r\nDTSTAMP:20260101T000000Z\r\n"
                          b"DTSTART:20260105T150000Z\r\nDTEND:20260105T160000Z\r\nRRULE:FREQ=WEEKLY;COUNT=3\r\nSUMMARY:Made-up class\r\n"
                          b"END:VEVENT\r\nEND:VCALENDAR\r\n")
            cfg = {"location": {"timezone": "UTC"}, "calendar": {"ics": str(f)}}
            start = datetime(2026, 1, 1, tzinfo=timezone.utc)
            self.assertEqual(len(calendar_src._fetch_ics(cfg, start, start + timedelta(days=60))), 3)


class BundleOutput(unittest.TestCase):
    def test_example_config_parses_and_documents_wired_and_sync(self):
        import tomllib
        text = (ROOT / "config.example.toml").read_text(encoding="utf-8")
        tomllib.loads(text)
        for needle in ("[wired]", "auto_eject = true", "# [sync]", "# dir"):
            self.assertIn(needle, text)
        self.assertTrue(tomllib.loads(text)["wired"]["auto_eject"] is True)            # live mode is the shipped default (the code default stays off)
        tomllib.loads(text.replace("# [sync]", "[sync]").replace("# dir", "dir"))

    def test_the_cable_profile_runs_for_ever_and_others_keep_the_24_hour_cap(self):
        self.assertEqual(bundle.max_hours({"link": "usb"}), 0)
        self.assertEqual(bundle.max_hours({"link": "usb", "max_hours": 6}), 6)          # an explicit choice always wins
        self.assertEqual(bundle.max_hours({"link": "wifi"}), 24)
        self.assertEqual(bundle.max_hours({}), 24)
        self.assertEqual(bundle.max_hours({"link": "usb", "max_hours": 0}), 0)

    def test_auto_bundle_files(self):
        out = Path(tempfile.mkdtemp())
        bundle.build_auto(out)
        self.assertTrue((out / "inkdock" / "auto.conf").exists())
        self.assertTrue((out / "documents" / "InkDock.sh").exists())          # the ONLY library entry we add
        self.assertEqual(sorted(p.name for p in (out / "documents").iterdir()), ["InkDock.sh"])
        self.assertTrue((out / "inkdock" / "tools" / "dashboard-stop.sh").exists())
        conf = (out / "inkdock" / "auto.conf").read_text()
        for key in ("AUTO_PC=wired", "AUTO_MAC=away", "AUTO_PC_IP=192.168.15.200"):
            self.assertIn(key, conf)
        for prof in ("wired", "away"):   # airplane mode is opt-in (owner, 2026-12-02): it kept the Kindle off Wi-Fi after restarts
            if (out / "inkdock" / f"{prof}.conf").exists():
                self.assertIn("AIRPLANE=off", (out / "inkdock" / f"{prof}.conf").read_text())
        for sh in list((out / "documents").glob("*.sh")) + list((out / "inkdock" / "tools").glob("*.sh")) + [out / "inkdock" / "inkdock.sh"]:
            r = subprocess.run([shutil.which("bash") or "bash", "--posix", "-n", str(sh)], capture_output=True, text=True)   # PATH's bash: CreateProcess would find WSL's first
            self.assertEqual(r.returncode, 0, f"{sh}: {r.stderr}")


class MacViews(unittest.TestCase):
    """Mac Performance (one-shot snapshot) and the shared media card: pure rendering, no hardware or players."""

    def _ctx(self, landscape, **kw):
        from datetime import datetime
        return Ctx({}, datetime.now().astimezone(), landscape, stamp=True, **kw)

    def test_performance_uses_mac_layout_when_a_mac_sample_is_present(self):
        m = mock.playback()
        long_no_art = type(m)("A very long track title " * 6, "An artist " * 12, "", None, False, "youtube")
        for ls in (True, False):
            for media in (m, long_no_art, None):   # cover / long title without art / nothing playing
                canvas.finish(modes_perf.performance(self._ctx(ls, mac=mock.mac_sample(), media=media)))
            img = modes_perf.performance(self._ctx(ls, mac=mock.mac_sample(), media=m))
            self.assertEqual(img.size, (1448, 1072) if ls else (1072, 1448))
            canvas.finish(img)   # fits the panel and quantises

    def test_weather_media_card_renders_with_and_without_cover_or_media(self):
        from inkdock import modes_weather
        for ls in (True, False):
            m = mock.playback()
            for media in (m, type(m)("x " * 80, "", "", None, False, "mock"), None):   # cover / no cover + long title / nothing playing
                c = self._ctx(ls, media=media)
                c.weather = mock.weather()
                canvas.finish(modes_weather.weather(c))

    def test_cover_art_gets_rounded_corners_that_grow_with_its_size(self):
        self.assertEqual([modes_media.art_radius(s) for s in (40, 100, 200, 400, 900)], [8, 8, 15, 30, 40])
        for side in (60, 150, 420):
            canvas_ = Image.new("L", (side + 40, side + 40), 255)
            modes_media.paste_rounded(canvas_, Image.new("L", (side, side), 0), (20, 20))
            self.assertEqual(canvas_.getpixel((20, 20)), 255)                    # the corner pixel stays background
            self.assertEqual(canvas_.getpixel((20 + side // 2, 20 + side // 2)), 0)
            self.assertEqual(canvas_.getpixel((20 + side // 2, 20)), 0)           # the straight edge is intact
        ctx = Ctx({"units": {}, "location": {"name": "X", "timezone": "UTC"}, "calendar": {}},
                  datetime(2026, 11, 2, 18, 0, tzinfo=timezone.utc), True, weather=mock.weather(), media=mock.playback())
        from inkdock import modes_weather
        self.assertEqual(modes_weather.weather(ctx).size, ctx.size)

    def test_cover_is_dithered_to_16_grays(self):
        art = modes_media.dither_cover(mock.playback().image, (200, 200))
        self.assertTrue({v for v in art.get_flattened_data()} <= {i * 17 for i in range(16)})

    def _fake_mac(self, np, running, **kw):
        """Fakes both halves of a macOS lookup: which apps run (one `ps`) and what each player answers over AppleScript."""
        import contextlib
        from unittest import mock as um
        stack = contextlib.ExitStack()
        stack.enter_context(um.patch.object(np, "_running_apps", lambda: set(running)))
        stack.enter_context(um.patch.object(np, "_osa", self._fake_osa(**kw)))
        return stack

    def _fake_osa(self, spotify="", arc="", music=""):
        def osa(script, timeout=4.0):
            if "System Events" in script:
                raise AssertionError("the slow System Events process list is no longer used")
            if 'application "Spotify"' in script:
                return spotify
            if 'application "Arc"' in script:
                return arc
            if 'application "Music"' in script:
                return music
            return ""
        return osa

    def test_mac_media_prefers_spotify_then_arc_youtube_and_ignores_other_tabs(self):
        from unittest import mock as um
        from inkdock import nowplaying as np
        sp_playing = "Song\tArtist\tAlbum\t\tplaying"
        sp_paused = "Song\tArtist\tAlbum\t\tpaused"
        yt = "(3) Some Talk - YouTube\thttps://www.youtube.com/watch?v=dQw4w9WgXcQ\tplaying|The Channel"
        cases = [
            (dict(running=["Spotify", "Arc"], spotify=sp_playing, arc=yt), "spotify", True),    # Spotify playing wins
            (dict(running=["Spotify", "Arc"], spotify=sp_paused, arc=yt), "youtube", True),      # YouTube beats a paused Spotify
            (dict(running=["Spotify", "Arc"], spotify=sp_paused, arc=""), "spotify", False),     # nothing else: show paused Spotify
            (dict(running=["Arc"], arc=yt), "youtube", True),
            (dict(running=["Google Chrome", "Safari", "Arc"], arc=""), None, None),              # never a blank/unrelated 'now playing'
        ]
        np._last_spotify, np._last_art = None, ("", None)
        with um.patch.object(np, "_https_image", lambda *a, **k: None):
            for kw, source, playing in cases:
                if source is None:
                    np._last_spotify = None   # the placeholder has its own test; here: no player at all
                with self._fake_mac(np, **kw):
                    got = np._mac(True)
                if source is None:
                    self.assertIsNone(got)
                else:
                    self.assertEqual((got.source, got.playing), (source, playing))
            with self._fake_mac(np, running=["Arc"], arc=yt):
                got = np._mac(False)
            self.assertEqual((got.title, got.artist), ("Some Talk", "The Channel"))   # prefix/suffix stripped, channel kept
            paused = yt.replace("playing|", "paused|")
            with self._fake_mac(np, running=["Arc"], arc=paused):
                self.assertFalse(np._mac(False).playing)

    def test_mac_running_apps_come_from_one_ps_and_match_exact_names(self):
        from unittest import mock as um
        from inkdock import nowplaying as np
        out = "launchd\nSpotify\nSpotify Helper (Renderer)\nArc\n  Music  \n"
        with um.patch.object(np.subprocess, "run", lambda *a, **k: um.Mock(returncode=0, stdout=out)) as _:
            self.assertEqual(np._running_apps() & {"Spotify", "Arc", "Music", "Spotify Helper"}, {"Spotify", "Arc", "Music"})
        with um.patch.object(np.subprocess, "run", um.Mock(side_effect=OSError)):
            self.assertEqual(np._running_apps(), set())   # no ps: no player is addressed (AppleScript would launch it)
        called = []
        with um.patch.object(np, "_running_apps", lambda: set()), um.patch.object(np, "_osa", lambda s, timeout=4.0: called.append(s) or ""):
            np._last_spotify = None
            self.assertIsNone(np._mac(True))
        self.assertEqual(called, [])   # nothing running: not a single osascript

    def test_last_spotify_track_is_the_placeholder_when_nothing_else_plays(self):
        from unittest import mock as um
        from inkdock import nowplaying as np
        np._last_spotify, np._last_art = None, ("", None)
        with um.patch.object(np, "_https_image", lambda *a, **k: b"img"):
            with self._fake_mac(np, running=["Spotify"], spotify="Song\tArtist\tAlbum\thttps://x/cover\tplaying"):
                self.assertTrue(np._mac(True).playing)
            with self._fake_mac(np, running=["Arc"]):   # Spotify quit, nothing playing
                got = np._mac(True)
        self.assertEqual((got.title, got.source, got.playing, got.image), ("Song", "spotify", False, b"img"))
        np._last_spotify, np._last_art = None, ("", None)
        with self._fake_mac(np, running=["Arc"]):
            self.assertIsNone(np._mac(True))   # never seen Spotify: nothing to show, not a blank card

    def test_charger_watts_are_parsed_only_when_an_adapter_is_connected(self):
        plugged = '"ExternalConnected" = Yes\n"AdapterDetails" = {"Watts"=96,"Voltage"=20000}\n"PowerTelemetryData" = {"SystemPowerIn"=61500,"SystemLoad"=14200}'
        self.assertEqual(mac_collect.parse_power(plugged), (96, 61.5, 14.2))
        unplugged = '"ExternalConnected" = No\n"AdapterDetails" = {"FamilyCode"=0}\n"PowerTelemetryData" = {"SystemPowerIn"=0,"SystemLoad"=8575}'
        self.assertEqual(mac_collect.parse_power(unplugged), (None, None, 8.575))
        # adapter connected but ioreg has no Watts: fall back to system_profiler's line
        self.assertEqual(mac_collect.parse_power('"ExternalConnected" = Yes', "Wattage (W): 67")[0], 67)

    def test_charger_tile_shows_adapter_when_plugged_and_live_usage_on_battery(self):
        import dataclasses
        from inkdock import modes_mac
        s = mock.mac_sample()
        self.assertEqual(modes_mac._charger(s)[:2], ("96", "W"))
        b = dataclasses.replace(s, batt_state="discharging", charger_w=None, power_in_w=None, system_w=8.64)
        self.assertEqual(modes_mac._charger(b), ("8.6", "W", "on battery"))
        self.assertEqual(modes_mac._charger(dataclasses.replace(b, system_w=None))[0], "–")

    def test_top_memory_is_parsed_and_grouped_by_app(self):
        rows = mac_collect.parse_top("PID    MEM  \n841    600M \n23700  1.5G+\n7      512K-\nnoise line\n")
        self.assertEqual([(p, round(mb, 1)) for p, mb in rows], [(841, 600.0), (23700, 1536.0), (7, 0.5)])

    def test_helper_processes_roll_up_into_their_app(self):
        self.assertEqual(mac_collect._app_name("Arc Helper (Renderer)"), "Arc")
        self.assertEqual(mac_collect._app_name("Finder"), "Finder")

    def test_live_sample_is_sane(self):
        if sys.platform != "darwin":
            self.skipTest("macOS only")
        s = mac_collect.sample()
        self.assertTrue(0 <= s.cpu_util <= 100 and s.cores and 0 < s.ram_pct <= 100 and s.disk_free_gb > 0)
        self.assertIn(s.thermal, {"Nominal", "Fair", "Serious", "Critical"})


class CalendarSnapshot(unittest.TestCase):
    """R14: the synced snapshot is rewritten only on change (or hourly); the server reuses the exporter's reading instead of running the helper."""

    def _clock(self, start=2_000_000_000.0):
        clock = {"t": start}

        class FakeTime:
            time = staticmethod(lambda: clock["t"])
            sleep = staticmethod(lambda s: None)
        return clock, FakeTime

    def test_unchanged_export_does_not_touch_the_file(self):
        from unittest.mock import patch
        from inkdock import calendar_src
        clock, FakeTime = self._clock()
        data = {"events": [{"title": "A", "start": 1.8e9, "end": 1.8e9 + 3600, "all_day": False}], "reminders": [], "access": {"events": True, "reminders": True}}
        cfg = {"location": {"timezone": "UTC"}}
        with tempfile.TemporaryDirectory() as d, patch.object(calendar_src, "CACHE", Path(d) / "cache"), patch.object(calendar_src, "time", FakeTime), \
                patch.object(calendar_src, "_fetch_eventkit_raw", lambda a, b: json.loads(json.dumps(data))):
            out = Path(d) / "calendar.json"
            self.assertEqual(calendar_src.export_snapshot_status(cfg, out), (1, True))
            os.utime(out, ns=(10**18, 10**18))
            before = out.stat().st_mtime_ns
            clock["t"] += 300
            self.assertEqual(calendar_src.export_snapshot_status(cfg, out), (1, False))
            self.assertEqual(out.stat().st_mtime_ns, before)                      # not rewritten, so no iCloud upload
            data["events"][0]["title"] = "B"
            clock["t"] += 300
            self.assertEqual(calendar_src.export_snapshot_status(cfg, out), (1, True))
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["events"][0]["title"], "B")
            clock["t"] += 300
            self.assertFalse(calendar_src.export_snapshot_status(cfg, out)[1])
            clock["t"] += 3601                                                    # unchanged but an hour old: re-stamped
            self.assertTrue(calendar_src.export_snapshot_status(cfg, out)[1])
            data["access"] = {"events": True, "reminders": False}                 # a lost permission is a change too
            clock["t"] += 300
            self.assertTrue(calendar_src.export_snapshot_status(cfg, out)[1])
            out.write_text("{not json", encoding="utf-8")                         # a damaged file is replaced
            self.assertTrue(calendar_src.export_snapshot_status(cfg, out)[1])

    def test_the_exporter_logs_only_when_it_wrote(self):
        import contextlib
        import io
        from types import SimpleNamespace
        from unittest.mock import patch
        from inkdock import __main__ as cli, calendar_src
        for wrote, expect in ((False, ""), (True, "exported 3 items")):
            buf = io.StringIO()
            with patch.object(cli, "_cfg", lambda a: {}), patch.object(calendar_src, "export_snapshot_status", lambda cfg, out: (3, wrote)), \
                    contextlib.redirect_stdout(buf):
                self.assertEqual(cli.cmd_export_calendar(SimpleNamespace(out="x.json", every=0)), 0)
            self.assertIn(expect, buf.getvalue())
            if not expect:
                self.assertEqual(buf.getvalue(), "")

    def test_live_cache_avoids_the_helper(self):
        from unittest.mock import patch
        from inkdock import calendar_src
        clock, FakeTime = self._clock()
        tz = timezone.utc
        first_day = datetime.now(tz).date() - timedelta(days=8)
        base = datetime.combine(first_day, datetime.min.time(), tz)
        raw = {"events": [{"title": "Cached", "start": (base + timedelta(days=3)).timestamp(), "end": (base + timedelta(days=3, hours=1)).timestamp(),
                           "all_day": False}], "reminders": []}
        cfg = {"location": {"timezone": "UTC"}, "calendar": {"source": "eventkit"}}
        calls = []

        def helper(a, b):
            calls.append((a, b))
            return json.loads(json.dumps(raw))
        with tempfile.TemporaryDirectory() as d, patch.object(calendar_src, "CACHE", Path(d) / "cache"), patch.object(calendar_src, "time", FakeTime), \
                patch.object(calendar_src, "_fetch_eventkit_raw", helper):
            self.assertEqual([e.title for e in calendar_src.fetch(cfg, first_day, 70).events], ["Cached"])
            self.assertEqual(len(calls), 1)                                       # nothing cached yet: the helper ran
            calendar_src.export_snapshot_status(cfg, Path(d) / "calendar.json")   # the exporter's own reading (call 2) fills the cache
            self.assertEqual(len(calls), 2)
            clock["t"] += 100
            self.assertEqual([e.title for e in calendar_src.fetch(cfg, first_day, 70).events], ["Cached"])
            self.assertEqual(len(calls), 2)                                       # served from the live cache
            calendar_src.fetch(cfg, first_day + timedelta(days=30), 70)
            self.assertEqual(len(calls), 3)                                       # a window the cache does not cover still asks the helper
            clock["t"] += 400                                                     # older than 330 s
            calendar_src.fetch(cfg, first_day, 70)
            self.assertEqual(len(calls), 4)


class BatteryMode(unittest.TestCase):
    """R15: a Mac on its battery slows prerendering, Auto checks, track refreshes and the calendar exporter."""

    @staticmethod
    def _sensor(plugged):
        from collections import namedtuple
        Batt = namedtuple("Batt", "percent secsleft power_plugged")
        return (lambda: None) if plugged is None else (lambda: Batt(50, 3600, plugged))

    def _real(self, plugged, platform="darwin"):
        from unittest.mock import patch
        stack = [patch.object(mac_collect, "on_battery", REAL_ON_BATTERY), patch.object(mac_collect, "_cache", {}),
                 patch.object(mac_collect.sys, "platform", platform), patch.object(mac_collect.psutil, "sensors_battery", self._sensor(plugged))]
        return stack

    def test_the_sensor_decides_and_only_on_a_mac(self):
        from contextlib import ExitStack
        for plugged, platform, want in ((False, "darwin", True), (True, "darwin", False), (None, "darwin", False), (False, "win32", False), (False, "linux", False)):
            with ExitStack() as st:
                for p in self._real(plugged, platform):
                    st.enter_context(p)
                self.assertIs(mac_collect.on_battery(), want, (plugged, platform))

    def test_on_battery_slows_the_expensive_cadences(self):
        from unittest.mock import patch
        from inkdock import hub
        helper = AutoSameBytes()
        results = {}
        for label, battery in (("ac", False), ("battery", True)):
            h = helper._hub()
            (p1, p2), clock = helper._patched()
            with p1, p2, patch.object(mac_collect, "on_battery", lambda b=battery: b):
                results[label, "auto"] = h.frame_response("auto", True)[1]
                h.media = helper._track("Song", True)
                results[label, "playing"] = h.frame_response("weather", True)[1]
                h.prerender_on = True
                started = []
                with patch.object(hub.threading, "Thread", lambda **k: type("T", (), {"start": lambda self: started.append(1), "is_alive": lambda self: False})()):
                    h._note_demand(True, False)
                results[label, "prerender"] = bool(started)
        self.assertEqual((results["ac", "auto"], results["battery", "auto"]), (hub.AUTO_POLL, hub.BATTERY_AUTO_POLL))
        self.assertEqual((results["ac", "playing"], results["battery", "playing"]), (3, hub.BATTERY_MEDIA_REFRESH))
        self.assertEqual((results["ac", "prerender"], results["battery", "prerender"]), (True, False))
        self.assertEqual((hub.BATTERY_AUTO_POLL, hub.BATTERY_MEDIA_REFRESH), (60, 15))

    def test_a_longer_configured_poll_is_not_shortened_on_battery(self):
        from unittest.mock import patch
        from inkdock import hub
        helper = AutoSameBytes()
        h = helper._hub({"now": "calendar"})                      # a view slower than 120 s (weather itself repaints every 60 s)
        h.cfg.setdefault("smart", {})["auto_poll_seconds"] = 120
        (p1, p2), clock = helper._patched()
        with p1, p2, patch.object(mac_collect, "on_battery", lambda: True):
            self.assertEqual(h.frame_response("auto", True)[1], 120)

    def test_the_exporter_sleeps_longer_on_battery_and_the_live_cache_stretches_with_it(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from inkdock import __main__ as cli, calendar_src

        class Stop(Exception):
            pass
        slept = []

        def fake_sleep(sec):
            slept.append(sec)
            raise Stop
        for battery, want in ((False, 300), (True, 900)):
            with patch.object(cli, "_cfg", lambda a: {}), patch.object(calendar_src, "export_snapshot_status", lambda cfg, out: (1, False)), \
                    patch.object(cli.time, "sleep", fake_sleep), patch.object(mac_collect, "on_battery", lambda b=battery: b):
                with self.assertRaises(Stop):
                    cli.cmd_export_calendar(SimpleNamespace(out="x.json", every=300))
            self.assertEqual(slept[-1], want)
        clock = {"t": 2_000_000_000.0}

        class FakeTime:
            time = staticmethod(lambda: clock["t"])
            sleep = staticmethod(lambda s: None)
        tz = timezone.utc
        first_day = datetime.now(tz).date() - timedelta(days=8)
        calls = []
        cfg = {"location": {"timezone": "UTC"}, "calendar": {"source": "eventkit"}}
        for battery, want_calls in ((False, 1), (True, 0)):
            calls.clear()
            clock["t"] = 2_000_000_000.0
            with tempfile.TemporaryDirectory() as d, patch.object(calendar_src, "CACHE", Path(d) / "cache"), patch.object(calendar_src, "time", FakeTime), \
                    patch.object(calendar_src, "_fetch_eventkit_raw", lambda a, b: (calls.append(1), {"events": [], "reminders": []})[1]):
                calendar_src.export_snapshot_status(cfg, Path(d) / "calendar.json")
                calls.clear()
                clock["t"] += 600                                                      # past the charger's 330 s, inside the battery's 960 s
                with patch.object(mac_collect, "on_battery", lambda b=battery: b):
                    calendar_src.fetch(cfg, first_day, 70)
            self.assertEqual(len(calls), want_calls, battery)


class MacStats(unittest.TestCase):
    """R09: slow readings are cached, so samples inside a minute spawn nothing for them."""

    def test_two_samples_within_a_minute_spawn_at_most_the_live_readers(self):
        from collections import namedtuple
        from unittest.mock import patch
        from inkdock import mac_sensors
        clock = {"t": 1000.0}

        class FakeTime:
            monotonic = staticmethod(lambda: clock["t"])
            time = staticmethod(lambda: 1_800_000_000.0)
            sleep = staticmethod(lambda s: None)

        calls = []

        def fake_run(*cmd):
            calls.append(cmd)
            if cmd[0] == "pmset" and "batt" in cmd:
                return "Now drawing from 'Battery Power'\n -InternalBattery-0 80%; discharging; 3:00 remaining"
            if cmd[0] == "pmset":
                return "No thermal warning level has been recorded\nNo performance warning level has been recorded"
            if cmd[0] == "ioreg":
                return '"CycleCount" = 100\n"AppleRawMaxCapacity" = 5000\n"DesignCapacity" = 6000\n"SystemLoad" = 9000'
            if cmd[0] == "sysctl" and "machdep.cpu.brand_string" in cmd:
                return "Test Chip\n"
            if cmd[0] == "sysctl":
                return "1\n"
            return ""

        Batt = namedtuple("Batt", "percent secsleft power_plugged")
        with patch.object(mac_collect, "time", FakeTime), patch.object(mac_collect, "_run", fake_run), \
                patch.object(mac_collect, "_cache", {}), patch.object(mac_collect, "_top_cache", None), \
                patch.object(mac_collect, "_cpu_t", 1000.0), \
                patch.object(mac_collect.psutil, "sensors_battery", lambda: Batt(80, 10800, False)), \
                patch.object(mac_sensors, "gpu_util", lambda: None), patch.object(mac_sensors, "temperatures", lambda: {}), \
                patch.object(mac_sensors, "fans", lambda: []):
            first = mac_collect.sample()
            self.assertEqual(first.chip, "Test Chip")
            self.assertEqual(first.batt_cycles, 100)
            self.assertEqual(first.system_w, 9.0)
            self.assertEqual(sum(1 for c in calls if c[0] == "ioreg"), 1, "one battery ioreg shared by battery and power")
            calls.clear()
            clock["t"] += 10                      # still inside the 60 s window (and top's 15 s one)
            mac_collect.sample()
            self.assertEqual(calls, [])
            clock["t"] += 100                     # past the window: each slow reader runs again, the chip never does
            mac_collect.sample()
            self.assertEqual(sum(1 for c in calls if c[0] == "ioreg"), 1)
            self.assertFalse(any("machdep.cpu.brand_string" in c for c in calls))


class PanelLogic(unittest.TestCase):
    """Overflow, space sharing, Day lanes and the cover-art cache."""

    def _ev(self, h0, h1, title="e", all_day=False):
        from datetime import timedelta
        from inkdock.calendar_src import Event
        tz = timezone.utc
        base = datetime(2026, 11, 2, 0, 0, tzinfo=tz)
        return Event(title, base + timedelta(hours=h0), base + timedelta(hours=h1), all_day)

    def test_overflow_drops_finished_events_first(self):
        from inkdock import modes_calendar
        now = datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)
        evs = [self._ev(8, 9, "a"), self._ev(10, 11, "b"), self._ev(16, 17, "c"), self._ev(18, 19, "d"), self._ev(20, 21, "e")]
        shown = modes_calendar._pick(evs, 4, now, True)       # 3 rows + '+N more'
        self.assertEqual([e.title for e in shown], ["c", "d", "e"])
        self.assertEqual([e.title for e in modes_calendar._pick(evs, 5, now, True)], list("abcde"))
        self.assertEqual([e.title for e in modes_calendar._pick(evs, 3, now, False)], ["a", "b"])   # other days keep order

    def test_overflow_keeps_most_recent_finished_when_room_is_left(self):
        from inkdock import modes_calendar
        now = datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)
        evs = [self._ev(8, 9, "a"), self._ev(10, 11, "b"), self._ev(12, 13, "c"), self._ev(16, 17, "d"), self._ev(18, 19, "e")]
        self.assertEqual([e.title for e in modes_calendar._pick(evs, 4, now, True)], ["c", "d", "e"])

    def test_share_never_exceeds_need_and_uses_all_spare_space(self):
        from inkdock import modes_calendar
        self.assertEqual(modes_calendar._share([100, 100, 100], 600), [100, 100, 100])
        out = modes_calendar._share([94, 700, 200], 700)
        self.assertEqual(out[0], 94)
        self.assertEqual(sum(out), 700)
        self.assertTrue(all(o <= n for o, n in zip(out, [94, 700, 200])))
        self.assertEqual(modes_calendar._share([0, 50], 40), [0, 40])

    def test_short_back_to_back_events_get_separate_lanes_when_drawn_tall(self):
        from inkdock import modes_calendar
        a, b = self._ev(9, 9.25, "a"), self._ev(9.25, 9.5, "b")
        self.assertEqual({ln for _e, ln, _n in modes_calendar._lanes([a, b])}, {0})            # real times never overlap
        self.assertEqual({ln for _e, ln, _n in modes_calendar._lanes([a, b], 38)}, {0, 1})     # but 38 px boxes would

    def test_cover_dither_is_cached_and_tolerates_bad_data(self):
        buf = BytesIO()
        Image.linear_gradient("L").resize((64, 64)).save(buf, format="PNG")
        raw = buf.getvalue()
        modes_media._DITHER_CACHE.clear()
        first = modes_media.dither_cover(raw, (40, 40))
        self.assertIsNotNone(first)
        self.assertTrue(set(first.tobytes()) <= {i * 17 for i in range(16)})
        self.assertIs(modes_media.dither_cover(raw, (40, 40)), first)
        self.assertIsNone(modes_media.dither_cover(b"not an image", (40, 40)))
        self.assertIsNone(modes_media.dither_cover(None, (40, 40)))

    def test_every_mode_renders_in_both_orientations_with_and_without_media(self):
        from inkdock import canvas, modes_calendar, modes_weather
        from zoneinfo import ZoneInfo
        now = datetime(2026, 11, 2, 18, 0, tzinfo=ZoneInfo("UTC"))
        cfg = {"units": {}, "location": {"name": "X", "timezone": "UTC"}, "calendar": {}}
        for land in (True, False):
            for media in (None, mock.playback()):
                ctx = Ctx(cfg, now, land, weather=mock.weather(now.date()), cal=mock.calendar(now.date(), "UTC"), media=media)
                for fn in (modes_weather.weather, modes_calendar.agenda, modes_calendar.week, modes_calendar.day):
                    self.assertEqual(Image.open(BytesIO(canvas.finish(fn(ctx)))).size, (1072, 1448), fn.__name__)


class BusView(unittest.TestCase):
    CFG = {"units": {}, "location": {"name": "X", "timezone": "UTC"}, "calendar": {},
           "bus": {"stops": ["s1", "s2"], "routes": ["R1", "R2", "R3", "R4"]}}

    def _ctx(self, land=True, data=None, pick=None, cfg=None):
        now = datetime(2026, 11, 2, 18, 0, tzinfo=timezone.utc)
        return Ctx(cfg or self.CFG, now, land, weather=mock.weather(now.date()), bus=mock.bus() if data is None else data, bus_pick=pick)

    def test_polyline_decoding_matches_the_documented_example(self):
        from inkdock.bus import decode_polyline
        pts = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@")
        self.assertEqual([(round(a * 1000), round(b * 1000)) for a, b in pts], [(38500, -120200), (40700, -120950), (43252, -126453)])

    def test_predictions_keep_the_first_per_bus_and_stop_and_label_due(self):
        from inkdock.bus import parse_vehicles
        veh = {"vehicles": [{"id": "1", "routeCode": "R1", "latitude": 1, "longitude": 2, "heading": 90, "speed": 5,
                             "destination": "X", "patternId": "7",
                             "predictions": [{"stopId": "9", "timeToArrivalInSeconds": 60, "predictionCountdown": "DUE", "routeCode": "R1",
                                              "destination": "Y"},
                                             {"stopId": "9", "timeToArrivalInSeconds": 900, "predictionCountdown": "15", "routeCode": "R1",
                                              "destination": "Y"}]}]}
        vs, arr = parse_vehicles("R1", veh)
        self.assertEqual(len(vs), 1)
        self.assertEqual([(a.countdown, a.pattern) for a in arr["9"]], [("DUE", "7")])
        self.assertEqual(arr["9"][0].label(), ("DUE", ""))
        slow = arr["9"][0].__class__("R1", "Y", 600, "10")
        self.assertEqual(slow.label(0), ("10", "min"))
        self.assertEqual(slow.label(300), ("5", "min"))   # an old snapshot counts down by itself
        self.assertEqual(slow.label(900), ("DUE", ""))

    def test_nearby_stops_are_one_unit_and_far_ones_are_not(self):
        from inkdock.bus import Route, Stop, clusters
        a, b, c = Stop("1", "Hall (Eastbound)", 40.0, -40.0), Stop("2", "Hall (Westbound)", 40.0004, -40.0), Stop("3", "Far", 40.01, -40.0)
        cl = clusters({"R": Route("R", [a, b, c])}, ["R"])
        self.assertEqual(sorted(len(x.stops) for x in cl), [1, 2])
        pair = next(x for x in cl if len(x.stops) == 2)
        self.assertEqual((pair.key, pair.name), ("1+2", "Hall"))

    def test_direction_of_travel_follows_the_pattern_the_bus_runs(self):
        from inkdock.bus import Route, bearing_at, compass
        east = [(40.0, -40.0), (40.0, -39.99)]
        west = [(40.0001, -39.99), (40.0001, -40.0)]
        r = Route("R", [], [east, west], ["e", "w"])
        self.assertAlmostEqual(bearing_at(r, "e", 40 + 1e-5, -40 + 5e-3), 90, delta=1)
        self.assertAlmostEqual(bearing_at(r, "w", 40 + 9e-5, -40 + 5e-3), 270, delta=1)
        self.assertIsNone(bearing_at(r, "e", 40.01, -39.995))
        self.assertEqual((compass(0), compass(90), compass(225), compass(359)), ("north", "east", "southwest", "north"))

    def test_stop_headings_use_the_name_then_the_nearest_pattern_and_merge_similar_routes(self):
        from inkdock.bus import BusData, Route, Stop, stop_headings
        st_named = Stop("1", "Hall (Westbound)", 40 + 1e-5, -40 + 5e-3)
        st_plain = Stop("2", "Lab", 40 + 1e-5, -40 + 6e-3)
        east = [(40.0, -40.0), (40.0, -39.99)]
        west = [(40 + 1.5e-4, -39.99), (40 + 1.5e-4, -40.0)]        # the other direction, ~17 m north
        r1 = Route("A", [st_named, st_plain], [east, west], ["e", "w"])
        r2 = Route("B", [st_plain], [[(40.0, -40.0), (40 + 1e-4, -39.99)]], ["x"])   # roughly east too
        data = BusData({"A": r1, "B": r2}, [], {}, time.time())
        h = stop_headings(data, ["A", "B"])
        self.assertEqual(h["1"], [270.0])                       # the name says westbound
        self.assertEqual(len(h["2"]), 1)                         # routes A and B both run east: one arrow
        self.assertAlmostEqual(h["2"][0], 90, delta=10)
        self.assertIs(stop_headings(data, ["A", "B"]), h)        # cached on the snapshot

    def test_bus_api_is_asked_hourly_in_the_quiet_hours_and_often_otherwise(self):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "pc": {"enabled": False},
                     "bus": {"stops": ["1"], "routes": ["R1"], "api": "https://transit.example.com/v"}})
        started = []
        h._fetch_bus = lambda: started.append(1)
        stamp = {"t": datetime(2026, 11, 2, 2, 30, tzinfo=timezone.utc)}
        h._now = lambda: stamp["t"]
        self.assertEqual(h._ttl("bus"), 3600)
        h._last["bus"] = time.monotonic() - 600             # asked 10 minutes ago
        h._ensure("bus", 0.0)
        self.assertEqual(started, [])                       # 02:30: not again within the hour
        h._last["bus"] = time.monotonic() - 3700
        h._ensure("bus", 1.0)
        self.assertEqual(len(started), 1)                   # but once the hour is up
        stamp["t"] = datetime(2026, 11, 2, 5, 0, tzinfo=timezone.utc)
        self.assertEqual(h._ttl("bus"), hub.SOURCE_TTL["bus"])
        h._busy.clear()
        h._last["bus"] = time.monotonic() - 60
        h._ensure("bus", 1.0)
        self.assertEqual(len(started), 2)                   # 05:00: back to the normal pace at once
        stamp["t"] = datetime(2026, 11, 2, 23, 59, tzinfo=timezone.utc)
        self.assertEqual(h._ttl("bus"), hub.SOURCE_TTL["bus"])

    def test_quiet_hours_say_updates_are_paused_instead_of_showing_old_buses(self):
        from inkdock import modes_bus
        night = datetime(2026, 11, 2, 2, 30, tzinfo=timezone.utc)
        base = {**self.CFG, "bus": {**self.CFG["bus"], "backdrop": False}}
        data = mock.bus()
        data.fetched_at = time.time() - 1800                 # last asked half an hour ago
        ctx = Ctx(base, night, True, weather=mock.weather(night.date()), bus=data)
        self.assertEqual(modes_bus._quiet_until(ctx), "5 AM")
        self.assertIsNone(modes_bus._quiet_until(Ctx(base, datetime(2026, 11, 2, 5, 0, tzinfo=timezone.utc), True)))
        self.assertEqual(modes_bus._quiet_until(Ctx({**base, "units": {"time_format": "24h"}}, night, True)), "05:00")
        for land in (True, False):
            modes_bus.bus(Ctx(base, night, land, weather=mock.weather(night.date()), bus=data))   # renders without error

    def test_loops_and_turnarounds_get_no_arrow_but_two_way_stops_do(self):
        from inkdock.bus import BusData, Route, Stop, stop_headings
        east, north = [(40.0, -40.0), (40.0, -39.99)], [(40.0, -39.995), (40.01, -39.995)]
        hub = Stop("h", "Central Hub", 40.0, -39.995)                      # two patterns pass exactly through it, 90 degrees apart
        loop = Stop("l", "Parking Loop", 40.0, -39.993)                    # a loop by name
        both = Stop("b", "Two-way Hall", 40.0, -39.992)                    # opposite directions on one line: still an ordinary stop
        west = [(40.0, -39.99), (40.0, -40.0)]
        data = BusData({"R": Route("R", [hub, loop], [east, north], ["e", "n"]), "T": Route("T", [both], [east, west], ["e", "w"])},
                       [], {}, time.time())
        h = stop_headings(data, ["R", "T"])
        self.assertEqual((h["h"], h["l"]), ([], []))
        self.assertEqual(len(h["b"]), 1)

    def test_every_visible_stop_unit_has_a_tap_zone_and_empty_map_has_none(self):
        from inkdock import modes_bus
        for land in (True, False):
            ctx = self._ctx(land)
            data = ctx.bus
            zones = modes_bus.stop_zones(ctx, data)
            self.assertGreaterEqual(len(zones), 3)
            W, H = ctx.size
            for c, x, y in zones:
                hit = modes_bus.hit_cluster(ctx, data, x * 1000 / W, y * 1000 / H)
                self.assertEqual(hit.key, c.key, (land, c.name))
            x0, y0, x1, y1 = modes_bus.map_zone(ctx, data)
            self.assertLess(x0, x1)
            self.assertIsNone(modes_bus.hit_cluster(ctx, data, 5, 5))   # the screen corner is not on the map

    def test_both_orientations_render_with_a_tapped_stop_no_service_and_stale_data(self):
        from inkdock import modes_bus
        from inkdock.bus import BusData
        ctxs = [self._ctx(land) for land in (True, False)]
        for ctx in ctxs:
            self.assertEqual(modes_bus.bus(ctx).size, ctx.size)
            for c, _, _ in modes_bus.stop_zones(ctx, ctx.bus):
                modes_bus.bus(self._ctx(ctx.landscape, pick=c.key))      # every unit's popup draws
            idle = BusData(ctx.bus.routes, [], {}, ctx.bus.fetched_at, synthetic=True)
            modes_bus.bus(self._ctx(ctx.landscape, idle))                # night: no service
            old = BusData(ctx.bus.routes, ctx.bus.vehicles, ctx.bus.arrivals, time.time() - 600, error="bus data unavailable", synthetic=True)
            modes_bus.bus(self._ctx(ctx.landscape, old))                 # long outage
            modes_bus.bus(Ctx(self.CFG, ctx.now, ctx.landscape, bus=None))   # nothing fetched yet
            modes_bus.bus(Ctx({**self.CFG, "bus": {}}, ctx.now, ctx.landscape))   # not configured

    def test_a_route_whose_first_geometry_failed_is_retried_within_minutes(self):
        from inkdock import bus as b
        calls = []

        def fake(url):
            calls.append(url)
            if url.endswith("/routes/R2") and not up["r2"]:
                raise OSError("timeout")
            return {"vehicles": []} if url.endswith("/vehicles") else {"stops": [], "patterns": []}
        up = {"r2": False}
        real = b._get
        try:
            b._get = fake
            c = b.BusClient(["R1", "R2"], ["s"], "https://api.invalid")
            c.refresh()
            self.assertEqual(sorted(c.geometry), ["R1"])
            calls.clear()
            c.refresh()
            self.assertFalse([u for u in calls if u.endswith("/routes/R2")])      # not hammered on every poll
            c.geometry_at -= 301                                                  # five minutes later it is asked for again ...
            up["r2"] = True
            c.refresh()
            self.assertEqual(sorted(c.geometry), ["R1", "R2"])
            c.geometry_at -= 301
            calls.clear()
            c.refresh()
            self.assertFalse([u for u in calls if u.endswith("/routes/R2")])      # ... and once everything loaded, the 12 hours apply
        finally:
            b._get = real

    def test_a_partly_failed_poll_keeps_that_routes_recent_arrivals(self):
        from inkdock import bus as b
        veh = lambda code: {"vehicles": [{"id": code, "routeCode": code, "latitude": 1, "longitude": 2, "heading": 0, "speed": 0,
                                          "destination": "D", "patternId": "p",
                                          "predictions": [{"stopId": "9", "timeToArrivalInSeconds": 400, "predictionCountdown": "7", "routeCode": code}]}]}
        down = set()

        def fake(url):
            code = url.split("/routes/")[1].split("/")[0]
            if url.endswith("/vehicles"):
                if code in down:
                    raise OSError("down")
                return veh(code)
            return {"stops": [], "patterns": []}
        real = b._get
        try:
            b._get = fake
            c = b.BusClient(["R1", "R2"], ["9"], "https://api.invalid")
            first = c.refresh()
            self.assertEqual(sorted(v.route for v in first.vehicles), ["R1", "R2"])
            down.add("R2")
            snap = c.refresh()
            self.assertEqual(snap.failed, ["R2"])                                  # the footer still says so
            self.assertEqual(sorted(v.route for v in snap.vehicles), ["R1", "R2"])
            r2 = [a for a in snap.arrivals["9"] if a.route == "R2"]
            self.assertEqual(len(r2), 1)
            self.assertLessEqual(r2[0].seconds, 400)
            self.assertEqual(r2[0].countdown, "")                                  # the API's own label is no longer current
            c.data.fetched_at -= b.STALE_AFTER + 5                                 # an old snapshot is not carried forward
            old = c.refresh()
            self.assertEqual(sorted(v.route for v in old.vehicles), ["R1"])
        finally:
            b._get = real

    def test_a_failed_poll_keeps_the_last_snapshot_and_marks_it(self):
        from inkdock import bus as b
        client = b.BusClient(["R1"], ["s"])
        client.geometry = {"R1": b.Route("R1")}
        client.geometry_at = time.time()
        veh = {"vehicles": [{"id": "1", "routeCode": "R1", "latitude": 1, "longitude": 2, "heading": 0, "speed": 0, "destination": "D"}]}
        real = b._get
        try:
            b._get = lambda url: veh
            self.assertEqual(len(client.refresh().vehicles), 1)
            def boom(url):
                raise OSError("down")
            b._get = boom
            snap = client.refresh()
            self.assertEqual((len(snap.vehicles), snap.error), (1, "bus data unavailable"))
            self.assertGreater(snap.fetched_at, 0)
        finally:
            b._get = real

    def test_hub_tap_selects_toggles_and_expires_and_the_frame_changes(self):
        from inkdock import hub, modes_bus
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True)
        plain, _, mode = h.frame_response("bus", True)
        self.assertEqual(mode, "bus")
        ctx = self._ctx(True, h._bus_snapshot(), cfg=h.cfg)
        c, x, y = modes_bus.stop_zones(ctx, ctx.bus)[0]
        tap = (round(x * 1000 / 1448), round(y * 1000 / 1072))
        picked, refresh, _ = h.frame_response("bus", True, tap=tap)
        self.assertNotEqual(picked, plain)
        self.assertEqual(h._current_pick(), c.key)
        self.assertLessEqual(refresh, hub.BUS_PICK_REFRESH)
        self.assertEqual(h.frame_response("bus", True)[0], picked)            # it stays up for later polls
        h.frame_response("bus", True, tap=tap)                                # the same stop again closes it
        self.assertIsNone(h._current_pick())
        h.frame_response("bus", True, tap=tap)
        h._bus_pick = (c.key, time.monotonic() - 1)                           # expiry
        self.assertIsNone(h._current_pick())
        h.frame_response("bus", True, tap=tap)
        h.frame_response("bus", True, tap=(5, 5))                             # empty map closes it too
        self.assertIsNone(h._current_pick())
        self.assertRegex(h.hotspot("bus", True), r"^\d+,\d+,\d+,\d+$")
        self.assertIsNone(h.hotspot("weather", True))

    def test_tap_result_distinguishes_hit_close_and_miss(self):
        import http.client
        from inkdock import hub, modes_bus, server as srv
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True)
        ctx = self._ctx(True, h._bus_snapshot(), cfg=h.cfg)
        c, x, y = modes_bus.stop_zones(ctx, ctx.bus)[0]
        tap = (round(x * 1000 / 1448), round(y * 1000 / 1072))
        results = []
        for t in (tap, (5, 5), tap, tap, (5, 5)):
            h.frame_response("bus", True, tap=t)
            results.append(h.tap_result.value)
        self.assertEqual(results, ["hit", "close", "hit", "close", "miss"])
        h.frame_response("bus", True)
        self.assertIsNone(h.tap_result.value)
        httpd = srv.serve(h, "tok", "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def answer(q):
                cn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=20)
                cn.request("GET", "/frame.png?" + q, headers={"Authorization": "Bearer tok"})
                r = cn.getresponse()
                r.read()
                return r.getheader("X-InkDock-Tap-Result")
            self.assertEqual(answer("mode=bus&o=landscape&tx=5&ty=5"), "miss")
            self.assertEqual(answer(f"mode=bus&o=landscape&tx={tap[0]}&ty={tap[1]}"), "hit")
            self.assertIsNone(answer("mode=bus&o=landscape"))
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_a_picked_stop_unit_looks_different_from_the_default_panels(self):
        from inkdock import modes_bus
        ctx = self._ctx(True)
        c = next(c for c, _, _ in modes_bus.stop_zones(ctx, ctx.bus) if len(c.stops) >= 1)
        plain = modes_bus.bus(ctx)
        picked = modes_bus.bus(self._ctx(True, pick=c.key))
        x0, y0, x1, y1 = modes_bus._layout(ctx, 2)["arr"][0]
        dark = lambda im: sum(1 for p in im.crop((x0, y0, x1, y0 + 84)).getdata() if p < 40)
        self.assertGreater(dark(picked), 5 * dark(plain))   # a black header band, not a letter tag

    def test_server_validates_taps_and_announces_the_map_zone(self):
        import http.client
        from inkdock import hub, server as srv
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True)
        httpd = srv.serve(h, "tok", "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def get(q):
                c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=20)
                c.request("GET", "/frame.png?" + q, headers={"Authorization": "Bearer tok"})
                r = c.getresponse()
                r.read()
                return r.status, r.getheader("X-InkDock-Hotspot")
            status, spot = get("mode=bus&o=landscape")
            self.assertEqual(status, 200)
            self.assertRegex(spot, r"^\d+,\d+,\d+,\d+$")
            self.assertEqual(get("mode=bus&o=landscape&tx=500&ty=300")[0], 200)
            self.assertEqual(get("mode=bus&o=landscape&tx=500")[0], 404)
            self.assertEqual(get("mode=bus&o=landscape&tx=abc&ty=1")[0], 404)
            self.assertEqual(get("mode=bus&o=landscape&tx=1001&ty=1")[0], 404)
            self.assertIsNone(get("mode=weather&o=landscape")[1])
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_auto_idle_rotation_skips_bus_without_configuration(self):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "smart": {"idle_modes": ["bus"], "show_now_playing": False}, "pc": {"enabled": False}})
        h._ensure = lambda name, wait_first: None
        self.assertNotEqual(h._auto_mode(), "bus")
        cfg = {"location": {"timezone": "UTC"}, "smart": {"idle_modes": ["bus"], "show_now_playing": False}, "pc": {"enabled": False},
               "bus": {"stops": ["1"], "routes": ["R1"], "api": "https://transit.example.com/v"}}
        h2 = hub.Hub(cfg)
        h2._ensure = lambda name, wait_first: None
        h2._now = lambda: datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(h2._auto_mode(), "bus")

    def test_bundle_lists_bus_in_the_default_tap_cycle(self):
        self.assertIn("bus", bundle.VALID_MODES)


class Prerender(unittest.TestCase):
    CFG = {"location": {"timezone": "UTC"}, "pc": {"enabled": False}, "units": {},
           "bus": {"stops": ["s1", "s2"], "routes": ["R1", "R2", "R3", "R4"], "api": "https://transit.example.com/v", "backdrop": False}}

    def _hub(self):
        from inkdock import hub
        h = hub.Hub(self.CFG)
        h.prerender_on = False   # drive it by hand: no background thread in tests
        calls = []
        h._ensure = lambda name, wait, due_wait=0.0: calls.append(name)
        return h, calls

    def test_nothing_is_rendered_before_its_data_exists_and_no_fetch_is_started(self):
        h, calls = self._hub()
        self.assertEqual(h._prerender_once(True, False), 0)
        self.assertEqual(calls, [])

    def test_cached_data_is_enough_and_a_second_pass_is_a_noop_until_the_frame_ages(self):
        from inkdock import hub
        h, calls = self._hub()
        now = datetime.now(timezone.utc)
        h.weather, h.cal, h.bus_data = mock.weather(now.date()), mock.calendar(now.date(), "UTC"), mock.bus()
        h.assign_data = mock.assignments(now, "UTC")
        h.bus_data.synthetic = True
        self.assertEqual(hub.PRERENDER_MODES, ("weather", "bus", "calendar"))    # the views the carousel visits, nothing else
        n = h._prerender_once(True, False)
        self.assertEqual(n, len(hub.PRERENDER_MODES))
        self.assertEqual(calls, [])                      # passive: it started no fetch of its own
        self.assertEqual(h._prerender_once(True, False), 0)
        for key in ("weather", "bus", f"calendar|{h.cal_view}"):
            self.assertIn((key, True, False), h.cache)
        key = ("bus", True, False)
        h.cache[key] = (time.monotonic() - hub.PRERENDER_EVERY["bus"] - 1, h.cache[key][1])
        before = h.cache[key][1]
        self.assertEqual(h._prerender_once(True, False), 0)   # aged, but nothing it is drawn from changed: kept, not redrawn (R13)
        self.assertEqual(h.cache[key][1], before)
        self.assertLess(time.monotonic() - h.cache[key][0], hub.PRERENDER_EVERY["bus"])   # ... and stamped fresh again
        h.cache[key] = (time.monotonic() - hub.PRERENDER_EVERY["bus"] - 1, h.cache[key][1])
        h._gen["bus"] += 1                                    # a new bus round arrived
        self.assertEqual(h._prerender_once(True, False), 1)   # only the aged view is redone

    def test_a_request_is_served_from_the_prerendered_frame_and_keeps_the_sources_polling(self):
        h, calls = self._hub()
        now = datetime.now(timezone.utc)
        h.weather, h.cal, h.bus_data = mock.weather(now.date()), mock.calendar(now.date(), "UTC"), mock.bus()
        h.bus_data.synthetic = True
        h._prerender_once(True, False)
        pre = h.cache[("bus", True, False)][1]
        h._ctx = lambda *a, **k: (_ for _ in ()).throw(AssertionError("rendered again"))
        png, _, mode = h.frame_response("bus", True)
        self.assertEqual((png, mode), (pre, "bus"))
        self.assertIn("bus", calls)                      # the API is still polled (rate-limited by SOURCE_TTL) while it is watched

    def test_the_calendar_tab_is_prerendered_under_its_own_key(self):
        from inkdock import hub
        h, _ = self._hub()
        now = datetime.now(timezone.utc)
        h.weather, h.cal = mock.weather(now.date()), mock.calendar(now.date(), "UTC")
        h.assign_data = mock.assignments(now, "UTC")
        h.cal_view = "week"
        h._prerender_once(True, False)
        pre = h.cache[("calendar|week", True, False)][1]
        h._ctx = lambda *a, **k: (_ for _ in ()).throw(AssertionError("rendered again"))
        self.assertEqual(h.frame_response("calendar", True)[0], pre)             # a tap onto the tab gets the ready picture
        self.assertEqual(hub.PRERENDER_EVERY["calendar"], 20)

    def test_a_one_shot_push_starts_no_background_rendering(self):
        import inkdock.__main__ as m
        seen = []
        real = m._hub
        m._hub = lambda cfg, mock_, host=None: (seen.append(real(cfg, True, host)) or seen[-1])
        try:
            d = Path(tempfile.mkdtemp())
            (d / "inkdock").mkdir()
            m.cmd_push(argparse.Namespace(config=None, mock=True, dest=str(d / "inkdock" / "inbox")))
        finally:
            m._hub = real
        self.assertFalse(seen[0].prerender_on)
        self.assertIsNone(seen[0]._pre_thread)                       # (other tests' hubs may have threads of their own)

    def test_fresher_bus_data_beats_a_prerendered_frame(self):
        h, _ = self._hub()
        h.bus_data = mock.bus()
        h.bus_data.synthetic = True
        h.weather = mock.weather()
        h._prerender_once(True, False)
        before = h.cache[("bus", True, False)][0]
        h.bus_data = mock.bus()                          # a newer snapshot arrives
        h.bus_data.synthetic = True
        h.frame_response("bus", True)
        self.assertGreater(h.cache[("bus", True, False)][0], before)

    def test_demand_starts_and_expires_the_background_thread(self):
        from inkdock import hub
        h, _ = self._hub()
        from unittest.mock import patch
        h.prerender_on = True
        with patch.object(hub, "PRERENDER_LOOP", 0.05):
            h._note_demand(True, False)
            self.assertTrue(h._pre_thread.is_alive())
            h._demand.clear()
            h._pre_thread.join(timeout=10)
        self.assertFalse(h._pre_thread.is_alive())



FEED_PATH = "/feeds/" + "calendars/user_"   # built at run time so this file itself holds no feed-URL-shaped text


class AssignmentsView(unittest.TestCase):
    CFG = {"units": {}, "location": {"name": "X", "timezone": "UTC"}, "calendar": {}, "assignments": {"feed": "", "feed_file": "secrets/none"}}
    NOW = datetime(2026, 11, 4, 15, 0, tzinfo=timezone.utc)

    @staticmethod
    def ics(*events):
        body = "".join(f"BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTART{dt}\r\nSUMMARY:{summary}\r\nEND:VEVENT\r\n" for uid, dt, summary in events)
        return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n" + body + "END:VCALENDAR\r\n").encode()

    def _parse(self, raw, **opts):
        from inkdock import assignments
        return assignments.parse(raw, {**self.CFG, "assignments": {**self.CFG["assignments"], **opts}}, self.NOW)

    def test_only_assignments_in_the_window_are_kept_soonest_first_without_duplicates(self):
        raw = self.ics(
            ("event-assignment-2", ":20261106T045900Z", "Problem set 3 [MATH 1000 Autumn 2026 (12345)]"),
            ("event-assignment-1", ":20261104T170000Z", "Lab 7 report [PHYS 2000]"),
            ("event-assignment-override-9", ":20261104T170000Z", "Lab 7 report [PHYS 2000]"),   # an override repeats the item
            ("event-calendar-event-5", ":20261105T150000Z", "Lecture [MATH 1000]"),               # a class meeting: not an assignment
            ("event-assignment-3", ":20261104T140000Z", "Quiz 1 [MATH 1000]"),                    # 1 h ago: inside the look-back
            ("event-assignment-4", ":20261104T040000Z", "Old thing [MATH 1000]"),                 # 11 h ago: outside it
            ("event-assignment-5", ":20271104T040000Z", "Far away [MATH 1000]"),                  # beyond days_ahead
            ("event-assignment-6", ";VALUE=DATE:20261105", "Essay [ENGL 1100]"))
        got = self._parse(raw)
        self.assertEqual([a.title for a in got], ["Quiz 1", "Lab 7 report", "Essay", "Problem set 3"])
        self.assertEqual([a.course for a in got], ["MATH 1000", "PHYS 2000", "ENGL 1100", "MATH 1000"])
        self.assertTrue(got[2].all_day)
        self.assertEqual(self._parse(raw, include_events=True)[2].title, "Lecture")
        self.assertNotIn("Lab 7 report", [a.title for a in self._parse(raw, exclude_courses=["phys"])])

    def test_course_labels_and_titles_are_tidied(self):
        from inkdock import assignments as a
        self.assertEqual(a.split_summary("Problem set 3 [MATH 1000 Autumn 2026 (12345)]")[:2], ("Problem set 3", "MATH 1000"))
        self.assertEqual(a.split_summary("Reading [Intro to Biology (BIOL-1113.01)]")[:2], ("Reading", "BIOL 1113"))
        self.assertEqual(a.split_summary("No course here"), ("No course here", "", ""))
        self.assertEqual(a.short_course("A very long course name without a code"), "A very long co")

    def test_the_feed_url_comes_from_the_secrets_file_and_never_reaches_an_error_message(self):
        from inkdock import assignments as a
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "feed"
            f.write_text("# private\n\nwebcal://127.0.0.1:1" + FEED_PATH + "SECRETSECRET.ics\n", encoding="utf-8")
            cfg = {**self.CFG, "assignments": {"feed": "", "feed_file": str(f)}}
            self.assertTrue(a.configured(cfg))
            with self.assertRaises(a.FeedError) as ctx:   # nothing listens on port 1: a refused connection, fast and offline
                a.fetch(cfg, self.NOW)
            self.assertNotIn("SECRET", str(ctx.exception))
            self.assertNotIn("127.0.0.1", str(ctx.exception))
            self.assertIn("SECRET", a.feed_source(cfg))
            for bad in ("http://example.com" + FEED_PATH + "SECRETSECRET.ics", str(Path(td) / "missing" / "SECRETSECRET.ics")):
                with self.assertRaises(a.FeedError) as ctx:
                    a.fetch({**self.CFG, "assignments": {"feed": bad}}, self.NOW)
                self.assertNotIn("SECRET", str(ctx.exception))
            garbage = Path(td) / "garbage.ics"
            garbage.write_text("this is not a calendar", encoding="utf-8")
            with self.assertRaises(a.FeedError) as ctx:
                a.fetch({**self.CFG, "assignments": {"feed": str(garbage)}}, self.NOW)
            self.assertIn("not a calendar", str(ctx.exception))
        self.assertFalse(a.configured(self.CFG))
        self.assertIn("not configured", a.diagnose(self.CFG))

    def test_diagnose_prints_counts_but_no_titles(self):
        from inkdock import assignments as a
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "x.ics"
            f.write_bytes(self.ics(("event-assignment-1", ":20261106T045900Z", "Secret title [MATH 1000]"),
                                   ("event-calendar-event-2", ":20261106T045900Z", "Lecture [MATH 1000]")))
            out = a.diagnose({**self.CFG, "assignments": {"feed": str(f)}})
        self.assertIn("2 calendar entries", out)
        self.assertNotIn("Secret title", out)

    def test_quiet_hours_slow_both_the_fetching_and_the_kindle_repaints(self):
        from inkdock import assignments as a
        z = timezone.utc
        night, edge, day = (datetime(2026, 11, 4, h, m, tzinfo=z) for h, m in ((3, 0), (6, 30), (14, 0)))
        self.assertEqual((a.poll_seconds(self.CFG, night), a.poll_seconds(self.CFG, edge), a.poll_seconds(self.CFG, day)), (3600, 300, 300))
        self.assertEqual(a.poll_seconds(self.CFG, datetime(2026, 11, 4, 2, 59, tzinfo=z)), 300)
        self.assertEqual((a.refresh_seconds(self.CFG, night, 300), a.refresh_seconds(self.CFG, day, 300)), (1800, 300))
        self.assertEqual(a.quiet_end_label(self.CFG, False), "6:30 AM")
        self.assertEqual(a.quiet_end_label(self.CFG, True), "06:30")
        custom = {**self.CFG, "assignments": {"quiet_start": "01:00", "quiet_end": "05:00", "quiet_poll_seconds": 7200}}
        self.assertEqual(a.poll_seconds(custom, datetime(2026, 11, 4, 2, 0, tzinfo=z)), 7200)

    def test_hub_fetches_the_feed_hourly_overnight_and_every_few_minutes_by_day(self):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "pc": {"enabled": False}, "assignments": {"feed": "x"}})
        started = []
        h._fetch_assign = lambda: started.append(1)
        stamp = {"t": datetime(2026, 11, 4, 4, 0, tzinfo=timezone.utc)}
        h._now = lambda: stamp["t"]
        h._last["assign"] = time.monotonic() - 900           # asked 15 minutes ago
        h._ensure("assign", 0.0)
        self.assertEqual(started, [])                         # 04:00: not again within the hour
        h._last["assign"] = time.monotonic() - 3700
        h._ensure("assign", 1.0)
        self.assertEqual(len(started), 1)
        stamp["t"] = datetime(2026, 11, 4, 6, 30, tzinfo=timezone.utc)
        h._busy.clear()
        h._last["assign"] = time.monotonic() - 400
        h._ensure("assign", 1.0)
        self.assertEqual(len(started), 2)                     # 06:30: back to the daytime pace at once
        self.assertEqual(h._refresh_for("assignments"), 300)
        stamp["t"] = datetime(2026, 11, 4, 5, 0, tzinfo=timezone.utc)
        self.assertEqual(h._refresh_for("assignments"), 1800)

    def test_hub_keeps_the_last_good_data_and_a_url_free_error_when_the_feed_fails(self):
        from inkdock import assignments as a, hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "pc": {"enabled": False}, "assignments": {"feed": "https://x.example/SECRETSECRET.ics"}})
        good = a.AssignmentData([a.Assignment("Essay", "ENGL 1100", datetime.now(timezone.utc) + timedelta(days=1))])
        a_fetch = a.fetch
        try:
            a.fetch = lambda cfg, now=None: good
            h._fetch_assign()
            self.assertIs(h.assign_data, good)
            def boom(cfg, now=None):
                raise a.FeedError("Canvas feed unreachable")
            a.fetch = boom
            h._fetch_assign()
        finally:
            a.fetch = a_fetch
        self.assertIs(h.assign_data, good)                    # still shown
        ctx = h._ctx("assignments", False)
        self.assertTrue(any("unreachable" in n and "older data" in n for n in ctx.notes), ctx.notes)
        self.assertTrue(all("SECRET" not in n for n in ctx.notes))

    def test_mock_frames_render_in_both_orientations_with_the_pre_render_and_idle_lists_aware_of_the_view(self):
        from inkdock import hub
        self.assertIn("assignments", hub.MODES)
        self.assertNotIn("assignments", hub.PRERENDER_MODES)       # reached through the calendar tab, which IS pre-rendered
        self.assertIn("assignments", bundle.VALID_MODES)
        h = hub.Hub({"location": {"timezone": "UTC"}, "pc": {"enabled": False}}, use_mock=True)
        h._now = lambda: datetime(2026, 11, 4, 12, 0, tzinfo=timezone.utc)    # midday: the overnight quiet hours (03:00-06:30) repaint rarely, which this is not about
        shots = {}
        for land in (True, False):
            png, refresh = h.frame("assignments", land)
            im = Image.open(BytesIO(png))
            self.assertEqual(im.size, (1072, 1448))
            self.assertEqual(refresh, 300)
            self.assertGreater(sum(1 for v in im.getdata() if v < 40), 3000)   # something was drawn
            shots[land] = png
        self.assertNotEqual(shots[True], shots[False])
        self.assertEqual(smart.choose_mode(game=False, playing=False, show_now_playing=False,
                                           idle_modes=["assignments"]), "assignments")

    def test_auto_leaves_assignments_out_of_the_idle_rotation_until_a_feed_exists(self):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "pc": {"enabled": False}, "calendar": {"source": "none"},
                     "smart": {"idle_modes": ["assignments"], "night_start": "00:00", "night_end": "00:00"},
                     "assignments": {"feed": "", "feed_file": "secrets/none"}})
        self.assertNotIn(h._auto_mode(), ("assignments", "calendar", "agenda"))   # no feed: the view is dropped from the rotation

    def test_a_long_list_flows_into_columns_keeps_headings_with_an_item_and_counts_what_is_hidden(self):
        from inkdock import modes_assign as ma
        items = mock.assignments(self.NOW, "UTC").items
        rows = ma.build_rows(items, self.NOW.date())
        self.assertEqual(rows[0], ("hdr", "TODAY"))
        self.assertEqual(sum(1 for r in rows if r[0] == "item"), len(items))
        placed, hidden = ma.layout(rows, 1, 200, 1300)
        self.assertGreater(hidden, 0)
        self.assertEqual(sum(1 for _, _, r in placed if r[0] == "item") + hidden, len(items))   # every item is drawn or counted
        self.assertNotEqual(placed[-1][2][0], "hdr")          # never a heading at the foot of the list
        placed2, hidden2 = ma.layout(rows, 2, 200, 1300)
        self.assertEqual(hidden2, 0)                          # two columns hold all twelve
        self.assertEqual({c for c, _, _ in placed2}, {0, 1})
        self.assertTrue(all(y + (ma.HDR + ma.ROW if r[0] == "hdr" else ma.ROW) <= 1300 for _, y, r in placed2))
        reserved, hidden3 = ma.layout(rows, 1, 200, 1300, reserve=ma.MORE)
        self.assertGreaterEqual(hidden3, hidden)              # the "+ N more" line costs room

    def test_countdown_and_day_labels(self):
        from inkdock import modes_assign as ma
        n = self.NOW
        self.assertEqual(ma.countdown(n + timedelta(minutes=45), n), "in 45 min")
        self.assertEqual(ma.countdown(n + timedelta(hours=3, minutes=20), n), "in 3 h 20 min")
        self.assertEqual(ma.countdown(n - timedelta(hours=2), n), "2 h ago")
        self.assertEqual(ma.countdown(n + timedelta(days=2), n), "")
        d = n.date()
        self.assertEqual([ma.day_label(d + timedelta(days=i), d) for i in (0, 1, 3)][:2], ["TODAY", "TOMORROW"])
        self.assertTrue(ma.day_label(d + timedelta(days=3), d).startswith("SATURDAY"))
        self.assertEqual(ma.day_label(d + timedelta(days=9), d), "FRI  ·  NOV 13")

    def test_unconfigured_and_empty_states_render(self):
        from inkdock import assignments as a, modes_assign
        for data in (None, a.AssignmentData([])):
            for land in (True, False):
                ctx = Ctx(self.CFG, self.NOW, land, assign=data)
                self.assertEqual(Image.open(BytesIO(canvas.finish(modes_assign.assignments(ctx)))).size, (1072, 1448))

    def test_privacy_guard_flags_a_canvas_feed_url(self):
        import privacy_check as pc
        hit = pc.scan_text("x.md", "see https://school.example.com" + FEED_PATH + "AbC123xyz.ics", [])
        self.assertTrue(any("Canvas calendar-feed" in h for h in hit), hit)
        self.assertEqual(pc.scan_text("x.md", "Canvas > Calendar > Calendar Feed gives a private .ics URL", []), [])


class PrivacyGuard(unittest.TestCase):
    def test_flags_personal_data_and_allows_placeholders(self):
        import privacy_check as pc
        nl = chr(10)
        bad = nl.join(["mail me at someone" + chr(64) + "gmail.com",
                       "here " + "12.345678" + ", " + "-98.76543",
                       "ip " + ".".join(["10", "20", "30", "40"]),
                       "mac " + ":".join(["aa"] * 6),
                       "path C:" + chr(92) + "Users" + chr(92) + "alice" + chr(92) + "x"])
        found = pc.scan_text("t.txt", bad, [])
        kinds = " ".join(found)
        for k in ("email address", "coordinates", "IP address", "MAC address", "home-directory path"):
            self.assertIn(k, kinds)
        ok = "contact you@example.com\npath C:/Users/you/OneDrive\nkindle 192.168.15.244 and 127.0.0.1\nlat 0.0 lon 0.0\n"
        self.assertEqual(pc.scan_text("t.txt", ok, []), [])

    def test_added_mode_judges_only_new_lines(self):
        import privacy_check as pc
        old_ip, new_ip = ".".join(["10", "20", "30", "40"]), ".".join(["10", "20", "30", "41"])   # built at run time: the guard reads this file
        old_hit, new_hit = "old " + old_ip, "new " + new_ip      # old_hit is already in the file: not re-judged
        diff = chr(10).join(["diff --git a/README.md b/README.md", "--- a/README.md", "+++ b/README.md",
                             "@@ -5,0 +6,2 @@", "+fine line", "+" + new_hit, "@@ -40 +41 @@", "-" + old_hit, "+" + "also fine",
                             "diff --git a/config.toml b/config.toml", "--- /dev/null", "+++ b/config.toml", "@@ -0,0 +1 @@", "+x = 1",
                             "diff --git a/gone.md b/gone.md", "--- a/gone.md", "+++ /dev/null", "@@ -1 +0,0 @@", "-" + old_hit])
        self.assertEqual(pc.added_lines(diff)["README.md"], [(6, "fine line"), (7, new_hit), (41, "also fine")])
        found = pc.check_added(diff)
        self.assertIn("README.md:7: IP address: " + new_ip, found)
        self.assertIn("config.toml: a file that must never be committed", found)
        self.assertFalse(any(old_ip in f or "gone.md" in f for f in found), found)

    def test_never_commit_paths(self):
        import privacy_check as pc
        for p in ("secrets/token", "config.toml", "logs/server.log", "private/x.md", "a/b/server.pem", "x.key", "dist/inkdock.sh", ".env",
                  "shared.toml", "sync/shared-settings.json", "shared-settings.json.tmp", "inkdock-sync/calendar.json", "canvas_feed"):
            self.assertTrue(pc.FORBIDDEN_PATH.search(p), p)
        for p in ("inkdock/hub.py", "config.example.toml", "README.md", "docs/INSTALL.md", "inkdock/syncdir.py", "tests/test_host.py"):
            self.assertFalse(pc.FORBIDDEN_PATH.search(p), p)



class ClaudeView(unittest.TestCase):
    """The Claude view: hook script -> state files -> hub (takeover, taps, carousel, change code) -> server watch."""

    def setUp(self):
        import importlib.util
        self.dir = Path(tempfile.mkdtemp())
        spec = importlib.util.spec_from_file_location("claude_hook_t", Path(__file__).resolve().parent.parent / "scripts" / "claude_hook.py")
        self.hk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.hk)
        self.hk.STATE = self.dir
        self.hk.POLL = 0.02

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def ev(self, name, **kw):
        return self.hk.handle({"hook_event_name": name, "session_id": "s1", "cwd": "/tmp/proj-x", **kw})

    def state(self):
        from inkdock import claude_state
        return claude_state.ClaudeState(self.dir)

    def ask(self, tool="Bash", tin=None):
        """Run a PermissionRequest in a thread (it blocks like the real hook); returns (thread, result box)."""
        box = {}
        tin = tin if tin is not None else {"command": "rm -rf dist", "description": "Clean the build"}
        t = threading.Thread(target=lambda: box.setdefault("out", self.ev("PermissionRequest", tool_name=tool, tool_input=tin)), daemon=True)
        t.start()
        for _ in range(200):
            if list((self.dir / "pending").glob("*.json")) if (self.dir / "pending").is_dir() else []:
                break
            time.sleep(0.01)
        return t, box

    def test_hook_records_the_task_and_the_plan(self):
        self.ev("SessionStart", source="startup", model="claude-opus-5-5")
        self.ev("UserPromptSubmit", prompt="Add a status screen")
        self.ev("PostToolUse", tool_name="TodoWrite", tool_input={"todos": [
            {"content": "one", "status": "completed"}, {"content": "two", "status": "in_progress"}, {"content": "three", "status": "pending"}]})
        snap = self.state().snapshot()
        self.assertEqual(snap.focus.project, "proj-x")
        self.assertEqual(snap.focus.shown_state, "working")
        self.assertEqual([t["status"] for t in snap.focus.todos], ["completed", "in_progress", "pending"])
        self.assertTrue(snap.active)
        self.ev("Stop", last_assistant_message="Which layout do you want?")
        self.assertEqual(self.state().snapshot().focus.shown_state, "your_turn")

    def test_a_kindle_allow_reaches_claude_and_a_stale_tap_does_nothing(self):
        t, box = self.ask()
        st = self.state()
        snap = st.snapshot()
        self.assertEqual(len(snap.pending), 1)
        self.assertEqual(snap.pending[0].title, "Run this command?")
        self.assertEqual(snap.pending[0].body, "rm -rf dist")
        rid = snap.pending[0].rid
        self.assertTrue(st.decide(rid, "allow"))
        t.join(3)
        out = json.loads(box["out"])
        self.assertEqual(out["hookSpecificOutput"]["decision"], {"behavior": "allow"})
        self.assertFalse(st.decide(rid, "deny"))                 # already answered: ignored
        self.assertFalse(st.decide("not-a-rid", "allow"))
        self.assertEqual(st.snapshot().pending, [])

    def test_deny_from_the_kindle(self):
        t, box = self.ask()
        st = self.state()
        self.assertTrue(st.decide(st.snapshot().pending[0].rid, "deny"))
        t.join(3)
        dec = json.loads(box["out"])["hookSpecificOutput"]["decision"]
        self.assertEqual(dec["behavior"], "deny")

    def test_answered_in_vs_code_withdraws_the_request_without_an_answer(self):
        tin = {"command": "ls", "description": "List"}
        t, box = self.ask(tin=tin)
        self.ev("PostToolUse", tool_name="Read", tool_input={"file_path": "/x"})   # a different call finishing proves nothing
        self.assertEqual(len(self.state().snapshot().pending), 1)
        self.ev("PostToolUse", tool_name="Bash", tool_input=tin)                     # the same call ran: it was allowed in VS Code
        t.join(3)
        self.assertIsNone(box["out"])
        self.assertEqual(self.state().snapshot().pending, [])

    def test_the_turn_ending_withdraws_requests(self):
        t, box = self.ask()
        self.ev("Stop", last_assistant_message="ok")
        t.join(3)
        self.assertIsNone(box["out"])

    def test_a_request_whose_hook_is_gone_is_dropped(self):
        (self.dir / "pending").mkdir(parents=True)
        (self.dir / "pending" / "aaaaaaaaaaaaaaaa.json").write_text(json.dumps({"rid": "aaaaaaaaaaaaaaaa", "sid": "s1", "pid": 999999, "ts": time.time()}))
        self.assertEqual(self.state().snapshot().pending, [])
        self.assertFalse((self.dir / "pending" / "aaaaaaaaaaaaaaaa.json").exists())

    def test_questions_are_shown_without_buttons(self):
        t, box = self.ask(tool="AskUserQuestion", tin={"questions": [{"question": "Which one?"}]})
        st = self.state()
        req = st.snapshot().pending[0]
        self.assertFalse(req.buttons)
        self.assertFalse(st.decide(req.rid, "allow"))
        self.ev("Stop")
        t.join(3)

    def test_transcript_tokens_and_context(self):
        tp = self.dir / "t.jsonl"
        rows = [{"message": {"id": "m1", "model": "claude-test-model", "usage": {"input_tokens": 10, "cache_read_input_tokens": 90_000, "output_tokens": 500}}},
                {"message": {"id": "m1", "model": "claude-test-model", "usage": {"input_tokens": 10, "cache_read_input_tokens": 90_000, "output_tokens": 500}}},
                {"message": {"id": "m2", "model": "claude-test-model", "usage": {"input_tokens": 5, "cache_read_input_tokens": 100_000, "output_tokens": 1000}}}]
        tp.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        self.ev("UserPromptSubmit", prompt="x", transcript_path=str(tp))
        f = self.state().snapshot().focus
        self.assertEqual(f.out_tokens, 1500)                     # m1 counted once
        self.assertAlmostEqual(f.context_pct, 50.0, places=1)    # 100,005 of a 200k window (a model the catalog does not know)
        self.assertEqual(f.tokens, 1515)                         # new tokens only: cached re-reads are not counted
        from inkdock.claude_state import context_window, pretty_model
        self.assertEqual(pretty_model("claude-opus-5-5"), "Opus 5.5")
        self.assertEqual(context_window("claude-unknown", 300_000), 1_000_000)   # already past 200k: it must be a 1M window
        self.assertEqual(context_window("claude-unknown[1m]"), 1_000_000)

    def test_text_is_cleaned_for_the_screen(self):
        from inkdock.claude_state import clean_text
        self.assertEqual(clean_text("<ide_selection>selected\ncode</ide_selection>\nFix the **bug** in `hub.py` (see [doc](https://x))"),
                         "Fix the bug in hub.py (see doc)")
        self.assertEqual(clean_text("<ide_opened_file>The user opened a file"), "")       # an unclosed context block is dropped too
        self.assertEqual(clean_text("Done. **Changes:**\n\n- one\n- two", first_paragraph=True), "Done. Changes:")
        self.assertEqual(clean_text("## Title\n1. first\n> quote"), "Title first quote")
        from inkdock import modes_claude
        from inkdock.canvas import font
        self.assertEqual(modes_claude.safe("a → b ✓", font(28)), "a -> b ok")

    def test_an_answered_question_is_withdrawn_although_its_input_grew(self):
        tin = {"questions": [{"question": "Which?", "options": [{"label": "A"}]}]}
        t, box = self.ask(tool="AskUserQuestion", tin=tin)
        self.ev("PostToolUse", tool_name="AskUserQuestion", tool_input={**tin, "answers": {"Which?": "A"}})
        t.join(3)
        self.assertIsNone(box["out"])
        self.assertEqual(self.state().snapshot().pending, [])

    def test_a_background_task_notice_is_not_a_new_task(self):
        self.ev("UserPromptSubmit", prompt="Fix the bug")
        self.ev("PostToolUse", tool_name="Bash", tool_input={"command": "ls"})
        self.ev("Stop", last_assistant_message="Waiting for the monitor")
        self.ev("UserPromptSubmit", prompt="<task-notification>\n<task-id>b8bz</task-id>\n<summary>Monitor event</summary>\n</task-notification>")
        f = self.state().snapshot().focus
        self.assertEqual((f.prompt, f.task_tools, f.shown_state), ("Fix the bug", 1, "working"))
        from inkdock.claude_state import clean_text
        self.assertEqual(clean_text("<task-notification><summary>x</summary></task-notification> real words"), "real words")

    def test_task_numbers_restart_with_each_prompt(self):
        self.ev("UserPromptSubmit", prompt="one")
        self.ev("PostToolUse", tool_name="Edit", tool_input={"file_path": "/p/a.py", "old_string": "x\ny", "new_string": "x\nz\nw"})
        self.ev("PostToolUse", tool_name="Write", tool_input={"file_path": "/p/b.py", "content": "1\n2\n3"})
        f = self.state().snapshot().focus
        self.assertEqual(f.task_tools, 2)
        self.assertEqual(f.task_files, {"/p/a.py": [2, 1], "/p/b.py": [3, 0]})
        self.ev("UserPromptSubmit", prompt="two")
        f = self.state().snapshot().focus
        self.assertEqual((f.task_tools, f.task_files), (0, {}))

    def test_statusline_records_plan_usage(self):
        line = self.hk.statusline({"session_id": "s1", "rate_limits": {"five_hour": {"used_percentage": 64, "resets_at": time.time() + 3600}},
                                   "context_window": {"used_percentage": 61, "context_window_size": 200000}, "model": {"display_name": "Opus 5.5"}})
        self.assertIn("5h 64%", line)
        self.ev("UserPromptSubmit", prompt="x", transcript_path=str(self.dir / "none.jsonl"))
        f = self.state().snapshot().focus
        self.assertEqual(f.limits["five_hour"][0], 64.0)
        self.assertEqual(round(f.context_pct), 61)

    def _hub(self):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "claude": {"dir": str(self.dir)}})
        h._pull_shared_settings = lambda: None
        return h

    def test_hub_takeover_tap_carousel_and_change_code(self):
        from inkdock import modes_claude
        self.ev("UserPromptSubmit", prompt="x")
        h = self._hub()
        self.assertIn("claude", h.carousel())                 # a session is being worked with
        self.assertEqual(h._auto_mode(), "claude")
        before = h.watch_sig("weather")
        t, box = self.ask()
        h.claude._snap = None
        self.assertNotEqual(h.watch_sig("weather"), before)  # the Kindle's watch on another view wakes up
        png, refresh, mode = h.frame_response("claude", True)
        self.assertEqual(mode, "claude")
        self.assertLessEqual(refresh, 10)
        self.assertTrue(h.hotspot("claude", True))
        x0, y0, x1, y1 = modes_claude.button_boxes(True)["allow"]
        tx, ty = (x0 + x1) // 2 * 1000 // 1448, (y0 + y1) // 2 * 1000 // 1072
        self.assertEqual(modes_claude.button_at(True, tx, ty), "allow")
        h.frame_response("claude", True, tap=(tx, ty))
        t.join(3)
        self.assertEqual(json.loads(box["out"])["hookSpecificOutput"]["decision"]["behavior"], "allow")
        self.assertIsNone(h.hotspot("claude", True))          # answered: no buttons any more

    def test_a_tap_never_answers_a_request_the_kindle_has_not_shown(self):
        from inkdock import modes_claude
        self.ev("UserPromptSubmit", prompt="x")
        h = self._hub()
        h.frame_response("claude", True)                      # shown: no request yet
        t, box = self.ask()
        h.claude._snap = None
        x0, y0, x1, y1 = modes_claude.button_boxes(True)["allow"]
        self.assertEqual(h.claude_tap(True, (x0 + x1) // 2 * 1000 // 1448, (y0 + y1) // 2 * 1000 // 1072), "hit")
        self.assertEqual(len(h.claude.snapshot().pending), 1)  # still waiting: the tap was on the older picture
        self.ev("Stop"); t.join(3)

    def test_reading_panel_keeps_every_paragraph_and_buttons_sit_under_the_request(self):
        from inkdock import mock, modes_claude
        from inkdock.claude_state import clean_paragraphs
        from inkdock.canvas import new_canvas, font
        msg = "First **paragraph** with `code`.\n\n- one item\n- two item\n\n```\nhidden()\n```\n\nLast paragraph."
        self.assertEqual(clean_paragraphs(msg), ["First paragraph with code.", "\u2022 one item", "\u2022 two item", "Last paragraph."])
        self.assertTrue(clean_paragraphs("x" * 7000)[-1].endswith("\u2026"))           # READ_LIMIT (6000): pages, not a cut at 1500
        self.assertLessEqual(len(clean_paragraphs("x " * 4000)[0]), 6002)
        self.assertEqual(len(clean_paragraphs("x " * 1000)[0]), 1999)
        # a long word (a path) is broken across lines instead of being cut off
        _, d = new_canvas(400, 100)
        lines = modes_claude._wrap_all(d, "cd /a/very/long/path/" + "x" * 120 + " && ls", font(24), 300)
        self.assertGreater(len(lines), 2)
        self.assertEqual("".join(lines).replace(" ", ""), ("cd /a/very/long/path/" + "x" * 120 + " && ls").replace(" ", ""))
        snap = mock.claude(pending=True)
        title, parts = modes_claude._reading_parts(snap, snap.focus)
        self.assertEqual(title, "Run this command?")                  # the panel is titled with the request's question
        self.assertEqual(parts[0], (snap.pending[0].body, True))
        for land in (True, False):
            panel_y1 = modes_claude._bar_box(land)[1]
            for b in modes_claude.button_boxes(land).values():
                self.assertGreater(b[1], panel_y1)                        # DENY / ALLOW are in the bar under the request
                self.assertLessEqual(b[3], (1072 if land else 1448) - 36)
        snap = mock.claude()
        snap.focus.state, snap.focus.last = "your_turn", time.time()
        snap.focus.message, snap.focus.reply = "Short.", ["Short.", "More text."]
        self.assertEqual(modes_claude._reading_parts(snap, snap.focus), ("Claude's reply", [("Short.", False), ("More text.", False)]))
        snap.focus.state = "working"
        self.assertIsNone(modes_claude._reading_parts(snap, snap.focus))   # working: the usual bottom panel, nothing to read

    def test_long_task_and_reply_scroll_instead_of_being_cut(self):
        from inkdock import modes_claude
        from inkdock.canvas import new_canvas
        long_task = " ".join(f"word{i}" for i in range(80))
        long_reply = [" ".join(f"line{p}-{i}" for i in range(60)) for p in range(8)]
        self.ev("UserPromptSubmit", prompt=long_task)
        self.hk.handle({"hook_event_name": "Stop", "session_id": "s1", "cwd": "/tmp/proj-x", "last_assistant_message": "\n\n".join(long_reply)})
        h = self._hub()
        h.claude._snap = None
        snap = h.claude.snapshot()
        d = new_canvas(8, 8)[1]
        for land in (True, False):
            lim = modes_claude.scroll_limits(snap, land)
            self.assertGreater(lim["title"], 0); self.assertGreater(lim["reading"], 0)
            L = modes_claude._layout(d, snap, land)
            box = modes_claude._reading_box(snap, land, L)
            lines, content, view = modes_claude.reading_lines(d, box, L["reading"][1])
            text = " ".join(ln for ln, *_ in lines)
            self.assertNotIn("\u2026", text)                                     # nothing is cut: the whole reply is there to scroll to
            self.assertEqual(text.split()[-1], long_reply[-1].split()[-1])
            self.assertGreaterEqual(lim["reading"], content - view)              # far enough to show the last line...
            self.assertIn(lim["reading"], [y for *_, y in lines])                # ...and always at the top of a whole line
            self.assertEqual(" ".join(L["title_lines"]).split(), long_task.split())
            self.assertEqual(set(modes_claude.scroll_boxes(snap, land)), {"title", "reading"})
        # a drag up on the reply scrolls it down by the finger's travel, clamped at the end; a drag down goes back, clamped at the top
        self.assertTrue(h.hotspot("claude", True))
        before, _r, _m = h.frame_response("claude", True)
        x0, y0, x1, y1 = modes_claude.scroll_boxes(snap, True)["reading"]
        start = ((x0 + x1) // 2 * 1000 // 1448, (y0 + y1) // 2 * 1000 // 1072)
        after, _r, _m = h.frame_response("claude", True, tap=start, gesture=("m", 0, -100))
        self.assertEqual(h.task_scroll["reading"], 100 * 1072 // 1000)
        self.assertNotEqual(before, after)                                    # a new picture, not the cached one
        for _ in range(3):                                                    # a few full-screen drags: stops at the end
            h.frame_response("claude", True, tap=start, gesture=("m", 0, -1000))
        self.assertEqual(h.task_scroll["reading"], modes_claude.scroll_limits(snap, True)["reading"])
        for _ in range(3):
            h.frame_response("claude", True, tap=start, gesture=("m", 0, 1000))
        self.assertEqual(h.task_scroll["reading"], 0)
        # the headline scrolls by whole lines; a drag that starts elsewhere scrolls nothing
        tx0, ty0, tx1, ty1 = modes_claude.scroll_boxes(snap, True)["title"]
        h.frame_response("claude", True, tap=((tx0 + tx1) // 2 * 1000 // 1448, (ty0 + ty1) // 2 * 1000 // 1072), gesture=("m", 0, -60))
        self.assertEqual(h.task_scroll["title"], 1)
        self.assertEqual(h.claude_scroll(True, 990, 5, -200), "miss")
        self.assertEqual(h.task_scroll["title"], 1)
        # a plain tap on the reply is no scroll (and no page turn): it stays an ordinary tap for the view
        self.assertEqual(h.claude_tap(True, *start), "miss")
        # a new task starts both sections at the top again
        self.ev("UserPromptSubmit", prompt="short")
        h.claude._snap = None
        h.frame_response("claude", True)
        self.assertEqual(h.task_scroll, {"title": 0, "reading": 0})

    def test_short_text_fits_and_does_not_scroll(self):
        from inkdock import mock, modes_claude
        snap = mock.claude()
        for land in (True, False):
            lim = modes_claude.scroll_limits(snap, land)
            self.assertEqual((lim["title"], lim["reading"]), (0, 0))
            self.assertEqual(modes_claude.scroll_boxes(snap, land), {})

    def test_a_tap_on_another_session_shows_it_and_its_request(self):
        from inkdock import modes_claude
        # s1 is waiting for an answer; s2 (another project) has just finished
        self.ev("UserPromptSubmit", prompt="task one")
        t, box = self.ask()
        self.hk.handle({"hook_event_name": "UserPromptSubmit", "session_id": "s2", "cwd": "/tmp/proj-y", "prompt": "task two"})
        self.hk.handle({"hook_event_name": "Stop", "session_id": "s2", "cwd": "/tmp/proj-y", "last_assistant_message": "Done.\n\nAll good."})
        h = self._hub()
        h.claude._snap = None
        snap = h.claude.snapshot()
        self.assertEqual(snap.focus.sid, "s1")                       # the request's session is shown first
        h.frame_response("claude", True)
        rows = h.claude.shown_rows[True]
        self.assertEqual([sid for sid, _ in rows], ["s2"])
        zone = [int(v) for v in h.hotspot("claude", True).split(",")]
        x0, y0, x1, y1 = rows[0][1]
        tx, ty = (x0 + x1) // 2 * 1000 // 1448, (y0 + y1) // 2 * 1000 // 1072
        self.assertTrue(zone[0] <= tx <= zone[2] and zone[1] <= ty <= zone[3])   # the row is inside the announced tap zone
        self.assertEqual(h.claude_tap(True, tx, ty), "hit")
        snap = h.claude.snapshot()
        self.assertEqual(snap.focus.sid, "s2")                       # now showing the other session...
        self.assertEqual(snap.mine, [])                              # ...whose screen has no buttons
        self.assertEqual(len(snap.pending), 1)                       # (s1's request still waits, listed as "waiting")
        self.assertEqual(modes_claude._reading_parts(snap, snap.focus)[1], [("Done.", False), ("All good.", False)])
        h.frame_response("claude", True)
        self.assertIsNone(h.claude.shown_rid[True])                  # a tap where ALLOW was cannot answer s1's request now
        x0, y0, x1, y1 = h.claude.shown_rows[True][0][1]             # and s1 is the row to tap to go back
        self.assertEqual(h.claude.shown_rows[True][0][0], "s1")
        h.claude_tap(True, (x0 + x1) // 2 * 1000 // 1448, (y0 + y1) // 2 * 1000 // 1072)
        self.assertEqual(h.claude.snapshot().focus.sid, "s1")
        # a NEW request from another session takes over even while one is chosen
        h.claude.choose("s2")
        self.assertEqual(h.claude.snapshot().focus.sid, "s2")
        time.sleep(0.05)
        t3 = threading.Thread(target=lambda: self.hk.handle({"hook_event_name": "PermissionRequest", "session_id": "s3", "cwd": "/tmp/proj-z",
                                                             "tool_name": "Bash", "tool_input": {"command": "ls"}}), daemon=True)
        t3.start()
        for _ in range(200):
            if len(list((self.dir / "pending").glob("*.json"))) >= 2:
                break
            time.sleep(0.01)
        h.claude._snap = None
        self.assertNotEqual(h.claude.snapshot().focus.sid, "s2")
        self.assertIsNone(h.claude.chosen)
        self.hk.handle({"hook_event_name": "Stop", "session_id": "s3", "cwd": "/tmp/proj-z"})
        self.ev("Stop"); t.join(3); t3.join(3)

    def test_view_renders_every_state_in_both_orientations(self):
        from inkdock import mock as mk, modes_claude
        from inkdock.modes import Ctx
        now = datetime.now(timezone.utc)
        for snap in (mk.claude(), mk.claude(pending=True), mk.claude(answered="deny"), None):
            for landscape in (True, False):
                img = modes_claude.claude(Ctx({}, now, landscape, claude=snap))
                self.assertEqual(img.size, (1448, 1072) if landscape else (1072, 1448))
        for landscape in (True, False):
            z = modes_claude.zone(landscape)
            self.assertTrue(0 <= z[0] < z[2] <= 1000 and 0 <= z[1] < z[3] <= 1000)

    def test_server_change_watch(self):
        import http.client
        from inkdock import server as srv

        class P:
            modes = ["weather"]
            sig = "aaa"
            watch_max = 30

            def frame(self, mode, landscape, flip=False):
                return b"png-bytes", 60

            def watch_sig(self, mode):
                return self.sig
        p = P()
        httpd = srv.serve(p, "tok", "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]

        def get(q, auth="tok"):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", "/frame.png?mode=weather&o=landscape" + q, headers={"Authorization": "Bearer " + auth})
            r = c.getresponse(); r.read()
            return r
        try:
            self.assertEqual(get("").getheader("X-InkDock-Watch"), "aaa")
            t0 = time.monotonic()
            self.assertEqual(get("&w=1&s=aaa").status, 304)          # nothing changed within the wait
            self.assertGreaterEqual(time.monotonic() - t0, 0.9)
            self.assertEqual(get("&w=5&s=bbb").status, 204)          # already different: answered at once
            threading.Timer(0.5, lambda: setattr(p, "sig", "ccc")).start()
            t0 = time.monotonic()
            self.assertEqual(get("&w=10&s=aaa").status, 204)         # changed while held
            self.assertLess(time.monotonic() - t0, 3)
            self.assertEqual(get("&w=99&s=ccc").status, 404)         # too long
            self.assertEqual(get("&w=5&s=BAD!").status, 404)
            self.assertEqual(get("&w=5&s=ccc", auth="nope").status, 404)
        finally:
            httpd.shutdown(); httpd.server_close()

    def test_setup_merges_and_removes_only_its_own_hooks(self):
        from inkdock import claude_setup
        path = self.dir / "settings.json"
        path.write_text(json.dumps({"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}}))
        self.assertEqual(claude_setup.run(settings_path=path), 0)
        d = json.loads(path.read_text())
        self.assertEqual(d["model"], "x")
        self.assertEqual(len(d["hooks"]["Stop"]), 2)
        self.assertTrue(any(h.get("timeout") == claude_setup.WAIT_TIMEOUT for e in d["hooks"]["PermissionRequest"] for h in e["hooks"]))
        self.assertTrue(all(h.get("async") for e in d["hooks"]["PostToolUse"] for h in e["hooks"]))
        self.assertIn("statusline", d["statusLine"]["command"])
        claude_setup.run(settings_path=path)                    # twice: unchanged
        self.assertEqual(json.loads(path.read_text()), d)
        claude_setup.run(remove=True, settings_path=path)
        d2 = json.loads(path.read_text())
        self.assertEqual(d2, {"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}})
        self.assertTrue(list(self.dir.glob("settings.json.inkdock-backup-*")))

    def test_hook_fails_open_on_garbage(self):
        import io
        old = sys.stdin
        try:
            sys.stdin = io.TextIOWrapper(io.BytesIO(b"{not json"))
            self.assertEqual(self.hk.main(["hook"]), 0)
        finally:
            sys.stdin = old


class CodexTaskView(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.sessions = self.home / "sessions" / "2026" / "12" / "03"
        self.sessions.mkdir(parents=True)
        self.rollout = self.sessions / "rollout-test.jsonl"

    def write(self, records):
        self.rollout.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    def test_reads_local_task_and_adapts_it_to_the_shared_template(self):
        now = datetime.now(timezone.utc).isoformat()
        self.write([
            {"type": "session_meta", "timestamp": now, "session_id": "sid", "cwd": "/Users/you/project-name"},
            {"type": "turn_context", "model": "gpt-test", "cwd": "/Users/you/project-name"},
            {"type": "event_msg", "timestamp": now, "payload": {"type": "task_started"}},
            {"type": "event_msg", "timestamp": now, "payload": {"type": "user_message", "message": "Build the screen"}},
            {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec_command"}},
        ])
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "codex": {"dir": str(self.home)}})
        self.assertEqual(h._auto_mode(), "claude")
        self.assertIn("claude", h.carousel())
        self.assertNotIn("codex", h.modes)
        ctx = h._ctx("claude", True)
        self.assertEqual(ctx.task_provider, "codex")
        self.assertEqual(ctx.claude.focus.provider, "codex")
        self.assertEqual(ctx.claude.focus.project, "project-name")
        self.assertNotIn("/Users/you", repr(ctx.claude))
        png, _refresh, mode = h.frame_response("claude", True, preview=True)
        self.assertEqual(mode, "claude")
        self.assertEqual(Image.open(BytesIO(png)).size, (1072, 1448))

    def test_switch_selector_selects_codex_while_both_tools_are_active(self):
        from unittest.mock import patch
        from inkdock import codex_state, hub, mock as mock_data
        from inkdock.modes_claude import provider_boxes
        now = time.time()
        codex = codex_state.Snapshot("codex-id", "project", "gpt-test", "working", now, now, "task", [], 0)
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True)
        with patch.object(h, "_claude_snap", return_value=mock_data.claude()), \
             patch.object(h, "_codex_snap", return_value=codex):
            snap, _raw, provider, both, _key = h._task_display()
            self.assertEqual(provider, "claude")
            self.assertTrue(both)
            self.assertTrue(snap.task_switch)
            x0, y0, x1, y1 = provider_boxes(True)["codex"]
            tx = ((x0 + x1) // 2) * 1000 // 1448
            ty = ((y0 + y1) // 2) * 1000 // 1072
            self.assertEqual(h.claude_tap(True, tx, ty), "hit")
            self.assertEqual(h.task_provider, "codex")
            self.assertEqual(h._task_display()[2], "codex")


class MacSampleWarm(unittest.TestCase):
    """A tap onto Performance on a Mac must not wait for a new reading (0.35-1 s) when a recent one exists."""

    def _hub(self):
        from inkdock import hub
        h = hub.Hub({"pc": {"enabled": False}, "location": {"timezone": "UTC"}}, host="mac")
        h.mock = False
        return h

    def _slow(self, calls, delay=0.4):
        def sample():
            calls.append(1)
            time.sleep(delay)
            return f"reading-{len(calls)}"
        return sample

    def _settle(self):
        for t in [t for t in threading.enumerate() if t.name == "mac-sample"]:
            t.join(3)

    def test_first_reading_is_waited_for_then_a_stale_one_is_shown_while_one_refresh_runs(self):
        from unittest.mock import patch
        from inkdock import hub
        h, calls = self._hub(), []
        with patch.object(mac_collect, "sample", self._slow(calls)):
            self.assertEqual(h._mac_sample(), "reading-1")                       # nothing yet: waited for
            h._mac = (time.monotonic() - hub.MAC_SAMPLE_TTL - 2, "old")          # a reading a few seconds old
            t0 = time.monotonic()
            self.assertEqual(h._mac_sample(), "old")                             # shown at once ...
            self.assertEqual(h._mac_sample(), "old")
            self.assertLess(time.monotonic() - t0, 0.2)
            self._settle()
            self.assertEqual(len(calls), 2)                                      # ... while exactly ONE refresh ran
            self.assertEqual(h._mac_sample(), "reading-2")

    def test_a_very_old_reading_or_a_push_still_waits(self):
        from unittest.mock import patch
        from inkdock import hub
        h, calls = self._hub(), []
        with patch.object(mac_collect, "sample", self._slow(calls, 0.05)):
            h._mac = (time.monotonic() - hub.MAC_SAMPLE_STALE - 1, "ancient")
            self.assertEqual(h._mac_sample(), "reading-1")
            h.stamp = True                                                        # frames pushed over USB must be current
            h._mac = (time.monotonic() - hub.MAC_SAMPLE_TTL - 2, "old")
            self.assertEqual(h._mac_sample(), "reading-2")

    def test_the_warm_loop_runs_only_on_mains_power_with_performance_in_the_carousel(self):
        from unittest.mock import patch
        from inkdock import hub
        for battery, views, want in ((False, ["performance", "weather"], True), (True, ["performance"], False), (False, ["weather"], False)):
            h, calls = self._hub(), []
            with patch.object(mac_collect, "sample", self._slow(calls, 0.0)), patch.object(hub, "MAC_WARM_IDLE", 0.5), \
                    patch.object(h, "on_battery", lambda b=battery: b), patch.object(h, "carousel", lambda v=views: v):
                h._mac = (time.monotonic() - 60, "old")                           # Performance has been drawn once
                h._mac_warm()
                first = h._mac_warm_thread
                h._mac_warm()                                                     # a second request does not start a second loop
                self.assertIs(h._mac_warm_thread, first)
                first.join(3)
            self.assertEqual(bool(calls), want, (battery, views))

    def test_the_warm_loop_never_runs_on_a_pc_or_for_pushed_frames(self):
        from inkdock import hub
        h = hub.Hub({"pc": {"enabled": False}, "location": {"timezone": "UTC"}}, host="pc")
        h._mac_warm()
        self.assertIsNone(h._mac_warm_thread)
        h = self._hub()
        h._mac_warm()
        self.assertIsNone(h._mac_warm_thread)                                 # Performance never drawn: no sampling at all
        h._mac = (time.monotonic(), "x")
        h.stamp = True
        h._mac_warm()
        self.assertIsNone(h._mac_warm_thread)


class ChangedRegions(unittest.TestCase):
    """Only the changed parts of a picture go to a Kindle that holds the previous one and can paint at an offset."""

    @staticmethod
    def _png(draw=None):
        from PIL import Image, ImageDraw
        img = Image.new("L", (1072, 1448), 255)
        if draw:
            draw(ImageDraw.Draw(img))
        return canvas.finish(img)

    def test_identical_or_mostly_changed_pictures_get_the_whole_frame(self):
        from inkdock import regions
        a = self._png(lambda d: d.text((10, 10), "a", fill=0))
        self.assertIsNone(regions.build(a, a))
        b = self._png(lambda d: d.rectangle((0, 0, 1071, 1000), fill=0))
        self.assertIsNone(regions.build(a, b))                       # > half the screen changed
        self.assertIsNone(regions.build(a, b"not a png"))

    def test_a_small_change_becomes_one_aligned_piece_with_its_byte_range(self):
        import io
        from PIL import Image
        from inkdock import regions
        a = self._png()
        b = self._png(lambda d: d.rectangle((500, 700, 540, 730), fill=0))
        body, hdr = regions.build(a, b)
        x, y, w, h, off, ln = (int(v) for v in hdr.split(","))
        self.assertTrue(x <= 500 and y <= 700 and x + w > 540 and y + h > 730)
        self.assertEqual((x % 8, y % 8, w % 8, h % 8), (0, 0, 0, 0))   # aligned for the e-ink controller
        piece = Image.open(io.BytesIO(body[off:off + ln]))
        self.assertEqual(piece.size, (w, h))
        self.assertEqual(piece.tobytes(), Image.open(io.BytesIO(b)).convert("L").crop((x, y, x + w, y + h)).tobytes())
        self.assertLess(len(body), len(b) // 4)

    def test_scattered_changes_are_capped_and_cover_every_changed_pixel(self):
        import io
        from PIL import Image, ImageChops
        from inkdock import regions
        a = self._png()
        spots = [(60 + 150 * i, 80 + 170 * (i % 5)) for i in range(7)] + [(900, 1300), (100, 1350)]
        b = self._png(lambda d: [d.rectangle((x, y, x + 6, y + 6), fill=0) for x, y in spots])
        body, hdr = regions.build(a, b)
        parts = [tuple(int(v) for v in p.split(",")) for p in hdr.split(";")]
        self.assertLessEqual(len(parts), regions.MAX_RECTS)
        rebuilt = Image.open(io.BytesIO(a)).convert("L")                  # paint the pieces over the old picture, as the Kindle does
        for x, y, w, h, off, ln in parts:
            rebuilt.paste(Image.open(io.BytesIO(body[off:off + ln])), (x, y))
        self.assertIsNone(ImageChops.difference(rebuilt, Image.open(io.BytesIO(b)).convert("L")).getbbox())

    def test_history_keeps_only_the_newest_pictures(self):
        from inkdock import regions
        h = regions.History(size=2)
        for i in range(3):
            h.put(f"e{i}", bytes([i]))
        self.assertEqual((h.get("e0"), h.get("e1"), h.get("e2")), (None, b"\x01", b"\x02"))

    def test_the_server_sends_pieces_only_when_asked_and_only_against_a_picture_it_served(self):
        import http.client
        from inkdock import server as srv
        pics = [self._png(), self._png(lambda d: d.rectangle((500, 700, 540, 730), fill=0))]

        class P:
            modes = ["weather"]
            n = 0

            def frame(self, mode, landscape, flip=False):
                return pics[min(self.n, 1)], 5
        prov = P()
        httpd = srv.serve(prov, "tok", "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def get(query, etag=None, method="GET"):
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
            h = {"Authorization": "Bearer tok"}
            if etag:
                h["If-None-Match"] = etag
            c.request(method, "/frame.png?mode=weather&o=landscape" + query, headers=h)
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        try:
            st, hd, body = get("&r=1")
            self.assertEqual((st, body), (200, pics[0]))                    # nothing held yet: the whole picture
            first = hd["ETag"]
            prov.n = 1
            st, hd, body = get("&r=1", first)
            self.assertEqual(st, 200)
            self.assertIn("X-InkDock-Regions", hd)
            self.assertLess(len(body), len(pics[1]) // 4)
            self.assertNotEqual(hd["ETag"], first)                          # the ETag names the WHOLE new picture
            st, hd2, _ = get("&r=1", hd["ETag"])
            self.assertEqual(st, 304)                                       # holding it now: unchanged
            st, hd, body = get("", first)
            self.assertEqual((body, "X-InkDock-Regions" in hd), (pics[1], False))   # no r=1: always whole
            st, hd, body = get("&r=1", '"0123456789abcdef0123456789abcdef"')
            self.assertEqual((body, "X-InkDock-Regions" in hd), (pics[1], False))   # a picture it never served: whole
            self.assertEqual(get("&r=2")[0], 404)                           # only r=0 / r=1
        finally:
            httpd.shutdown(); httpd.server_close()



class PresenceRest(unittest.TestCase):
    """Nobody at the computers: the host slows the Kindle down and says so (X-InkDock-Rest); anyone coming back wakes it at once."""

    def _presence(self, idle, clock, **kw):
        from inkdock import presence
        return presence.Presence(kw.pop("cfg", {}), host=kw.pop("host", "pc"), idle_fn=lambda: idle[0], clock=lambda: clock[0],
                                 enabled=True, **kw)

    def test_states_follow_idle_time_and_touch(self):
        idle, clock = [0.0], [10_000.0]
        p = self._presence(idle, clock)
        p.sample(); self.assertEqual(p.state(), "")
        clock[0] += 400; idle[0] = 400; p.sample()
        self.assertEqual(p.state(), "away")
        self.assertEqual(p.refresh_floor("away"), 300)
        clock[0] += 2000; idle[0] = 2400; p.sample()
        self.assertEqual(p.state(), "sleep")
        self.assertEqual(p.refresh_floor("sleep"), 1800)
        p.touch()                                            # a tap on the Kindle
        self.assertEqual(p.state(), "")
        clock[0] += 400; idle[0] = 2800; p.sample()
        self.assertEqual(p.state(), "away")
        p.note_active(); self.assertEqual(p.state(), "")     # a game presenting frames

    def test_unknown_idle_never_rests_and_settings_are_clamped(self):
        from inkdock import presence
        idle, clock = [None], [10_000.0]
        p = self._presence(idle, clock)
        clock[0] += 99_999; p.sample()
        self.assertEqual(p.state(), "")
        o = presence.settings({"presence": {"away_after": 600, "sleep_after": 60, "away_refresh": 1, "sleep_refresh": 99_999,
                                            "enabled": "yes", "bogus": 1}})
        self.assertEqual((o["away_after"], o["sleep_after"], o["away_refresh"], o["sleep_refresh"], o["enabled"]), (600, 600, 5, 3600, True))
        self.assertEqual(presence.parse_hid_idle('  |   "HIDIdleTime" = 2500000000\n'), 2.5)
        self.assertIsNone(presence.parse_hid_idle("nothing here"))

    def test_the_other_computer_keeps_it_awake_through_the_synced_folder(self):
        from inkdock import presence
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            idle_mac, idle_pc, clock = [0.0], [5000.0], [100_000.0]
            mac = self._presence(idle_mac, clock, host="mac", sync_dir=lambda: d)
            pc = self._presence(idle_pc, clock, sync_dir=lambda: d)
            pc.local_active = pc.touched = clock[0] - 5000
            mac.sample()                                      # someone at the Mac: its stamp is written
            self.assertTrue((d / "presence-mac.json").exists())
            self.assertFalse((d / "presence-pc.json").exists())   # nobody at the PC: nothing written
            pc.sample()
            self.assertEqual(pc.state(), "")                  # ... and the PC's Kindle stays awake
            (d / "presence-mac.json").write_text("garbage")
            pc._peer_read = 0; pc.sample()
            self.assertEqual(pc.state(), "sleep")
            (d / "presence-mac.json").write_text(json.dumps({"active": clock[0] + 99_999}))   # from the future: ignored
            self.assertEqual(presence.read_peer(d, "mac", clock[0]), 0.0)

    def _hub(self):
        from inkdock import hub, presence
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True)
        idle, clock = [0.0], [time.time()]
        h.presence = presence.Presence(h.cfg, host="pc", idle_fn=lambda: idle[0], clock=lambda: clock[0], enabled=True)
        h.presence.start = lambda: None
        h._media = lambda: None   # mock mode always has a track playing, which (media_counts) keeps the Kindle awake
        return h, idle, clock

    def test_hub_slows_down_and_wakes_through_the_change_watch(self):
        h, idle, clock = self._hub()
        _, refresh, _ = h.frame_response("weather", True)
        self.assertEqual(h.rest_shown, "")
        clock[0] += 4000; idle[0] = 4000; h.presence.sample()
        _, refresh, _ = h.frame_response("weather", True)      # same view again: not a tap
        self.assertEqual(h.rest_shown, "sleep")
        self.assertGreaterEqual(refresh, 1800)
        sig = h.watch_sig("weather")
        self.assertRegex(sig, r"^r[0-9a-f]{15}$")              # a resting Kindle always gets a watch to hold
        self.assertEqual(h.watch_sig("weather"), sig)
        idle[0] = 0; h.presence.sample()                        # someone is back at the keyboard
        self.assertNotEqual(h.watch_sig("weather"), sig)        # the held watch answers 204 -> the Kindle fetches now
        _, refresh, _ = h.frame_response("weather", True)
        self.assertEqual(h.rest_shown, "")
        clock[0] += 4000; idle[0] = 4000; h.presence.sample()
        h.frame_response("weather", True)
        self.assertEqual(h.rest_shown, "sleep")
        h.kindle_touched()                                      # u=1 from the Kindle
        h.frame_response("weather", True)
        self.assertEqual(h.rest_shown, "")

    def test_views_someone_is_steering_never_rest(self):
        h, idle, clock = self._hub()
        h.frame_response("weather", True)
        clock[0] += 4000; idle[0] = 4000; h.presence.sample()
        self.assertEqual(h.rest_state("claude"), "")
        self.assertEqual(h.rest_state("screen"), "")
        self.assertEqual(h.rest_state("weather", "playing"), "")   # music playing counts (media_counts)
        h.interactive_until = time.monotonic() + 60
        self.assertEqual(h.rest_state("weather"), "")
        h.interactive_until = 0
        self.assertEqual(h.rest_state("weather"), "sleep")
        h.frame_response("calendar", True)                       # another view than last time = a tap
        self.assertEqual(h.rest_shown, "")

    def test_the_kindles_own_carousel_step_is_no_touch(self):
        h, idle, clock = self._hub()
        h.frame_response("weather", True)
        clock[0] += 4000; idle[0] = 4000; h.presence.sample()
        h.frame_response("calendar", True, cycled=True)          # c=1: the timed carousel (or Auto after a pause), nobody tapped
        self.assertEqual(h.rest_shown, "sleep")
        h.frame_response("weather", True)                        # a real tap to another view still wakes it
        self.assertEqual(h.rest_shown, "")

    def test_server_sends_rest_and_takes_the_touch(self):
        import http.client
        from inkdock import server as srv

        class P:
            modes = ["weather"]
            rest_shown = "away"
            touched = 0

            def frame(self, mode, landscape, flip=False):
                return b"png-bytes", 300

            def kindle_touched(self):
                self.touched += 1
        p = P()
        httpd = srv.serve(p, "tok", "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]

        def get(q, etag=None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            hd = {"Authorization": "Bearer tok"}
            if etag:
                hd["If-None-Match"] = etag
            c.request("GET", "/frame.png?mode=weather&o=landscape" + q, headers=hd)
            r = c.getresponse(); r.read()
            return r
        try:
            r = get("")
            self.assertEqual(r.getheader("X-InkDock-Rest"), "away")
            self.assertEqual(get("", r.getheader("ETag")).getheader("X-InkDock-Rest"), "away")   # on a 304 too
            self.assertEqual(get("&u=1").status, 200)
            self.assertEqual(p.touched, 1)
            self.assertEqual(get("&u=2").status, 404)
            self.assertEqual(get("&c=1").status, 200)            # the Kindle's own view change: accepted, and no touch
            self.assertEqual(p.touched, 1)
            self.assertEqual(get("&c=2").status, 404)
            p.rest_shown = "bogus"
            self.assertIsNone(get("").getheader("X-InkDock-Rest"))
        finally:
            httpd.shutdown(); httpd.server_close()
class CarouselChoicesTest(unittest.TestCase):
    """The panel's Carousel offers every view the Kindle accepts; the later ones start off so a saved carousel stays as it was."""

    def _hub(self, carousel=None):
        from inkdock.hub import Hub
        from inkdock import config
        cfg = config.load(ROOT / "config.example.toml")
        if carousel is not None:
            cfg["carousel"] = carousel
        return Hub(cfg, use_mock=True, host="mac")

    def test_every_view_the_kindle_accepts_is_offered(self):
        from inkdock.hub import Hub
        script = (ROOT / "kindle/inkdock/inkdock.sh").read_text(encoding="utf-8")
        accepted = re.search(r'case "\$cr_m" in ([a-z|]+)\)', script).group(1).split("|")
        self.assertEqual(set(Hub.CAROUSEL_ALL), set(accepted))            # nothing offered the Kindle would refuse, nothing missing
        h = self._hub()
        items = {i["id"]: i["enabled"] for i in h.carousel_items()}
        self.assertEqual({m for m, on in items.items() if on}, set(Hub.CAROUSEL_DEFAULT_ON))
        self.assertFalse(items["claude"] or items["agenda"] or items["week"] or items["day"])

    def test_claude_on_is_always_there_off_only_while_working(self):
        h = self._hub({"order": ["auto", "claude", "performance", "weather"], "enabled": ["auto", "claude", "performance", "weather"]})
        h._claude_snap = lambda: None; h._codex_snap = lambda: None
        self.assertEqual(h.carousel()[:2], ["auto", "claude"])           # on: kept where it was put, even with no agent working
        h.cfg["carousel"]["enabled"] = ["auto", "performance", "weather"]
        self.assertNotIn("claude", h.carousel())                           # off and nobody working: not in the cycle
        h.cfg["claude"] = {"enabled": False}; h.cfg["codex"] = {"enabled": False}; h.claude_enabled = False
        h.cfg["carousel"]["enabled"] = ["auto", "claude", "weather"]
        self.assertNotIn("claude", h.carousel())                           # both agents switched off: nothing to show there

    def test_a_saved_carousel_from_before_keeps_its_choice(self):
        h = self._hub({"order": ["weather", "auto"], "enabled": ["weather", "auto"]})
        self.assertEqual(h.carousel(), ["weather", "auto"])
        ids = [i["id"] for i in h.carousel_items()]
        self.assertEqual(ids[:2], ["weather", "auto"])
        self.assertIn("claude", ids)                                       # offered, switched off

    def test_the_legacy_month_name_is_not_a_preview_tab(self):
        from inkdock import gui
        h = self._hub()
        st = gui.status(h, "192.168.15.200")
        self.assertNotIn("month", st["modes"]); self.assertIn("calendar", st["modes"])
        self.assertEqual(st["computers"]["this"], "mac")


class ComputersTest(unittest.TestCase):
    """Which computers the Kindle can switch to (Control Center PC / Mac): this one, and the other one if it answered a ping lately."""

    def _hub(self, host):
        from inkdock.hub import Hub
        from inkdock import config
        h = Hub(config.load(ROOT / "config.example.toml"), use_mock=True, host=host)
        h.mock = False   # (computers() reports only this computer for a --mock hub)
        return h

    def test_this_one_always_and_the_other_after_a_ping(self):
        h = self._hub("mac")
        asked = []

        class Peer:
            enabled = True

            def ask(self, op, timeout=4.0):
                asked.append(op)
                return {"v": 1, "host": "pc"}
        h.peer = Peer()
        self.assertEqual(h.computers(), {"mac": True, "pc": False})   # never waits: the first check runs in the background
        for _ in range(50):
            if not getattr(h, "_peer_pinging", False) and asked:
                break
            time.sleep(0.02)
        self.assertEqual(h.computers(), {"mac": True, "pc": True})
        self.assertEqual(asked, ["ping"])                            # one check per PEER_PING_EVERY, not one per picture
        h._peer_ok_at = time.monotonic() - h.PEER_PING_FRESH - 1
        h._peer_ping_at = time.monotonic()
        self.assertEqual(h.computers()["pc"], False)                  # an old answer no longer counts

    def test_a_wrong_or_missing_answer_is_not_up(self):
        h = self._hub("pc")

        class Peer:
            enabled = True

            def ask(self, op, timeout=4.0):
                return {"v": 1, "host": "pc"}   # (itself, a misconfigured peer)
        h.peer = Peer()
        h.computers()
        time.sleep(0.2)
        self.assertEqual(h.computers(), {"pc": True, "mac": False})
        self.assertEqual(h.peer_ping(), {"v": 1, "host": "pc"})

    def test_server_answers_ping_without_counting_it_as_use_and_sends_the_header(self):
        import http.client
        import ssl
        from inkdock import server as srv

        class P:
            modes = ["weather"]
            host = "mac"
            noted = 0

            def frame(self, mode, landscape, flip=False):
                return b"png-bytes", 300

            def peer_ping(self):
                return {"v": 1, "host": "mac"}

            def note_peer(self):
                self.noted += 1

            def computers(self):
                return {"pc": True, "mac": True}
        p = P()
        httpd = srv.serve(p, "tok", "127.0.0.1", 0, peer_token="ptok") if "peer_token" in srv.serve.__code__.co_varnames else None
        if httpd is None:
            self.skipTest("this server has no peer token argument")
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", "/frame.png?mode=weather&o=landscape", headers={"Authorization": "Bearer tok"})
            r = c.getresponse(); r.read()
            self.assertEqual(r.getheader("X-InkDock-Computers"), "pc=1 mac=1")
        finally:
            httpd.shutdown()


class CoverTest(unittest.TestCase):
    """The library entry's cover: inline in the scriptlet, within the 6 header lines SH_Integration reads."""

    def test_committed_cover_is_the_drawn_one_in_kindle_greys(self):
        from inkdock import cover
        img = Image.open(cover.COVER)
        self.assertEqual(img.size, (600, 800))
        self.assertLess(cover.COVER.stat().st_size, 20_000)        # small: it travels inline in a shell comment
        self.assertEqual(Image.open(BytesIO(cover.render())).size, img.size)
        self.assertTrue(set(img.convert("L").getdata()) <= {v * 17 for v in range(16)})

    def test_library_scriptlets_carry_it(self):
        import base64
        with tempfile.TemporaryDirectory() as d:
            bundle.build_auto(Path(d))
            lines = (Path(d) / "documents" / "InkDock.sh").read_text(encoding="utf-8").splitlines()
        icon = [i for i, line in enumerate(lines[:6]) if line.startswith("# Icon: data:image/png;base64,")]
        self.assertEqual(len(icon), 1)
        png = base64.b64decode(lines[icon[0]].split(",", 1)[1])
        self.assertEqual(Image.open(BytesIO(png)).size, (600, 800))
        self.assertEqual(lines[0], "#!/bin/sh")
        self.assertIn("# DontUseFBInk", lines[:6])
        self.assertIn('exec sh /mnt/us/inkdock/inkdock.sh autostart', lines)

    def test_kpm_build_puts_it_in(self):
        text = (ROOT / "scripts" / "make-kpkg.sh").read_text(encoding="utf-8")
        self.assertIn("kindle/cover.png", text)
        self.assertIn("# Icon: data:image/png;base64,", text)


class KpmPackageTest(unittest.TestCase):
    """kindle/kpm/ is the source of the KPM package (scripts/make-kpkg.sh). Checked offline: the build itself downloads kpm-helper.py."""
    KPM = ROOT / "kindle" / "kpm"

    def test_manifest(self):
        m = json.loads((self.KPM / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m["manifest_version"], 2)
        self.assertEqual(m["id"], "inkdock")
        self.assertRegex(m["id"], r"^[a-z0-9_-]+$")
        self.assertTrue(m["name"].strip())
        self.assertEqual(m["dependencies"], [])
        self.assertTrue(set(m["supported_platforms"]) <= {"kindle", "kindle5", "kindlepw2", "kindlehf"})
        self.assertNotIn("kindle", m["supported_platforms"])   # firmware 5.x only

    def test_hooks_and_scriptlet(self):
        for name in ("install.sh", "uninstall.sh", "launch.sh", "scriptlets/InkDock.sh"):
            text = (self.KPM / name).read_text(encoding="utf-8")
            self.assertTrue(text.startswith("#!/bin/sh\n"), name)
            self.assertNotIn("\r", text, name)
            self.assertNotRegex(text, r"mntroot|/etc/|/usr/(?!sbin/eips)", name)   # never the root filesystem
        self.assertIn("/var/local/kmc/bin/kpm launch inkdock", (self.KPM / "scriptlets/InkDock.sh").read_text(encoding="utf-8"))
        self.assertFalse((self.KPM / "rootfs").exists() or (self.KPM / "startup.sh").exists())   # reserved by KPM

    def test_install_reads_the_client_version_format(self):
        # install.sh compares INKDOCK_VERSION lines; the client must still carry one in the form it parses
        self.assertRegex((ROOT / "kindle/inkdock/inkdock.sh").read_text(encoding="utf-8"), r'(?m)^INKDOCK_VERSION="\d{8}\.\d+"')


if __name__ == "__main__":
    unittest.main(verbosity=2)


class GuiPanel(unittest.TestCase):
    def setUp(self):
        import json as _j, urllib.request as _u
        from inkdock import config, gui
        from inkdock.hub import Hub
        self.j, self.u, self.gui = _j, _u, gui
        self.hub = Hub(config.load(None), use_mock=True)
        d = Path(tempfile.mkdtemp()); gui.STORE = d / "o.json"; gui.TOKEN_FILE = d / "tok"; self.tok = gui.panel_token()
        self.httpd = gui.start(self.hub, "192.168.15.200", 0) or None
        if self.httpd is None:   # port 0 is refused by start's OSError path only if busy; bind manually
            self.skipTest("cannot bind")
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown(); self.httpd.server_close()

    def _post(self, path, body, header=True):
        req = self.u.Request(self.base + path, self.j.dumps(body).encode(), ({"X-InkDock": "1", "Cookie": f"inkdock={self.tok}"} if header else {}), method="POST")
        try:
            return self.j.loads(self.u.urlopen(req).read())
        except Exception as e:
            return {"error": getattr(e, "code", str(e))}

    def _get(self, path):
        req = self.u.Request(self.base + path, headers={"Cookie": f"inkdock={self.tok}"})
        try:
            return self.j.loads(self.u.urlopen(req).read())
        except Exception as e:
            return {"error": getattr(e, "code", str(e))}

    def test_a_preview_is_not_counted_as_kindle_traffic_and_ignores_the_pin(self):
        self.hub.prerender_on = True
        before = self.hub.last_req
        self.u.urlopen(self.u.Request(self.base + "/preview/weather.png", headers={"Cookie": f"inkdock={self.tok}"})).read()
        self.assertEqual(self.hub.last_req, before)
        self.assertEqual(self.hub._demand, {})
        self.hub.pinned = ("agenda", time.monotonic() + 300)
        self.assertEqual(self.hub.frame_response("weather", True, preview=True)[2], "weather")
        self.hub.prerender_on = False
        self.assertEqual(self.hub.frame_response("weather", True)[2], "agenda")       # the Kindle itself still follows the pin
        self.assertEqual(self.hub.last_req[2], "agenda")

    def test_wireless_refresh_queues_work_without_starting_pc_sampling(self):
        from unittest.mock import patch
        self.hub.mock = False
        self.hub.cache[("weather", True, False)] = (time.monotonic(), b"old")
        self.hub._last["weather"] = time.monotonic()
        with patch("inkdock.tailnet.enabled", return_value=True), patch("inkdock.peer.relay_refresh", return_value=True):
            result = self.gui._action(self.hub, "wireless_refresh")
        self.assertIn("trusted peer", result)
        self.assertFalse(self.hub.cache)
        self.assertEqual(self.hub._last["weather"], 0.0)
        self.assertIsNone(self.hub._pc_thread)           # only the Kindle's later pull may start sampling
        page = (ROOT / "inkdock" / "gui.html").read_text(encoding="utf-8")
        self.assertIn("Request wireless update", page)

    def test_client_update_queues_only_the_restricted_pull(self):
        from unittest.mock import patch
        self.hub.mock = False
        self.assertFalse(self.hub.client_update_pending())
        with patch("inkdock.tailnet.enabled", return_value=True), patch("inkdock.peer.relay_client_update", return_value=True):
            result = self.gui._action(self.hub, "client_update")
        self.assertIn("trusted peer", result)
        self.assertTrue(self.hub.client_update_pending())
        data, digest = self.hub.client_update()
        self.assertTrue(data.startswith(b"#!/bin/sh\n"))
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertIsNone(self.hub._pc_thread)
        page = (ROOT / "inkdock" / "gui.html").read_text(encoding="utf-8")
        self.assertIn("Update Kindle client", page)

    def test_kindle_files_are_a_mounted_usb_only_allowlist(self):
        """The panel may edit exactly four profiles and view the log, never arbitrary Kindle paths."""
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "Kindle" / "inkdock"; root.mkdir(parents=True)
            (root / "auto.conf").write_bytes(b"AUTO_USB=wired\n")      # bytes: the Kindle's files have Unix line endings, on every host
            (root / "tailnet.conf").write_bytes(b"LINK=tailnet\n")
            (root / "inkdock.log").write_bytes(b"dashboard started\n")
            with patch("inkdock.wired.kindle_drive", return_value=str(root.parent)):
                listed = self._get("/api/kindle-files")
                self.assertTrue(listed["mounted"])
                self.assertEqual({f["name"] for f in listed["files"]}, {"tailnet.conf", "auto.conf", "wired.conf", "away.conf", "inkdock.log"})
                self.assertEqual(self._get("/api/kindle-files/tailnet.conf")["content"], "LINK=tailnet\n")
                self.assertTrue(self._post("/api/kindle-files", {"name": "tailnet.conf", "content": "LINK=tailnet\nCHARGING_REFRESH=10\n"})["ok"])
                self.assertEqual((root / "tailnet.conf").read_bytes(), b"LINK=tailnet\nCHARGING_REFRESH=10\n")
                self.assertEqual(self._post("/api/kindle-files", {"name": "inkdock.log", "content": "erase"})["error"], 400)
                self.assertEqual(self._get("/api/kindle-files/../secrets/token")["error"], 400)
                (root / "inkdock.sh").write_text("old client\n")
                result = self._post("/api/action", {"name": "install_client_usb"})["result"]
                self.assertIn("installed", result)
                self.assertTrue((root / "inkdock.sh").read_bytes().startswith(b"#!/bin/sh\n"))
                self.assertEqual((root / "inkdock.sh.prev").read_text(), "old client\n")
        with patch("inkdock.wired.kindle_drive", return_value=None):
            self.assertFalse(self._get("/api/kindle-files")["mounted"])

    def test_status_preview_settings_pin_and_security(self):
        def get(path):
            return self.u.urlopen(self.u.Request(self.base + path, headers={"Cookie": f"inkdock={self.tok}"})).read()
        try:
            self.u.urlopen(self.base + "/api/status"); self.fail("no cookie must be refused")
        except Exception as e:
            self.assertEqual(getattr(e, "code", None), 401)
        st = self.j.loads(get("/api/status"))
        self.assertIn("link", st); self.assertIn("modes", st)
        self.assertEqual(st["client"]["version"], "")                  # no Kindle has asked yet
        self.hub.note_client("20261105")
        self.assertEqual(self.j.loads(get("/api/status"))["client"]["version"], "20261105")
        self.hub.note_client("")
        png = get("/preview/weather.png?orient=portrait")
        self.assertTrue(all(isinstance(c["name"], str) for c in self.j.loads(get("/api/security"))))
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertTrue(self._post("/api/config", {"key": "smart.enabled", "value": False})["ok"])
        self.assertFalse(self.hub.cfg["smart"]["enabled"])
        self.assertIn("smart.enabled", self.gui.STORE.read_text())
        self._post("/api/config", {"key": "refresh.bus", "value": 45}); self.assertEqual(self.hub.refresh["bus"], 45)
        self._post("/api/pin", {"mode": "agenda", "minutes": 5}); self.assertEqual(self.hub._auto_mode(), "agenda")
        self._post("/api/pin", {"mode": None}); self.assertIsNone(self.hub.pinned)
        self.assertEqual(self._post("/api/pin", {"mode": "auto"})["error"], 400)         # auto has no picture of its own
        self.assertEqual(self._post("/api/pin", {"mode": "nonsense"})["error"], 400)
        self.assertIsNone(self.hub.pinned)
        self.assertIn("refresh.calendar", self.j.loads(get("/api/config")))              # the Calendar tab's own refresh is editable
        self.assertEqual(self._post("/api/config", {"key": "refresh.calendar", "value": 120})["value"], 120)
        self.assertEqual(self.hub.refresh["calendar"], 120)
        health = self.j.loads(get("/api/health"))
        self.assertIn(health["state"], ("ok", "waiting", "problem"))
        self.assertTrue(all({"id", "ok", "title", "fix"} <= set(i) for i in health["items"]))
        cfg = self.j.loads(get("/api/config"))
        self.assertTrue(all("group" in f and "label" in f for f in cfg.values()))      # the page builds its cards from these
        self.assertEqual(self._post("/api/calview", {"view": "week"})["view"], "week")
        self.assertEqual(self.hub.cal_view, "week")
        r = self._post("/api/carousel", {"order": ["calendar", "weather", "performance"], "enabled": ["calendar", "performance"]})
        self.assertEqual(r["active"][:2], ["calendar", "performance"])                    # dragged order + switched-off views are applied
        self.assertEqual(self.hub.carousel()[:2], ["calendar", "performance"])
        self.assertIn("calendar", self.gui.STORE.read_text())                             # and remembered
        self.assertEqual(self._post("/api/carousel", {"order": ["auto"], "enabled": []})["error"], 400)   # cannot switch everything off
        self.assertIn("nothing", self._post("/api/action", {"name": "resume"})["result"])   # nothing mounted here: harmless, caches cleared
        self.assertEqual(self._post("/api/config", {"key": "smart.enabled", "value": True}, header=False)["error"], 403)   # CSRF guard
        self.assertEqual(self._post("/api/config", {"key": "server.port", "value": 1})["error"], 400)                     # not an editable key


class Handback(unittest.TestCase):
    """`python -m inkdock handback` and the panel's Resume: leave a fresh note and eject, retrying an ignored eject."""

    def _drive(self):
        d = tempfile.mkdtemp()
        (Path(d) / "inkdock").mkdir()
        (Path(d) / "inkdock" / "keep").write_text("", encoding="utf-8")        # what Menu > USB drive leaves
        return d

    def _patched(self, d, present, ejects, notes, eject_works_on=None):
        """Stubs for the drive, the eject and the note: nothing here can touch a real Kindle. `present` says whether the drive is still there."""
        import contextlib
        from unittest.mock import patch

        def eject(drive):
            ejects.append(drive)
            if eject_works_on is not None and len(ejects) >= eject_works_on:
                present["v"] = False
            return True
        stack = contextlib.ExitStack()
        stack.enter_context(patch.object(wired, "kindle_drive", lambda label="Kindle": d if present["v"] else None))
        stack.enter_context(patch.object(wired, "eject", eject))
        stack.enter_context(patch.object(wired, "write_note", lambda drive, host="pc": notes.append(host)))
        stack.enter_context(patch.object(wired, "EJECT_WAIT", 0.0))
        stack.enter_context(patch.object(wired.time, "sleep", lambda s: None))
        return stack

    def test_it_drops_keep_writes_a_fresh_note_every_round_and_retries_an_ignored_eject(self):
        d, present, ejects, notes = self._drive(), {"v": True}, [], []
        with self._patched(d, present, ejects, notes, eject_works_on=2):       # the first eject is ignored, the second works
            ok, message = wired.handback(d, gap=0)
        self.assertTrue(ok)
        self.assertIn("on try 2", message)
        self.assertEqual((len(ejects), notes), (2, ["pc", "pc"]))              # a note per round: the Kindle trusts only a young one
        self.assertFalse((Path(d) / "inkdock" / "keep").exists())

    def test_it_gives_up_after_the_attempts_and_says_how_to_finish_by_hand(self):
        d, present, ejects, notes = self._drive(), {"v": True}, [], []
        with self._patched(d, present, ejects, notes):                           # never ejects
            ok, message = wired.handback(d, attempts=3, gap=0)
        self.assertFalse(ok)
        self.assertEqual(len(ejects), 3)
        self.assertIn("would not eject after 3 tries", message)
        self.assertIn("by hand", message)

    def test_an_eject_that_finishes_late_ends_the_retries_quietly(self):
        from unittest.mock import patch
        d, present, ejects, notes = self._drive(), {"v": True}, [], []
        with self._patched(d, present, ejects, notes):
            with patch.object(wired.time, "sleep", lambda s: present.__setitem__("v", False)):   # the drive goes while we wait between rounds
                ok, message = wired.handback(d, gap=1)
        self.assertTrue(ok)
        self.assertEqual((len(ejects), len(notes)), (1, 1))                      # no second round, no write to a drive that is gone

    def test_no_mounted_kindle_writes_and_ejects_nothing(self):
        d, present, ejects, notes = self._drive(), {"v": False}, [], []
        with self._patched(d, present, ejects, notes):
            ok, message = wired.handback()
        self.assertEqual((ok, ejects, notes), (False, [], []))
        self.assertIn("no mounted", message)
        self.assertTrue((Path(d) / "inkdock" / "keep").exists())                   # untouched

    def test_the_command_prints_the_message_and_returns_the_exit_code(self):
        import contextlib
        import importlib
        import io
        from unittest.mock import patch
        m = importlib.import_module("inkdock.__main__")
        for result, code in (((True, "left the note on E: and ejected it"), 0), ((False, "it would not eject"), 1)):
            buf = io.StringIO()
            with patch.object(wired, "handback", lambda drive=None, attempts=None, gap=None: result), contextlib.redirect_stdout(buf):
                self.assertEqual(m.cmd_handback(argparse.Namespace(attempts=None)), code)
            self.assertIn(result[1], buf.getvalue())


class DoctorCommand(unittest.TestCase):
    def test_it_prints_the_clock_in_utc_so_two_computers_can_be_compared(self):
        from inkdock import doctor
        with tempfile.TemporaryDirectory() as d:
            lines: list[str] = []
            doctor.run({}, Path(d), lines.append)
            clock = [x for x in lines if x.startswith("clock:")]
            self.assertEqual(len(clock), 1)
            self.assertRegex(clock[0], r"clock:\s+\d{4}-\d\d-\d\d \d\d:\d\d:\d\d UTC")

    def test_warns_about_a_cert_near_expiry_and_a_missing_venv(self):
        from inkdock import certs, doctor
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cert, _key, _fp = certs.make_cert(root / "secrets" / "wired", ["127.0.0.1"], 30)       # valid for 30 days: under the 180-day line
            self.assertIn(doctor.cert_days_left(cert), (29, 30))
            lines: list[str] = []
            doctor.run({}, root, lines.append)
            text = "\n".join(lines)
            self.assertIn("pinned certificate expires in", text)
            self.assertIn("is missing", text)                                    # no .venv in the temp root
            far = doctor.cert_days_left(cert, now=time.time() + 40 * 86400)
            self.assertLess(far, 0)

    def test_no_warning_for_a_long_lived_cert_and_a_present_venv(self):
        from inkdock import certs, doctor
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            certs.make_cert(root / "secrets" / "wired", ["127.0.0.1"], 3650)
            py = doctor.venv_python(root)
            py.parent.mkdir(parents=True); py.write_text("")
            lines: list[str] = []
            doctor.run({}, root, lines.append)
            self.assertFalse([x for x in lines if x.startswith("WARNING")])

    def test_output_contains_no_secrets(self):
        import io
        from inkdock import certs, doctor
        with tempfile.TemporaryDirectory() as d:
            root, shared = Path(d), Path(d) / "shared"
            shared.mkdir()
            token, feed, title = "t0k" * 13, "https://example.invalid/" + "f33d" * 6 + ".ics", "Made-up private appointment"
            (root / "secrets").mkdir()
            (root / "secrets" / "token").write_text(token + "\n", encoding="utf-8")
            cert, key, fingerprint = certs.make_cert(root / "secrets" / "wired", ["127.0.0.1"], 30)
            (shared / "canvas_feed").write_text(feed + "\n", encoding="utf-8")
            (shared / "calendar.json").write_text(json.dumps({"events": [{"title": title}], "reminders": []}), encoding="utf-8")
            (shared / "shared.toml").write_text("[units]\ntemperature = 'celsius'\n", encoding="utf-8")
            cfg = {"sync": {"dir": str(shared)}, "location": {"timezone": "Not/AZone"}, "assignments": {"feed": feed},
                   "server": {"token_file": "secrets/token"}, "wired": {"tls_cert": "secrets/wired/server.pem"}, "calendar": {"source": "snapshot"}}
            lines: list[str] = []
            self.assertEqual(doctor.run(cfg, root, lines.append), 0)
            text = "\n".join(lines)
            for secret in (token, feed, "f33d", title, key.read_text(encoding="utf-8")[40:80], "PRIVATE KEY"):
                self.assertNotIn(secret, text)
            import hashlib
            self.assertIn(hashlib.sha256(token.encode()).hexdigest()[:8], text)              # a short fingerprint, so two machines can be compared
            self.assertIn(fingerprint, text)
            self.assertIn("NOT A KNOWN ZONE", text)
            self.assertIn("calendar.json: ", text)
            self.assertNotIn("absent", text.split("calendar.json: ")[1].splitlines()[0])
            cfg["sync"] = {}
            cfg["calendar"] = {}
            lines.clear()
            doctor.run({**cfg, "server": {"token_file": "nope"}}, root, lines.append)         # nothing configured: says so, does not crash
            self.assertIn("NOT SET", "\n".join(lines))
            self.assertIn("token:     missing", "\n".join(lines))

    def test_the_watcher_beside_the_live_server_is_called_out_on_a_mac(self):
        from unittest.mock import patch
        from inkdock import doctor
        both = type("R", (), {"stdout": "123\t0\tcom.inkdock.watch-kindle\n456\t0\tcom.inkdock.serve-wired\n", "returncode": 0})()
        with patch.object(doctor.sys, "platform", "darwin"), patch.object(doctor.subprocess, "run", lambda *a, **k: both):
            self.assertTrue(any("WARNING" in line for line in doctor._autostart()))       # faked platform; real launchd is checked by hand
        only = type("R", (), {"stdout": "456\t0\tcom.inkdock.serve-wired\n", "returncode": 0})()
        with patch.object(doctor.sys, "platform", "darwin"), patch.object(doctor.subprocess, "run", lambda *a, **k: only):
            self.assertFalse(any("WARNING" in line for line in doctor._autostart()))

    def test_health_reports_an_unset_sync_folder(self):
        from inkdock import config, gui
        from inkdock.hub import Hub
        base = {k: dict(v) for k, v in config.DEFAULTS.items()}
        base["sync"], base["calendar"] = {}, {"source": "snapshot"}
        items = {i["id"]: i for i in gui.health(Hub(base, use_mock=True), "127.0.0.1")["items"]}
        self.assertIsNone(items["sync"]["ok"])                                                # information, not an alarm
        self.assertIn("No shared folder", items["sync"]["title"])
        with tempfile.TemporaryDirectory() as d:
            snap = Path(d) / "calendar.json"
            base["sync"], base["calendar"] = {"dir": d}, {"source": "snapshot", "snapshot": str(snap)}
            self.assertIn("No calendar", {i["id"]: i for i in gui.health(Hub(base, use_mock=True), "127.0.0.1")["items"]}["sync"]["title"])
            snap.write_text("{}", encoding="utf-8")
            old = time.time() - 7 * 3600
            os.utime(snap, (old, old))
            self.assertIn("old", {i["id"]: i for i in gui.health(Hub(base, use_mock=True), "127.0.0.1")["items"]}["sync"]["title"])
            os.utime(snap, None)
            self.assertNotIn("sync", {i["id"] for i in gui.health(Hub(base, use_mock=True), "127.0.0.1")["items"]})
        base["sync"] = {"dir": str(Path(d) / "gone")}
        self.assertIn("not there", {i["id"]: i for i in gui.health(Hub(base, use_mock=True), "127.0.0.1")["items"]}["sync"]["title"])

    def test_the_panel_port_comes_from_the_config(self):
        import inkdock.__main__ as m
        from inkdock import gui, launcher
        seen = []
        d = Path(tempfile.mkdtemp())
        (d / "config.toml").write_text("[gui]\nport = 9191\n", encoding="utf-8")
        with self.__class__._patch(launcher, "ensure_server", lambda port=8787, wait=25.0: seen.append(port) or True), \
             self.__class__._patch(gui, "panel_token", lambda: "tok"):
            self.assertEqual(m.cmd_gui(argparse.Namespace(config=str(d / "config.toml"), print_url=True)), 0)
        self.assertEqual(seen, [9191])

    @staticmethod
    def _patch(obj, name, value):
        from unittest.mock import patch
        return patch.object(obj, name, value)


class UnifiedCalendarAndNowPlaying(unittest.TestCase):
    def _hub(self):
        from inkdock import config, hub
        h = hub.Hub(config.load(None), use_mock=True, host="mac")
        h.CAL_VIEW_FILE = Path(tempfile.mkdtemp()) / "view"
        h.cal_view = "day"
        return h

    def test_mock_events_use_the_same_zone_as_the_clock_when_none_is_configured(self):
        from inkdock import config, hub
        cfg = {k: dict(v) for k, v in config.DEFAULTS.items()}
        cfg["location"]["timezone"] = ""
        h = hub.Hub(cfg, use_mock=True)
        ctx = h._ctx("calendar", True)
        self.assertEqual(ctx.now.utcoffset(), datetime.now().astimezone().utcoffset())
        self.assertEqual(ctx.cal.events[0].start.utcoffset(), ctx.now.utcoffset())
        self.assertEqual(ctx.assign.items[0].due.utcoffset(), ctx.now.utcoffset()) if getattr(ctx.assign, "items", None) else None

    def test_a_canvas_feed_alone_keeps_the_calendar_tab_available(self):
        from inkdock import config, hub
        with tempfile.TemporaryDirectory() as d:
            feed = Path(d) / "feed.txt"
            feed.write_text("https://example.invalid/feed.ics\n", encoding="utf-8")
            base = {k: dict(v) for k, v in config.DEFAULTS.items()}
            base["calendar"]["source"] = "none"
            base["pc"]["enabled"] = False
            base["assignments"] = NO_FEED
            self.assertFalse(hub.Hub(base)._calendar_data_available())
            self.assertFalse(hub.Hub(base).calendar_available())
            base["assignments"] = {"feed": "https://example.invalid/feed.ics"}
            h = hub.Hub(base)
            h._ensure = lambda *a, **k: None
            self.assertFalse(h._calendar_data_available())
            self.assertTrue(h.calendar_available())
            h.prerender_on = False
            h.cal_view = "day"
            self.assertTrue(h.frame_response("calendar", True)[0].startswith(b"\x89PNG"))   # the tab still renders with no calendar

    def test_toggle_zone_and_segments(self):
        from inkdock import modes_cal
        for land in (True, False):
            x0, y0, x1, y1 = modes_cal.zone(land)
            self.assertTrue(0 < x0 < 100 and x1 > 900 and y1 < 200)
            mid_y = (y0 + y1) // 2
            picked = [modes_cal.segment_at(land, x0 + (x1 - x0) * (2 * i + 1) // 8, mid_y) for i in range(4)]
            self.assertEqual(picked, list(modes_cal.VIEWS))
            self.assertIsNone(modes_cal.segment_at(land, 500, y1 + 50))      # below the bar: an ordinary tap

    def test_tapping_the_toggle_switches_view_and_the_frame_follows(self):
        from inkdock import modes_cal
        h = self._hub()
        x0, y0, x1, y1 = modes_cal.zone(True)
        png_day, _, mode = h.frame_response("calendar", True)
        self.assertEqual(mode, "calendar")
        self.assertEqual(h.hotspot("calendar", True), f"{x0},{y0},{x1},{y1}")
        week_x = x0 + (x1 - x0) * 3 // 8
        png_week, _, _ = h.frame_response("calendar", True, tap=(week_x, (y0 + y1) // 2))
        self.assertEqual((h.cal_view, h.tap_result.value), ("week", "hit"))
        self.assertNotEqual(png_day, png_week)
        h.frame_response("calendar", True, tap=(500, 800))
        self.assertEqual((h.cal_view, h.tap_result.value), ("week", "miss"))   # outside the bar: view unchanged, ordinary tap
        self.assertEqual(h._load_cal_view(), "week")                           # remembered

    def test_mac_performance_uses_the_shared_media_card(self):
        from unittest import mock as um
        from inkdock import modes_media
        h = self._hub()
        with um.patch.object(modes_media, "draw_media_card", wraps=modes_media.draw_media_card) as card:
            png, _, _ = h.frame_response("performance", True)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertTrue(card.called)


class AgendaReminders(unittest.TestCase):
    def _rems(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        from inkdock.calendar_src import Reminder
        now = datetime(2026, 11, 4, 12, 0, tzinfo=ZoneInfo("UTC"))
        mk = lambda t, days, hh=None, pr=0, lst="Things To Do": Reminder(
            t, (now + timedelta(days=days)).replace(hour=hh or 0, minute=0) if days is not None else None, hh is not None, lst, pr)
        return now, [mk("late a", -9, 9, 1), mk("late b", -2), mk("today", 0, 17), mk("tomorrow", 1, 8), mk("wed", 3, 9)] + \
               [mk(f"nodate {i}", None) for i in range(5)]

    def test_groups_labels_and_summary(self):
        from inkdock import modes_calendar as mi
        now, rems = self._rems()
        groups = dict(mi._rem_groups(rems, now.date()))
        self.assertEqual({g: len(v) for g, v in groups.items()}, {"OVERDUE": 2, "TODAY": 1, "TOMORROW": 1, "THIS WEEK": 1, "NO DATE": 5})
        self.assertEqual(mi._rem_when(rems[0], now.date(), False), ("9 d late", True))
        self.assertEqual(mi._rem_when(rems[1], now.date(), False), ("2 d late", True))
        self.assertEqual(mi._rem_when(rems[2], now.date(), False), ("5p", False))
        self.assertEqual(mi._rem_priority(rems[0]), "High")
        self.assertEqual(mi._rem_summary(rems, now.date()), "10 open  ·  2 overdue")

    def test_agenda_renders_with_many_reminders_in_both_orientations(self):
        from inkdock import mock
        from inkdock.calendar_src import CalendarData
        from inkdock.modes import Ctx
        from inkdock import modes_calendar as mi
        now, rems = self._rems()
        rems = rems * 6                                    # far more than fit: the panel must truncate, not overflow or crash
        for land in (True, False):
            ctx = Ctx({"units": {}, "location": {"timezone": "UTC"}}, now, land, weather=mock.weather(now.date()),
                      cal=CalendarData([], rems))
            img = mi.agenda(ctx)
            self.assertEqual(img.size, ctx.size)


class CarouselFromTheHost(unittest.TestCase):
    def _hub(self):
        from inkdock import config, hub
        return hub.Hub(config.load(None), use_mock=True, host="mac")

    def test_default_order_and_edits(self):
        h = self._hub()
        self.assertEqual(h.carousel(), ["auto", "performance", "weather", "bus", "calendar"])
        h.cfg["carousel"] = {"order": ["calendar", "weather", "bogus"], "enabled": ["calendar", "performance", "weather", "x"]}
        self.assertEqual(h.carousel(), ["calendar", "weather", "performance"])          # bad names dropped, missing ones appended (off)
        items = {i["id"]: i["enabled"] for i in h.carousel_items()}
        self.assertEqual(set(items), set(h.CAROUSEL_ALL))
        h.cfg["carousel"] = {"order": [], "enabled": []}
        self.assertEqual(h.carousel(), ["auto"])                                          # never empty: the Kindle always has somewhere to go

    def test_server_sends_it_with_every_picture(self):
        import http.client, threading
        from inkdock import server
        h = self._hub()
        h.cfg["carousel"] = {"order": ["weather", "auto", "calendar"], "enabled": ["weather", "auto", "calendar"]}
        httpd = server.serve(h, "tok", "127.0.0.1", 0, "", "", True)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1])
            c.request("GET", "/frame.png?mode=weather&orient=landscape&flip=0", headers={"Authorization": "Bearer tok"})
            r = c.getresponse(); r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual(r.getheader("X-InkDock-Carousel"), "weather,auto,calendar")
        finally:
            httpd.shutdown(); httpd.server_close()


class WindowsCompat(unittest.TestCase):
    """Runs the Windows branches of the new code on any OS by faking sys.platform and the OS commands. This cannot prove the real
    PowerShell/Edge/UAC behaviour (that stays UNVERIFIED until run on a PC) but it catches crashes, wrong arguments and POSIX-only calls."""

    def setUp(self):
        from unittest import mock as um
        self.um = um
        self.win = um.patch.object(sys, "platform", "win32")
        self.win.start()
        self.addCleanup(self.win.stop)

    def _run_stub(self, forbidden=("sysctl", "networksetup", "osascript", "launchctl", "diskutil", "ifconfig", "ioreg")):
        calls = []

        def fake(cmd, *a, **k):
            calls.append(cmd)
            if cmd[0] in forbidden:
                raise AssertionError(f"POSIX-only command on Windows: {cmd[0]}")
            out = ('{"Name":"Ethernet 3","InterfaceDescription":"Remote NDIS Compatible Device"}' if cmd[0] == "powershell" else "")
            return type("R", (), {"stdout": out, "stderr": "", "returncode": 0})()
        return fake, calls

    def test_adapter_discovery_uses_powershell_and_parses_json(self):
        from inkdock import gui
        fake, calls = self._run_stub()
        with self.um.patch.object(gui.subprocess, "run", fake):
            ad = gui._adapter()
        self.assertEqual((ad["found"], ad["name"]), (True, "Ethernet 3"))
        self.assertEqual(calls[0][0], "powershell")

    def test_security_and_health_make_no_posix_calls(self):
        from inkdock import config, gui, hub
        fake, calls = self._run_stub()
        h = hub.Hub(config.load(None), use_mock=True, host="pc")
        with self.um.patch.object(gui.subprocess, "run", fake):
            sec = gui.security("192.168.15.200", 8787)
            health = gui.health(h, "192.168.15.200")
            st = gui.status(h, "192.168.15.200")
        self.assertTrue(any("Windows Firewall" in c["name"] for c in sec))
        self.assertIn(health["state"], ("ok", "waiting", "problem"))
        self.assertNotIn("gpu_pct", st["sensors"])               # the Mac-only sensors are not touched
        self.assertIn("cpu_pct", st["sensors"])

    def test_repair_runs_the_existing_elevating_script(self):
        from inkdock import gui
        launched = []
        with self.um.patch.object(gui.subprocess, "Popen", lambda cmd, **k: launched.append(cmd)), \
             self.um.patch.object(gui, "_adapter", lambda: {"found": True, "name": "Ethernet 3", "device": "Ethernet 3"}):
            msg = gui._repair_link("192.168.15.200")
        self.assertIn("administrator", msg)
        self.assertEqual(launched[0][:3], ["cmd", "/c", "start"])
        self.assertTrue(launched[0][-1].endswith("wired-setup.bat"))

    def test_launcher_starts_the_server_detached_and_opens_an_edge_app_window(self):
        from inkdock import launcher
        popen = []
        ups = iter([False, False, True])
        with self.um.patch.object(launcher, "_up", lambda port: next(ups, True)), \
             self.um.patch.object(launcher.subprocess, "Popen", lambda cmd, **k: popen.append((cmd, k))), \
             self.um.patch.object(launcher.time, "sleep", lambda s: None):
            self.assertTrue(launcher.ensure_server(wait=5))
        cmd, kw = popen[0]
        self.assertEqual(cmd[1:], ["-m", "inkdock", "serve", "--wired"])
        self.assertEqual(kw["creationflags"], 0x00000008 | 0x08000000)       # DETACHED_PROCESS | CREATE_NO_WINDOW: no console window
        popen.clear()
        edge = Path(tempfile.mkdtemp()) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        edge.parent.mkdir(parents=True); edge.write_text("")
        env = {"ProgramFiles(x86)": str(edge.parents[3]), "ProgramFiles": "", "LocalAppData": ""}
        with self.um.patch.dict(launcher.os.environ, env), self.um.patch.object(launcher.subprocess, "Popen", lambda cmd, **k: popen.append(cmd)):
            self.assertTrue(launcher._app_browser("http://127.0.0.1:8787/?k=x"))
        self.assertTrue(popen[0][1].startswith("--app=http://127.0.0.1:8787"))

    def test_mac_only_sensors_degrade_quietly(self):
        from inkdock import mac_sensors
        self.assertEqual(mac_sensors.temperatures(), {})
        self.assertEqual(mac_sensors.fans(), [])

    def test_wired_helpers_do_not_use_the_mac_paths(self):
        from inkdock import wired
        self.assertIsNone(wired.kindle_drive())                  # no drive letters here, and it must not look in /Volumes
        fake, calls = self._run_stub()
        with self.um.patch.object(wired.subprocess, "run", fake):
            wired.eject("E:")
        self.assertEqual(calls[0][0], "powershell")
        self.assertIn("Start-Sleep", calls[0][-1])               # the Shell verb runs inside PowerShell: it must not exit straight away

    def test_panel_reports_a_failed_eject(self):
        from inkdock import gui, wired
        from inkdock.hub import Hub
        hub = Hub({"location": {}}, use_mock=True)
        ejects = []
        with tempfile.TemporaryDirectory() as d, \
             self.um.patch.object(wired, "eject", lambda drive: ejects.append(drive) or True), self.um.patch.object(gui.time, "sleep", lambda s: None), \
             self.um.patch.object(wired, "EJECT_WAIT", 0.0), self.um.patch.object(wired, "HANDBACK_GAP", 0.0):
            with self.um.patch.object(wired, "kindle_drive", lambda label="Kindle": d):         # the call "succeeded" but the drive stayed
                self.assertIn("would not eject", gui._action(hub, "eject"))
                (Path(d) / "inkdock").mkdir()
                ejects.clear()
                self.assertIn("would not eject", gui._action(hub, "resume"))
                self.assertEqual(len(ejects), wired.HANDBACK_ATTEMPTS)                  # Resume now tries again instead of giving up after one
            gone = iter([d, None])
            with self.um.patch.object(wired, "kindle_drive", lambda label="Kindle": next(gone)):
                self.assertIn("ejected", gui._action(hub, "eject"))
            with self.um.patch.object(wired, "kindle_drive", lambda label="Kindle": None):
                self.assertIn("no mounted", gui._action(hub, "eject"))

    def test_launcher_does_not_redirect_output(self):
        from inkdock import launcher
        popen = []
        with self.um.patch.object(launcher.subprocess, "Popen", lambda cmd, **k: popen.append(k)):
            launcher.spawn_server()
        self.assertFalse({"stdout", "stderr", "stdin"} & set(popen[0]))          # pythonw then has no streams, so its output goes to logs/server.log

    def test_restart_spawns_a_replacement_before_exiting(self):
        from inkdock import gui, launcher
        order = []

        class FakeTimer:
            def __init__(self, delay, fn, args):
                self.fn = fn

            def start(self):
                order.append("exit")
        with self.um.patch.object(launcher, "spawn_server", lambda: order.append("spawn")), self.um.patch.object(gui.threading, "Timer", FakeTimer):
            self.assertIn("new server", gui._action(None, "restart"))
        self.assertEqual(order, ["spawn", "exit"])
        order.clear()

        def broken():
            raise OSError("cannot start")
        with self.um.patch.object(launcher, "spawn_server", broken), self.um.patch.object(gui.threading, "Timer", FakeTimer):
            self.assertIn("keeps running", gui._action(None, "restart"))
        self.assertEqual(order, [])                                              # never exit without a replacement
        with self.um.patch.object(launcher, "launchd_managed", lambda: True), self.um.patch.object(gui.threading, "Timer", FakeTimer), \
             self.um.patch.object(launcher, "spawn_server", lambda: order.append("spawn")):
            self.assertIn("launchd", gui._action(None, "restart"))
        self.assertEqual(order, ["exit"])                                        # launchd does the starting on a Mac with the agent

    @unittest.skipUnless(sys.platform == "win32", "runs pythonw for real; only a PC can answer this")
    def test_a_real_pythonw_under_the_launcher_flags_has_no_output_streams(self):
        with tempfile.TemporaryDirectory() as d:
            out, script = Path(d) / "out.txt", Path(d) / "probe.py"
            script.write_text("import os, sys\nopen(os.environ['INKDOCK_PW_OUT'], 'w').write(str(sys.stdout is None and sys.stderr is None))\n", encoding="utf-8")
            subprocess.Popen([str(Path(sys.executable).with_name("pythonw.exe")), str(script)], creationflags=0x00000008 | 0x08000000, close_fds=True,
                             env={**os.environ, "INKDOCK_PW_OUT": str(out)})
            for _ in range(60):
                if out.exists() and out.stat().st_size:
                    break
                time.sleep(0.25)
            self.assertEqual(out.read_text(encoding="utf-8"), "True")


class WeatherPace(unittest.TestCase):
    def test_the_weather_view_repaints_every_minute_when_nothing_plays(self):
        from inkdock import hub
        self.assertEqual(hub.VIEWS["weather"][1], 60)


class SharedFolderSync(unittest.TestCase):
    """Canvas feed, shared.toml and control-panel settings travel through a cloud-synced folder (iCloud/OneDrive)."""

    def _cfg(self, d, **extra):
        return {"calendar": {"snapshot": str(Path(d) / "calendar.json")}, **extra}

    def test_canvas_feed_falls_back_to_the_synced_folder(self):
        from inkdock import assignments
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "canvas_feed").write_text("# note\nhttps://example.invalid/feed.ics\n", encoding="utf-8")
            cfg = self._cfg(d, assignments={"feed_file": str(Path(d) / "missing")})
            self.assertEqual(assignments.feed_source(cfg), "https://example.invalid/feed.ics")
            self.assertEqual(assignments.feed_source({"assignments": {"feed": "x", "feed_file": "nope"}}), "x")

    def test_shared_toml_sits_under_the_local_config_and_never_carries_machine_keys(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "shared.toml").write_text(
                '[units]\ntemperature="celsius"\nwind="kph"\n[calendar]\nweek_start="sunday"\nsource="eventkit"\n[pc]\npresentmon="x"\n',
                encoding="utf-8")
            out = syncdir.merge_shared_toml(self._cfg(d, units={"wind": "mph"}))
            self.assertEqual(out["units"], {"temperature": "celsius", "wind": "mph"})   # local key wins
            self.assertEqual(out["calendar"]["week_start"], "sunday")
            self.assertNotIn("source", out["calendar"])
            self.assertNotIn("pc", out)

    def test_game_detection_tuning_stays_on_the_machine_it_was_set_on(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            cfg = self._cfg(d)
            (Path(d) / "shared.toml").write_text("[smart]\ngpu_threshold = 1\ngame_stop_seconds = 1\nidle_rotation_seconds = 600\n", encoding="utf-8")
            merged = syncdir.merge_shared_toml(cfg)
            self.assertEqual(merged["smart"], {"idle_rotation_seconds": 600})
            for key in ("smart.gpu_threshold", "smart.gpu_start_seconds", "smart.game_stop_seconds"):
                self.assertFalse(syncdir.travels(key), key)
                syncdir.push(cfg, key, 99)
            self.assertTrue(syncdir.travels("smart.idle_rotation_seconds"))
            self.assertFalse((Path(d) / "shared-settings.json").exists())     # nothing was written for them
            (Path(d) / "shared-settings.json").write_text(json.dumps({     # an entry another (older) copy wrote is not applied either
                "smart.gpu_threshold": {"v": 99, "t": time.time()}, "smart.idle_rotation_seconds": {"v": 700, "t": time.time()}}), encoding="utf-8")
            got = {}
            syncdir.pull(cfg, got.__setitem__)
            self.assertEqual(got, {"smart.idle_rotation_seconds": 700})

    def test_panel_changes_travel_newest_wins_and_machine_keys_stay_home(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            cfg = self._cfg(d)
            syncdir.push(cfg, "smart.idle_rotation_seconds", 600)
            syncdir.push(cfg, "wired.auto_eject", True)
            got = {}
            changed = syncdir.pull(cfg, got.__setitem__)
            self.assertEqual(got, {"smart.idle_rotation_seconds": 600})
            self.assertEqual(changed, ["smart.idle_rotation_seconds"])
            self.assertEqual(syncdir.pull(cfg, got.__setitem__), [])         # unchanged file: nothing to do
            (Path(d) / "shared-settings.json").write_text("", encoding="utf-8")   # half-synced: ignored, no crash
            self.assertEqual(syncdir.pull(cfg, got.__setitem__), [])
            syncdir.push(cfg, "smart.idle_rotation_seconds", 900)             # a push never overwrites a file it cannot read ...
            self.assertEqual((Path(d) / "shared-settings.json").read_text(encoding="utf-8"), "")
            old = time.time() - syncdir.UNREADABLE_GRACE - 5
            os.utime(Path(d) / "shared-settings.json", (old, old))            # ... until it has clearly stopped being mid-sync, and a pull heals it
            times = {"smart.idle_rotation_seconds": time.time()}
            syncdir.pull(cfg, got.__setitem__, times, lambda k: 900)
            healed = json.loads((Path(d) / "shared-settings.json").read_text(encoding="utf-8"))
            self.assertEqual(healed["smart.idle_rotation_seconds"]["v"], 900)

    def _write_shared(self, d, **entries):
        (Path(d) / "shared-settings.json").write_text(json.dumps({k.replace("__", "."): e for k, e in entries.items()}), encoding="utf-8")

    def _shared(self, d):
        return json.loads((Path(d) / "shared-settings.json").read_text(encoding="utf-8"))

    def test_a_half_written_file_is_never_overwritten(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            cfg = self._cfg(d)
            syncdir.push(cfg, "units.temperature", "celsius")
            syncdir.push(cfg, "smart.enabled", False)
            path = Path(d) / "shared-settings.json"
            half = path.read_text(encoding="utf-8")[:20]
            path.write_text(half, encoding="utf-8")
            syncdir.push(cfg, "units.time_format", "24h")
            self.assertEqual(path.read_text(encoding="utf-8"), half)
            self.assertEqual([f.name for f in Path(d).iterdir()], ["shared-settings.json"])     # no temporary file left behind

    def test_an_evicted_icloud_file_is_not_mistaken_for_an_empty_one(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            cfg = self._cfg(d)
            (Path(d) / ".shared-settings.json.icloud").write_bytes(b"placeholder")
            syncdir.push(cfg, "units.temperature", "celsius")
            self.assertFalse((Path(d) / "shared-settings.json").exists())
            syncdir.pull(cfg, lambda k, v: None, {"smart.enabled": time.time()}, lambda k: False)
            self.assertFalse((Path(d) / "shared-settings.json").exists())

    def test_an_older_shared_value_does_not_beat_a_newer_local_one(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            now = time.time()
            self._write_shared(d, units__temperature={"v": "fahrenheit", "t": now - 86400})
            got = {}
            self.assertEqual(syncdir.pull(self._cfg(d), got.__setitem__, {"units.temperature": now}), [])
            self.assertEqual(got, {})

    def test_a_newer_shared_value_is_applied(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            now, times, got = time.time(), {"units.temperature": 100.0}, {}
            self._write_shared(d, units__temperature={"v": "celsius", "t": now})
            self.assertEqual(syncdir.pull(self._cfg(d), got.__setitem__, times), ["units.temperature"])
            self.assertEqual(got, {"units.temperature": "celsius"})
            self.assertEqual(times["units.temperature"], now)

    def test_entries_without_a_usable_time_never_win(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            for bad in ("soon", None, True, float("inf"), float("nan")):
                syncdir._seen.clear()
                self._write_shared(d, units__temperature={"v": "celsius", "t": bad})
                got = {}
                self.assertEqual(syncdir.pull(self._cfg(d), got.__setitem__, {}), [], bad)

    def test_a_refused_value_is_not_recorded_as_seen(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            times = {}
            self._write_shared(d, units__temperature={"v": 5, "t": time.time()})
            self.assertEqual(syncdir.pull(self._cfg(d), lambda k, v: False, times), [])
            self.assertEqual(times, {})

    def test_a_lost_local_change_is_pushed_again(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            now = time.time()
            self._write_shared(d, smart__enabled={"v": False, "t": now - 50})   # another computer's key must survive
            times = {"units.temperature": now - 10, "wired.auto_eject": now, "smart.enabled": now - 50}
            values = {"units.temperature": "celsius", "wired.auto_eject": True}
            syncdir.pull(self._cfg(d), lambda k, v: None, times, values.get)
            shared = self._shared(d)
            self.assertEqual(shared["units.temperature"], {"v": "celsius", "t": now - 10})      # the original time, not "now"
            self.assertEqual(shared["smart.enabled"]["v"], False)
            self.assertNotIn("wired.auto_eject", shared)                                        # machine keys still stay home

    def test_healing_is_not_skipped_after_a_local_save_on_an_unchanged_file(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            cfg, now = self._cfg(d), time.time()
            self._write_shared(d, smart__enabled={"v": False, "t": now - 50})
            times = {}
            syncdir.pull(cfg, lambda k, v: None, times, lambda k: None)
            times["units.temperature"] = now                                    # saved while the push could not reach the folder
            syncdir.pull(cfg, lambda k, v: None, times, lambda k: "celsius")
            self.assertEqual(self._shared(d)["units.temperature"]["v"], "celsius")

    def test_a_cloud_folder_that_is_not_there_is_not_recreated(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            gone = Path(d) / "offline"
            cfg = {"sync": {"dir": str(gone)}}
            syncdir.pull(cfg, lambda k, v: None, {"units.temperature": time.time()}, lambda k: "celsius")
            self.assertFalse(gone.exists())

    def _panel(self, d):
        from inkdock import config, gui
        saved = gui.STORE, gui._CFG
        gui.STORE = Path(d) / "local" / "gui-overrides.json"
        self.addCleanup(lambda: (setattr(gui, "STORE", saved[0]), setattr(gui, "_CFG", saved[1])))
        return gui, {**{k: dict(v) for k, v in config.DEFAULTS.items()}, "sync": {"dir": str(Path(d) / "shared")}}

    def test_a_pulled_value_survives_a_restart_and_a_local_edit_beats_an_older_shared_one(self):
        from inkdock import syncdir
        with tempfile.TemporaryDirectory() as d:
            gui, cfg = self._panel(d)
            (Path(d) / "shared").mkdir()
            now = time.time()
            (Path(d) / "shared" / "shared-settings.json").write_text(json.dumps({"units.temperature": {"v": "celsius", "t": now - 100}}), encoding="utf-8")
            gui.apply_overrides(cfg)
            self.assertEqual(cfg["units"]["temperature"], "celsius")

            restarted = {**{k: dict(v) for k, v in cfg.items()}, "units": {"temperature": "fahrenheit"}}
            syncdir._seen.clear()
            (Path(d) / "shared" / "shared-settings.json").unlink()              # the folder is away at the next start: the value is still known
            gui.apply_overrides(restarted)
            self.assertEqual(restarted["units"]["temperature"], "celsius")

            gui._set(restarted, "units.temperature", "fahrenheit")              # what the panel does on an edit
            gui._persist("units.temperature", "fahrenheit")
            self.assertEqual(self._shared(Path(d) / "shared")["units.temperature"]["v"], "fahrenheit")
            (Path(d) / "shared" / "shared-settings.json").write_text(json.dumps({"units.temperature": {"v": "celsius", "t": now - 100}}), encoding="utf-8")
            gui.pull_shared(restarted)                                          # a delayed cloud copy of the old value cannot undo the edit
            self.assertEqual(restarted["units"]["temperature"], "fahrenheit")
            self.assertEqual(self._shared(Path(d) / "shared")["units.temperature"]["v"], "fahrenheit")

    def test_wrong_typed_shared_values_are_ignored_and_auto_still_renders(self):
        from inkdock.hub import Hub
        with tempfile.TemporaryDirectory() as d:
            gui, cfg = self._panel(d)
            (Path(d) / "shared").mkdir()
            t = time.time()
            bad = {"smart.idle_rotation_seconds": "soon", "refresh.bus": "abc", "smart.enabled": 1, "units.temperature": "kelvin",
                   "smart.idle_modes": "weather", "carousel.enabled": 5, "carousel.order": [1, 2], "carousel.other": ["x"], "bus.stops": [7]}
            (Path(d) / "shared" / "shared-settings.json").write_text(json.dumps({k: {"v": v, "t": t} for k, v in bad.items()}), encoding="utf-8")
            hub = Hub(cfg, use_mock=True)
            hub.prerender_on = False
            before, refresh = json.dumps(cfg, sort_keys=True, default=str), hub.refresh["bus"]
            gui.pull_shared(cfg, hub)
            self.assertEqual(json.dumps(cfg, sort_keys=True, default=str), before)
            self.assertEqual(hub.refresh["bus"], refresh)
            self.assertTrue(hub.frame_response("auto", True)[0].startswith(b"\x89PNG"))
            self.assertTrue(hub.carousel())
            gui.STORE.parent.mkdir(exist_ok=True)
            gui.STORE.write_text(json.dumps({"refresh.bus": 0, "smart.enabled": False, "server.port": 1}), encoding="utf-8")
            fresh = {k: dict(v) for k, v in cfg.items()}
            gui.apply_overrides(fresh)                                          # the saved file gets the same check
            self.assertFalse(fresh["smart"]["enabled"])
            self.assertNotIn("bus", fresh["refresh"])
            self.assertEqual(fresh["server"]["port"], cfg["server"]["port"])

    def test_the_panel_escapes_a_number_it_puts_in_its_html(self):
        html = (ROOT / "inkdock" / "gui.html").read_text(encoding="utf-8")
        self.assertIn('value="${esc(f.value)}"', html)
        self.assertNotIn('value="${f.value}"', html)

    def test_snapshot_export_covers_the_whole_current_week(self):
        from inkdock import calendar_src
        with tempfile.TemporaryDirectory() as d:
            seen, real = [], calendar_src._fetch_eventkit_raw
            calendar_src._fetch_eventkit_raw = lambda a, b: (seen.extend([a, b]), {"events": [], "reminders": []})[1]
            try:
                calendar_src.export_snapshot({"location": {"timezone": "UTC"}}, Path(d) / "calendar.json")
            finally:
                calendar_src._fetch_eventkit_raw = real
            today = datetime.now(timezone.utc).date()
            self.assertEqual(seen[0].date(), today - timedelta(days=8))        # whatever day the week starts on, it is covered
            self.assertEqual(seen[1].date(), today + timedelta(days=70))       # and looking ahead reaches as far as the Mac's own view
            self.assertIn("generated", json.loads((Path(d) / "calendar.json").read_text(encoding="utf-8")))

    def test_shared_urls_must_be_https(self):
        from inkdock import hub, syncdir
        with tempfile.TemporaryDirectory() as d:
            for line, want in (("https://example.invalid/f.ics", "https://example.invalid/f.ics"), ("webcal://example.invalid/f.ics", "webcal://example.invalid/f.ics"),
                               ("file:///some/private/file", ""), ("http://example.invalid/f.ics", ""), ("/a/local/path.ics", ""), ("ftp://example.invalid/f", "")):
                (Path(d) / "canvas_feed").write_text(f"# note\n{line}\n", encoding="utf-8")
                self.assertEqual(syncdir.read_feed_line(Path(d)), want, line)
        base = {"location": {"timezone": "UTC"}, "pc": {"enabled": False}, "bus": {"stops": ["1"], "routes": ["R1"]}}
        for api, expect in (("file:///etc/hosts", False), ("http://transit.example.com/v", False), ("https://transit.example.com/v", True)):
            self.assertEqual(hub.Hub({**base, "bus": {**base["bus"], "api": api}}).bus_client is not None, expect, api)

    def test_relative_sync_paths_resolve_from_the_repo(self):
        from inkdock import config, syncdir
        elsewhere = tempfile.mkdtemp()
        here = os.getcwd()
        try:
            os.chdir(elsewhere)                                            # a launchd/Startup process can start anywhere
            self.assertEqual(syncdir.folder({"sync": {"dir": "shared-here"}}), config.ROOT / "shared-here")
            self.assertEqual(syncdir.folder({"calendar": {"snapshot": ".cache/x/calendar.json"}}), config.ROOT / ".cache" / "x")
            self.assertEqual(syncdir.folder({"sync": {"dir": "~/inkdock-sync"}}), Path("~/inkdock-sync").expanduser())
            self.assertFalse(Path(elsewhere, "shared-here").exists())
        finally:
            os.chdir(here)

    def test_a_snapshot_reporting_lost_reminders_access_says_so(self):
        from inkdock import calendar_src
        tz = timezone.utc
        raw = {"events": [{"title": "A", "start": 1.8e9, "end": 1.8e9 + 3600, "all_day": False}], "reminders": [],
               "access": {"events": True, "reminders": False}, "generated": time.time()}
        data = calendar_src._from_raw(raw, tz)
        self.assertIn("Reminders access was lost", data.note)
        self.assertNotIn("Calendar and", data.note)
        raw["access"] = {"events": False, "reminders": False}
        self.assertIn("Calendar and Reminders", calendar_src._from_raw(raw, tz).note)
        with tempfile.TemporaryDirectory() as d:                            # and the staleness note is added to it, not replacing it
            f = Path(d) / "calendar.json"
            raw["generated"] = time.time() - 7 * 3600
            f.write_text(json.dumps(raw), encoding="utf-8")
            note = calendar_src._read_snapshot({"calendar": {"snapshot": str(f)}, "location": {"timezone": "UTC"}}).note
            self.assertIn("access was lost", note)
            self.assertIn("7h old", note)

    def test_an_old_snapshot_without_access_flags_still_loads(self):
        from inkdock import calendar_src
        raw = {"events": [{"title": "A", "start": 1.8e9, "end": 1.8e9 + 3600, "all_day": False}], "reminders": []}
        data = calendar_src._from_raw(raw, timezone.utc)
        self.assertEqual((len(data.events), data.note), (1, ""))                     # no flags: no news, not "denied"
        for odd in (None, "yes", [], {"events": None}, {"unknown": False}):
            self.assertEqual(calendar_src._from_raw({**raw, "access": odd}, timezone.utc).note, "", odd)

    def test_export_does_not_overwrite_when_calendar_access_is_lost(self):
        from inkdock import calendar_src
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "calendar.json"
            real = calendar_src._fetch_eventkit_raw
            try:
                calendar_src._fetch_eventkit_raw = lambda a, b: {"events": [], "reminders": [], "access": {"events": True, "reminders": True}}
                calendar_src.export_snapshot({"location": {"timezone": "UTC"}}, out)
                good = out.read_text(encoding="utf-8")
                calendar_src._fetch_eventkit_raw = lambda a, b: {"events": [], "reminders": [], "access": {"events": False, "reminders": True}}
                with self.assertRaises(RuntimeError):
                    calendar_src.export_snapshot({"location": {"timezone": "UTC"}}, out)
                self.assertEqual(out.read_text(encoding="utf-8"), good)
                calendar_src._fetch_eventkit_raw = lambda a, b: {"events": [], "reminders": [], "access": {"events": True, "reminders": False}}
                calendar_src.export_snapshot({"location": {"timezone": "UTC"}}, out)      # lost reminders only: published, flagged for the reader
                self.assertFalse(json.loads(out.read_text(encoding="utf-8"))["access"]["reminders"])
            finally:
                calendar_src._fetch_eventkit_raw = real

    def test_the_eventkit_helper_is_built_beside_the_real_one_and_moved_into_place(self):
        import subprocess as sp
        from unittest.mock import patch
        from inkdock import calendar_src
        with tempfile.TemporaryDirectory() as d:
            built = []

            def fake(cmd, **k):
                if cmd[0] == "swiftc":
                    target = Path(cmd[cmd.index("-o") + 1])
                    built.append(target)
                    self.assertEqual(k.get("timeout"), 300)
                    target.write_text("helper", encoding="utf-8")
                return type("R", (), {"stdout": "", "stderr": "", "returncode": 0})()
            with patch.object(calendar_src, "CACHE", Path(d)), patch.object(calendar_src.subprocess, "run", fake):
                app = calendar_src._eventkit_app()
            exe = app / "Contents" / "MacOS" / "eventkit_events"
            self.assertEqual(exe.read_text(encoding="utf-8"), "helper")
            self.assertNotEqual(built[0], exe)                                         # never compiled in place
            self.assertEqual([p.name for p in exe.parent.iterdir()], ["eventkit_events"])
            exe.write_text("old", encoding="utf-8")
            os.utime(exe, (1, 1))                                                          # older than the Swift source: it must be rebuilt

            def broken(cmd, **k):
                if cmd[0] == "swiftc":
                    Path(cmd[cmd.index("-o") + 1]).write_text("half", encoding="utf-8")
                    raise sp.CalledProcessError(1, cmd)
                return type("R", (), {"stdout": "", "stderr": "", "returncode": 0})()
            with patch.object(calendar_src, "CACHE", Path(d)), patch.object(calendar_src.subprocess, "run", broken):
                with self.assertRaises(sp.CalledProcessError):
                    calendar_src._eventkit_app()
            self.assertEqual(exe.read_text(encoding="utf-8"), "old")                    # a failed build leaves the working helper alone
            self.assertEqual([p.name for p in exe.parent.iterdir()], ["eventkit_events"])

    def test_a_malformed_shared_section_is_skipped(self):
        from inkdock import config, syncdir
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "shared.toml").write_text('units = "x"\n[display]\nlandscape_rotation = 270\n', encoding="utf-8")
            out = syncdir.merge_shared_toml(self._cfg(d))
            self.assertNotIn("units", out)
            self.assertEqual(out["display"]["landscape_rotation"], 270)
            own = Path(d) / "config.toml"
            own.write_text(f'[sync]\ndir = {json.dumps(str(d))}\n', encoding="utf-8")
            self.assertEqual(config.load(own)["units"]["temperature"], config.DEFAULTS["units"]["temperature"])

    def test_a_bad_timezone_falls_back_to_local_time(self):
        from inkdock import assignments, calendar_src, config
        from inkdock.hub import Hub
        cfg = {k: dict(v) for k, v in config.DEFAULTS.items()}
        cfg["location"]["timezone"] = "Not/AZone"
        local = datetime.now().astimezone().utcoffset()
        self.assertEqual(datetime.now(config.zone(cfg)).utcoffset(), local)
        self.assertEqual(datetime.now(calendar_src._tz(cfg)).utcoffset(), local)
        self.assertEqual(datetime.now(assignments._tz(cfg)).utcoffset(), local)
        self.assertEqual(Hub(cfg, use_mock=True)._now().utcoffset(), local)
        cfg["location"]["timezone"] = "UTC"
        self.assertEqual(config.zone(cfg).key, "UTC")

    def test_numbers_that_do_not_parse_cannot_stop_the_hub(self):
        from inkdock import config
        from inkdock.hub import Hub, REFRESH
        cfg = {k: dict(v) for k, v in config.DEFAULTS.items()}
        cfg["refresh"] = {"bus": "abc", "weather": 600}
        cfg["location"].update(latitude="north", longitude="west")
        h = Hub(cfg, use_mock=True)
        self.assertEqual(h.refresh["bus"], REFRESH["bus"])
        self.assertEqual(h.refresh["weather"], 600)
        self.assertFalse(h.have_loc)


class BusStopArrowDirection(unittest.TestCase):
    def test_both_route_sets_stay_cached_on_one_snapshot(self):
        from inkdock import bus
        data = self._two_way(8, [])
        a = bus.stop_headings(data, ["X"])
        b = bus.stop_headings(data, ["X", "Y"])                       # the map asks about more routes than the panels do
        self.assertIs(bus.stop_headings(data, ["X"]), a)
        self.assertIs(bus.stop_headings(data, ["Y", "X"]), b)
        self.assertEqual(sorted(data._headings), [("X",), ("X", "Y")])

    @staticmethod
    def _two_way(metres_north, listed, order=("E", "W")):
        import time
        from inkdock import bus
        east = [(0.0, 0.0), (0.0, 0.01)]
        paths = {"E": east, "W": list(reversed(east))}                   # one centre line, driven both ways (made-up coordinates)
        stop = bus.Stop("1", "Plain Stop", metres_north / 111320, 0.005)
        route = bus.Route("X", [stop], [paths[k] for k in order], list(order))
        arrivals = {"1": [bus.Arrival("X", "x", 60 * (n + 1), "", "", k) for n, k in enumerate(listed)]}
        return bus.BusData({"X": route}, [], arrivals, time.time())

    def test_a_stop_beside_a_shared_two_way_line_uses_the_side_of_the_street(self):
        from inkdock import bus
        for order in (("E", "W"), ("W", "E")):
            for metres in (8, -8):                                       # north of the line: serves westbound; south: eastbound
                data = self._two_way(metres, [], order)
                self.assertEqual(bus.stop_headings(data, ["X"])["1"], [270.0 if metres > 0 else 90.0], (order, metres))
        on = self._two_way(0, [], ("E", "W"))                            # exactly on the line: no side evidence, today's answer stands
        self.assertEqual(bus.stop_headings(on, ["X"])["1"], [90.0])

    def test_a_listed_opposite_bus_cannot_flip_the_arrow_on_a_shared_line(self):
        from inkdock import modes_bus
        for listed in (["E"], ["W"], ["E", "W"], ["W", "E"]):
            self.assertEqual(modes_bus._stop_bearing(self._two_way(2, listed), "1"), 270.0, listed)     # 2 m: inside the 3 m evidence radius
            self.assertEqual(modes_bus._stop_bearing(self._two_way(-2, listed), "1"), 90.0, listed)

    def test_a_stop_faces_the_pattern_through_it_not_opposite_direction_buses_the_api_lists_under_it(self):
        import time
        from inkdock import bus, modes_bus
        lat, lon = 10.5, 20.5   # made-up coordinates
        east = [(lat, lon - 0.003), (lat, lon + 0.003)]                    # runs THROUGH the stop, heading east
        west = [(lat + 0.0001, lon + 0.003), (lat + 0.0001, lon - 0.003)]  # ~11 m across the street, heading west
        route = bus.Route("R1", [bus.Stop("58", "Sample Lab", lat, lon)], [east, west], ["E", "W"])
        data = bus.BusData({"R1": route}, [], {"58": [bus.Arrival("R1", "x", 60, "1", "", "W"), bus.Arrival("R1", "x", 120, "2", "", "W")]},
                           time.time())
        self.assertEqual(modes_bus._stop_bearing(data, "58"), 90.0)        # east, though only westbound buses are listed


# ---- second review (R01-R30) -------------------------------------------------

class GpuCounters(unittest.TestCase):
    def _buffer(self):
        import ctypes
        from inkdock import pc_collect as pc
        def nm(pid, eng, kind):
            return "pid_%d_luid_0xAA_0xBB_phys_0_eng_%d_engtype_%s" % (pid, eng, kind)
        names = [nm(1, 0, "3D"), nm(2, 1, "3D"), nm(1, 2, "Copy"), "no match"]
        arr = (pc._CounterItem * len(names))()
        for i, (n, v) in enumerate(zip(names, [10.0, 15.0, 4.0, 99.0])):
            arr[i].name, arr[i].val.v = n, v
        return arr, len(names)

    def test_parse_counters_sums_by_luid_and_engine_type(self):
        from inkdock.pc_collect import GpuEngineLoad
        arr, n = self._buffer()
        self.assertEqual(GpuEngineLoad._parse_counters(arr, n), {"0xAA_0xBB": {"3D": 25.0, "Copy": 4.0}})

    def test_read_creates_no_new_ctypes_classes(self):
        import ctypes
        import gc
        from inkdock.pc_collect import GpuEngineLoad
        arr, n = self._buffer()
        GpuEngineLoad._parse_counters(arr, n)
        before = len(ctypes.Structure.__subclasses__())     # (no gc.get_objects() scan: it crashed CPython on macOS)
        for _ in range(100):
            GpuEngineLoad._parse_counters(arr, n)
        self.assertEqual(before, len(ctypes.Structure.__subclasses__()))


class MediaLookup(unittest.TestCase):
    def test_windows_manager_is_requested_once_and_reset_after_error(self):
        import types
        from unittest.mock import patch
        from inkdock import nowplaying
        calls = {"n": 0, "boom": False}

        class Mgr:
            def get_sessions(self):
                if calls["boom"]:
                    raise RuntimeError("service restarted")
                return []

            def get_current_session(self):
                return None

        class Manager:
            @staticmethod
            async def request_async():
                calls["n"] += 1
                return Mgr()

        mods = {}
        for name in ("winrt", "winrt.windows", "winrt.windows.media", "winrt.windows.media.control",
                     "winrt.windows.storage", "winrt.windows.storage.streams"):
            mods[name] = types.ModuleType(name)
        mods["winrt.windows.media.control"].GlobalSystemMediaTransportControlsSessionManager = Manager
        mods["winrt.windows.storage.streams"].DataReader = object
        with patch.dict(sys.modules, mods), patch.object(nowplaying, "_manager", None):
            for _ in range(3):
                self.assertIsNone(nowplaying._windows([], False))
            self.assertEqual(calls["n"], 1)
            calls["boom"] = True
            self.assertIsNone(nowplaying._windows([], False))
            self.assertIsNone(nowplaying._manager)
            calls["boom"] = False
            nowplaying._windows([], False)
            self.assertEqual(calls["n"], 2)


    def test_youtube_cover_downloads_once_per_video(self):
        from unittest.mock import patch
        from inkdock import nowplaying
        shown = {"url": "https://www.youtube.com/watch?v=abcdefghijk"}
        fetched = []

        def fake_osa(script, timeout=4.0):
            return "Some video - YouTube\t" + shown["url"] + "\tplaying|Channel"

        def fake_image(url, limit=8_000_000):
            fetched.append(url)
            return b"IMG:" + url.encode()

        with patch.object(nowplaying, "_osa", fake_osa), patch.object(nowplaying, "_https_image", fake_image), \
                patch.object(nowplaying, "_last_art", ("", None)):
            for _ in range(3):
                got = nowplaying._mac_arc_youtube(True)
            self.assertEqual(len(fetched), 1)
            self.assertTrue(got.image.startswith(b"IMG:"))
            shown["url"] = "https://www.youtube.com/watch?v=zzzzzzzzzzz"
            nowplaying._mac_arc_youtube(True)
            self.assertEqual(len(fetched), 2)
            nowplaying._mac_arc_youtube(False)           # no art wanted: no download at all
            self.assertEqual(len(fetched), 2)

    def test_arc_script_parses_and_separates_fields_with_a_real_tab(self):
        """Regression: inside `tell application "Arc"` the word `tab` is Arc's tab class (the output was the literal text "tab"), and `st` is
        reserved on current macOS (a syntax error). Either made every YouTube lookup return nothing."""
        import re as _re
        from unittest.mock import patch
        from inkdock import nowplaying
        seen = []

        def fake_osa(script, timeout=4.0):
            seen.append(script)
            return 'Some video - YouTube\thttps://www.youtube.com/watch?v=abcdefghijk\t"playing|Some Channel"'
        with patch.object(nowplaying, "_osa", fake_osa), patch.object(nowplaying, "_last_art", ("", None)):
            got = nowplaying._mac_arc_youtube(False)
        self.assertEqual((got.title, got.artist, got.playing), ("Some video", "Some Channel", True))   # the page's quotes are stripped
        script = seen[0]
        self.assertIn("ASCII character 9", script)
        self.assertIsNone(_re.search(r"&\s*tab\s*&", script), "`tab` inside tell Arc is a class, not a tab character")
        self.assertIsNone(_re.search(r"\bst\b", script), "`st` is a reserved word")

    def test_a_playing_youtube_video_in_a_background_tab_is_found_but_only_if_it_is_playing(self):
        """The script asks about the active tab first, then about every other tab, and returns a background one only when the page says playing."""
        from unittest.mock import patch
        from inkdock import nowplaying
        seen = []
        with patch.object(nowplaying, "_osa", lambda script, timeout=4.0: (seen.append(script), "")[1]):
            self.assertIsNone(nowplaying._mac_arc_youtube(False))
        script = seen[0]
        self.assertLess(script.index("active tab of w"), script.index("repeat with t in tabs of w"))   # the active tab still wins
        self.assertIn('if pageState contains "playing|" then return', script)                           # a paused background tab is ignored

    def test_a_video_thumbnail_gets_a_16_9_tile_within_the_bounds_and_no_bands(self):
        from inkdock import modes_media
        wide, square = Image.new("L", (320, 180), 128), Image.new("L", (300, 300), 128)
        wb, sb = BytesIO(), BytesIO()
        wide.save(wb, "PNG"); square.save(sb, "PNG")
        wide_png, square_png = wb.getvalue(), sb.getvalue()
        self.assertEqual(modes_media.art_size(square_png, 400, 300), (300, 300))      # album art: the square tile, as before
        self.assertEqual(modes_media.art_size(None, 400, 300), (300, 300))
        w, h = modes_media.art_size(wide_png, 400, 300)                                # wide and room to spare: the full width, 16:9
        self.assertEqual((w, abs(h - round(w * 9 / 16)) <= 1), (400, True))
        w, h = modes_media.art_size(wide_png, 600, 150)                                # little height: shrinks to stay inside it
        self.assertEqual((h <= 150, w <= 600, abs(w / h - 16 / 9) < 0.05), (True, True, True))
        tile = modes_media.dither_cover(wide_png, (w, h))
        self.assertEqual(tile.size, (w, h))
        self.assertTrue(all(abs(tile.getpixel(xy) - 128) < 40 for xy in ((2, 2), (w // 2, 1), (w // 2, h - 2), (w - 3, h - 3))), "picture to the edge, no mat")

    def test_youtube_shows_the_videos_own_name_not_arcs_generic_tab_title(self):
        from unittest.mock import patch
        from inkdock import nowplaying

        def fake_osa(script, timeout=4.0):      # Arc's tab title is just "YouTube"; the page's title is last because it may contain "|"
            return 'YouTube\thttps://www.youtube.com/watch?v=abcdefghijk\t"paused|The Channel|Part 1 | The Show | Season 1 - YouTube"'
        with patch.object(nowplaying, "_osa", fake_osa):
            got = nowplaying._mac_arc_youtube(False)
        self.assertEqual((got.title, got.artist, got.playing), ("Part 1 | The Show | Season 1", "The Channel", False))

    def test_a_wide_thumbnail_is_shown_whole_on_a_mat_and_album_art_still_fills_the_tile(self):
        from inkdock import modes_media
        wide = Image.new("L", (320, 180), 128)
        wide.paste(0, (0, 0, 20, 180)); wide.paste(255, (300, 0, 320, 180))       # a dark left edge and a white right edge: both must survive
        buf = BytesIO(); wide.save(buf, "PNG")
        tile = modes_media._dither_cover_uncached(buf.getvalue(), (200, 200))
        self.assertEqual(tile.size, (200, 200))
        self.assertLess(tile.getpixel((2, 100)), 60)                                # the left edge is there (a cropped fit would have cut it)
        self.assertGreater(tile.getpixel((197, 100)), 200)                          # and the right edge
        self.assertGreater(tile.getpixel((100, 3)), 200)                            # the mat above and below the 16:9 picture
        square = Image.new("L", (300, 300), 40); buf = BytesIO(); square.save(buf, "PNG")
        self.assertLess(modes_media._dither_cover_uncached(buf.getvalue(), (200, 200)).getpixel((100, 3)), 80)   # no mat on square art

    def _music_osa(self, state, exported):
        import re as _re

        def fake_osa(script, timeout=4.0):
            if "open for access" in script:
                path = _re.search(r'POSIX file "([^"]+)"', script).group(1)
                Path(path).write_bytes(b"COVER")
                exported.append(path)
                return path
            return "Song\tArtist\tAlbum\t" + state["id"] + "\tplaying"
        return fake_osa

    def test_music_artwork_is_exported_once_per_track(self):
        from unittest.mock import patch
        from inkdock import nowplaying
        state, exported = {"id": "1234"}, []
        with patch.object(nowplaying, "_osa", self._music_osa(state, exported)), patch.object(nowplaying, "_last_music_art", ("", None)):
            for _ in range(3):
                got = nowplaying._mac_music(True)
            self.assertEqual(got.image, b"COVER")
            self.assertEqual(len(exported), 1)
            state["id"] = "5678"                      # next track: exported again
            self.assertEqual(nowplaying._mac_music(True).image, b"COVER")
            self.assertEqual(len(exported), 2)
            nowplaying._mac_music(False)              # no art wanted: nothing written
            self.assertEqual(len(exported), 2)
            self.assertFalse(any(Path(x).exists() for x in exported), "temp covers are removed")

    def test_music_without_a_database_id_behaves_as_before(self):
        from unittest.mock import patch
        from inkdock import nowplaying
        state, exported = {"id": ""}, []
        with patch.object(nowplaying, "_osa", self._music_osa(state, exported)), patch.object(nowplaying, "_last_music_art", ("", None)):
            for _ in range(3):
                self.assertEqual(nowplaying._mac_music(True).image, b"COVER")
            self.assertEqual(len(exported), 3)


class FinishEncoding(unittest.TestCase):
    def test_finish_is_16_gray_and_decodes_to_the_same_pixels(self):
        img = Image.new("L", (canvas.NATIVE_W, canvas.NATIVE_H), 255)
        for x in range(0, canvas.NATIVE_W, 7):
            for y in range(0, 40):
                img.putpixel((x, y), (x * 3) % 256)
        out = Image.open(BytesIO(canvas.finish(img)))
        self.assertEqual(out.size, (canvas.NATIVE_W, canvas.NATIVE_H))
        self.assertEqual(out.mode, "L")
        expect = img.point(lambda v: min(255, int(round(v / 17.0)) * 17))
        self.assertEqual(out.tobytes(), expect.tobytes())
        self.assertTrue(all(v % 17 == 0 for v in set(out.tobytes())))


class TopApps(unittest.TestCase):
    def _hub(self):
        from inkdock import hub
        h = hub.Hub({"pc": {"enabled": False}, "location": {"timezone": "UTC"}}, host="pc")
        h._ensure = lambda name, wait_first: None
        return h

    def test_a_slow_process_scan_does_not_delay_the_frame(self):
        from unittest.mock import patch
        from inkdock import procs
        h = self._hub()
        release, done, calls = threading.Event(), threading.Event(), []

        def slow_top(n):
            calls.append(n)
            release.wait(10)
            done.set()
            return [("App", 1.0, 1 << 20)]

        with patch.object(procs, "top", slow_top):
            self.assertIsNone(h._top_apps())          # returns at once with nothing, while the scan is still blocked
            self.assertIsNone(h._top_apps())          # a second request does not start a second scan
            self.assertEqual(len(calls), 1)
            release.set()
            self.assertTrue(done.wait(10))
            for t in threading.enumerate():
                if t.name == "top-apps":
                    t.join(10)
            self.assertEqual(h._top_apps(), [("App", 1.0, 1 << 20)])
            self.assertEqual(len(calls), 1)           # fresh enough: no new scan

    def test_no_presentmon_no_extra_wait(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from inkdock import frames, hub
        for exe, error, expect_wait in ((None, "PresentMon not configured", False), ("pm.exe", "PresentMon exited (1)", False),
                                        ("pm.exe", "", True)):
            h = self._hub()
            h.pc_on = True
            h.sample = SimpleNamespace(gpu_util=None)
            h.frames = frames.FrameMonitor(exe)
            h.frames.error = error
            h.frames.start = lambda: None
            h._pc_loop = lambda: None
            slept = []
            with patch.object(hub.time, "sleep", slept.append):
                h._pc_demanded()
            self.assertEqual(2.0 in slept, expect_wait, (exe, error))


class GameDetection(unittest.TestCase):
    def test_gpu_load_seen_between_polls_counts(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from inkdock import hub
        h = hub.Hub({"pc": {"enabled": False}, "location": {"timezone": "UTC"}}, host="pc")
        h.sample = SimpleNamespace(gpu_util=90.0)
        clock = [1000.0]
        with patch.object(hub.time, "monotonic", lambda: clock[0]):
            self.assertFalse(h._feed_game())
            clock[0] += 31                            # the sampler fed it twice in the 30 s the Kindle did not ask
            self.assertTrue(h._feed_game())

    def test_a_passive_prerender_does_not_decide_the_performance_refresh(self):
        from inkdock import hub
        h = hub.Hub({"pc": {"enabled": False}, "location": {"timezone": "UTC"}}, host="pc")
        h._ensure = lambda name, wait_first: None
        h._busy_pc = True
        h.mock = False
        h.pc_on = False
        h._ctx("weather", True, passive=True)
        self.assertTrue(h._busy_pc)


class Frames(unittest.TestCase):
    def test_repeated_quick_exits_back_off(self):
        from unittest.mock import patch
        from inkdock import frames as fr
        m = fr.FrameMonitor("pm.exe")
        m._stop = False
        pauses, logged = [], []

        class P:
            stdout = iter(())
            returncode = 1

            def __init__(self, *a, **k):
                pass

            def wait(self):
                return 1

        def pause(seconds):
            pauses.append(seconds)
            if len(pauses) >= 8:
                m._stop = True

        m._pause = pause
        with patch.object(fr.subprocess, "Popen", P), patch.object(fr, "log", lambda *a: logged.append(a)):
            m._run()
        self.assertEqual(pauses[:4], [5, 10, 20, 40])
        self.assertTrue(all(p == 3600 for p in pauses[4:]), pauses)
        self.assertEqual(len(logged), 5)               # four ordinary lines, then one "trying again only every hour"


class Metrics(unittest.TestCase):
    def test_a_popen_is_counted(self):
        from inkdock import metrics
        metrics.install_spawn_counter(force=True)
        before = metrics.snapshot().get("spawns", 0)
        subprocess.run([sys.executable, "-c", "pass"], check=True)
        self.assertGreaterEqual(metrics.snapshot().get("spawns", 0), before + 1)

    def test_status_reports_counters(self):
        from inkdock import config, gui, hub, metrics
        metrics.reset()
        h = hub.Hub(config.load(None), use_mock=True, host="pc")
        h.frame_response("weather", True)
        h.frame_response("weather", True, preview=True)          # the panel looking is not the Kindle asking
        st = gui.status(h, "192.168.15.200")
        self.assertEqual(st["metrics"]["frames_served"], 1)
        self.assertGreaterEqual(st["metrics"]["renders"], 1)
        self.assertIn("spawn_counting", st["metrics"])


class Soak(unittest.TestCase):
    def test_one_sample_of_this_process(self):
        import psutil
        import soak
        row = soak.sample_row(psutil.Process())
        self.assertEqual(set(row), set(soak.FIELDS))
        self.assertGreater(row["rss_mb"], 1)
        self.assertGreaterEqual(row["threads"], 1)

    def test_verdict_flags_growth_and_ignores_the_warm_up(self):
        import soak
        day = 86400

        def rows(rss_end, handles_end=100):
            return [{"time": 0, "pid": 1, "cpu_pct": 0.5, "rss_mb": 10, "threads": 10, "handles": 100},
                    {"time": 7200, "pid": 1, "cpu_pct": 0.5, "rss_mb": 60, "threads": 10, "handles": 100},   # the warm-up growth is ignored
                    {"time": 7200 + day, "pid": 1, "cpu_pct": 0.5, "rss_mb": rss_end, "threads": 10, "handles": handles_end}]
        self.assertEqual(soak.verdict(rows(62), 7200, "win32"), [])
        self.assertTrue(any("RSS" in p for p in soak.verdict(rows(160), 7200, "win32")))
        self.assertTrue(any("handles" in p for p in soak.verdict(rows(62, 400), 7200, "win32")))


class PanelPolling(unittest.TestCase):
    def test_health_does_not_ask_powershell_when_the_link_is_up(self):
        from unittest.mock import patch
        from inkdock import config, gui, hub
        h = hub.Hub(config.load(None), use_mock=True, host="pc")
        gui._cache.clear()
        asked = []
        up = {"up": True, "interface": "x", "kindle_drive": None}
        with patch.object(gui, "_link", lambda ip: up), patch.object(gui, "_adapter", lambda: asked.append(1) or {"found": False, "name": "", "device": ""}):
            gui.health(h, "192.168.15.200")
            self.assertEqual(asked, [])
            gui.health(h, "192.168.15.200")
            down = {"up": False, "interface": "", "kindle_drive": None}
            with patch.object(gui, "_link", lambda ip: down):
                gui.health(h, "192.168.15.200")
                gui.health(h, "192.168.15.200")
        self.assertEqual(len(asked), 1)                           # link down: asked once, then cached for 60 s


class SharedConfigRobustness(unittest.TestCase):
    CASES = [('[display]\nlandscape_rotation = "x"\n'), ('[smart]\nidle_rotation_seconds = "x"\n'), ('[smart]\nidle_modes = 5\n'),
             ('[assignments]\npoll_seconds = "x"\n'), ('[bus]\npoll_seconds = "x"\nquiet_poll_seconds = "x"\nroutes = 3\n'),
             ('[refresh]\nweather = "soon"\n'), ('[smart]\nauto_poll_seconds = true\n')]

    def test_wrong_types_in_shared_toml_never_stop_the_server(self):
        from unittest.mock import patch
        from inkdock import config, hub
        for toml in self.CASES:
            with tempfile.TemporaryDirectory() as d:
                (Path(d) / "shared.toml").write_text(toml, encoding="utf-8")
                (Path(d) / "config.toml").write_text(
                    f'[calendar]\nsnapshot = "{(Path(d) / "calendar.json").as_posix()}"\n[pc]\nenabled = false\n'
                    '[presence]\nshare = false\n', encoding="utf-8")   # (the resting sampler would write presence-pc.json into d while it is removed)
                cfg = config.load(Path(d) / "config.toml")
                with patch.object(hub.Hub, "_fetch_weather", lambda self: None), patch.object(hub.Hub, "_fetch_cal", lambda self: None), \
                     patch.object(hub.Hub, "_fetch_bus", lambda self: None), patch.object(hub.Hub, "_fetch_assign", lambda self: None):
                    h = hub.Hub(cfg)
                    png, _, _ = h.frame_response("auto", True)
                self.assertTrue(png.startswith(b"\x89PNG"), toml)

    def test_sanitise_restores_defaults_and_keeps_good_values(self):
        from inkdock import config
        cfg = {"display": {"landscape_rotation": "x"}, "bus": {"poll_seconds": 30, "routes": 3, "quiet_poll_seconds": "x"},
               "smart": {"idle_modes": ["a", 1], "enabled": 1}, "refresh": {"weather": 600, "bus": "x"}}
        config.sanitise(cfg)
        self.assertEqual(cfg["display"]["landscape_rotation"], 90)
        self.assertEqual(cfg["bus"]["poll_seconds"], 30)
        self.assertEqual(cfg["bus"]["routes"], [])                  # the DEFAULTS value comes back
        self.assertEqual(cfg["bus"]["quiet_poll_seconds"], 3600)
        self.assertEqual(cfg["smart"]["idle_modes"], config.DEFAULTS["smart"]["idle_modes"])
        self.assertTrue(cfg["smart"]["enabled"] is True)           # an int is not a bool: the default (True) applies
        self.assertEqual(cfg["refresh"], {"weather": 600})

    def test_a_far_future_stamp_cannot_win_or_be_written_back(self):
        from inkdock import gui, syncdir
        with tempfile.TemporaryDirectory() as d:
            cfg = {"calendar": {"snapshot": str(Path(d) / "calendar.json")}}
            (Path(d) / "shared-settings.json").write_text(json.dumps({"refresh.weather": {"v": 300, "t": 4e9}}), encoding="utf-8")
            got = {}
            syncdir.pull(cfg, lambda k, v: got.update({k: v}), {})
            self.assertEqual(got, {})                                  # t=4e9 (year 2096) counts as 0: not applied
            self.assertEqual(syncdir._stamp({"t": time.time() + 3600}) > 0, True)     # an hour ahead (clock skew) is still fine
            self.assertEqual(syncdir._stamp({"t": time.time() + 3 * 86400}), 0.0)
            tf = Path(d) / "times.json"
            tf.write_text(json.dumps({"a": 4e9, "b": 1000.0}), encoding="utf-8")
            from unittest.mock import patch
            with patch.object(gui, "_times_file", lambda: tf):
                self.assertEqual(gui._load_times(), {"b": 1000.0})


class AutoSameBytes(unittest.TestCase):
    def _hub(self, views=None):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True)
        h.prerender_on = False
        views = views or {"now": "weather"}
        h._auto_mode = lambda: views["now"]
        h._media_pace = lambda: "paused" if h.media is not None and not h.media.playing else ("playing" if h.media is not None else "")
        h._media = lambda: h.media
        h.media = None
        return h

    @staticmethod
    def _track(title, playing):
        from inkdock import nowplaying
        return nowplaying.Playback(title=title, artist="A", album="B", image=None, playing=playing, source="x")

    def _patched(self):
        import itertools
        from unittest.mock import patch
        from inkdock import hub
        n = itertools.count()
        clock = [1000.0]
        stack = [patch.object(hub.canvas, "finish", lambda im, flip=False: b"\x89PNG" + str(next(n)).encode()),
                 patch.object(hub.time, "monotonic", lambda: clock[0])]
        return stack, clock

    def test_paused_track_repaints_only_when_due_or_changed(self):
        from inkdock import hub
        h = self._hub()
        h.media = self._track("One", False)
        (p1, p2), clock = self._patched()
        with p1, p2:
            png1, refresh, _ = h.frame_response("auto", True)
            self.assertEqual(refresh, hub.AUTO_POLL)
            for _ in range(5):                                       # the minute clock ticking is not a reason to repaint
                clock[0] += 10
                h.cache.clear()
                self.assertEqual(h.frame_response("auto", True)[0], png1)
            h.media = self._track("Two", False)                       # a track change repaints at once, without waiting for the timer
            png2, _, _ = h.frame_response("auto", True)
            self.assertNotEqual(png2, png1)
            clock[0] += h.refresh["weather"] + 1                       # the view's own refresh has passed: due
            self.assertNotEqual(h.frame_response("auto", True)[0], png2)

    def test_tapped_weather_polls_and_shows_a_new_song(self):
        from inkdock import hub
        h = self._hub()
        (p1, p2), clock = self._patched()
        with p1, p2:
            png1, refresh, mode = h.frame_response("weather", True)
            self.assertEqual((mode, refresh), ("weather", hub.AUTO_POLL))
            clock[0] += 30
            self.assertEqual(h.frame_response("weather", True)[0], png1)         # nothing changed: the same bytes, no repaint
            h.media = self._track("Song", True)                                   # a song starts
            png2, refresh, _ = h.frame_response("weather", True)
            self.assertNotEqual(png2, png1)
            self.assertEqual(refresh, 3)                                          # playing keeps its fast cadence

    def test_panel_setting_reaches_auto_immediately(self):
        h = self._hub()
        (p1, p2), clock = self._patched()
        with p1, p2:
            png1, _, _ = h.frame_response("auto", True)
            clock[0] += 30
            self.assertEqual(h.frame_response("auto", True)[0], png1)
            h.invalidate()                                                        # what every panel setting change calls
            self.assertNotEqual(h.frame_response("auto", True)[0], png1)


class SleepWake(unittest.TestCase):
    def test_a_wall_clock_jump_drops_cached_frames_and_source_timers(self):
        from unittest.mock import patch
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True)
        wall, mono = [1_000_000.0], [50.0]
        with patch.object(hub.time, "time", lambda: wall[0]), patch.object(hub.time, "monotonic", lambda: mono[0]):
            h._wake_check()
            h.cache[("weather", True, False)] = (mono[0], b"old")
            h._auto_shown[(True, False)] = (("weather", True, False), b"old", mono[0], ())
            h._last["weather"] = 40.0
            h._mac = (40.0, object())
            wall[0] += 30
            mono[0] += 30                                                         # an ordinary 30 s
            h._wake_check()
            self.assertIn(("weather", True, False), h.cache)
            wall[0] += 8 * 3600
            mono[0] += 30                                                         # the monotonic clock stood still while asleep
            h._wake_check()
            self.assertEqual((h.cache, h._auto_shown, h._mac), ({}, {}, None))
            self.assertEqual(h._last["weather"], 0.0)
            h.cache[("weather", True, False)] = (mono[0], b"new")
            wall[0] -= 3600
            mono[0] += 10                                                         # a backward step is ignored
            h._wake_check()
            self.assertIn(("weather", True, False), h.cache)


class PrerenderGenerations(unittest.TestCase):
    CFG = {"location": {"timezone": "UTC"}, "pc": {"enabled": False}, "units": {}, "calendar": {"source": "ics", "ics": "x"}}

    def _hub(self):
        from inkdock import hub
        h = hub.Hub(self.CFG)
        h.prerender_on = False
        h._ensure = lambda name, wait, due_wait=0.0: None
        return h

    def test_unchanged_data_in_the_same_minute_is_not_rendered_again(self):
        import itertools
        from unittest.mock import patch
        from inkdock import hub
        h = self._hub()
        now = datetime.now(timezone.utc)
        h.weather, h.cal = mock.weather(now.date()), mock.calendar(now.date(), "UTC")
        h.assign_data = mock.assignments(now, "UTC")
        h.prerender_modes = ["weather", "calendar"]                              # (no bus client in this hub)
        n = itertools.count()
        clock, wall = [1000.0], [60 * 5000.0]
        with patch.object(hub.canvas, "finish", lambda im, flip=False: b"\x89PNG" + str(next(n)).encode()), \
             patch.object(hub.time, "monotonic", lambda: clock[0]), patch.object(hub.time, "time", lambda: wall[0]):
            self.assertEqual(h._prerender_once(True, False), 2)
            clock[0] += 31
            wall[0] += 31
            self.assertEqual(h._prerender_once(True, False), 0)                 # frames are old, the minute and the data are not
            clock[0] += 31
            wall[0] += 31                                                        # the minute turned over: the clock on screen is different
            self.assertEqual(h._prerender_once(True, False), 2)
            clock[0] += 31
            h._gen["cal"] += 1                                                   # calendar data changed
            done = h._prerender_once(True, False)
            self.assertEqual(done, 1)                                            # only the calendar tab uses it (weather/bus do not)

    def test_new_calendar_data_goes_out_on_the_next_poll(self):
        import itertools
        from unittest.mock import patch
        from inkdock import hub
        h = self._hub()
        views = {"now": "agenda"}
        h._auto_mode = lambda: views["now"]
        h._media_pace = lambda: ""
        h._media = lambda: None
        n = itertools.count()
        clock = [1000.0]
        with patch.object(hub.canvas, "finish", lambda im, flip=False: b"\x89PNG" + str(next(n)).encode()), \
             patch.object(hub.time, "monotonic", lambda: clock[0]):
            png1, refresh, _ = h.frame_response("auto", True)
            self.assertEqual(refresh, hub.AUTO_POLL)
            clock[0] += 30
            self.assertEqual(h.frame_response("auto", True)[0], png1)            # nothing changed: same bytes
            h._gen["cal"] += 1
            self.assertNotEqual(h.frame_response("auto", True)[0], png1)         # not after the 5 minutes the agenda would otherwise wait

    def test_an_unchanged_calendar_fetch_does_not_bump_the_generation_or_drop_frames(self):
        from unittest.mock import patch
        from inkdock import calendar_src
        h = self._hub()
        now = datetime.now(timezone.utc)
        data = mock.calendar(now.date(), "UTC")
        with patch.object(calendar_src, "fetch", lambda *a, **k: data):
            h._fetch_cal()
            self.assertEqual(h._gen["cal"], 1)
            h.cache[("calendar|day", True, False)] = (1.0, b"x")
            h._fetch_cal()
            self.assertEqual(h._gen["cal"], 1)
            self.assertIn(("calendar|day", True, False), h.cache)
            data2 = calendar_src.CalendarData(list(data.events[:-1]), list(data.reminders), data.note)
        with patch.object(calendar_src, "fetch", lambda *a, **k: data2):
            h._fetch_cal()
            self.assertEqual(h._gen["cal"], 2)
            self.assertNotIn(("calendar|day", True, False), h.cache)             # the Calendar tab's frames drop too


class Budget(unittest.TestCase):
    CFG = {"location": {"timezone": "UTC"}, "pc": {"enabled": False}, "units": {},
           "bus": {"stops": ["s1"], "routes": ["R1"], "api": "https://transit.example.com/v", "backdrop": False}}

    def _hub(self):
        from inkdock import hub
        h = hub.Hub(self.CFG)
        h.prerender_on = False
        return h

    def test_slow_shared_folder_does_not_delay_a_frame(self):
        from unittest.mock import patch
        from inkdock import gui
        h = self._hub()
        h.mock = False
        h._ensure = lambda name, wait, due_wait=0.0: None
        started, release = threading.Event(), threading.Event()

        def slow_pull(cfg, hub_):
            started.set()
            release.wait(10)
        with patch.object(gui, "pull_shared", slow_pull):
            h._shared_checked = 0.0
            t0 = time.monotonic()
            h._pull_shared_settings()                    # returns at once although the pull blocks
            self.assertLess(time.monotonic() - t0, 2.0)
            self.assertTrue(started.wait(5))
            h._shared_checked = 0.0
            h._pull_shared_settings()                    # a second call while one runs starts no second thread
            self.assertTrue(h._shared_thread.is_alive())
            release.set()
            h._shared_thread.join(5)

    def test_slow_sources_share_one_budget(self):
        from unittest.mock import patch
        from inkdock import hub
        h = self._hub()
        h.mock = False
        waits = []

        class Th:
            def __init__(self, *a, **k):
                pass

            def start(self):
                pass

            def join(self, timeout=None):
                waits.append(timeout)

            def is_alive(self):
                return False
        clock = [100.0]
        with patch.object(hub.threading, "Thread", Th), patch.object(hub.time, "monotonic", lambda: clock[0]):
            h._deadline.value = clock[0] + h.REQUEST_BUDGET
            h._ensure("weather", 12.0)
            clock[0] += 5.5                               # the weather wait ate most of the budget
            h._ensure("cal", 10.0)
            clock[0] += 0.5
            h._ensure("assign", 8.0)
        self.assertEqual(waits, [6.0, 0.5, 0.0])          # 12 s is capped to the budget; later sources get what is left, never more

    def test_bus_frame_uses_the_round_it_started(self):
        from unittest.mock import patch
        from inkdock import hub
        h = self._hub()
        h.mock = False
        h.weather = mock.weather()
        old = mock.bus()
        old.synthetic = True
        h.bus_data = old
        fresh = mock.bus()
        fresh.synthetic = True
        h.bus_client = object()
        from datetime import datetime, timezone
        h._now = lambda: datetime(2026, 1, 1, 12, tzinfo=timezone.utc)   # outside the bus quiet hours (00:00-05:00), whatever the time

        def fetch():
            time.sleep(0.2)
            h.bus_data = fresh
            h._gen["bus"] += 1
        with patch.object(h, "_fetch_bus", fetch), patch.object(hub, "SOURCE_TTL", {**hub.SOURCE_TTL, "bus": 1}):
            h._last["bus"] = time.monotonic() - 5              # a poll is due
            h.last_req = (time.time(), "bus", "bus", True, False)   # the Kindle is already on Bus: a regular refresh
            h.frame_response("bus", True)
        self.assertIs(h.bus_data, fresh)                        # the request waited for it (up to BUS_DUE_WAIT) and drew from it
        self.assertGreaterEqual(h._gen["bus"], 1)

    def test_a_tap_onto_bus_does_not_wait_for_a_due_poll(self):
        from unittest.mock import patch
        from inkdock import hub
        h = self._hub()
        h.mock = False
        h.weather = mock.weather()
        old = mock.bus()
        old.synthetic = True
        h.bus_data = old
        h.bus_client = object()
        gate = threading.Event()

        def fetch():
            gate.wait(5)
        with patch.object(h, "_fetch_bus", fetch), patch.object(hub, "SOURCE_TTL", {**hub.SOURCE_TTL, "bus": 1}):
            h._last["bus"] = time.monotonic() - 5              # a poll is due ...
            h.last_req = (time.time(), "weather", "weather", True, False)   # ... but the Kindle was on Weather: this is a tap
            t0 = time.monotonic()
            h.frame_response("bus", True)
            self.assertLess(time.monotonic() - t0, 1.0)         # answered from what is there (was: up to BUS_DUE_WAIT = 2 s)
            gate.set()
        self.assertIs(h.bus_data, old)


class WiredEject(unittest.TestCase):
    class FakeK32:
        def __init__(self, refuse=()):
            self.codes, self.refuse, self.closed = [], set(refuse), 0

        def CreateFileW(self, *a):
            self.codes.append("open")
            return 7

        def DeviceIoControl(self, h, code, *rest):
            self.codes.append(code)
            return 0 if code in self.refuse else 1

        def CloseHandle(self, h):
            self.closed += 1

    def test_fallback_only_after_the_verb_failed_and_never_without_the_lock(self):
        from unittest.mock import patch
        k = self.FakeK32()
        self.assertTrue(wired._eject_fallback("E:", k))
        self.assertEqual(k.codes[:3], ["open", wired.FSCTL_LOCK_VOLUME, wired.FSCTL_DISMOUNT_VOLUME])
        self.assertEqual(k.codes[-1], wired.IOCTL_STORAGE_EJECT_MEDIA)
        self.assertEqual(k.closed, 1)
        busy = self.FakeK32(refuse={wired.FSCTL_LOCK_VOLUME})                  # something has the volume open: stop right there
        self.assertFalse(wired._eject_fallback("E:", busy))
        self.assertEqual(busy.codes, ["open", wired.FSCTL_LOCK_VOLUME])
        self.assertEqual(busy.closed, 1)
        # eject(): the fallback runs only when switched on AND the drive is still there after the Shell verb
        d = Path(tempfile.mkdtemp())
        calls = []
        import types
        with patch.object(wired, "sys", types.SimpleNamespace(platform="win32")), patch.object(wired.subprocess, "run", lambda *a, **kw: None), \
             patch.object(wired, "_eject_fallback", lambda drive: calls.append(drive) or True), patch.object(wired, "FALLBACK_SETTLE", 0.0), \
             patch.object(wired, "_vol", lambda drive: d):
            wired.eject("E:", fallback=False)
            self.assertEqual(calls, [])                                          # off by default
            wired.eject("E:", fallback=True)
            self.assertEqual(calls, ["E:"])                                      # still mounted after the verb
            calls.clear()
            with patch.object(wired, "_vol", lambda drive: d / "gone"):
                wired.eject("E:", fallback=True)
            self.assertEqual(calls, [])                                          # the verb worked: no fallback

    def test_a_bad_drive_string_is_refused(self):
        k = self.FakeK32()
        for bad in ("", "E", "E:" + chr(92) + "x", "e:", "EE:", "E: ; calc", "C:" + chr(92) + "Windows", None):
            self.assertFalse(wired._eject_fallback(bad, k), bad)
        self.assertEqual(k.codes, [])


class Net(unittest.TestCase):
    class FakeResponse:
        def __init__(self, chunks, ctype="application/json"):
            self.chunks, self.headers = list(chunks), {"Content-Type": ctype}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read1(self, n):
            return self.chunks.pop(0)[:n] if self.chunks else b""

    class FakeOpener:
        def __init__(self, response):
            self.response = response

        def open(self, req, timeout=None):
            return self.response

    def _patched(self, response):
        from unittest.mock import patch
        from inkdock import net
        return patch.object(net.urllib.request, "build_opener", lambda *h: self.FakeOpener(response))

    def test_redirect_to_http_is_refused(self):
        import urllib.error
        import urllib.request
        from inkdock import net
        h = net._HttpsOnly()
        req = urllib.request.Request("https://example.com/a")
        for bad in ("http://example.com/b", "https://127.0.0.1/x", "https://" + ".".join(["10", "1", "2", "3"]) + "/x", "https://[::1]/x", "file:///etc/passwd", "ftp://x/y"):
            with self.assertRaises(urllib.error.URLError, msg=bad):
                h.redirect_request(req, None, 302, "Found", {}, bad)
        self.assertIsNotNone(h.redirect_request(req, None, 302, "Found", {}, "https://cdn.example.com/b"))

    def test_only_https_urls_are_fetched(self):
        from inkdock import net
        for bad in ("http://example.com/", "file:///x", "ftp://example.com/", "https://127.0.0.1/", "https://" + ".".join(["192", "168", "1", "1"]) + "/", "https:///x"):
            with self.assertRaises(ValueError, msg=bad):
                net.fetch(bad, 1000, 5)

    def test_oversize_body_is_refused(self):
        from inkdock import net
        with self._patched(self.FakeResponse([b"x" * 600, b"x" * 600])):
            with self.assertRaisesRegex(ValueError, "too large"):
                net.fetch("https://example.com/", 1000, 5)
        with self._patched(self.FakeResponse([b"x" * 600, b"x" * 400])):
            self.assertEqual(len(net.fetch("https://example.com/", 1000, 5)), 1000)      # exactly at the cap is fine

    def test_a_slow_drip_hits_the_deadline_and_wrong_content_type_is_refused(self):
        from unittest.mock import patch
        from inkdock import net
        clock = [0.0]

        def drip():
            while True:
                clock[0] += 10
                yield b"x"
        resp = self.FakeResponse([])
        gen = drip()
        resp.read1 = lambda n: next(gen)
        with self._patched(resp), patch.object(net.time, "monotonic", lambda: clock[0]):
            with self.assertRaises(TimeoutError):
                net.fetch("https://example.com/", 10_000, 5, deadline=30)
        with self._patched(self.FakeResponse([b"abc"], ctype="text/html")):
            with self.assertRaisesRegex(ValueError, "content type"):
                net.fetch("https://example.com/", 100, 5, content_type="image/")


class MediaCard(unittest.TestCase):
    def test_bomb_cover_shows_no_art(self):
        import struct
        import zlib

        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        header = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 20000, 20000, 8, 0, 0, 0, 0))
        bomb = header + chunk(b"IDAT", zlib.compress(b"\x00" * 100)) + chunk(b"IEND", b"")
        self.assertIsNone(modes_media.dither_cover(bomb, (128, 128)))
        self.assertIsNone(modes_media.dither_cover(b"not an image at all", (128, 128)))
        ok = BytesIO()
        Image.new("L", (64, 64), 128).save(ok, "PNG")
        self.assertIsNotNone(modes_media.dither_cover(ok.getvalue(), (32, 32)))


class CalendarErrorText(unittest.TestCase):
    def test_error_note_has_no_path(self):
        from unittest.mock import patch
        from inkdock import calendar_src, hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "calendar": {"source": "ics", "ics": "x"}}, use_mock=True)
        h.mock = False
        secret_path = "C:" + chr(92) + "Users" + chr(92) + "someone" + chr(92) + "cal.ics"

        def boom(*a, **k):
            raise FileNotFoundError(2, "No such file", secret_path)
        with patch.object(calendar_src, "fetch", boom), patch.object(hub, "log", lambda *a: None):
            h._fetch_cal()
        self.assertNotIn("someone", h.cal_err)
        self.assertIn("FileNotFoundError", h.cal_err)


class PanelRepair(unittest.TestCase):
    def test_repair_refuses_a_name_with_shell_characters(self):
        from unittest.mock import patch
        from inkdock import gui
        seen = []

        def run(cmd, **kw):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        for name, expect_literal in (("Ethernet 3", False), ("RNDIS/Ethernet Gadget #2", True), ('x" ; touch /tmp/p #', True), ("a$(id)", True), ("", True)):
            seen.clear()
            with patch.object(gui, "sys", __import__("types").SimpleNamespace(platform="darwin")), patch.object(gui.subprocess, "run", run), \
                 patch.object(gui, "_adapter", lambda: {"found": True, "name": name, "device": "en9"}):
                gui._repair_link("192.168.15.200")
            script = seen[0][-1]
            if expect_literal:
                self.assertNotIn("touch", script)
                self.assertNotIn("$(", script)
                self.assertIn('RNDIS/Ethernet Gadget', script)
            else:
                self.assertIn("Ethernet 3", script)


class UsbWatch(unittest.TestCase):
    """watch-usb: the server runs only while a Kindle (drive or network gadget) is on the cable."""

    def _w(self, grace=60):
        from inkdock import usbwatch
        st = {"present": False, "running": False, "starts": 0, "stops": 0}

        def start():
            st["starts"] += 1
            st["running"] = True

        def stop():
            st["stops"] += 1
            st["running"] = False
        return st, usbwatch.Watcher(lambda: st["present"], lambda: st["running"], start, stop, grace)

    def test_ids(self):
        from inkdock.usbwatch import kindle_present
        self.assertTrue(kindle_present(["USB\VID_1949&PID_0004\G0SERIAL"]))
        self.assertTrue(kindle_present(["USB\VID_0525&PID_A4A2\6&10D2C9A7&0&1"]))
        self.assertFalse(kindle_present(["USB\VID_046D&PID_C52B\5&1", "USB\VID_0525&PID_A4A1\X"]))

    def test_mac_presence_spawns_nothing(self):
        """macOS: the Kindle is seen as a mounted drive or as the bindable USB-network address; no process is started to find out."""
        import socket
        from unittest import mock
        from inkdock import usbwatch
        self.assertFalse(hasattr(usbwatch, "subprocess"))    # the ioreg poll (a fork + 250 KB of XML every 2 s) is gone
        with tempfile.TemporaryDirectory() as t:
            self.assertTrue(usbwatch.mac_kindle_present("203.0.113.9", t))                 # the drive is mounted
            self.assertFalse(usbwatch.mac_kindle_present("203.0.113.9", t + "/absent"))    # no drive, and an address this machine does not have
            self.assertTrue(usbwatch.mac_kindle_present("127.0.0.1", t + "/absent"))       # the gadget's address exists -> bindable
        with mock.patch.object(socket.socket, "bind", side_effect=OSError):
            self.assertFalse(usbwatch.mac_kindle_present("127.0.0.1", "/nonexistent-volume"))

    def test_small_commands_do_not_load_the_renderer(self):
        """watch-usb, the supervisor and the CLI's start-up must not import Pillow or the hub (tens of MB for a process that only waits)."""
        import subprocess
        code = ("import sys; import inkdock.__main__, inkdock.usbwatch, inkdock.wired, inkdock.launcher, inkdock.tailnet, inkdock.log; "
                "print(sorted(m for m in sys.modules if m.split('.')[0] == 'PIL' or m in ('inkdock.hub', 'inkdock.canvas', 'inkdock.gui')))")
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT), timeout=60)
        self.assertEqual(out.stdout.strip(), "[]", out.stderr)
        from inkdock import canvas, log
        self.assertIs(canvas.log, log.log)   # older imports keep working

    def test_knock_wakes_the_server_once(self):
        """Wireless: with no server running the watcher holds the port on the tailnet address; a connection there is the Kindle asking."""
        import socket
        from inkdock import usbwatch
        probe = socket.socket(); probe.bind(("127.0.0.1", 0)); port = probe.getsockname()[1]; probe.close()
        ip = {"v": "127.0.0.1"}
        k = usbwatch.Knock(lambda: ip["v"], port)
        try:
            self.assertFalse(k.poll(False))            # listening now, nobody there
            self.assertIsNotNone(k.sock)
            c = socket.create_connection(("127.0.0.1", port), timeout=2)
            deadline = time.time() + 2
            hit = False
            while not hit and time.time() < deadline:
                hit = k.poll(False)
            c.close()
            self.assertTrue(hit)
            self.assertIsNone(k.sock)                  # the port is free for the server to bind
            s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", port)); s.close()
            self.assertFalse(k.poll(True))             # a server is running: the watcher keeps its hands off the port
            self.assertIsNone(k.sock)
            ip["v"] = ""                               # Tailscale is off: nothing to listen on
            self.assertFalse(k.poll(False))
            self.assertIsNone(k.sock)
        finally:
            k.close()


    def test_start_on_plug_stop_after_grace(self):
        st, w = self._w()
        self.assertEqual(w.tick(0), "idle")
        st["present"] = True
        self.assertEqual(w.tick(2), "started")
        self.assertEqual(w.tick(4), "present")
        st["present"] = False                      # the drive vanishes while the Kindle switches to its network gadget
        self.assertEqual(w.tick(6), "waiting")
        st["present"] = True                       # ... and the gadget appears: the server keeps running
        self.assertEqual(w.tick(10), "present")
        st["present"] = False                      # unplugged
        self.assertEqual(w.tick(12), "waiting")
        self.assertEqual(w.tick(71), "waiting")
        self.assertEqual(w.tick(72), "stopped")
        self.assertEqual((st["starts"], st["stops"]), (1, 1))
        self.assertEqual(w.tick(200), "idle")

    def test_no_double_start_while_server_boots(self):
        st, w = self._w()
        st["present"] = True
        w.tick(0)
        st["running"] = False                      # spawned, not holding its lock yet
        self.assertEqual(w.tick(2), "present")
        self.assertEqual(w.tick(31), "started")    # it really died: start again
        self.assertEqual(st["starts"], 2)

    def test_leaves_a_hand_started_server_alone(self):
        st, w = self._w()
        st["running"] = True                       # InkDock app opened with nothing plugged in
        for t in range(0, 300, 2):
            self.assertEqual(w.tick(t), "idle")
        self.assertEqual(st["stops"], 0)


class Tailnet(unittest.TestCase):
    """The wireless link's host half: finding the tailnet address, the second listener, the idle exit, the Kindle bundle."""

    def test_addresses(self):
        from inkdock import tailnet
        self.assertTrue(tailnet.is_tailnet_ip("100.64.0." "1"))
        self.assertTrue(tailnet.is_tailnet_ip("100.127.255." "254"))
        for bad in ("100.128.0." "1", "192.168.15.200", "192.0.2.1", "", "host", "fd7a::1"):
            self.assertFalse(tailnet.is_tailnet_ip(bad), bad)
        self.assertEqual(tailnet.local_ip({"tailnet": {"ip": "100.64.0." "7"}}), "100.64.0." "7")
        self.assertEqual(tailnet.local_ip({"tailnet": {"ip": "203.0.113.8"}}), "")          # an override outside the tailnet range is refused
        self.assertFalse(tailnet.enabled({}))
        self.assertTrue(tailnet.enabled({"tailnet": {"enabled": True}}))
        self.assertEqual(tailnet.port({"wired": {"port": 9443}}), 9443)
        st = {"Self": {"OS": "macOS", "TailscaleIPs": ["100.64.0." "1", "fd7a::1"]},
              "Peer": {"a": {"OS": "windows", "TailscaleIPs": ["100.64.0." "2"]}, "b": {"OS": "iOS", "TailscaleIPs": ["100.64.0." "3"]},
                       "c": {"OS": "linux", "TailscaleIPs": ["100.64.0." "4"]}}}
        self.assertEqual(tailnet.computers(st), ["100.64.0." "1", "100.64.0." "2"])           # this computer first; phones and servers are not hosts
        self.assertEqual(tailnet.computers({}), [])
        mac_st = {"Peer": {"m": {"OS": "macOS", "TailscaleIPs": ["100.64.0." "9"]}}}
        self.assertEqual(tailnet.mac_peer_ip(mac_st), "100.64.0." "9")
        self.assertEqual(tailnet.mac_peer_ip({"Peer": {"a": mac_st["Peer"]["m"], "b": mac_st["Peer"]["m"]}}), "")

    def _run(self, **kw):
        """wired.run in a thread against a fake `serve`; returns (thread, binds, hub)."""
        from unittest import mock
        from inkdock import server, wired
        binds = []

        class FakeHttpd:
            def __init__(self, bind):
                self.bind, self.closed = bind, False
                binds.append(self)

            def serve_forever(self):
                while not self.closed:
                    time.sleep(0.01)

            def shutdown(self):
                self.closed = True

            def server_close(self):
                pass
        hub = types.SimpleNamespace(last_req=None)
        patches = [mock.patch.object(server, "serve", lambda hub, token, bind, port, cert, key: FakeHttpd((bind, port))),
                   mock.patch.object(wired, "ip_present", lambda ip: False), mock.patch.object(wired, "_address_alive", lambda ip: True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        th = threading.Thread(target=lambda: wired.run(hub, "t" * 40, "192.168.15.200", 8443, "c", "k", poll=0.02, **kw), daemon=True)
        th.start()
        return th, binds, hub

    def test_second_listener_only_on_the_tailnet_address_and_idle_exit(self):
        ip = {"v": ""}
        th, binds, hub = self._run(tailnet_ip=lambda: ip["v"], tailnet_port=8443, idle_exit=0.6)
        time.sleep(0.15)
        self.assertEqual(binds, [])                      # Tailscale off: nothing is listening anywhere
        ip["v"] = "100.64.0." "1"
        time.sleep(0.15)
        self.assertEqual([b.bind for b in binds], [("100.64.0." "1", 8443)])   # bound to the tailnet address only, never 0.0.0.0
        hub.last_req = (time.time(), "auto", "weather", True, False)        # the Kindle is asking: not idle
        time.sleep(0.4)
        self.assertTrue(th.is_alive())
        ip["v"] = ""                                     # Tailscale switched off: the listener goes with it
        time.sleep(0.15)
        self.assertTrue(binds[0].closed)
        th.join(3)
        self.assertFalse(th.is_alive())                  # quiet for idle_exit seconds with no Kindle on the cable: the server stops itself

    def test_no_idle_exit_unless_asked(self):
        th, binds, hub = self._run(tailnet_ip=lambda: "", idle_exit=0)
        time.sleep(0.3)
        self.assertTrue(th.is_alive())                   # a server started for the cable (or by hand) never stops by itself

    def test_spawn_passes_idle_exit(self):
        from unittest import mock
        from inkdock import launcher
        with mock.patch.object(launcher.subprocess, "Popen") as po:
            launcher.spawn_server()
            launcher.spawn_server(idle_exit=900)
        self.assertEqual(po.call_args_list[0].args[0][1:], ["-m", "inkdock", "serve", "--wired"])
        self.assertEqual(po.call_args_list[1].args[0][1:], ["-m", "inkdock", "serve", "--wired", "--idle-exit", "900"])

    def test_bundle(self):
        from inkdock import bundle
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "token").write_text("k" * 40)
            (t / "server.pem").write_text("CERT")
            (t / "authkey").write_text("tskey-auth-EXAMPLE\n")
            cfg = {"server": {"token_file": str(t / "token")}, "wired": {"tls_cert": str(t / "server.pem")},
                   "tailnet": {"authkey_file": str(t / "authkey")}, "smart": {}}
            fake = lambda version="": ("1.2.3", b"CLI", b"DAEMON")   # noqa: E731  (no download in a test)
            out = t / "dist"
            bundle.build_tailnet(cfg, out, hosts=["100.64.0." "1", "100.64.0." "2"], fetch=fake)
            conf = (out / "inkdock" / "tailnet.conf").read_text()
            self.assertIn("LINK=tailnet\n", conf)
            self.assertIn('URL="https://192.168.15.200:8443/frame.png"', conf)     # the name the pinned certificate was issued for
            self.assertIn('TS_HOSTS="100.64.0.' '1 100.64.0.' '2"', conf)
            self.assertIn("NET_CHECK=wifi", conf)
            self.assertIn("MIN_REFRESH=15", conf)
            self.assertIn("CHARGING_REFRESH=10", conf)
            self.assertIn("INTERACTIVE_REFRESH=5", conf)
            self.assertIn("TS_PRIMARY_RECHECK=300", conf)
            self.assertEqual((out / "inkdock" / "tailnet.pem").read_text(), "CERT")   # the same pin as on the cable
            self.assertEqual((out / "inkdock" / "ts" / "tailscaled").read_bytes(), b"DAEMON")
            self.assertEqual((out / "inkdock" / "ts" / "tailscale").read_bytes(), b"CLI")
            self.assertEqual((out / "inkdock" / "ts" / "authkey").read_text(), "tskey-auth-EXAMPLE\n")
            for bad in (["198.51.100.5"], ["100.64.0." "1; reboot"]):
                with self.assertRaises(SystemExit):
                    bundle.build_tailnet(cfg, out, hosts=bad, fetch=fake)
            with self.assertRaises(SystemExit):   # only Tailscale's own package host is ever downloaded from
                bundle._get("https://example.com/tailscale.tgz")
            with self.assertRaises(SystemExit):
                bundle.fetch_tailscale("1.2.3; rm")
            bundle.build_auto(out, wifi="tailnet")
            self.assertIn("AUTO_WIFI=tailnet\n", (out / "inkdock" / "auto.conf").read_text())
            self.assertTrue((out / "inkdock" / "menu.sum").read_text().strip())
            self.assertTrue((out / "inkdock" / "menu" / "black.png").exists() and (out / "inkdock" / "menu" / "white.png").exists())
            bundle.build_auto(out)
            self.assertNotIn("AUTO_WIFI", (out / "inkdock" / "auto.conf").read_text())



class ScreenMirror(unittest.TestCase):
    """The screen-mirror view: capture -> e-ink frame, zoom taps, the rate-limited change code, never in the carousel or Auto."""

    def _screen(self, cfg=None, img=None):
        from inkdock import screen
        box = {"img": img if img is not None else Image.new("RGB", (3840, 2160), (30, 30, 30)), "n": 0}

        def grab():
            box["n"] += 1
            return box["img"]
        return screen.Screen(cfg if cfg is not None else {"screen": {"enabled": True}}, grab=grab), box

    def test_whole_display_is_letterboxed_and_zoom_fills_the_canvas(self):
        sc, _ = self._screen()
        crop, dest = sc.layout((3840, 2160), (1448, 1072))
        self.assertEqual(crop, (0, 0, 3840, 2160))
        self.assertEqual(dest[2] - dest[0], 1448)
        self.assertLess(dest[3] - dest[1], 1072)
        self.assertEqual(sc.tap((1448, 1072), 900, 500), "hit")
        crop, dest = sc.layout((3840, 2160), (1448, 1072))
        self.assertEqual((dest[2] - dest[0], dest[3] - dest[1]), (1448, 1072))   # zoomed: the whole canvas
        self.assertEqual(crop[2], 3840)   # a tap near the right edge clamps the zoomed area to the display
        self.assertAlmostEqual((crop[2] - crop[0]) / 3840, 0.5, places=2)   # 2x of the fitted view
        self.assertEqual(sc.tap((1448, 1072), 500, 500), "hit")
        self.assertIsNone(sc.zoom)   # a second tap zooms back out

    def test_dark_display_is_inverted_for_the_whole_display_with_hysteresis(self):
        sc, box = self._screen()
        img = sc.render((1448, 1072))
        self.assertEqual(img.getpixel((724, 500)), 255)     # a dark theme comes out as clean white paper on e-ink
        self.assertTrue(sc.is_dark(Image.new("RGB", (3840, 2160), (110, 110, 110))))   # between the thresholds: unchanged
        self.assertFalse(sc.is_dark(Image.new("RGB", (3840, 2160), (230, 230, 230))))
        self.assertGreater(len(canvas.finish(img)), 1000)

    def test_colours_become_distinct_greys_and_photos_dither_instead_of_banding(self):
        from PIL import ImageDraw
        from inkdock import screen
        shot = Image.new("RGB", (1920, 1080), (255, 255, 255))
        d = ImageDraw.Draw(shot)
        d.rectangle((100, 100, 400, 400), fill=(230, 80, 70))     # red and green bars of a chart: nearly the same luma,
        d.rectangle((500, 100, 800, 400), fill=(80, 160, 90))     # one grey under plain conversion
        d.rectangle((900, 100, 1200, 400), fill=(128, 128, 128))  # neutral grey: no colour ink
        d.rectangle((100, 600, 400, 640), fill=(0, 0, 0))         # black text
        for x in range(1300, 1900):                               # a smooth gradient (a photo, a video)
            d.line((x, 600, x, 900), fill=(int(255 * (x - 1300) / 600),) * 3)
        sc, _ = self._screen({"screen": {"enabled": True, "invert": False}}, img=shot)
        out = sc.render((1448, 1072))
        frame = Image.open(BytesIO(canvas.finish(out))).rotate(-90, expand=True)   # what the Kindle paints (16 greys)
        crop, dest = sc.layout(shot.size, (1448, 1072))
        k = (dest[2] - dest[0]) / shot.size[0]
        at = lambda x, y: (dest[0] + int(x * k), dest[1] + int(y * k))
        from PIL import ImageStat

        def mean(box):   # the average grey over a patch (dithered patches mix two neighbouring greys)
            return ImageStat.Stat(frame.crop((*at(*box[:2]), *at(*box[2:])))).mean[0]
        red, green, grey = mean((150, 150, 350, 350)), mean((550, 150, 750, 350)), mean((950, 150, 1150, 350))
        self.assertGreater(abs(red - green), 34)                 # at least two of the 16 greys apart
        self.assertEqual(frame.getpixel(at(1000, 500)), 255)     # white paper stays clean white (no dither speckle)
        self.assertEqual(frame.getpixel(at(250, 620)), 0)        # black stays solid black
        row = [frame.getpixel(at(1300 + i, 750)) for i in range(0, 600, 3)]
        self.assertGreater(len(set(row)), 10)                    # the gradient keeps its tones
        flat = frame.crop((*at(1590, 700), *at(1610, 800)))      # a narrow slice of it: mixed neighbouring greys, not one band
        self.assertGreater(len(set(flat.get_flattened_data())), 1)
        self.assertEqual(out.tobytes(), sc.render((1448, 1072)).tobytes())   # an unchanged display gives the same picture (ordered dither)
        plain = screen.Screen({"screen": {"enabled": True, "invert": False, "color": 0, "dither": False}}, grab=lambda: shot).render((1448, 1072))
        self.assertLess(abs(plain.getpixel(at(250, 250)) - plain.getpixel(at(650, 250))), 34)   # without colour ink they nearly merge
        self.assertEqual(screen.settings({"screen": {"color": 9}})["color"], 2.0)
        self.assertIs(screen.settings({})["dither"], True)

    def test_change_code_ignores_noise_and_is_rate_limited(self):
        from PIL import ImageDraw
        from inkdock import screen
        sc, box = self._screen({"screen": {"enabled": True, "min_interval": 0.5, "poll": 0.5}})
        a = sc.sig()
        self.assertEqual(sc.sig(), a)
        self.assertEqual(box["n"], 1)   # the grab is reused within [screen] poll (the watch asks every 0.25 s)
        cursor = box["img"].copy(); ImageDraw.Draw(cursor).rectangle((1000, 1000, 1003, 1040), fill=(255, 255, 255))
        box["img"] = cursor; sc._raw = None
        sc._sig_at -= 1.0
        self.assertEqual(sc.sig(), a)   # a blinking cursor is below the noise threshold
        text = box["img"].copy(); ImageDraw.Draw(text).rectangle((1000, 1000, 1400, 1100), fill=(255, 255, 255))
        box["img"] = text; sc._raw = None; sc._sig_at = time.monotonic()
        self.assertEqual(sc.sig(), a)   # a real change, but too soon after the last one
        sc._sig_at -= 1.0; sc._raw = None
        b = sc.sig()
        self.assertNotEqual(b, a)
        self.assertRegex(b, r"^[a-z0-9]{1,12}$")
        self.assertEqual(screen.settings({"screen": {"zoom": 99}})["zoom"], 4.0)
        self.assertIs(screen.settings({"screen": {"invert": "true"}})["invert"], True)
        self.assertEqual(screen.settings({"screen": {"invert": "auto"}})["invert"], "auto")
        self.assertEqual(screen.settings({})["enabled"], sys.platform == "win32")   # PC only unless asked for

    def test_hub_serves_it_with_a_zoom_zone_but_never_in_the_carousel_or_auto(self):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "screen": {"enabled": True}}, use_mock=True)
        png, refresh, shown = h.frame_response("screen", True)
        self.assertEqual(shown, "screen")
        self.assertEqual(Image.open(BytesIO(png)).size, (1072, 1448))
        self.assertEqual(h.hotspot("screen", True), "200,0,800,1000")
        self.assertRegex(h.watch_sig("screen"), r"^s[0-9a-f]{15}$")
        self.assertNotIn("screen", h.carousel())
        self.assertNotIn("screen", h.CAROUSEL_ALL)
        self.assertNotEqual(h._auto_mode(), "screen")
        h.frame_response("screen", True, tap=(500, 500))
        self.assertEqual(h.tap_result.value, "hit")
        self.assertIsNotNone(h.screen.zoom)
        h.frame_response("weather", True)
        self.assertIsNone(h.screen.zoom)   # leaving the mirror resets the zoom
        self.assertEqual(h.watch_sig("weather"), "")   # other views never capture the display

    def test_disabled_shows_a_notice_and_never_watches(self):
        from inkdock import hub, screen
        sc, box = self._screen({"screen": {"enabled": False}})
        img = screen.view(Ctx({"screen": {"enabled": False}}, datetime.now(), True, screen=sc))
        self.assertGreater(img.getpixel((10, 10)), 250)
        h = hub.Hub({"location": {"timezone": "UTC"}, "screen": {"enabled": False}}, use_mock=True)
        self.assertEqual(h.watch_sig("screen"), "")


class ScreenMirrorTouch(unittest.TestCase):
    """Pinch to zoom (1..4x), drag to move, the visible-part-only capture and the cheaper change code."""

    def _screen(self, opts=None):
        from inkdock import screen
        img = Image.new("RGB", (3840, 2160), (30, 30, 30))
        calls = []

        def grab(bbox=None):
            calls.append(bbox)
            return img.crop(bbox) if bbox else img
        cfg = {"screen": {"enabled": True, **(opts or {})}}
        return screen.Screen(cfg, grab=grab), calls

    def test_pinch_zooms_up_to_4x_around_the_fingers_and_back_out(self):
        sc, _ = self._screen()
        C = (1448, 1072)
        self.assertEqual(sc.gesture(C, ("p", 200, 500, 500)), "hit")
        self.assertAlmostEqual(sc.factor, 2.0)
        self.assertIsNotNone(sc.zoom)
        before = sc._display_point(C, 600, 400)
        sc.gesture(C, ("p", 150, 600, 400))
        self.assertAlmostEqual(sc.factor, 3.0)
        after = sc._display_point(C, 600, 400)
        self.assertLess(abs(before[0] - after[0]), 4)   # the point under the fingers stays under them
        self.assertLess(abs(before[1] - after[1]), 4)
        sc.gesture(C, ("p", 300, 500, 500))
        self.assertEqual(sc.factor, 4.0)                 # capped at 4x
        crop = sc.layout(sc.size, C)[0]
        self.assertAlmostEqual((crop[2] - crop[0]) / 3840, 0.25, places=2)
        sc.gesture(C, ("p", 20, 500, 500))
        self.assertIsNone(sc.zoom)                       # pinched below ~1.15x: the whole display again
        self.assertEqual(sc.factor, 1.0)

    def test_drag_moves_the_zoomed_area_and_stops_at_the_edges(self):
        sc, _ = self._screen()
        C = (1448, 1072)
        self.assertEqual(sc.gesture(C, ("m", 100, 0)), "miss")   # nothing to move on the whole display
        sc.gesture(C, ("p", 200, 500, 500))
        x0 = sc.layout(sc.size, C)[0][0]
        sc.gesture(C, ("m", -100, 0))                            # finger to the left: the picture follows, the view moves right
        x1 = sc.layout(sc.size, C)[0][0]
        self.assertAlmostEqual(x1 - x0, 100 / 1000 * 1448 / (1448 / 3840 * 2), delta=3)
        for _ in range(20):
            sc.gesture(C, ("m", -500, -500))
        crop = sc.layout(sc.size, C)[0]
        self.assertEqual((crop[2], crop[3]), (3840, 2160))       # clamped to the bottom-right corner
        sc.gesture(C, ("m", 200, 0))
        self.assertLess(sc.layout(sc.size, C)[0][2], 3840)       # and the opposite drag moves at once (no dead travel)

    def test_zoomed_capture_grabs_only_the_visible_part(self):
        sc, calls = self._screen()
        C = (1448, 1072)
        sc.render(C)
        self.assertEqual(calls[-1], None)                        # whole display while not zoomed
        sc.gesture(C, ("p", 400, 500, 500))
        sc._raw = None
        img = sc.render(C)
        self.assertEqual(calls[-1], sc.layout(sc.size, C)[0])    # 4x: a sixteenth of the display
        self.assertEqual(img.size, C)
        self.assertEqual(sc.state_key(), sc.state_key())
        self.assertIn("z400", sc.state_key())

    def test_a_capture_function_without_bbox_still_works_zoomed(self):
        from inkdock import screen
        img = Image.new("RGB", (1920, 1080), (240, 240, 240))
        sc = screen.Screen({"screen": {"enabled": True}}, grab=lambda: img)
        sc.render((1448, 1072))
        sc.gesture((1448, 1072), ("p", 250, 300, 300))
        sc._raw = None
        self.assertEqual(sc.render((1448, 1072)).size, (1448, 1072))

    def test_reuse_is_adaptive_and_the_thumbnail_is_made_once_per_grab(self):
        from inkdock import screen
        sc, calls = self._screen()
        sc._grab_s = 0.065
        self.assertAlmostEqual(sc.reuse_for(), 0.39)             # 4K whole display: ~a sixth of a core, only while the mirror is open
        sc._grab_s = 0.002
        self.assertEqual(sc.reuse_for(), screen.MIN_POLL)        # a small zoomed grab: at most every 0.25 s
        sc._grab_s = 5
        self.assertEqual(sc.reuse_for(), 0.4)                    # never longer than [screen] poll
        sc._grab_s = 0.065
        from unittest.mock import patch
        orig, n = Image.Image.reduce, [0]

        def counting(img, *a, **k):
            n[0] += 1
            return orig(img, *a, **k)
        with patch.object(Image.Image, "reduce", counting):
            for _ in range(6):
                sc.sig()
        self.assertEqual(len(calls), 1)
        self.assertEqual(n[0], 1)                                # was: a 4K reduce on every look (every 0.25 s per watcher)
        self.assertEqual(screen.settings({})["min_interval"], 0.3)

    def test_hub_passes_gestures_and_keeps_one_cached_frame_per_change(self):
        from inkdock import hub
        h = hub.Hub({"location": {"timezone": "UTC"}, "screen": {"enabled": True}}, use_mock=True)
        h.frame_response("screen", True)
        png1, _, _ = h.frame_response("screen", True)
        png2, _, _ = h.frame_response("screen", True)
        self.assertIs(png1, png2)                                 # unchanged display, same zoom: not rendered again
        h.frame_response("screen", True, gesture=("p", 200, 500, 500))
        self.assertEqual(h.tap_result.value, "hit")
        self.assertAlmostEqual(h.screen.factor, 2.0)
        h.frame_response("screen", True, gesture=("m", 50, 0))
        keys = [k for k in h.cache if isinstance(k[0], str) and k[0].startswith("screen|") and k[1] is True]
        self.assertEqual(len(keys), 1)                            # one frame per orientation kept, not one per change
        h.frame_response("weather", True)
        self.assertIsNone(h.screen.zoom)
        self.assertEqual(h.screen.factor, 1.0)

    def test_server_takes_gestures_and_answers_an_inline_watch_with_the_picture(self):
        import http.client
        from inkdock import server as srv

        class P:
            modes = ["screen"]
            sig = "aaa"
            watch_max = 30
            screen = object()

            def __init__(self):
                self.got = []

            def frame_response(self, mode, landscape, flip=False, gesture=None):
                self.got.append(gesture)
                return b"\x89PNG-" + self.sig.encode(), 10, "screen"

            def watch_sig(self, mode):
                return self.sig
        p = P()
        httpd = srv.serve(p, "tok", "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]

        def get(q, headers=None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", "/frame.png?mode=screen&o=landscape" + q, headers={"Authorization": "Bearer tok", **(headers or {})})
            r = c.getresponse(); body = r.read()
            return r, body
        try:
            self.assertEqual(get("&g=p180_400_600")[0].status, 200)
            self.assertEqual(p.got[-1], ("p", 180, 400, 600))
            get("&g=m-120_35")
            self.assertEqual(p.got[-1], ("m", -120, 35))
            for bad in ("&g=p5_1_1", "&g=m2000_0", "&g=x1_2", "&g=p100_1001_0", "&i=2&w=1&s=aaa"):
                self.assertEqual(get(bad)[0].status, 404, bad)
            r, body = get("&w=1&s=aaa&i=1")
            self.assertEqual((r.status, body), (304, b""))      # quiet: re-arm, nothing to paint
            threading.Timer(0.4, lambda: setattr(p, "sig", "bbb")).start()
            t0 = time.monotonic()
            r, body = get("&w=10&s=aaa&i=1")
            self.assertEqual((r.status, body), (200, b"\x89PNG-bbb"))   # the change brings the picture itself
            self.assertLess(time.monotonic() - t0, 3)
            self.assertEqual(r.getheader("X-InkDock-Mode"), "screen")
            self.assertEqual(get("&w=5&s=aaa")[0].status, 204)    # without i=1: the plain watch, as before
        finally:
            httpd.shutdown(); httpd.server_close()


class MirrorHopHeader(unittest.TestCase):
    """The Kindle hops to the PC over Tailscale for the mirror only when the picture says a Mac drew it (X-InkDock-Host)."""

    def test_the_host_kind_is_sent_and_nothing_else_is(self):
        import http.client
        from inkdock import server as srv

        class P:
            modes = ["weather"]

            def __init__(self, host):
                self.host = host

            def frame(self, mode, landscape, flip=False):
                return b"png-bytes", 60
        for host, want in (("mac", "mac"), ("pc", "pc"), ("evil\r\nX: 1", None)):
            httpd = srv.serve(P(host), "tok", "127.0.0.1", 0)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                c.request("GET", "/frame.png?mode=weather&o=landscape", headers={"Authorization": "Bearer tok"})
                r = c.getresponse(); r.read()
                self.assertEqual(r.getheader("X-InkDock-Host"), want, host)
            finally:
                httpd.shutdown(); httpd.server_close()

    def test_the_mac_notice_points_at_the_hop(self):
        from inkdock import screen
        sc = screen.Screen({"screen": {"enabled": False}}, grab=lambda: None)
        from unittest.mock import patch
        with patch.object(screen.sys, "platform", "darwin"):
            img = sc.render((1448, 1072))
        self.assertGreater(img.getpixel((10, 10)), 250)


class KindleModels(unittest.TestCase):
    """Other Kindle models: frames and menu pictures are scaled to the model's panel; the bundle tells the Kindle its size."""

    def tearDown(self):
        canvas.set_panel(canvas.NATIVE_W, canvas.NATIVE_H)

    def test_the_default_is_the_tested_paperwhite_3(self):
        from inkdock import models
        self.assertEqual(models.panel({}), (1072, 1448))
        self.assertTrue(models.MODELS[models.DEFAULT].verified)

    def test_a_model_name_or_an_explicit_panel_picks_the_size(self):
        from inkdock import models
        self.assertEqual(models.panel({"display": {"kindle": "PW5"}}), (1236, 1648))
        self.assertEqual(models.panel({"display": {"kindle": "pw5", "panel": "1680x1264"}}), (1264, 1680))   # panel wins, either order
        for bad in ({"display": {"kindle": "nook"}}, {"display": {"panel": "12x34"}}, {"display": {"panel": "1000x3000"}}):
            with self.assertRaises(SystemExit):
                models.panel(bad)

    def test_every_model_is_close_to_the_design_canvas_shape(self):
        from inkdock import models
        design = models.DESIGN[0] / models.DESIGN[1]
        for key, m in models.MODELS.items():
            self.assertLess(abs(m.width / m.height - design) / design, 0.02, key)

    def test_finished_frames_are_scaled_to_the_panel_and_keep_16_greys(self):
        img, d = canvas.new_canvas(1448, 1072)
        d.rectangle((0, 0, 724, 1072), fill=0)
        for w, h in ((1236, 1648), (600, 800), (1072, 1448)):
            canvas.set_panel(w, h)
            out = Image.open(BytesIO(canvas.finish(img.copy())))
            self.assertEqual(out.size, (w, h))
            self.assertTrue(all(v % 17 == 0 for v in set(out.getdata())))

    def test_bundle_writes_the_panel_and_touch_range(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            bundle.build({"smart": {}}, "away", "", None, False, True, 0, out, panel=(1236, 1648))
            conf = (out / "inkdock" / "away.conf").read_text(encoding="utf-8")
        for line in ("PANEL_W=1236", "PANEL_H=1648", "TOUCH_X_MAX=1235", "TOUCH_Y_MAX=1647", "TOUCH_DEVICE=auto"):
            self.assertIn(line, conf.splitlines())

    def test_menu_pictures_follow_the_panel(self):
        canvas.set_panel(758, 1024)
        with tempfile.TemporaryDirectory() as td:
            menu.write_assets(Path(td))
            for name in ("landscape.b0.a0.png", "portrait-f.b3.a1.png", "black.png", "lost.landscape.png"):
                self.assertEqual(Image.open(Path(td) / "menu" / name).size, (758, 1024), name)
            self.assertIn("landscape close", (Path(td) / "menu.layout").read_text(encoding="utf-8"))   # per-mille: unchanged

    def test_the_cli_bundle_takes_a_model(self):
        from inkdock import __main__ as cli
        with tempfile.TemporaryDirectory() as td:
            cli.main(["bundle", "away", "--offline", "--kindle", "kt4", "--out", td])
            conf = (Path(td) / "inkdock" / "away.conf").read_text(encoding="utf-8")
        self.assertIn("PANEL_W=600", conf)
        self.assertEqual(tuple(canvas.PANEL), (600, 800))   # (tearDown puts the default back)


class PerformanceSource(unittest.TestCase):
    """Performance from either computer: the source rule, the peer answers, the PC reading the Mac's calendar directly."""

    def test_picker_follows_games_then_recent_input_with_hysteresis(self):
        from inkdock.activity import Activity as A, SourcePicker
        p = SourcePicker(switch_after=20)
        self.assertEqual(p.choose("pc", 0, A("mac", 1), A("pc", 500)), ("pc", ""))            # a fixed choice is obeyed
        self.assertEqual(p.choose("pc", 0, A("mac", 1), None), ("mac", "PC ASLEEP"))          # ... unless that computer is away
        self.assertEqual(p.choose("mac", 0, A("mac", 1), None), ("mac", ""))
        p = SourcePicker(switch_after=20)
        self.assertEqual(p.choose("auto", 0, A("pc", 300), A("mac", 2)), ("mac", "AUTO"))      # first look: no waiting
        self.assertEqual(p.choose("auto", 5, A("pc", 300, True), A("mac", 2)), ("mac", "AUTO"))   # a PC game beats newer Mac input...
        self.assertEqual(p.choose("auto", 24, A("pc", 300, True), A("mac", 2)), ("mac", "AUTO"))
        self.assertEqual(p.choose("auto", 25, A("pc", 300, True), A("mac", 2)), ("pc", "AUTO"))   # ...once it has led for 20 s
        self.assertEqual(p.choose("auto", 30, A("pc", 300), A("mac", 2)), ("pc", "AUTO"))      # the Mac leads from 30 s
        self.assertEqual(p.choose("auto", 40, A("pc", 1), A("mac", 2)), ("pc", "AUTO"))        # a glance back at the PC resets that
        self.assertEqual(p.choose("auto", 55, A("pc", 300), A("mac", 2)), ("pc", "AUTO"))
        self.assertEqual(p.choose("auto", 74, A("pc", 300), A("mac", 2)), ("pc", "AUTO"))
        self.assertEqual(p.choose("auto", 75, A("pc", 300), A("mac", 2)), ("mac", "AUTO"))
        self.assertEqual(p.choose("auto", 80, A("pc", 300), None), ("pc", "AUTO · MAC ASLEEP"))
        self.assertEqual(SourcePicker().choose("auto", 0, A("pc", None), A("mac", 999))[0], "mac")   # unknown idle never wins

    def _payloads(self):
        import dataclasses
        s, hist, fs = mock.pc_sample()
        pc = {"host": "pc", "activity": {"host": "pc", "idle_s": 1.0, "game": False},
              "pc": {"sample": dataclasses.asdict(s), "hist": {k: list(v) for k, v in hist.items()}, "frames": dataclasses.asdict(fs),
                     "hint": "", "fps_idle": False, "top_procs": [["Game", 40.0, 2_000_000_000]]}}
        mac = {"host": "mac", "activity": {"host": "mac", "idle_s": 1.0, "game": False}, "mac": dataclasses.asdict(mock.mac_sample())}
        return json.loads(json.dumps(pc)), json.loads(json.dumps(mac))   # exactly what crosses the wire

    def test_the_other_computers_reading_renders_with_its_own_layout(self):
        from inkdock import hub
        pc, mac = self._payloads()
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True, host="mac")
        for payload, want_mac in ((pc, False), (mac, True)):
            for land in (True, False):
                ctx = h._remote_perf_ctx(payload, land, h._now(), "AUTO")
                self.assertIsNotNone(ctx)
                self.assertEqual(ctx.mac is not None, want_mac)
                self.assertEqual(ctx.source_label, "AUTO")
                png = canvas.finish(modes_perf.performance(ctx))
                self.assertEqual(Image.open(BytesIO(png)).size, (1072, 1448))
        h._remote_perf_ctx(pc, True, h._now(), "AUTO")          # the PC is presenting frames: its stats repaint at the busy pace here too
        h.mock = False
        try:
            self.assertEqual(h._refresh_for("performance"), h.perf_active)
        finally:
            h.mock = True
        self.assertIsNone(h._remote_perf_ctx({"pc": {"sample": {"t": 1}}}, True, h._now(), ""))   # an older peer's reading: ignored

    def test_choice_uses_the_peer_reading_and_the_setting(self):
        from inkdock import hub, activity as act
        pc, _ = self._payloads()

        class FakePeer:
            enabled = True
            def sample(self, fresh): return pc
        h = hub.Hub({"location": {"timezone": "UTC"}}, use_mock=True, host="mac")
        h.peer = FakePeer()
        h._mac = (time.monotonic(), mock.mac_sample())
        real = act.idle_seconds
        act.idle_seconds = lambda: 300.0      # this Mac untouched for 5 min; the PC used a second ago
        try:
            h.mock = False
            self.assertEqual(h._perf_choice(), ("pc", "AUTO", pc))
            h.picker = act.SourcePicker()
            h.cfg["performance"] = {"source": "mac"}
            self.assertEqual(h._perf_choice(), ("mac", "", None))
        finally:
            h.mock = True
            act.idle_seconds = real
        self.assertTrue(h._perf_sources_available)
        from inkdock import modes_common
        self.assertEqual(h.hotspot("performance", True), ",".join(str(v) for v in modes_common.performance_source_zone(True)))
        h.cfg["performance"] = {"source": "auto"}
        self.assertEqual(h.perf_source(), "auto")
        FakePeer.enabled = False
        self.assertIsNone(h.hotspot("performance", True))   # no other computer: no tap zone, the corner is an ordinary tap

    def test_kindle_override_is_temporary_and_only_offered_with_both_sources(self):
        from inkdock import hub, activity as act, modes_common
        pc, _ = self._payloads()
        pc["activity"]["idle_s"] = 300.0

        class FakePeer:
            enabled = True
            def sample(self, fresh): return pc

        h = hub.Hub({"location": {"timezone": "UTC"}, "performance": {"source": "auto"}}, use_mock=True, host="mac")
        h.peer = FakePeer()
        h._mac = (time.monotonic(), mock.mac_sample())
        real = act.idle_seconds
        act.idle_seconds = lambda: 1.0
        try:
            h.mock = False
            self.assertEqual(h._perf_choice()[0], "mac")                # Auto follows the Mac's newer input
            self.assertTrue(h._perf_sources_available)
            pc_box, mac_box, _ = modes_common.performance_source_boxes(True)
            tx = ((pc_box[0] + pc_box[2]) // 2) * 1000 // 1448
            ty = ((pc_box[1] + pc_box[3]) // 2) * 1000 // 1072
            self.assertEqual(h.performance_source_tap(True, tx, ty), "hit")
            self.assertEqual(h._perf_choice()[0], "pc")                   # the tap overrides Auto immediately
            self.assertEqual(h.perf_source(), "auto")                      # it does not persist the override
            source, left = h._perf_override_state()
            self.assertEqual(source, "pc")
            self.assertGreater(left, 0)
            h._perf_override = ("pc", time.monotonic() - 1)
            self.assertEqual(h._perf_override_state(), ("", 0))
            h.picker = act.SourcePicker()
            self.assertEqual(h._perf_choice()[0], "mac")                   # Auto resumes when the timer expires
            FakePeer.enabled = False
            self.assertIsNone(h.hotspot("performance", True))
            self.assertEqual(h.performance_source_tap(True, tx, ty), "miss")
        finally:
            h.mock = True
            act.idle_seconds = real

    def test_performance_selector_buttons_are_equal_and_stay_above_widgets(self):
        from inkdock import modes_common
        for landscape, (w, h) in ((True, (1448, 1072)), (False, (1072, 1448))):
            pc, mac, _ = modes_common.performance_source_boxes(landscape)
            self.assertEqual(pc[2] - pc[0], mac[2] - mac[0])
            self.assertLessEqual(pc[3], 32)
            self.assertLess(pc[3], 36)       # widgets begin at the 36 px panel margin
            zone = modes_common.performance_source_zone(landscape)
            self.assertLess(zone[0], zone[2])
            self.assertEqual(modes_common.performance_source_at(landscape, ((pc[0] + pc[2]) // 2) * 1000 // w,
                                                                    ((pc[1] + pc[3]) // 2) * 1000 // h), "pc")
            self.assertEqual(modes_common.performance_source_at(landscape, ((mac[0] + mac[2]) // 2) * 1000 // w,
                                                                    ((mac[1] + mac[3]) // 2) * 1000 // h), "mac")

    def test_performance_selector_renders_in_both_orientations(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        s, hist, fs = mock.pc_sample()
        now = datetime(2026, 12, 3, 15, 0, tzinfo=ZoneInfo("UTC"))
        cfg = {"units": {}, "location": {"timezone": "UTC"}, "calendar": {}}
        for landscape in (True, False):
            ctx = Ctx(cfg, now, landscape, s, hist, fs, "", mock.weather(now.date()), None,
                      perf_sources_available=True, perf_source="mac", perf_override_seconds=1200)
            frame = canvas.finish(modes_perf.performance(ctx))
            self.assertEqual(Image.open(BytesIO(frame)).size, (1072, 1448))

    def test_peer_answers_are_fixed_and_need_the_peer_token(self):
        import http.client
        from inkdock import server as srv

        class P(ServerRobustness._P):
            def __init__(self): self.source, self.override, self.noted = None, None, 0
            def peer_sample(self): return {"v": 1, "host": "pc", "activity": {"host": "pc", "idle_s": 3, "game": False}}
            def peer_calendar(self): return None
            def peer_ping(self): return {"v": 1, "host": "pc"}
            def note_peer(self): self.noted += 1
            def set_perf_source(self, source, relay=True): self.source = (source, relay)
            def set_perf_override(self, source, seconds, relay=True): self.override = (source, seconds, relay)
        p = P()
        httpd = srv.serve(p, "kindle-token", "127.0.0.1", 0, peer_token="p" * 40)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def post(token, body):
                c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                c.request("POST", "/peer-command", json.dumps(body).encode(), {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                r = c.getresponse()
                return r.status, r.getheader("Content-Type"), r.read()
            self.assertEqual(post("kindle-token", {"v": 1, "op": "sample"})[0], 404)       # the Kindle's token never reads the peer path
            st, ct, body = post("p" * 40, {"v": 1, "op": "sample"})
            self.assertEqual((st, ct, json.loads(body)["host"], p.noted), (200, "application/json", "pc", 1))
            self.assertEqual(post("p" * 40, {"v": 1, "op": "sample", "x": 1})[0], 404)     # nothing extra in the request
            st, ct, body = post("p" * 40, {"v": 1, "op": "ping"})
            self.assertEqual((st, json.loads(body), p.noted), (200, {"v": 1, "host": "pc"}, 1))   # answered, and not counted as use
            self.assertEqual(post("kindle-token", {"v": 1, "op": "ping"})[0], 404)
            self.assertEqual(post("p" * 40, {"v": 1, "op": "calendar"})[0], 404)           # a PC has no calendar to give
            self.assertEqual(post("p" * 40, {"v": 1, "op": "source", "source": "mac"})[0], 204)
            self.assertEqual(p.source, ("mac", False))                                      # applied without echoing it back
            self.assertEqual(post("p" * 40, {"v": 1, "op": "source-temp", "source": "pc", "seconds": 1200})[0], 204)
            self.assertEqual(p.override, ("pc", 1200, False))
            self.assertEqual(post("p" * 40, {"v": 1, "op": "source-temp", "source": "pc", "seconds": True})[0], 404)
            self.assertEqual(post("p" * 40, {"v": 1, "op": "source", "source": "both"})[0], 404)
            self.assertEqual(post("p" * 40, ["not", "an", "object"])[0], 404)
        finally:
            httpd.shutdown(); httpd.server_close()

    def _raw(self, now):
        return {"generated": now, "access": {"events": True, "reminders": True},
                "events": [{"title": "Standup", "start": now + 3600, "end": now + 5400, "all_day": False, "calendar": "Work"},
                           {"title": "Hidden", "start": now + 3600, "end": now + 5400, "all_day": False, "calendar": "Private"},
                           {"title": "Far away", "start": now + 200 * 86400, "end": now + 200 * 86400 + 60, "all_day": False, "calendar": "Work"}],
                "reminders": [{"title": "Buy milk", "list": "Home"}]}

    def test_pc_reads_the_macs_calendar_directly_and_falls_back(self):
        from inkdock import hub
        now = time.time()
        answers = [self._raw(now)]

        class FakePeer:
            enabled = True
            def ask(self, op, timeout=4.0): return answers[0] if op == "calendar" else None
        h = hub.Hub({"location": {"timezone": "UTC"}, "calendar": {"source": "none", "exclude": ["Private"]}}, use_mock=True, host="pc")
        h.peer = FakePeer()
        h.mock = False
        try:
            self.assertEqual(h._cal_source(), "peer")
            h._fetch_cal()
            self.assertEqual(([e.title for e in h.cal.events], [r.title for r in h.cal.reminders]), (["Standup"], ["Buy milk"]))
            self.assertEqual(h._ttl("cal"), hub.PEER_CAL_TTL)
            answers[0] = None                        # the Mac went to sleep
            h._fetch_cal()
            self.assertIn("not answering", h.cal_err)
            self.assertEqual([e.title for e in h.cal.events], ["Standup"])   # the last good calendar stays up
            self.assertEqual(h._ttl("cal"), hub.SOURCE_TTL["cal"])
        finally:
            h.mock = True

    @unittest.skipUnless(sys.platform == "darwin", "the Mac side answers from its EventKit cache")
    def test_mac_answers_from_its_live_cache_without_waiting(self):
        from inkdock import calendar_src as c
        calls = []
        real = c._fetch_eventkit_raw
        c._fetch_eventkit_raw = lambda start, end: calls.append(1) or {"events": [], "reminders": []}
        try:
            now = time.time()
            c._write_json(c._live_cache_path(), {**self._raw(now), "window": [0, 1]})
            got = c.peer_raw({"location": {"timezone": "UTC"}})
            self.assertEqual((sorted(got), calls), (["access", "events", "generated", "reminders"], []))   # fresh: no EventKit read
            c._write_json(c._live_cache_path(), {**self._raw(now - c.PEER_MAX_AGE - 5), "window": [0, 1]})
            self.assertIsNone(c.peer_raw({"location": {"timezone": "UTC"}}))   # too old to offer: the PC reads the synced file
            for _ in range(50):
                if calls and not c._peer_busy:
                    break
                time.sleep(0.05)
            self.assertEqual(calls, [1])                                         # ...and one background re-read was started
        finally:
            c._fetch_eventkit_raw = real

    def test_panel_setting_is_validated(self):
        from inkdock import gui
        self.assertTrue(gui._valid("performance.source", "pc"))
        self.assertFalse(gui._valid("performance.source", "both"))


class MirrorStream(unittest.TestCase):
    """The screen mirror's live stream (inkdock/stream.py, /stream) and the Kindle's painter that reads it (inkdock.sh painter_lua)."""

    class P:
        """A host whose 'display' is a picture we change by hand."""
        modes = ["screen"]

        def __init__(self, size=(64, 48)):
            self.img = Image.new("L", size, 255)
            self.n = 0
            self.effective = "screen"
            self.screen = types.SimpleNamespace(opts={"settle": 0.6})
            self.touched = 0

        def change(self, box, grey):
            self.img = self.img.copy()
            self.img.paste(grey, box)
            self.n += 1

        def watch_sig(self, mode):
            return f"s{self.n}"

        def frame_response(self, mode, landscape, flip=False):
            buf = BytesIO(); self.img.save(buf, format="PNG")
            return buf.getvalue(), 10, self.effective

        def stream_ok(self):
            return True

        def touch_request(self):
            self.touched += 1

    @staticmethod
    def parse(data):
        import struct, zlib
        out, i = [], 0
        while i < len(data):
            assert data[i:i + 2] == b"ID"
            kind, wave = data[i + 2:i + 3].decode(), data[i + 3]
            x, y, w, h, n = struct.unpack(">HHHHI", data[i + 4:i + 16])
            pay = data[i + 16:i + 16 + n]
            if kind == "Z":
                pay = zlib.decompress(pay)
            out.append((kind, wave, (x, y, w, h), pay))
            i += 16 + n
        return out

    def stream(self, p, base=None, compress=True):
        from inkdock import stream
        clock = [100.0]
        st = stream.MirrorStream(p, True, False, base, compress=compress, clock=lambda: clock[0])
        return st, clock

    def test_whole_picture_first_then_fast_black_and_white_then_settled_greys(self):
        from inkdock import stream
        p = self.P()
        st, clock = self.stream(p)
        first = self.parse(st.begin())
        self.assertEqual([m[0] for m in first], ["G", "Z", "E"])
        self.assertEqual(first[0][2], (0, 0, 64, 48))
        self.assertEqual((first[1][1], first[1][2]), (stream.WAVE_SETTLE, (0, 0, 64, 48)))   # nothing to compare with: all of it, cleanly
        self.assertEqual(st.step(), b"")                                   # nothing changed, nothing sent
        p.change((40, 8, 60, 20), 136)                                     # a mid grey appears
        clock[0] += 0.1
        fast = self.parse(st.step())
        self.assertEqual({m[0] for m in fast}, {"Z"})
        self.assertTrue(all(m[1] == stream.WAVE_FAST for m in fast))
        self.assertTrue(set(b"".join(m[3] for m in fast)) <= {0, 255})    # DU can only show black and white: the grey is dithered
        self.assertIn(0, b"".join(m[3] for m in fast))
        clock[0] += 0.3
        self.assertEqual(st.step(), b"")                                   # still settling
        clock[0] += 0.4
        settle = self.parse(st.step())
        self.assertEqual([m[0] for m in settle][-1], "E")
        rects = [m for m in settle if m[0] == "Z"]
        self.assertTrue(rects and all(m[1] == stream.WAVE_SETTLE for m in rects))
        self.assertIn(136, b"".join(m[3] for m in rects))                 # the real grey once it is still
        self.assertEqual(settle[-1][3].decode(), stream.etag_of(p.frame_response("screen", True)[0]))

    def test_known_picture_sends_only_the_difference_and_a_flash_clears_ghosting(self):
        from inkdock import stream
        p = self.P()
        base = p.frame_response("screen", True)[0]
        p.change((0, 0, 8, 8), 0)
        st, clock = self.stream(p, base)
        first = self.parse(st.begin())
        self.assertEqual([m[0] for m in first], ["G", "Z"])                # the Kindle already shows `base`: only the change, fast
        self.assertEqual(first[1][1], stream.WAVE_FAST)
        waves = []
        for i in range(12):                                                # big changes, each allowed to settle
            p.change((0, 0, 64, 48), 0 if i % 2 else 255)
            clock[0] += 0.1; st.step()
            clock[0] += 1.0
            waves += [m[1] for m in self.parse(st.step()) if m[0] == "Z"]
        self.assertIn(stream.WAVE_FLASH, waves)                            # ~two screens of changes: one whole-screen flash

    def test_ends_when_the_host_shows_another_view_and_keeps_the_host_awake(self):
        from inkdock import stream
        p = self.P()
        st, clock = self.stream(p)
        st.begin()
        clock[0] += stream.KEEPALIVE + 0.1
        self.assertEqual(self.parse(st.step())[0][0], "K")
        self.assertEqual(p.touched, 1)                                     # the idle exit sees a Kindle using this host
        p.effective = "claude"; p.change((0, 0, 4, 4), 0)
        last = self.parse(st.step())
        self.assertEqual((last[0][0], last[0][3], st.done), ("Q", b"view", True))
        st2, clock2 = self.stream(self.P())
        st2.begin(); clock2[0] += stream.MAX_AGE
        self.assertEqual(self.parse(st2.step())[0][3], b"age")

    def test_server_streams_with_the_token_only(self):
        import http.client
        from inkdock import server as srv
        p = self.P()
        httpd = srv.serve(p, "tok", "127.0.0.1", 0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        port = httpd.server_address[1]

        def get(q, token="tok", method="GET"):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request(method, "/stream" + q, headers={"Authorization": "Bearer " + token})
            r = c.getresponse()
            return r, c
        try:
            self.assertEqual(get("?o=landscape", token="bad")[0].status, 404)
            for bad in ("?o=sideways", "?o=landscape&f=2", "?o=landscape&z=9"):
                self.assertEqual(get(bad)[0].status, 404, bad)
            self.assertEqual(get("?o=landscape", method="HEAD")[0].status, 404)
            p.stream_ok = lambda: False
            self.assertEqual(get("?o=landscape")[0].status, 404)            # [screen] stream = false (or the mirror off)
            p.stream_ok = lambda: True
            r, c = get("?o=landscape&f=0&z=0")
            self.assertEqual(r.status, 200)
            head = r.read(16)
            self.assertEqual(head[:3], b"IDG")
            c.close()
        finally:
            httpd.shutdown(); httpd.server_close()

    def test_hub_offers_the_stream_only_with_the_mirror_on(self):
        from inkdock import hub
        self.assertFalse(hub.Hub({"location": {"timezone": "UTC"}, "screen": {"enabled": False}}, use_mock=True).stream_ok())
        h = hub.Hub({"location": {"timezone": "UTC"}, "screen": {"enabled": True}}, use_mock=True)
        self.assertTrue(h.stream_ok())
        self.assertFalse(hub.Hub({"location": {"timezone": "UTC"}, "screen": {"enabled": True, "stream": False}}, use_mock=True).stream_ok())
        h.last_req = (1.0, "screen", "screen", True, False)
        h.touch_request()
        self.assertGreater(h.last_req[0], time.time() - 5)
        self.assertEqual(h.last_req[1:], ("screen", "screen", True, False))

    @unittest.skipUnless(shutil.which("luajit"), "luajit not installed (the Kindle uses KOReader's)")
    def test_the_kindle_painter_paints_exactly_what_the_host_streamed(self):
        """The REAL painter from inkdock.sh (dry mode: a file stands in for /dev/fb0, refreshes are listed instead of made)."""
        from inkdock import stream
        p = self.P(size=(64, 48))
        st, clock = self.stream(p)
        data = st.begin()
        for box, grey in (((4, 4, 20, 12), 0), ((30, 30, 50, 40), 119)):
            p.change(box, grey)
            clock[0] += 0.1; data += st.step()
        clock[0] += 1.0; data += st.step()                                 # settle
        data += stream.message(b"Q", payload=b"age")
        with tempfile.TemporaryDirectory() as td:
            lua = Path(td) / "painter.lua"
            lua.write_text(subprocess.run(["sh", "-c", f". '{ROOT}/kindle/inkdock/inkdock.sh'; painter_lua"], env={**os.environ, "INKDOCK_LIB": "1"},
                                          capture_output=True, text=True, check=True).stdout)
            fb, etag, stats = Path(td) / "fb", Path(td) / "etag", Path(td) / "stats"
            env = {**os.environ, "INKDOCK_PAINTER_DRY": str(fb), "INKDOCK_PAINTER_GEOM": "64 48 80"}
            probe = subprocess.run(["luajit", str(lua), "probe"], env=env, capture_output=True, text=True)
            self.assertEqual(probe.returncode, 0)
            self.assertIn("zlib yes", probe.stdout)
            r = subprocess.run(["luajit", str(lua), "run", str(os.getpid()), str(etag), str(stats), "du", "gl16"], input=data, env=env,
                               capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            raw = fb.read_bytes()
            self.assertEqual(len(raw), 80 * 48)
            shown = Image.frombytes("L", (64, 48), b"".join(raw[y * 80:y * 80 + 64] for y in range(48)))
            self.assertEqual(shown.tobytes(), p.img.tobytes())             # stride respected; the settled greys are what stays
            self.assertEqual(etag.read_text(), stream.etag_of(p.frame_response("screen", True)[0]))
            self.assertRegex(stats.read_text(), r"^updates=\d+ fast=\d+ settle=\d+ flash=0 kb=\d+ secs=\d+ paint_ms=\d+ link_kbps=\d+ end=age$")
            log = (Path(str(fb) + ".log")).read_text().splitlines()
            self.assertEqual(log[0], "update 0 0 64 48 wf=5 full=0")      # the first whole picture: GL16, no flash
            self.assertTrue(any(line.endswith("wf=1 full=0") for line in log))   # DU while it changed
            bad = subprocess.run(["luajit", str(lua), "run", str(os.getpid()), str(etag), str(stats), "du", "gl16"],
                                 input=stream.message(b"G", 0, (0, 0, 100, 100)), env=env, capture_output=True)
            self.assertEqual(bad.returncode, 6)                            # frames of another size: refused, the Kindle falls back
            junk = subprocess.run(["luajit", str(lua), "run", str(os.getpid()), str(etag), str(stats), "du", "gl16"],
                                  input=data[:16] + stream.message(b"R", 1, (60, 40, 10, 10), b"x" * 100), env=env, capture_output=True)
            self.assertEqual(junk.returncode, 8)                           # a rectangle outside the screen: refused, nothing written


class ServerLog(unittest.TestCase):
    def test_lines_carry_the_time(self):
        from contextlib import redirect_stderr
        from inkdock import log
        buf = __import__("io").StringIO()
        with redirect_stderr(buf):
            log.log("hello")
        self.assertRegex(buf.getvalue(), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d hello\n$")
