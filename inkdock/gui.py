"""Tiny local control panel for the running server (http://127.0.0.1:8787). Shares the live hub: previews are exactly what the Kindle
gets, settings apply immediately and persist to .cache/gui-overrides.json. Localhost only; POSTs need an X-InkDock header (a web page on
another origin cannot send it without a CORS preflight, which is never granted). No polling unless the page is open."""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config

HERE = Path(__file__).parent
STORE = config.ROOT / ".cache" / "gui-overrides.json" if hasattr(config, "ROOT") else HERE.parent / ".cache" / "gui-overrides.json"
TOKEN_FILE = config.ROOT / "secrets" / "gui-token"
T0 = time.time()
from .hub import LEGACY_MODES  # noqa: E402  (old request names, e.g. month: never a tab of their own)
HIDDEN_MODES = {"clock", "nowplaying", "day", "week", "agenda", "assignments"}   # the clocks are used by auto mode itself; the calendar views live inside "calendar"

# The panel is a convenience editor for a Kindle deliberately mounted as a USB
# drive.  This is an allowlist, not a file manager: profiles are useful to inspect
# and adjust; state, credentials, Tailscale identity and dashboard frames are not.
KINDLE_FILES = {
    "tailnet.conf": {"label": "Wireless profile", "editable": True, "help": "Tailscale hosts and wireless refresh policy."},
    "auto.conf": {"label": "Auto launcher", "editable": True, "help": "Chooses the wired and wireless profiles at startup."},
    "wired.conf": {"label": "Cable profile", "editable": True, "help": "The private USB-network dashboard profile."},
    "away.conf": {"label": "Offline profile", "editable": True, "help": "Static frames shown when no host is available."},
    "inkdock.log": {"label": "Kindle log", "editable": False, "help": "Read-only; the newest 64 KB are shown."},
}
KINDLE_FILE_LIMIT = 64 * 1024
KINDLE_CLIENT_LIMIT = 1_000_000


def panel_token() -> str:
    """Per-install secret the browser must present (cookie). Created 0600 on first use; `inkdock gui` / the app read it to open the page."""
    try:
        t = TOKEN_FILE.read_text().strip()
        if t:
            return t
    except OSError:
        pass
    TOKEN_FILE.parent.mkdir(exist_ok=True)
    t = secrets.token_urlsafe(24)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(t + "\n")
    return t


def _kindle_root() -> Path | None:
    """The known inkdock directory on a mounted Kindle, never a caller-supplied path."""
    from . import wired
    drive = wired.kindle_drive()
    if not drive:
        return None
    root = wired._vol(drive) / "inkdock"
    return root if (root / "auto.conf").is_file() else None


def _kindle_path(name: str) -> Path:
    if name not in KINDLE_FILES:
        raise ValueError("that Kindle file is not available in InkDock")
    root = _kindle_root()
    if root is None:
        raise ValueError("connect the Kindle in USB-drive mode first")
    return root / name


def _read_kindle_file(name: str) -> dict:
    path = _kindle_path(name)
    spec = KINDLE_FILES[name]
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raw = b""
        exists = False
    except OSError as e:
        raise ValueError(f"could not read {name} ({type(e).__name__})") from e
    else:
        exists = True
    # The log is intentionally tailed; the profiles themselves must be small text.
    if name == "inkdock.log" and len(raw) > KINDLE_FILE_LIMIT:
        raw = raw[-KINDLE_FILE_LIMIT:]
    if len(raw) > KINDLE_FILE_LIMIT:
        raise ValueError(f"{name} is too large to open in InkDock")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ValueError(f"{name} is not UTF-8 text") from e
    return {"name": name, "label": spec["label"], "help": spec["help"], "editable": spec["editable"],
            "exists": exists, "content": text}


def kindle_files() -> dict:
    """Metadata only: the editor reads one fixed allowlisted item at a time."""
    root = _kindle_root()
    files = []
    for name, spec in KINDLE_FILES.items():
        path = root / name if root else None
        try:
            size = path.stat().st_size if path and path.is_file() else 0
            exists = bool(path and path.is_file())
        except OSError:
            size, exists = 0, False
        files.append({"name": name, "label": spec["label"], "help": spec["help"], "editable": spec["editable"],
                      "exists": exists, "size": min(size, KINDLE_FILE_LIMIT)})
    return {"mounted": root is not None, "files": files}


def _safe_profile_text(value) -> bytes:
    if not isinstance(value, str):
        raise ValueError("file contents must be text")
    value = value.replace("\r\n", "\n")
    if len(value.encode("utf-8")) > KINDLE_FILE_LIMIT:
        raise ValueError("profile is too large")
    if "\x00" in value or "\r" in value or any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise ValueError("profile contains unsupported control characters")
    return value.encode("utf-8")


def _atomic_write(path: Path, data: bytes) -> None:
    """Write beside the target then rename, so the Kindle never sees half a profile."""
    tmp = path.with_name("." + path.name + ".new")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def save_kindle_file(name: str, value) -> None:
    spec = KINDLE_FILES.get(name)
    if not spec or not spec["editable"]:
        raise ValueError("that Kindle file is read-only or unavailable")
    _atomic_write(_kindle_path(name), _safe_profile_text(value))


def install_kindle_client_usb() -> str:
    """Bootstrap/update precisely inkdock.sh while you have deliberately mounted the Kindle."""
    root = _kindle_root()
    if root is None:
        return "connect the Kindle in USB-drive mode first"
    source = config.ROOT / "kindle" / "inkdock" / "inkdock.sh"
    try:
        data = source.read_bytes()
    except OSError as e:
        return f"could not read this checkout's Kindle client ({type(e).__name__})"
    if not (1024 <= len(data) <= KINDLE_CLIENT_LIMIT) or not data.startswith(b"#!/bin/sh\n"):
        return "refused: this checkout's Kindle client is not a valid bounded shell script"
    target, previous = root / "inkdock.sh", root / "inkdock.sh.prev"
    try:
        if target.is_file():
            _atomic_write(previous, target.read_bytes())
        _atomic_write(target, data)
    except OSError as e:
        return f"could not install Kindle client ({type(e).__name__})"
    return "installed the verified Kindle client; previous copy is inkdock.sh.prev (eject or Hand back when finished)"
# key -> field. type: bool | int | text | list | multi | select. restart: needs a server restart to take effect.
def _f(type, label, default, group, help="", restart=False, **kw):
    return {"type": type, "label": label, "default": default, "group": group, "help": help, "restart": restart, **kw}


FIELDS = {
    "smart.enabled": _f("bool", "Choose the view automatically", True, "Smart switching",
                        "When the Kindle is on Auto: a game running shows Performance, music playing shows Weather with the track, otherwise it rotates through the idle views."),
    "smart.mac_game_detect": _f("bool", "Detect games from GPU load (Mac)", True, "Smart switching",
                                "No frame-rate counter exists on macOS, so 35% GPU load for 30 s counts as a game."),
    "performance.source": _f("select", "Performance shows", "auto", "Smart switching",
                             "auto: the computer running a game, otherwise the one you used last. Needs [peer] on both computers. "
                             "On the Kindle, the PC and Mac buttons on Performance override this for 20 minutes.", options=["auto", "pc", "mac"]),
    "smart.idle_modes": _f("order", "Idle rotation", ["calendar", "weather", "bus"], "Smart switching",
                           "The views Auto cycles through when nothing else is going on. Switch one off to skip it; drag to change the order.",
                           options=["calendar", "weather", "bus"]),
    "smart.idle_rotation_seconds": _f("int", "Switch idle view every", 900, "Smart switching", unit="seconds"),
    "smart.show_now_playing": _f("bool", "Show the track when music plays", True, "Media",
                                 "Auto switches to Weather, which carries the track card, while something is playing."),
    "nowplaying.enabled": _f("bool", "Read what is playing", True, "Media"),
    "nowplaying.show_art": _f("bool", "Show album art", True, "Media"),
    "refresh.performance": _f("int", "Performance", 15, "How often the Kindle refreshes", unit="seconds"),
    "refresh.bus": _f("int", "Bus", 30, "How often the Kindle refreshes", unit="seconds"),
    "refresh.weather": _f("int", "Weather", 60, "How often the Kindle refreshes", unit="seconds"),
    "refresh.calendar": _f("int", "Calendar", 300, "How often the Kindle refreshes",
                           "The Calendar tab (Day, Week, Reminders, Assignments).", unit="seconds"),
    "refresh.agenda": _f("int", "Reminders (standalone view)", 300, "How often the Kindle refreshes",
                         "Lower is fresher but means more work for this computer and more e-ink flashing.", unit="seconds"),
    "bus.stops": _f("list", "Your stops", [], "Bus", "Stop ids, comma separated. They get the A/B panels.", restart=True),
    "bus.routes": _f("list", "Routes", [], "Bus", "Route codes to draw and watch, comma separated.", restart=True),
    "bus.backdrop": _f("bool", "Street-map backdrop", True, "Bus", "A faint OpenStreetMap behind the routes.", restart=True),
    "units.temperature": _f("select", "Temperature", "fahrenheit", "Units", options=["fahrenheit", "celsius"]),
    "units.time_format": _f("select", "Clock", "12h", "Units", options=["12h", "24h"]),
    "claude.enabled": _f("bool", "Show Claude Code", True, "AI agents",
                         "While Claude Code is working on this computer the Kindle shows its progress first, and its permission requests "
                         "with Allow / Deny. A long task or reply scrolls: drag up or down on it. Needs `python -m inkdock claude-setup` once."),
    "codex.enabled": _f("bool", "Show Codex", True, "AI agents",
                         "The newest local Codex task in the same view while it is active (Claude / Codex buttons when both are). "
                         "Reads session files only; no setup or account access is needed."),
    "refresh.claude": _f("int", "Claude / Codex", 30, "How often the Kindle refreshes",
                         "A Kindle with the current script hears about changes at once; this is only the fallback.", unit="seconds"),
    "presence.enabled": _f("bool", "Rest the Kindle when nobody is around", True, "Resting",
                           "Nobody at either computer (keyboard and mouse idle, no touch on the Kindle, no game, no music): the Kindle "
                           "repaints less often, turns its light down and skips cleanup flashes. It wakes within seconds when you are back."),
    "presence.away_after": _f("int", "Rest after", 300, "Resting", "Without input on either computer or a touch on the Kindle.", unit="seconds"),
    "presence.sleep_after": _f("int", "Rest deeper after", 1800, "Resting", "Pictures every 30 minutes instead of every 5.", unit="seconds"),
    "presence.media_counts": _f("bool", "Music playing counts as someone here", True, "Resting"),
    "screen.stream": _f("bool", "Live screen mirror", True, "Screen mirror",
                        "A Kindle with a current script gets only the changed parts of the screen, painted quickly while it changes. "
                        "Off: whole pictures. Hold two fingers on the Kindle for 3 s (or Menu > PC screen) to open the mirror."),
    "wired.auto_eject": _f("bool", "Hand the Kindle over automatically", False, "Cable",
                           "When the Kindle shows up as a drive, eject it so it starts the live view by itself.", restart=True),
}


def _get(cfg: dict, key: str, default):
    for part in key.split("."):
        if not isinstance(cfg, dict) or part not in cfg:
            return default
        cfg = cfg[part]
    return cfg


def _set(cfg: dict, key: str, value) -> None:
    *path, last = key.split(".")
    for part in path:
        cfg = cfg.setdefault(part, {})
    cfg[last] = value


def _coerce(kind: str, v):
    if kind == "bool":
        return bool(v)
    if kind == "int":
        return max(1, int(v))
    if kind in ("list", "multi", "order"):
        return [x.strip() for x in (v if isinstance(v, list) else str(v).split(",")) if str(x).strip()]
    return str(v).strip()


_CFG: dict | None = None   # the live config, so _persist knows where the shared folder is
CAROUSEL_KEYS = ("carousel.order", "carousel.enabled")
_store_lock = threading.Lock()
_refused: set[str] = set()


def _times_file() -> Path:
    """When each saved setting last changed, beside the settings themselves. Older versions ignore this file."""
    return STORE.with_name("gui-override-times.json")


def _read_json(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _load_times() -> dict[str, float]:
    from . import syncdir
    limit = time.time() + syncdir.MAX_FUTURE_STAMP   # a stamp from the far future would beat every real edit (and be written back)
    return {k: float(t) for k, t in _read_json(_times_file()).items()
            if isinstance(t, (int, float)) and not isinstance(t, bool) and t == t and t <= limit}


def _valid(key: str, value) -> bool:
    """Whether a saved or shared value is one the panel itself could have produced. Everything else stays out of the render path."""
    if key in CAROUSEL_KEYS:
        kind = "list"
    elif key in FIELDS:
        kind = FIELDS[key]["type"]
    else:
        return False
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool) and value >= 1
    if kind == "select":
        return isinstance(value, str) and value in FIELDS[key]["options"]
    if kind in ("order", "multi", "list"):
        return isinstance(value, list) and all(isinstance(x, str) for x in value)
    return isinstance(value, str)


def _refuse(key: str) -> None:
    if key not in _refused:      # the name only: values never reach the log
        _refused.add(key)
        print(f"settings: ignored an unusable value for {key}", file=sys.stderr, flush=True)


def pull_shared(cfg: dict, hub=None) -> None:
    """Apply newer control-panel changes made on the other computer (called now and then while serving), and write back local changes
    the shared file lost. What arrives is saved locally too, so it survives a restart while the shared folder is away."""
    from . import syncdir
    times, applied = _load_times(), {}

    def setter(k, v):
        if not _valid(k, v):
            _refuse(k)
            return False
        _set(cfg, k, v)
        applied[k] = v
        if hub is not None and k.startswith("refresh."):
            hub.refresh[k[8:]] = v

    def current(k):
        v = _get(cfg, k, None)
        return v if _valid(k, v) else None
    syncdir.pull(cfg, setter, times, current)
    if applied:
        try:
            with _store_lock:
                data, saved = _read_json(STORE), _load_times()
                data.update(applied)
                saved.update({k: max(times[k], saved.get(k, 0.0)) for k in applied})
                _write_json(STORE, data)
                _write_json(_times_file(), saved)
        except OSError as e:
            print(f"settings: could not save shared changes ({type(e).__name__})", file=sys.stderr, flush=True)


def apply_overrides(cfg: dict) -> None:
    """Merge the saved GUI settings into a freshly loaded config (called at startup)."""
    for k, v in _read_json(STORE).items():
        if _valid(k, v):
            _set(cfg, k, v)
        else:
            _refuse(k)
    global _CFG
    _CFG = cfg
    pull_shared(cfg)   # changes made on the other computer (newest per key wins)


def _persist(key: str, value) -> None:
    from . import syncdir
    now = time.time()
    with _store_lock:
        data, times = _read_json(STORE), _load_times()
        data[key], times[key] = value, now
        _write_json(STORE, data)
        _write_json(_times_file(), times)
    try:
        syncdir.push(_CFG, key, value, now) if _CFG else None
    except Exception:
        pass


def _link(ip: str) -> dict:
    import psutil
    iface = next((n for n, addrs in psutil.net_if_addrs().items() if any(a.address == ip for a in addrs)), None)
    from . import wired
    return {"ip": ip, "interface": iface, "up": iface is not None, "kindle_drive": wired.kindle_drive()}


def _is_admin() -> bool:
    try:
        if hasattr(os, "geteuid"):
            return os.geteuid() == 0
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def security(ip: str, gui_port: int) -> list[dict]:
    """Read-only self-check of what this setup exposes. Each item: {name, ok (True/False/None=info), detail}."""
    import psutil
    out: list[dict] = []
    add = lambda name, ok, detail: out.append({"name": name, "ok": ok, "detail": detail})
    try:
        socks = [c.laddr for c in psutil.Process().net_connections(kind="tcp") if c.status == "LISTEN"]
        odd = [f"{a.ip}:{a.port}" for a in socks if a.ip not in (ip, "127.0.0.1", "::1")]
        add("Only two listening sockets: the USB-cable address and loopback", not odd,
            ", ".join(f"{a.ip}:{a.port}" for a in socks) + (f"  — UNEXPECTED: {', '.join(odd)}" if odd else ""))
    except Exception as e:
        add("Listening sockets", None, f"could not inspect ({e})")
    add("Control panel needs a login cookie and listens on this computer only", True, f"127.0.0.1:{gui_port}")
    try:
        root = config.ROOT
        files = [root / "secrets" / "token", root / "secrets" / "wired" / "server.key", TOKEN_FILE]
        if os.name == "posix":
            loose = [f.name for f in files if f.exists() and f.stat().st_mode & 0o077]
            add("Token and private keys readable only by you (0600)", not loose, ("loose: " + ", ".join(loose)) if loose else "ok")
        else:
            add("Token and private keys", None, "Windows: keep secrets/ inside your user profile (NTFS ACLs)")
    except OSError as e:
        add("Secret file permissions", None, str(e))
    add("Not running as administrator/root", not _is_admin(), "runs as your normal user")
    if sys.platform == "darwin":
        try:
            fw = subprocess.run(["/usr/libexec/ApplicationFirewall/socketfilterfw", "--getglobalstate"], capture_output=True, text=True, timeout=5).stdout
            add("macOS firewall (optional here; some networks need it off)", None,
                (fw.strip().splitlines()[0] if fw.strip() else "unknown") + " — InkDock itself only listens on the cable address and loopback either way")
            fwd = subprocess.run(["sysctl", "-n", "net.inet.ip.forwarding"], capture_output=True, text=True, timeout=5).stdout.strip()
            add("This Mac does not route traffic between the Kindle and your network", fwd == "0", f"ip.forwarding = {fwd}")
        except (OSError, subprocess.SubprocessError):
            pass
    elif sys.platform == "win32":
        add("Windows Firewall", None, "check Windows Security > Firewall is on; the scripts add an address-scoped rule (192.168.15.244 -> 192.168.15.200:8443 only)")
    return out


def _kindle_script_version() -> str:
    """INKDOCK_VERSION in this checkout's kindle/inkdock/inkdock.sh ("" when the script has none yet)."""
    try:
        text = (config.ROOT / "kindle" / "inkdock" / "inkdock.sh").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r'^INKDOCK_VERSION="?([0-9a-z.-]{1,24})"?', text, re.M)
    return m.group(1) if m else ""


def status(hub, ip: str) -> dict:
    import psutil
    p = psutil.Process()
    lr = getattr(hub, "last_req", None)
    out = {"link": _link(ip), "host": hub.host, "pinned": None,
           "server": {"uptime_s": int(time.time() - T0), "cpu_s": round(sum(p.cpu_times()[:2]), 1), "rss_mb": round(p.memory_info().rss / 2**20),
                      "pid": os.getpid()},
           "last_request": ({"age_s": int(time.time() - lr[0]), "asked": lr[1], "showing": lr[2], "landscape": lr[3], "flip": lr[4]} if lr else None),
           "sources": {k: (int(time.monotonic() - v) if v else None) for k, v in hub._last.items()},
           "cal_view": hub.cal_view, "bus_configured": hub.bus_client is not None, "modes": [m for m in hub.modes if m != "auto" and m not in HIDDEN_MODES and m not in LEGACY_MODES]}
    pin = getattr(hub, "pinned", None)
    if pin and pin[1] > time.monotonic():
        out["pinned"] = {"mode": pin[0], "left_s": int(pin[1] - time.monotonic())}
    import platform
    out["client"] = {"version": getattr(hub, "last_client", ""), "repo": _kindle_script_version()}
    pres = getattr(hub, "presence", None)
    if pres is not None:   # resting: what the Kindle was last told, and how long nobody has been around
        out["rest"] = {"enabled": bool(pres.enabled()), "state": getattr(hub, "rest_shown", "") or "", "idle_s": int(pres.idle())}
    comps = hub.computers() if callable(getattr(hub, "computers", None)) else None
    if comps:   # what the Kindle's PC / Mac row shows: this computer, and whether the other one answers
        out["computers"] = {"this": hub.host, **{k: bool(v) for k, v in comps.items()}}
    pl = getattr(hub, "peer", None)
    if pl is not None and getattr(pl, "enabled", False):   # the other computer ([peer]): when its stats last arrived
        smp = getattr(pl, "_sample", None)
        out["peer"] = {"name": "Mac" if hub.host == "pc" else "PC",
                       "age_s": int(time.monotonic() - smp[0]) if isinstance(smp, tuple) and smp and smp[0] else None}
    out["about"] = {"platform": platform.platform(terse=True), "python": platform.python_version(), "config": str(config.ROOT / "config.toml"),
                    "log": str(config.ROOT / "logs" / "server.log"), "panel": "127.0.0.1 only"}
    from . import metrics
    out["metrics"] = metrics.snapshot()
    out["sensors"] = {"cpu_pct": psutil.cpu_percent(), "ram_pct": psutil.virtual_memory().percent}
    if sys.platform == "darwin":
        from . import mac_sensors
        t = mac_sensors.temperatures()
        out["sensors"].update({"gpu_pct": mac_sensors.gpu_util(), "die_c": t.get("die"), "die_max_c": t.get("die_max"),
                               "battery_c": t.get("battery"), "fans": [round(f[0]) for f in mac_sensors.fans()]})
    return out


_cache: dict = {}


def _cached(key: str, ttl: float, fn):
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (now, val)
    return val


def _adapter() -> dict:
    """The Kindle's USB-network adapter as the operating system lists it: {found, name (service/alias), device}. Works on macOS and Windows."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["networksetup", "-listallhardwareports"], capture_output=True, text=True, timeout=8).stdout
            for block in out.split("\n\n"):
                if "RNDIS" in block or "Ethernet Gadget" in block:
                    name = next((ln.split(":", 1)[1].strip() for ln in block.splitlines() if ln.startswith("Hardware Port")), "")
                    dev = next((ln.split(":", 1)[1].strip() for ln in block.splitlines() if ln.startswith("Device")), "")
                    return {"found": True, "name": name, "device": dev}
        elif sys.platform == "win32":
            ps = ("Get-NetAdapter | Where-Object { $_.InterfaceDescription -match 'RNDIS|Remote NDIS|Ethernet Gadget' } | "
                  "Select-Object -First 1 Name,InterfaceDescription | ConvertTo-Json -Compress")
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=15,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
            if out:
                j = json.loads(out)
                return {"found": True, "name": j.get("Name", ""), "device": j.get("Name", "")}
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return {"found": False, "name": "", "device": ""}


def claude_status(hub) -> dict:
    """Whether the Claude view can work here: hooks installed in Claude Code's user settings, sessions seen, requests waiting."""
    from . import claude_setup
    hooks = False
    try:
        settings = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8"))
        hooks = any(claude_setup._ours(e) for e in settings.get("hooks", {}).get("PermissionRequest", []))
    except (OSError, ValueError, AttributeError):
        pass
    snap = hub._claude_snap() if hasattr(hub, "_claude_snap") else None
    sessions = ([snap.focus] if snap and snap.focus else []) + (list(snap.others) if snap else [])
    active = [x for x in sessions if x.active]
    detail = (f"{len(active)} active session{'s' if len(active) != 1 else ''}: it shows first while you work" if active else
              "No active session: the view appears in the carousel while Claude Code is working")
    return {"enabled": bool(hub.cfg.get("claude", {}).get("enabled", True)), "hooks": hooks, "active": len(active),
            "pending": len(snap.pending) if snap else 0, "detail": detail}


def health(hub, ip: str) -> dict:
    """Everything that can stop the Kindle from getting pictures, in the order you would check it, each with its one-click fix.
    state: ok (Kindle is being served) | waiting (nothing wrong, the Kindle just is not connected) | problem."""
    from . import wired
    items: list[dict] = []

    def add(id, ok, title, detail="", fix=None, label=""):
        items.append({"id": id, "ok": ok, "title": title, "detail": detail, "fix": fix, "fix_label": label})

    link = _link(ip)
    ad = {"found": False, "name": "", "device": ""} if link["up"] else _cached("adapter", 60, _adapter)   # PowerShell / networksetup only when the link is down
    add("server", True, "Dashboard server is running", f"up {int((time.time() - T0) / 60)} min · serving {ip} while the Kindle is on the cable")
    drive = link["kindle_drive"]
    if drive:
        parked = wired.wants_files(drive)
        add("drive", None if parked else False, "The Kindle is mounted as a USB drive",
            "You chose USB drive on the Kindle, so it is being left alone." if parked else
            "It will not show the dashboard while it is a drive.", "resume", "Hand it back to the dashboard")
    elif link["up"]:
        add("drive", True, "Kindle is not stuck in drive mode")
    if link["up"]:
        add("adapter", True, "USB network is up", f"{link['interface']} · {ip}")
    elif ad["found"]:
        add("adapter", False, "The Kindle's network adapter has no address",
            f"{ad['name'] or 'adapter'} exists but is not set to {ip}. Needs your administrator approval once.", "repair_link",
            "Set the address (asks for your password)")
    elif not drive:
        add("adapter", None, "No Kindle network adapter yet",
            "Normal if the Kindle is asleep or showing something else: tap InkDock on the Kindle (cable plugged in).")
    lr = getattr(hub, "last_req", None)
    if link["up"]:
        age = int(time.time() - lr[0]) if lr else None
        if age is not None and age <= 120:
            add("traffic", True, "The Kindle is fetching pictures", f"last request {age} s ago · showing {lr[2]}")
        else:
            add("traffic", False, "The link is up but the Kindle has not asked for a picture",
                "On the Kindle tap InkDock, or open its menu (swipe down) and choose Refresh. The Kindle itself has to start the dashboard.")
    from . import syncdir
    folder = syncdir.folder(hub.cfg)
    if folder is None:
        add("sync", None, "No shared folder is set", "Settings and the calendar do not travel between computers. Set [sync] dir in config.toml.")
    elif not folder.is_dir():
        add("sync", None, "The shared folder is not there right now", "The cloud drive may be offline; this computer keeps its last known settings and calendar.")
    elif hub._cal_source() == "snapshot":
        try:
            old = time.time() - (folder / "calendar.json").stat().st_mtime
        except OSError:
            old = None
        if old is None:
            add("sync", None, "No calendar from the other computer yet", "calendar.json is not in the shared folder.")
        elif old > 6 * 3600:
            add("sync", None, "The other computer's calendar is old", f"calendar.json was written {int(old // 3600)} h ago: that computer may be off or asleep.")
    if sys.platform == "darwin" and hub.cal_err and "not granted" in hub.cal_err:
        add("calendar", False, "Calendar and Reminders are not allowed", "macOS needs your permission once.", "calendar_test", "Ask macOS for access")
    if hub.weather_err and not hub.mock:
        add("weather", None, "Weather is unavailable", hub.weather_err)
    c = claude_status(hub)
    if c["enabled"]:
        if not c["hooks"]:
            add("claude", None, "Claude view: Claude Code's hooks are not installed",
                "Run once in a terminal, in the inkdock folder:  .venv/bin/python -m inkdock claude-setup")
        elif c["pending"]:
            add("claude", None, f"Claude is waiting for your OK ({c['pending']})", "Answer on the Kindle or in Claude Code.")
        else:
            add("claude", True, "Claude view is ready", c["detail"])
    bad = [i for i in items if i["ok"] is False]
    state = "problem" if bad else "ok" if link["up"] and lr and time.time() - lr[0] <= 120 else "waiting"
    summary = {"ok": "Kindle connected", "waiting": "Waiting for the Kindle", "problem": f"{len(bad)} thing{'s' if len(bad) != 1 else ''} to fix"}[state]
    return {"state": state, "summary": summary, "items": items,
            "showing": lr[2] if lr else None, "age_s": int(time.time() - lr[0]) if lr else None}


def _eject_and_wait(d: str) -> bool:
    """True only once the drive has really gone: on Windows the eject call reports success whatever happened."""
    from . import wired
    if not wired.eject(d):
        return False
    for _ in range(16):
        if not wired.kindle_drive():
            return True
        time.sleep(0.5)
    return False


def _resume(hub) -> str:
    """Non-admin repair: hand a mounted Kindle back (drop the 'keep' marker, leave the PC/Mac note, eject), then start from clean caches."""
    from . import wired
    msgs = []
    d = wired.kindle_drive()
    if d:
        ok, message = wired.handback(d)      # retries the eject, with a fresh note each round
        msgs.append(f"{message}: the Kindle will start the live view in a few seconds" if ok else message)
    hub.invalidate()
    hub._last = {k: 0.0 for k in hub._last}
    return "; ".join(msgs) or "nothing was stuck; caches cleared"


def _repair_link(ip: str) -> str:
    """Give the Kindle's network adapter its fixed address. Needs administrator rights, so the OS asks the user (password / UAC)."""
    ad = _adapter()
    if sys.platform == "darwin":
        # the name comes from a USB device and goes into a script that runs as root: only plain characters are accepted
        svc = ad["name"] if re.fullmatch(r"[A-Za-z0-9 /._()-]{1,64}", ad["name"] or "") else "RNDIS/Ethernet Gadget"
        cmd = f'networksetup -setmanual \\"{svc}\\" {ip} 255.255.255.0'
        r = subprocess.run(["osascript", "-e", f'do shell script "{cmd}" with administrator privileges'], capture_output=True, text=True, timeout=180)
        return "address set" if r.returncode == 0 else f"not changed ({(r.stderr or 'cancelled').strip()[:120]})"
    if sys.platform == "win32":
        bat = config.ROOT / "scripts" / "wired-setup.bat"
        subprocess.Popen(["cmd", "/c", "start", "", str(bat)], cwd=config.ROOT)
        return "a window asks for administrator approval; accept it, then replug or re-tap the Kindle"
    return "automatic repair is only available on macOS and Windows"


def _fix_all(hub, ip: str) -> str:
    out = []
    for it in health(hub, ip)["items"]:
        if it["ok"] is False and it["fix"] in ("resume", "repair_link", "calendar_test"):
            out.append(f"{it['title']}: " + _action(hub, it["fix"], ip))
    return "\n".join(out) or "everything checks out; if the Kindle still shows nothing, tap InkDock on the Kindle"


def _upright(png: bytes, landscape: bool, cfg: dict) -> bytes:
    """The Kindle's panel is portrait-native: landscape frames are stored rotated (display.landscape_rotation). Turn them back so the
    preview has the same shape as the Kindle's screen as you hold it."""
    if not landscape:
        return png
    import io
    from PIL import Image
    rot = int(_get(cfg, "display.landscape_rotation", 90)) % 360
    im = Image.open(io.BytesIO(png))
    if rot:
        im = im.rotate(-rot, expand=True)
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def make_handler(hub, ip: str):
    page = (HERE / "gui.html").read_bytes()
    tok = panel_token()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json", extra=None):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost")

        def _authed(self) -> bool:
            for part in self.headers.get("Cookie", "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "inkdock" and hmac.compare_digest(v.encode(), tok.encode()):
                    return True
            return False

        def do_GET(self):
            u = urlparse(self.path)
            if not self._host_ok():
                return self._send(403, {"error": "host"})
            q = parse_qs(u.query)
            if u.path == "/" and "k" in q:    # first open from the launcher: trade the one-time URL token for an HttpOnly cookie
                if not hmac.compare_digest(q["k"][0].encode(), tok.encode()):
                    return self._send(403, {"error": "bad token"})
                self.send_response(302)
                self.send_header("Set-Cookie", f"inkdock={tok}; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000")
                self.send_header("Location", "/")
                self.end_headers()
                return
            if not self._authed():
                return self._send(401, b"Open this page with the InkDock app or: python -m inkdock gui", "text/plain")
            try:
                if u.path == "/":
                    self._send(200, page, "text/html; charset=utf-8")
                elif u.path == "/api/status":
                    self._send(200, status(hub, ip))
                elif u.path == "/api/config":
                    self._send(200, {k: {**{x: v for x, v in f.items() if x != "default"}, "value": _get(hub.cfg, k, f["default"])} for k, f in FIELDS.items()})
                elif u.path == "/api/carousel":
                    self._send(200, {"items": hub.carousel_items(), "active": hub.carousel()})
                elif u.path == "/api/health":
                    self._send(200, health(hub, ip))
                elif u.path == "/api/security":
                    self._send(200, security(ip, self.server.server_address[1]))
                elif u.path == "/api/kindle-files" and not u.query:
                    self._send(200, kindle_files())
                elif u.path.startswith("/api/kindle-files/") and not u.query:
                    self._send(200, _read_kindle_file(u.path.removeprefix("/api/kindle-files/")))
                elif u.path.startswith("/preview/"):
                    mode = u.path[9:].removesuffix(".png")
                    land = q.get("orient", ["landscape"])[0] != "portrait"
                    if mode not in hub.modes:
                        return self._send(404, {"error": "mode"})
                    t0 = time.perf_counter()
                    png = _upright(hub.frame(mode, land, q.get("flip", ["0"])[0] == "1", preview=True)[0], land, hub.cfg)
                    self._send(200, png, "image/png", {"X-Render-Ms": str(int((time.perf_counter() - t0) * 1000))})
                else:
                    self._send(404, {"error": "not found"})
            except (ValueError, TypeError) as e:
                self._send(400, {"error": f"bad request: {e}"})
            except Exception as e:  # keep the panel alive whatever a view does
                self._send(500, {"error": str(e)})

        def do_POST(self):
            if not self._host_ok() or self.headers.get("X-InkDock") != "1" or not self._authed():
                return self._send(403, {"error": "forbidden"})
            try:
                length = int(self.headers.get("Content-Length", 0) or 0)
                if length < 0 or length > KINDLE_FILE_LIMIT + 4096:
                    return self._send(413, {"error": "request is too large"})
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path == "/api/config":
                    key = body["key"]
                    kind, restart = FIELDS[key]["type"], FIELDS[key]["restart"]
                    val = _coerce(kind, body["value"])
                    if key == "performance.source" and not _valid(key, val):
                        raise ValueError("choose auto, pc or mac")
                    if key == "performance.source" and hasattr(hub, "set_perf_source"):   # also tells the other computer at once
                        hub.set_perf_source(val)
                        return self._send(200, {"ok": True, "restart_needed": False, "value": val})
                    _set(hub.cfg, key, val)
                    if key.startswith("refresh."):
                        hub.refresh[key[8:]] = val
                    _persist(key, val)
                    hub.invalidate()
                    self._send(200, {"ok": True, "restart_needed": restart, "value": val})
                elif self.path == "/api/pin":
                    mode = body.get("mode")
                    if mode and (mode == "auto" or mode not in hub.modes):   # "auto" has no picture of its own: pinning it breaks every request
                        raise ValueError(f"cannot pin {str(mode)[:30]!r}")
                    minutes = float(body.get("minutes", 10))
                    if not hub.set_pin(mode, minutes):
                        raise ValueError("invalid pin")
                    relay = False
                    if not hub.mock:  # previews/tests must never create a tailnet request
                        try:
                            from . import peer
                            relay = peer.relay_pin(hub.cfg, mode, minutes)
                        except Exception:
                            pass
                    lr = getattr(hub, "last_req", None)
                    self._send(200, {"ok": True, "relay": relay,
                                     "waiting": not lr or time.time() - lr[0] > 120})
                elif self.path == "/api/carousel":
                    allowed = list(hub.CAROUSEL_ALL)
                    order = [m for m in body["order"] if m in allowed]
                    order += [m for m in allowed if m not in order]
                    enabled = [m for m in order if m in set(body["enabled"])]
                    if not enabled:
                        return self._send(400, {"error": "at least one view must stay on"})
                    _set(hub.cfg, "carousel.order", order)
                    _set(hub.cfg, "carousel.enabled", enabled)
                    _persist("carousel.order", order)
                    _persist("carousel.enabled", enabled)
                    self._send(200, {"ok": True, "active": hub.carousel()})
                elif self.path == "/api/calview":
                    hub.set_cal_view(body.get("view", ""))
                    hub.invalidate()
                    self._send(200, {"ok": True, "view": hub.cal_view})
                elif self.path == "/api/kindle-files":
                    save_kindle_file(body.get("name"), body.get("content"))
                    self._send(200, {"ok": True})
                elif self.path == "/api/action":
                    self._send(200, {"ok": True, "result": _action(hub, body.get("name"), ip)})
                else:
                    self._send(404, {"error": "not found"})
            except (KeyError, ValueError, TypeError) as e:
                self._send(400, {"error": f"bad request: {e}"})
            except Exception as e:
                self._send(500, {"error": str(e)})
    return H


def _action(hub, name: str, ip: str = "192.168.15.200") -> str:
    if name == "clear_cache":
        hub.invalidate()
        hub._last = {k: 0.0 for k in hub._last}
        return "caches cleared; sources refetch on the next request"
    if name == "wireless_refresh":
        from . import tailnet
        if not tailnet.enabled(hub.cfg):
            return "wireless refresh is unavailable: enable the Tailscale profile first"
        refresh = getattr(hub, "request_wireless_refresh", None)
        if not callable(refresh):
            raise ValueError("this server cannot queue a wireless refresh")
        refresh()
        relayed = False
        if not hub.mock:
            try:
                from . import peer
                relayed = peer.relay_refresh(hub.cfg)
            except Exception:
                pass
        return ("wireless refresh queued on this host" + (" and its trusted peer" if relayed else "") +
                "; the Kindle securely pulls the fresh frame on its next check")
    if name == "client_update":
        from . import tailnet
        if not tailnet.enabled(hub.cfg):
            return "wireless client update is unavailable: enable the Tailscale profile first"
        update = getattr(hub, "request_client_update", None)
        if not callable(update):
            raise ValueError("this server cannot offer a wireless client update")
        update()
        relayed = False
        if not hub.mock:
            try:
                from . import peer
                relayed = peer.relay_client_update(hub.cfg)
            except Exception:
                pass
        return ("Kindle client update queued on this host" + (" and its trusted peer" if relayed else "") +
                "; the Kindle verifies and installs inkdock.sh on its next secure wireless check")
    if name == "install_client_usb":
        return install_kindle_client_usb()
    if name == "eject":
        from . import wired
        d = wired.kindle_drive()
        if not d:
            return "no mounted Kindle drive found"
        return f"ejected {d}" if _eject_and_wait(d) else f"{d} would not eject: close anything using it, or eject it by hand"
    if name == "resume":
        return _resume(hub)
    if name == "repair_link":
        return _repair_link(ip)
    if name == "fix_all":
        return _fix_all(hub, ip)
    if name == "calendar_test":
        from . import calendar_src
        return calendar_src.eventkit_selftest()
    if name == "restart":
        from . import launcher
        if launcher.launchd_managed():
            message = "restarting: launchd starts the server again within ~30 s"
        else:
            try:
                launcher.spawn_server()      # it waits for this process to let go of the single-instance lock
            except OSError as e:
                return f"could not start a replacement ({type(e).__name__}), so the server keeps running"
            message = "restarting: a new server is starting; it takes over in a few seconds"
        frames = getattr(hub, "frames", None)
        if frames is not None:
            try:
                frames.stop()    # os._exit skips atexit: never leave PresentMon's ETW trace running
            except Exception:
                pass
        threading.Timer(0.5, os._exit, [0]).start()
        return message
    raise ValueError(f"unknown action {name}")


def open_url(port: int = 8787) -> str:
    return f"http://127.0.0.1:{port}/?k={panel_token()}"


class _PanelServer(ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"   # on Windows SO_REUSEADDR lets a second process share a busy port


def start(hub, ip: str, port: int = 8787) -> ThreadingHTTPServer | None:
    try:
        httpd = _PanelServer(("127.0.0.1", port), make_handler(hub, ip))
    except OSError:
        return None   # port busy: the panel is optional
    threading.Thread(target=httpd.serve_forever, daemon=True, name="gui").start()
    return httpd
