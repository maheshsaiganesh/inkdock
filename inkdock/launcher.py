"""`python -m inkdock gui` / the InkDock app: make sure the server is running, then open the control panel in its own window
(Chrome/Edge/Brave app mode when installed, otherwise the default browser). Works on macOS and Windows."""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from . import config

LABEL = "com.inkdock.serve-wired"


def _up(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.4).close()
        return True
    except OSError:
        return False


def launchd_managed() -> bool:
    """True when the Mac's login agent looks after the server, so launchd is what starts it."""
    return sys.platform == "darwin" and subprocess.run(["launchctl", "list", LABEL], capture_output=True).returncode == 0


def spawn_server(idle_exit: int = 0) -> None:
    """Start `serve --wired` in the background. A second copy waits for the first to let go of its lock, or exits.
    `idle_exit` > 0 (a server woken by the Kindle over Tailscale): it stops by itself after that many seconds without a request."""
    py = sys.executable
    cmd = ["-m", "inkdock", "serve", "--wired"] + (["--idle-exit", str(int(idle_exit))] if idle_exit else [])
    if sys.platform == "win32":
        pw = Path(py).with_name("pythonw.exe")
        py = str(pw) if pw.exists() else py
        flags = 0x00000008 | 0x08000000   # DETACHED_PROCESS | CREATE_NO_WINDOW
        # No stdout/stderr redirect: pythonw then has none at all, which is what sends its output to logs/server.log (__main__).
        subprocess.Popen([py, *cmd], cwd=config.ROOT, creationflags=flags, close_fds=True)
    else:
        log = open(config.ROOT / "logs" / "server.log", "ab") if (config.ROOT / "logs").is_dir() else subprocess.DEVNULL
        subprocess.Popen([py, *cmd], cwd=config.ROOT, start_new_session=True, stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL)


def ensure_server(port: int = 8787, wait: float = 25.0) -> bool:
    if _up(port):
        return True
    if launchd_managed():
        subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)   # the login agent, if installed
    else:
        spawn_server()
    end = time.time() + wait
    while time.time() < end:
        if _up(port):
            return True
        time.sleep(0.5)
    return False


def _app_browser(url: str) -> bool:
    if sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Brave Browser"):
            if Path(f"/Applications/{app}.app").exists():
                subprocess.Popen(["open", "-na", app, "--args", f"--app={url}", "--window-size=1100,900"])
                return True
    elif sys.platform == "win32":
        pf = [os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData")]
        for rel in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
            for base in pf:
                exe = Path(base) / rel
                if base and exe.exists():
                    subprocess.Popen([str(exe), f"--app={url}", "--window-size=1100,900"])
                    return True
    exe = shutil.which("google-chrome") or shutil.which("chromium")
    if exe:
        subprocess.Popen([exe, f"--app={url}"])
        return True
    return False


def open_panel(port: int = 8787) -> int:
    if not ensure_server(port):
        print("the server did not start; see logs/server.log", file=sys.stderr)
        return 1
    from . import gui
    url = gui.open_url(port)
    if not _app_browser(url):
        webbrowser.open(url)
    return 0
