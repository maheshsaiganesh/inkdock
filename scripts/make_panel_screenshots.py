"""Render the control panel screenshots in the README (docs/images/control-panel-*.png) from synthetic data only.

    python scripts/make_panel_screenshots.py            # needs Google Chrome (or CHROME=/path/to/chrome-or-chromium)

The real panel (inkdock/gui.py + gui.html) is started on a free local port with a --mock hub and the made-up data of
make_screenshots.py, as a Mac whose Kindle is on the cable and fetching pictures: the status card, the health list and the badge show
a connected Kindle instead of their empty "nothing yet" / "never" / "Waiting for the Kindle" states. Headless Chrome then captures
each tab. Nothing private is shown: the cable interface, uptime, Kindle script version, shared folder, paths and the security check
(which would otherwise read this computer's firewall and sockets) are set below.
"""
from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import make_screenshots as gallery  # noqa: E402  (its made-up data and config)
from inkdock import gui, syncdir  # noqa: E402
from inkdock.hub import Hub  # noqa: E402

OUT = ROOT / "docs" / "images"
SHOTS = [("dashboard", (1280, 920)), ("settings", (1280, 920)), ("system", (1280, 1180))]
CABLE_IP = "192.168.15.200"


def chrome() -> str:
    for c in (os.environ.get("CHROME", ""), "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              shutil.which("google-chrome") or "", shutil.which("chromium") or "", shutil.which("chrome") or ""):
        if c and Path(c).exists():
            return c
    raise SystemExit("Google Chrome or Chromium is needed (set CHROME=/path/to/it)")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def security(ip: str, gui_port: int) -> list[dict]:
    """The security card as on a typical setup: the panel on its default port, the frame server on the cable address, firewall on."""
    fw = "Firewall is enabled. (State = 1) — InkDock itself only listens on the cable address and loopback either way"
    return [{"name": "Only two listening sockets: the USB-cable address and loopback", "ok": True, "detail": f"{ip}:8443, 127.0.0.1:8787"},
            {"name": "Control panel needs a login cookie and listens on this computer only", "ok": True, "detail": "127.0.0.1:8787"},
            {"name": "Token and private keys readable only by you (0600)", "ok": True, "detail": "ok"},
            {"name": "Not running as administrator/root", "ok": True, "detail": "runs as your normal user"},
            {"name": "macOS firewall (optional here; some networks need it off)", "ok": None, "detail": fw},
            {"name": "This Mac does not route traffic between the Kindle and your network", "ok": True, "detail": "ip.forwarding = 0"}]


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cover", help="album art for the now-playing card in the preview (as make_screenshots.py)")
    ap.add_argument("--track"); ap.add_argument("--artist"); ap.add_argument("--album")
    args = ap.parse_args()
    gallery.TRACK.update({k: v for k, v in (("cover", args.cover), ("title", args.track), ("artist", args.artist),
                                             ("album", args.album)) if v})
    browser = chrome()
    token = secrets.token_urlsafe(24)   # this run's own panel token: the installed one is never read
    work = Path(tempfile.mkdtemp(prefix="inkdock-panel-"))
    shared = work / "shared"
    shared.mkdir()
    (shared / "calendar.json").write_text("{}", encoding="utf-8")
    real_status = gui.status

    def status(hub, ip):
        out = real_status(hub, ip)
        out["about"].update({"config": "~/inkdock/config.toml", "log": "~/inkdock/logs/server.log"})
        return out

    def connected(hub):
        hub.last_req = (time.time() - 4, "auto", "performance", True, False)   # the Kindle asked 4 s ago, on Auto, landscape
        hub.last_client = gui._kindle_script_version()
        hub.presence._forced_enabled = True   # (a --mock hub never rests) resting on, someone at the keyboard
        hub.computers = lambda: {"pc": True, "mac": True}   # the other computer answers too (the Kindle's PC / Mac row)

    try:
        with ExitStack() as st:
            for p in gallery.data_patches():
                st.enter_context(p)
            st.enter_context(patch.object(gui, "panel_token", lambda: token))
            st.enter_context(patch.object(gui, "T0", time.time() - 3 * 3600 - 17 * 60))
            st.enter_context(patch.object(gui, "_link", lambda ip: {"ip": ip, "interface": "en7", "up": True, "kindle_drive": None}))
            st.enter_context(patch.object(gui, "status", status))
            st.enter_context(patch.object(gui, "security", security))
            st.enter_context(patch.object(gui, "claude_status", lambda hub: {
                "enabled": True, "hooks": True, "active": 0, "pending": 0,
                "detail": "No active session: the view appears in the carousel while Claude Code is working"}))
            st.enter_context(patch.object(syncdir, "folder", lambda cfg: shared))
            hub = Hub(gallery.gallery_config(), use_mock=True, host="mac")
            connected(hub)
            port = free_port()
            httpd = gui.start(hub, CABLE_IP, port)
            if httpd is None:
                raise SystemExit("could not start the control panel")
            OUT.mkdir(parents=True, exist_ok=True)
            for tab, (w, h) in SHOTS:
                connected(hub)   # keep "last picture" a few seconds old for every shot
                out = OUT / f"control-panel-{tab}.png"
                subprocess.run([browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                                f"--user-data-dir={work / 'chrome'}", f"--window-size={w},{h}", "--virtual-time-budget=8000",
                                f"--screenshot={out}", f"http://127.0.0.1:{port}/?k={token}#{tab}"],
                               check=True, capture_output=True, timeout=120)
                print(f"  {out.relative_to(ROOT)}  {w}x{h}")
            httpd.shutdown()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
