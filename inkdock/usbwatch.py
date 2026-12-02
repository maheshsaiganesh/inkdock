"""`python -m inkdock watch-usb`: run the wired server only while a Kindle needs it (Windows and macOS).

Started at login instead of the server, and built to cost next to nothing while it waits:

* macOS: no process is spawned. A Kindle on the cable is either a mounted drive (`/Volumes/Kindle`) or the USB network gadget, whose
  fixed address (192.168.15.200) exists on this Mac only while the gadget is attached. Both are one system call. (It used to run
  `ioreg -l -a` and parse ~250 KB of XML every 2 s: 3-5 % of a core, all day.)
* Windows: cfgmgr32 lists the present USB devices (no admin, no WMI, no process): drive mode is USB\\VID_1949, the dashboard's
  network gadget USB\\VID_0525&PID_A4A2.

Starting the dashboard makes the drive vanish and the network gadget appear a few seconds later, so "connected" is "either one is
present", and the server is only stopped after GRACE seconds with neither (the switch, a quick replug, a Kindle reboot all fit inside).
A server this watcher did not see a Kindle for (started by hand / the InkDock app with nothing plugged in) is left alone.

Wireless (`[tailnet] enabled = true`): while no server runs, the watcher holds the server's port on this computer's Tailscale address.
The Kindle's first request over the tailnet is the knock: the watcher lets go of the port and starts the server with `--idle-exit`, so it
stops by itself once the Kindle has been quiet for a while. The Kindle's next try (seconds later) gets its picture.
"""
from __future__ import annotations

import ctypes
import os
import socket
import sys
import time

from .log import log

KINDLE_IDS = ("USB\\VID_1949&", "USB\\VID_0525&PID_A4A2")
POLL = 2.0
GRACE = 60.0

CM_GETIDLIST_FILTER_ENUMERATOR = 0x00000001
CM_GETIDLIST_FILTER_PRESENT = 0x00000100
CR_SUCCESS, CR_BUFFER_SMALL = 0, 0x1A


def mac_kindle_present(ip: str = "192.168.15.200", volume: str = "/Volumes/Kindle") -> bool:
    """macOS, without spawning anything: the Kindle is a mounted drive, or its USB network gadget is attached (the gadget's fixed
    address can only be bound while the interface exists)."""
    if os.path.isdir(volume):
        return True
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind((ip, 0))
        return True
    except OSError:
        return False
    finally:
        s.close()


def present_usb_ids() -> list[str]:
    """Windows: instance ids of the USB devices attached right now (upper case)."""
    cm = ctypes.WinDLL("cfgmgr32")
    flags = CM_GETIDLIST_FILTER_ENUMERATOR | CM_GETIDLIST_FILTER_PRESENT
    for _ in range(4):   # the list can grow between the size query and the fetch
        size = ctypes.c_ulong(0)
        if cm.CM_Get_Device_ID_List_SizeW(ctypes.byref(size), "USB", flags) != CR_SUCCESS:
            return []
        buf = ctypes.create_unicode_buffer(size.value + 1)
        rc = cm.CM_Get_Device_ID_ListW("USB", buf, size.value + 1, flags)
        if rc == CR_SUCCESS:
            return [s.upper() for s in buf[:size.value].split("\0") if s]
        if rc != CR_BUFFER_SMALL:
            return []
    return []


def kindle_present(ids=None) -> bool:
    ids = present_usb_ids() if ids is None else ids
    return any(i.startswith(k) for i in ids for k in KINDLE_IDS)


def server_running() -> bool:
    """True while some `serve --wired` holds the one-server lock."""
    from . import wired
    fh = wired._try_lock(wired._lock_path())
    if fh is None:
        return True
    wired._unlock(fh)
    return False


def stop_server() -> int:
    """Kill every `inkdock serve --wired` (the venv launcher and the interpreter it starts). Returns how many were stopped."""
    import psutil
    n = 0
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            cmd = " ".join(p.info["cmdline"] or [])
            if (p.info["name"] or "").lower().startswith("python") and "inkdock serve --wired" in cmd:
                p.kill()
                n += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return n


class Watcher:
    """One decision per tick; split out so the tests can drive it with a fake clock and fake devices."""

    def __init__(self, present, running, start, stop, grace: float = GRACE):
        self.present, self.running, self.start, self.stop, self.grace = present, running, start, stop, grace
        self.seen = False          # a Kindle was on the cable since the server was (last) started
        self.gone_since: float | None = None
        self.started_at: float | None = None   # a fresh server needs a few seconds to take its lock; do not start a second one

    def tick(self, now: float) -> str:
        if self.present():
            self.gone_since = None
            self.seen = True
            if not self.running() and (self.started_at is None or now - self.started_at >= 30):
                self.start()
                self.started_at = now
                return "started"
            return "present"
        if not self.seen:
            return "idle"
        if self.gone_since is None:
            self.gone_since = now
        if now - self.gone_since < self.grace:
            return "waiting"
        self.seen, self.gone_since = False, None
        if self.running():
            self.stop()
            return "stopped"
        return "idle"


KNOCK_IDLE_EXIT = 900     # a server woken over Tailscale stops itself after this many seconds without a request
KNOCK_HOLDOFF = 30.0      # after waking the server, leave the port alone this long (it needs a moment to take its lock and bind)


class Knock:
    """Holds the server's port on the tailnet address while no server runs. A connection there is the Kindle asking over Tailscale."""

    def __init__(self, ip_fn, port: int):
        self.ip_fn, self.port = ip_fn, port
        self.sock: socket.socket | None = None
        self.bound = ""

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock, self.bound = None, ""

    def poll(self, server_up: bool) -> bool:
        """One look. True = someone knocked (the port has been released for the server to take)."""
        if server_up:
            self.close()
            return False
        ip = self.ip_fn()
        if not ip or ip != self.bound:
            self.close()
            if not ip:
                return False
        if self.sock is None:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                if sys.platform != "win32":
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind((ip, self.port))
                s.listen(4)
                s.setblocking(False)
            except OSError:
                s.close()
                return False
            self.sock, self.bound = s, ip
        try:
            conn, _ = self.sock.accept()
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            self.close()
            return False
        try:
            conn.close()
        except OSError:
            pass
        self.close()
        return True


def run(poll: float = POLL, grace: float = GRACE) -> int:
    if sys.platform not in ("win32", "darwin"):
        log("watch-usb: Windows and macOS only")
        return 2
    from . import config, launcher, tailnet, wired
    cfg = config.load()
    if sys.platform == "darwin" and launcher.launchd_managed():
        log(f"watch-usb: warning: the {launcher.LABEL} agent is loaded; launchd would restart a server this watcher stops. "
            "Run scripts/install-mac-autostart.sh --usb")
    if not wired.single_instance(wait=0, path=wired._lock_path().with_name("watch-usb.lock")):
        log("watch-usb: another watcher is already running; this one exits")
        return 0

    def start():
        log("watch-usb: Kindle connected; starting the server")
        launcher.spawn_server()

    def stop():
        log(f"watch-usb: no Kindle on the cable for {grace:.0f} s; stopped {stop_server()} server process(es)")

    if sys.platform == "darwin":
        usb_ip = str((cfg.get("wired") or {}).get("ip", "192.168.15.200"))
        present = lambda: mac_kindle_present(usb_ip)   # noqa: E731
    else:
        present = kindle_present
    w = Watcher(present, server_running, start, stop, grace)
    knock = Knock(lambda: tailnet.local_ip(cfg), tailnet.port(cfg)) if tailnet.enabled(cfg) else None
    woke_at = -1e9
    log(f"watch-usb: waiting for a Kindle on USB (checks every {poll:g} s, stops the server {grace:.0f} s after it leaves)"
        + ("; also listening for it on Tailscale" if knock else ""))
    last = ""
    while True:
        try:
            now = time.monotonic()
            w.tick(now)
            if knock is not None:
                held = now - woke_at < KNOCK_HOLDOFF or (w.started_at is not None and now - w.started_at < KNOCK_HOLDOFF)
                if held:
                    knock.close()
                elif knock.poll(server_running()):
                    woke_at = now
                    log("watch-usb: the Kindle asked over Tailscale; starting the server")
                    launcher.spawn_server(idle_exit=KNOCK_IDLE_EXIT)
        except Exception as e:   # never let one bad probe end the watcher
            msg = f"{type(e).__name__}: {e}"
            if msg != last:
                last = msg
                log("watch-usb: step failed, carrying on: " + msg)
        time.sleep(poll)
