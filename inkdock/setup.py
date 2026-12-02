"""`python -m inkdock setup`: everything a first install needs on this computer, in one idempotent step.

1. config.toml from config.example.toml (only if it does not exist), with your Kindle model and location filled in when given;
2. secrets/token, the bearer token the Kindle sends (kept if present);
3. secrets/wired/server.pem + .key, the self-signed certificate the Kindle pins for the USB-cable link (kept if present);
4. dist/: the folder you copy onto the Kindle (the cable profile `wired`, the offline profile `away`, the `auto` watcher, the menu
   pictures at your Kindle's panel size, and ONE library entry, InkDock.sh).

Nothing here touches the Kindle, the network settings or the firewall; the printed next steps say what is left to do by hand.
Running it again rebuilds dist/ and keeps your config, token and certificate (so a Kindle that already pins them keeps working).
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

from . import config, models

CABLE_IP = "192.168.15.200"   # the Kindle firmware's own USB-network default for the computer (the Kindle is .244)


def set_toml_key(text: str, section: str, key: str, value: str) -> str:
    """Set `key = value` (value is a TOML literal) inside [section], replacing an existing or commented-out line, else adding it.
    A missing section is appended. Line-based on purpose: the comments in config.toml are kept."""
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip() == f"[{section}]"), None)
    if start is None:
        return text.rstrip("\n") + f"\n\n[{section}]\n{key} = {value}\n"
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"\s*\[", lines[i])), len(lines))
    pat = re.compile(rf"^\s*#?\s*{re.escape(key)}\s*=")
    for i in range(start + 1, end):
        if pat.match(lines[i]):
            comment = re.search(r"\s+#.*$", lines[i].split("=", 1)[1])
            lines[i] = f"{key} = {value}" + (comment.group(0) if comment and not lines[i].lstrip().startswith("#") else "")
            return "\n".join(lines) + "\n"
    lines.insert(start + 1, f"{key} = {value}")
    return "\n".join(lines) + "\n"


def write_config(path: Path, kindle: str | None, lat: float | None, lon: float | None, tz: str | None,
                 units: str | None) -> list[str]:
    """Create config.toml from the example if needed and apply the given answers. Returns what was done."""
    done = []
    if not path.exists():
        shutil.copyfile(config.ROOT / "config.example.toml", path)
        done.append(f"created {path.name} from config.example.toml")
    text = path.read_text(encoding="utf-8")
    if kindle:
        if kindle not in models.MODELS:
            raise SystemExit(f"--kindle {kindle!r}: not a known model; `python -m inkdock models` lists them")
        text = set_toml_key(text, "display", "kindle", f'"{kindle}"')
        done.append(f"Kindle model: {models.MODELS[kindle].name}")
    if lat is not None and lon is not None:
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise SystemExit("--lat must be -90..90 and --lon -180..180")
        text = set_toml_key(text, "location", "latitude", f"{lat:.4f}")
        text = set_toml_key(text, "location", "longitude", f"{lon:.4f}")
        done.append("location set (weather on)")
    if tz:
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(tz)
        except Exception:
            raise SystemExit(f"--timezone {tz!r} is not a time zone name like Europe/Paris or America/Chicago") from None
        text = set_toml_key(text, "location", "timezone", f'"{tz}"')
        done.append(f"time zone {tz}")
    if units in ("metric", "imperial"):
        m = units == "metric"
        text = set_toml_key(text, "units", "temperature", '"celsius"' if m else '"fahrenheit"')
        text = set_toml_key(text, "units", "wind", '"kmh"' if m else '"mph"')
        text = set_toml_key(text, "units", "time_format", '"24h"' if m else '"12h"')
        done.append(f"{units} units")
    path.write_text(text, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return done


def ensure_token(cfg: dict) -> str:
    import os
    from .server import make_token
    path = config.resolve(cfg["server"]["token_file"])
    if path.exists() and path.read_text(encoding="utf-8").strip():
        return f"token kept ({path.relative_to(config.ROOT) if path.is_relative_to(config.ROOT) else path})"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(make_token() + "\n")
    return "token created (secrets/token)"


def ensure_cert(cfg: dict) -> str:
    from .certs import make_cert
    w = cfg.get("wired", {}) or {}
    cert = config.resolve(w.get("tls_cert", "secrets/wired/server.pem"))
    key = config.resolve(w.get("tls_key", "secrets/wired/server.key"))
    if cert.exists() and key.exists():
        return "cable certificate kept (secrets/wired/)"
    cert.parent.mkdir(parents=True, exist_ok=True)
    make_cert(cert.parent, [str(w.get("ip", CABLE_IP))], 1825)
    return "cable certificate created (secrets/wired/server.pem, valid 5 years)"


def cable_modes(cfg: dict) -> str:
    """The cable profile's carousel: what is set up on this computer (the host can reorder it later from the control panel)."""
    modes = ["auto", "performance", "weather", "calendar"]
    if (cfg.get("bus") or {}).get("api") and (cfg.get("bus") or {}).get("stops"):
        modes.append("bus")
    a = cfg.get("assignments") or {}
    if a.get("feed") or config.resolve(a.get("feed_file", "secrets/canvas_feed")).exists():
        modes.append("assignments")
    return " ".join(modes)


def build_dist(cfg: dict, out: Path, orientation: str = "landscape") -> list[Path]:
    from . import canvas
    from .bundle import build, build_auto
    panel = models.panel(cfg)
    canvas.set_panel(*panel)
    if out.exists():
        if not (out.resolve().name == "dist" or (out / "inkdock" / "inkdock.sh").exists()):
            raise SystemExit(f"{out} exists and does not look like an earlier bundle; choose another --out")
        shutil.rmtree(out)
    w = cfg.get("wired", {}) or {}
    url = f"https://{w.get('ip', CABLE_IP)}:{int(w.get('port', 8443))}/frame.png"
    cert = str(config.resolve(w.get("tls_cert", "secrets/wired/server.pem")))
    build(cfg, "wired", url, cert, False, False, 0, out, link="usb", modes=cable_modes(cfg), orientation=orientation, panel=panel)
    build(cfg, "away", "", None, False, True, 0, out, modes="weather agenda week day", orientation=orientation, panel=panel)
    build_auto(out, pc="wired", mac="away")
    # one entry in the Kindle's library: InkDock.sh. (The per-profile launchers stay available in inkdock/tools.)
    docs = out / "documents"
    for f in docs.glob("InkDock *.sh"):
        f.unlink()
    return sorted(p for p in out.rglob("*") if p.is_file())


def next_steps(out: Path) -> str:
    k = "the Kindle drive (E:\\ or similar)" if sys.platform == "win32" else "/Volumes/Kindle"
    common = f"""
Next steps
  1. Plug the Kindle in so it shows up as a USB drive ({k}).
  2. Copy {out}/inkdock/ to the Kindle's inkdock/ folder and {out}/documents/InkDock.sh to its documents/ folder.
     Copy inkdock/auto.conf LAST: once it is there, this computer starts handing the Kindle over by itself.
  3. Eject the Kindle, open its library and tap "InkDock" once (again after every Kindle reboot).
"""
    if sys.platform == "win32":
        return common + r"""  4. One time, as administrator (each asks for approval):
       powershell -ExecutionPolicy Bypass -File scripts\install-rndis-driver.ps1     (the Kindle's USB network driver)
       scripts\wired-setup.bat                                                    (cable address + one scoped firewall rule)
  5. powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1        (start with Windows; no admin)
     powershell -ExecutionPolicy Bypass -File scripts\make-windows-app.ps1        (the InkDock control panel in the Start menu)
  Details and troubleshooting: docs/INSTALL.md
"""
    if sys.platform == "darwin":
        return common + f"""  4. One time (asks for your password): give the Kindle's network adapter its address after the Kindle has been on the cable once:
       sudo networksetup -setmanual "RNDIS/Ethernet Gadget" {CABLE_IP} 255.255.255.0
  5. bash scripts/install-mac-autostart.sh --usb     (start the server when the Kindle is plugged in; no admin)
     bash scripts/make-mac-app.sh                    (the InkDock control panel app)
  Details and troubleshooting: docs/INSTALL.md
"""
    return common + "  This computer is neither Windows nor macOS: the frame server runs, but the cable helpers do not. See docs/INSTALL.md.\n"


def run(args) -> int:
    cfg_path = Path(args.config) if getattr(args, "config", None) else config.ROOT / "config.toml"
    for line in write_config(cfg_path, args.kindle, args.lat, args.lon, args.timezone, args.units):
        print("  " + line)
    cfg = config.load(cfg_path)
    print("  " + ensure_token(cfg))
    print("  " + ensure_cert(cfg))
    out = config.resolve(args.out)
    files = build_dist(cfg, out, args.orientation)
    w, h = models.panel(cfg)
    print(f"  Kindle bundle built in {out} ({len(files)} files, pictures at {w}x{h}, cable carousel: {cable_modes(cfg)})")
    print(next_steps(out))
    return 0
