"""`python -m inkdock doctor`: a plain-text check-up to run on BOTH computers and compare by eye (commit, dependencies, shared folder,
certificate, token fingerprint, timezone, autostart). It never prints a token, a private key, a feed URL or any calendar content."""
from __future__ import annotations

import hashlib
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

from . import config, syncdir

WINDOWS_ONLY = ("winrt.windows.media.control", "winrt.windows.storage.streams")
MAC_ONLY = ("jwt",)                                   # WeatherKit is dormant: informational only


def _have(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _age(path: Path) -> str:
    try:
        s = time.time() - path.stat().st_mtime
    except OSError:
        return "absent"
    return f"{int(s // 60)} min ago" if s < 7200 else f"{int(s // 3600)} h ago"


def _git(root: Path) -> str:
    try:
        run = lambda *a: subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, timeout=5)
        head = run("rev-parse", "--short", "HEAD").stdout.strip()
        dirty = len([line for line in run("status", "--porcelain").stdout.splitlines() if line.strip()])
    except (OSError, subprocess.SubprocessError):
        return "unknown (git not available)"
    return (head or "unknown") + (f" + {dirty} uncommitted file(s)" if dirty else "")


def _cert(path: Path) -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    try:
        cert = x509.load_pem_x509_certificate(path.read_bytes())
    except (OSError, ValueError):
        return "missing or unreadable"
    end = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after
    return f"SHA-256 {cert.fingerprint(hashes.SHA256()).hex(':').upper()}, expires {end:%Y-%m-%d}"


def cert_days_left(path: Path, now: float | None = None) -> int | None:
    """Whole days until the pinned certificate expires (negative once it has), or None when it cannot be read."""
    from datetime import datetime, timezone
    from cryptography import x509
    try:
        cert = x509.load_pem_x509_certificate(path.read_bytes())
    except (OSError, ValueError):
        return None
    end = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=timezone.utc)
    return int((end - datetime.fromtimestamp(time.time() if now is None else now, timezone.utc)).total_seconds() // 86400)


CERT_WARN_DAYS = 180


def venv_python(root: Path) -> Path:
    return root / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def _autostart() -> list[str]:
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return ["launchd: could not be asked"]
        labels = sorted({w for line in out.splitlines() for w in line.split() if w.startswith("com.inkdock.")})
        lines = ["launchd agents: " + (", ".join(labels) or "none")]
        if "com.inkdock.watch-kindle" in labels and "com.inkdock.serve-wired" in labels:
            lines.append("WARNING: the static watcher and the live server are both loaded; they fight over the Kindle "
                         "(run scripts/install-mac-autostart.sh)")
        return lines
    if sys.platform == "win32":
        link = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "inkdock-server.lnk"
        return ["Startup shortcut: " + ("present" if link.exists() else "MISSING (scripts\\install-autostart.ps1)")]
    return ["autostart: not checked on this platform"]


def run(cfg: dict, root: Path | None = None, out=print) -> int:
    root = root or config.ROOT
    path = lambda p: (lambda q: q if q.is_absolute() else root / q)(Path(str(p)).expanduser())
    out(f"inkdock doctor: compare this output between the computers (nothing secret is printed)")
    out(f"commit:    {_git(root)}")
    out(f"platform:  {sys.platform}, Python {sys.version.split()[0]}")
    out(f"clock:     {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())} UTC (settings: the newest change wins by this clock, so keep both within a few seconds)")
    needed = ["PIL", "cryptography", "icalendar", "recurring_ical_events", "psutil", "tzdata"]
    needed += list(WINDOWS_ONLY if sys.platform == "win32" else ())
    missing = [m for m in needed if not _have(m)]
    out("imports:   " + ("all present" if not missing else "MISSING " + ", ".join(missing) + " (pip install -r the requirements file)"))
    if sys.platform == "darwin" and not all(_have(m) for m in MAC_ONLY):
        out("           (optional, dormant: PyJWT for WeatherKit)")
    folder = syncdir.folder(cfg)
    if folder is None:
        out("shared:    NOT SET: settings and the calendar will not travel between computers ([sync] dir)")
    else:
        out(f"shared:    {str(folder).replace(str(Path.home()), '~')}" + ("" if folder.is_dir() else "  (NOT THERE right now)"))
        for name in ("calendar.json", "shared-settings.json", "shared.toml", "canvas_feed"):
            out(f"           {name}: {_age(folder / name)}")
    w = cfg.get("wired", {})
    cert_path = path(w.get('tls_cert', 'secrets/wired/server.pem'))
    out(f"cert:      {_cert(cert_path)}")
    left = cert_days_left(cert_path)
    if left is not None and left < CERT_WARN_DAYS:
        out(f"WARNING:   the pinned certificate " + (f"expires in {left} day(s)" if left >= 0 else "has EXPIRED") +
            "; make a new one and copy it to the Kindle before then (docs/TROUBLESHOOTING.md)")
    if not venv_python(root).exists():
        out(f"WARNING:   {venv_python(root).relative_to(root)} is missing: the autostart entry and the update script need the venv "
            "(python -m venv .venv, then pip install -r the requirements file)")
    try:
        token = path(cfg.get("server", {}).get("token_file", "secrets/token")).read_text(encoding="utf-8").strip()
        out(f"token:     fingerprint {hashlib.sha256(token.encode()).hexdigest()[:8]}" if token else "token:     EMPTY")
    except OSError:
        out("token:     missing")
    tz = cfg.get("location", {}).get("timezone", "")
    if not tz:
        out("timezone:  not set (local time of this computer is used)")
    else:
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(tz)
            out("timezone:  valid")
        except Exception:
            out("timezone:  NOT A KNOWN ZONE; this computer shows its own local time instead")
    out(f"mode:      calendar source '{cfg.get('calendar', {}).get('source') or 'none'}', auto_eject {bool(w.get('auto_eject', False))}")
    for line in _autostart():
        out(f"autostart: {line}")
    return 0
