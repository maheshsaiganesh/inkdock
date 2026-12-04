"""Assemble a ready-to-copy Kindle folder: dist/inkdock/ + dist/documents/.

Nothing here touches the Kindle; you copy `dist/` onto it yourself (see README).
"""
from __future__ import annotations

import hashlib
import re
import shutil
import urllib.request
from pathlib import Path

from . import config, models
from .server import read_token

ROOT = config.ROOT
CACERT_URL = "https://curl.se/ca/cacert.pem"
VALID_MODES = {"auto", "performance", "weather", "bus", "assignments", "calendar", "agenda", "week", "day"}


def _fetch_cacert(dest: Path) -> None:
    """Download Mozilla's CA bundle from curl.se and verify its published SHA-256."""
    with urllib.request.urlopen(CACERT_URL, timeout=30) as r:  # noqa: S310
        pem = r.read()
    with urllib.request.urlopen(CACERT_URL + ".sha256", timeout=30) as r:  # noqa: S310
        want = r.read().decode().split()[0]
    got = hashlib.sha256(pem).hexdigest()
    if got != want:
        raise SystemExit(f"cacert.pem checksum mismatch ({got} != {want}); refusing to use it")
    dest.write_bytes(pem)


def _scriptlet(profile: str) -> str:
    return f"""#!/bin/sh
# Name: InkDock - {profile}
# Author: inkdock
# DontUseFBInk
# Starts the dashboard and a tiny dock watcher: it runs while docked, hands the screen back by itself
# after being unplugged for 15 s, and restarts when you dock again (until the next reboot).
# tap = next mode, hold ~3 s = rotate, hold ~7 s = exit to Home.
exec sh /mnt/us/inkdock/inkdock.sh start {profile}
"""


TEST_SCRIPTLET = """#!/bin/sh
# Name: InkDock Test
# Author: inkdock
# DontUseFBInk
# Safe first run. Writes device facts to /mnt/us/inkdock/diag.log, then fetches and paints each configured
# profile's first mode once (the stock UI stays running), shows it for 20 s and returns Home.
# Results are in /mnt/us/inkdock/inkdock.log (curl 60 = pin mismatch, 22 = bad token, 28/7 = unreachable).
for c in /mnt/us/inkdock/*.conf; do
    [ -f "$c" ] || continue
    p="$(basename "$c" .conf)"
    [ "$p" = auto ] && continue
    sh /mnt/us/inkdock/inkdock.sh diag "$p"
    sh /mnt/us/inkdock/inkdock.sh once "$p" && sleep 20
done
/usr/sbin/eips -c >/dev/null 2>&1
lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home >/dev/null 2>&1
"""

STOP_SCRIPTLET = """#!/bin/sh
# Name: InkDock Stop
# Author: inkdock
# DontUseFBInk
# Stops the auto watcher, every dashboard and dock watcher, and gives the screen back to the Kindle.
sh /mnt/us/inkdock/inkdock.sh autostop
for c in /mnt/us/inkdock/*.conf; do
    [ -f "$c" ] || continue
    p="$(basename "$c" .conf)"
    [ "$p" = auto ] && continue
    sh /mnt/us/inkdock/inkdock.sh stop "$p"
done
"""

AUTO_SCRIPTLET = """#!/bin/sh
# Name: InkDock
# Author: inkdock
# DontUseFBInk
# Starts the one watcher that picks the right dashboard by itself: plug the cable into the PC and you get the PC stats,
# plug it into the Mac and you get the calendar. Swipe down from the top-center of a dashboard for the menu. Runs until the Kindle
# reboots (then tap this once more).
exec sh /mnt/us/inkdock/inkdock.sh autostart
"""


def with_cover(script: str) -> str:
    """A library scriptlet with the InkDock cover (inkdock/cover.py) as its `# Icon:` header line, right after `# Author:`.
    SH_Integration reads only a scriptlet's first 6 lines, so the line must stay up there."""
    from .cover import icon_line
    head, sep, rest = script.partition("# Author: inkdock\n")
    return head + sep + icon_line() + "\n" + rest if sep else script


def panel_lines(panel: tuple[int, int]) -> list[str]:
    """The Kindle's panel (portrait px) and the raw touch range the client divides by. On the tested Paperwhite 3 a tap reports the
    pixel it hit, so the range is the panel size; other models are assumed to do the same until a tap log says otherwise
    (docs/KINDLE-MODELS.md shows how to read it and set TOUCH_X_MAX / TOUCH_Y_MAX by hand)."""
    w, h = panel
    return [f"PANEL_W={w}", f"PANEL_H={h}", f"TOUCH_X_MAX={w - 1}", f"TOUCH_Y_MAX={h - 1}", "TOUCH_DEVICE=auto"]


def write_menu_assets(kd: Path) -> None:
    from . import menu
    menu.write_assets(kd)


def build_auto(out: Path, pc: str = "wired", mac: str = "away", wifi: str = "") -> list[Path]:
    """The auto profile: which dashboard to start for a PC cable and for a Mac cable (both must already exist), and optionally
    (`wifi`) which one to start on a charger with no computer on the cable (the Tailscale profile)."""
    for n in (pc, mac) + ((wifi,) if wifi else ()):
        if not re.fullmatch(r"[a-z0-9_-]+", n):
            raise SystemExit(f"bad profile name: {n}")
    kd, docs = out / "inkdock", out / "documents"
    kd.mkdir(parents=True, exist_ok=True)
    docs.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "kindle/inkdock/inkdock.sh", kd / "inkdock.sh")
    write_menu_assets(kd)
    (kd / "auto.conf").write_text(f"# inkdock auto profile (generated)\nAUTO_PC={pc}\nAUTO_MAC={mac}\n"
                                  "AUTO_PC_IP=192.168.15.200\nAUTO_HOST_MAX_AGE=300\nAUTO_PC_WAIT=45\nAUTO_RETRY_SECONDS=20\nAUTO_MAX_TRIES=6\n"
                                  + (f"AUTO_WIFI={wifi}\n" if wifi else ""), encoding="utf-8", newline="\n")
    # Only ONE entry appears in the Kindle's library; the stop/diagnostic scripts live in /inkdock/tools (hidden from the library)
    tools = kd / "tools"
    tools.mkdir(exist_ok=True)
    (docs / "InkDock.sh").write_text(with_cover(AUTO_SCRIPTLET), encoding="utf-8", newline="\n")
    (tools / "dashboard-stop.sh").write_text(STOP_SCRIPTLET, encoding="utf-8", newline="\n")
    (tools / "dashboard-test.sh").write_text(TEST_SCRIPTLET, encoding="utf-8", newline="\n")
    return [kd / "inkdock.sh", kd / "menu.layout", kd / "menu", kd / "auto.conf", docs / "InkDock.sh",
            tools / "dashboard-stop.sh", tools / "dashboard-test.sh"]


def max_hours(o: dict) -> int:
    """Hours before a dashboard hands the screen back on its own. The cable profile runs for ever: it is powered, and inkdock.sh looks at the
    physical link on a schedule (LINK_CHECK_SECONDS) and gives the screen back when it is unplugged. An unpowered/Wi-Fi profile keeps the 24 h cap."""
    h = o.get("max_hours")
    return int(h) if h is not None else (0 if o.get("link") == "usb" else 24)


def build(cfg: dict, profile: str, url: str, cert: str | None, public_ca: bool, offline: bool,
          refresh: int, out: Path, **o) -> list[Path]:
    if not re.fullmatch(r"[a-z0-9_-]+", profile):
        raise SystemExit("profile must match [a-z0-9_-]+")
    default_modes = "performance weather day agenda week" if offline else "auto performance weather bus calendar assignments"
    modes = (o.get("modes") or default_modes).split()
    bad = [m for m in modes if m not in VALID_MODES]
    if bad:
        raise SystemExit(f"unknown mode(s): {bad}; choose from {sorted(VALID_MODES)}")
    # 'performance' stays valid offline: a Mac pushes a snapshot of its own stats (a PC cannot push live data over USB)
    if offline and "auto" in modes:
        raise SystemExit("'auto' needs the live host; remove it from an offline profile")
    kd, docs = out / "inkdock", out / "documents"
    kd.mkdir(parents=True, exist_ok=True)
    docs.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    shutil.copy2(ROOT / "kindle/inkdock/inkdock.sh", kd / "inkdock.sh")
    written.append(kd / "inkdock.sh")
    (docs / f"InkDock - {profile}.sh").write_text(with_cover(_scriptlet(profile)), encoding="utf-8", newline="\n")
    (docs / "InkDock Test.sh").write_text(with_cover(TEST_SCRIPTLET), encoding="utf-8", newline="\n")
    (docs / "InkDock Stop.sh").write_text(with_cover(STOP_SCRIPTLET), encoding="utf-8", newline="\n")
    written += [docs / f"InkDock - {profile}.sh", docs / "InkDock Test.sh", docs / "InkDock Stop.sh"]

    lines = [f"# inkdock profile '{profile}' (generated)", f'MODES="{" ".join(modes)}"',
             f"ORIENTATION={o.get('orientation', 'landscape')}", f"MAX_HOURS={max_hours(o)}",
             f"SUSPEND={o.get('suspend', 'no')}", "FRONTLIGHT=0", f"NET_CHECK={'none' if o.get('link') == 'usb' else o.get('net_check', 'wifi')}",
             f"AUTO_CYCLE_SECONDS={o.get('auto_cycle', 0)}", f"LINK={o.get('link', 'wifi')}", f"AIRPLANE={'on' if o.get('airplane') is True else 'off'}",
             f"AUTO_PAUSE_SECONDS={int(cfg.get('smart', {}).get('auto_pause_seconds', 900))}"]
    lines += panel_lines(o.get("panel") or models.panel(cfg))
    if refresh:
        lines.append(f"REFRESH_OVERRIDE={refresh}")
    if o.get("link") == "usb":   # a local cable: allow quick repaints, and flash the whole panel a bit more often
        lines += ["MIN_REFRESH=3", "FULL_REFRESH_SECONDS=240"]
    if offline:
        lines += ["LOCAL_DIR=inbox", "REFRESH_SECONDS=60", "DOCKED_REFRESH=30", "STALE_FRAME_MINUTES=30"]
    else:
        if not url.startswith("https://") or "?" in url:
            raise SystemExit("--url must be https://host:port/frame.png (no query string)")
        tok = read_token(config.resolve(cfg["server"]["token_file"]))
        hdr = kd / f"{profile}.hdr"
        hdr.write_text(f"Authorization: Bearer {tok}\n", encoding="utf-8", newline="\n")
        written.append(hdr)
        lines.append(f'URL="{url}"')
        if public_ca:
            _fetch_cacert(kd / "cacert.pem")
            lines += ["CA_FILE=cacert.pem", "MIN_REFRESH=60  # shared network: be gentle"]
            written.append(kd / "cacert.pem")
        else:
            if not cert:
                raise SystemExit("give --cert (pinned self-signed server.pem) or --public-ca")
            shutil.copy2(cert, kd / f"{profile}.pem")
            lines.append(f"CA_FILE={profile}.pem")
            written.append(kd / f"{profile}.pem")
    conf = kd / f"{profile}.conf"
    conf.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    written.append(conf)
    if offline:
        (kd / "inbox").mkdir(exist_ok=True)
    return written


# ---- the Tailscale (wireless) profile ---------------------------------------------------------------------------------------------
TS_PKGS = "https://pkgs.tailscale.com/stable/"
TS_ARCH = "arm"   # the Paperwhite 3 is armv7l: the 32-bit "arm" static build, not arm64


def _get(url: str, limit: int = 120_000_000) -> bytes:
    if not url.startswith("https://pkgs.tailscale.com/"):
        raise SystemExit(f"refusing to download from {url}")
    with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310
        data = r.read(limit + 1)
    if len(data) > limit:
        raise SystemExit(f"{url}: larger than expected")
    return data


def fetch_tailscale(version: str = "") -> tuple[str, bytes, bytes]:
    """(version, tailscale, tailscaled): Tailscale's own static Linux build for the Kindle's CPU, downloaded from pkgs.tailscale.com over
    HTTPS, checked against the SHA-256 published next to it, and kept in .cache/tailscale so a rebuild does not download again."""
    import io
    import json
    import tarfile
    if version and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise SystemExit("--ts-version must look like 1.80.3")
    if not version:
        info = json.loads(_get(TS_PKGS + "?mode=json", 2_000_000))
        version = str(info.get("TarballsVersion") or info.get("Version") or "")
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            raise SystemExit("could not read the current Tailscale version from pkgs.tailscale.com; pass --ts-version")
    name = f"tailscale_{version}_{TS_ARCH}.tgz"
    cache = ROOT / ".cache" / "tailscale"
    cache.mkdir(parents=True, exist_ok=True)
    want = _get(TS_PKGS + name + ".sha256", 1000).decode("ascii", "replace").split()[0].lower()
    tgz = cache / name
    if not (tgz.exists() and hashlib.sha256(tgz.read_bytes()).hexdigest() == want):
        data = _get(TS_PKGS + name)
        got = hashlib.sha256(data).hexdigest()
        if got != want:
            raise SystemExit(f"{name}: checksum mismatch ({got} != {want}); refusing to use it")
        tgz.write_bytes(data)
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(tgz.read_bytes()), mode="r:gz") as tf:
        for m in tf.getmembers():
            base = m.name.rsplit("/", 1)[-1]
            if m.isfile() and base in ("tailscale", "tailscaled"):
                out[base] = tf.extractfile(m).read()
    if set(out) != {"tailscale", "tailscaled"}:
        raise SystemExit(f"{name}: the archive does not hold tailscale and tailscaled")
    return version, out["tailscale"], out["tailscaled"]


def build_tailnet(cfg: dict, out: Path, hosts: list[str] | None = None, version: str = "", profile: str = "tailnet",
                  fetch=fetch_tailscale) -> list[Path]:
    """The wireless profile: the Kindle joins your tailnet (Tailscale in userspace mode, no kernel module, no listening port
    beyond 127.0.0.1) and asks the SAME server with the SAME token and pinned certificate as on the cable. The URL keeps the cable's
    address, so the certificate the Kindle already pins still matches; curl is told (`--connect-to`) to reach it at a tailnet address."""
    from . import tailnet
    t = cfg.get("tailnet") or {}
    hosts = list(hosts or t.get("hosts") or tailnet.computers())
    bad = [h for h in hosts if not tailnet.is_tailnet_ip(h)]
    if bad or not hosts:
        raise SystemExit("bundle tailnet: need this computer's Tailscale address. Turn Tailscale on (`tailscale up`) and run this again, "
                         "or set [tailnet] hosts = [\"100.x.y.z\", ...] in config.toml" + (f" (not tailnet addresses: {bad})" if bad else ""))
    w = cfg.get("wired") or {}
    url = f"https://{w.get('ip', '192.168.15.200')}:{int(t.get('port', w.get('port', 8443)))}/frame.png"
    cert = config.resolve(w.get("tls_cert", "secrets/wired/server.pem"))
    written = build(cfg, profile, url, str(cert), False, False, 0, out, link="tailnet", max_hours=0)
    kd = out / "inkdock"
    conf = kd / f"{profile}.conf"
    name = str(t.get("kindle_name", "inkdock"))
    if not re.fullmatch(r"[a-z0-9-]{1,40}", name):
        raise SystemExit("[tailnet] kindle_name may only hold a-z, 0-9 and -")
    with open(conf, "a", encoding="utf-8", newline="\n") as f:
        f.write(f'TS_HOSTS="{" ".join(hosts)}"\nTS_PORT={int(t.get("socks_port", 1055))}\nTS_NAME={name}\n'
                "MIN_REFRESH=15   # Wi-Fi: every fetch is a TLS handshake through the tunnel\n"
                "CHARGING_REFRESH=10   # while docked on a charger, cap normal wireless refreshes at 10 s\n"
                "INTERACTIVE_REFRESH=5   # brief 5 s follow-up after Show on Kindle; host marker expires quickly\n"
                "TS_PRIMARY_RECHECK=300   # prefer the first host again after a fallback, without delaying every fetch\n"
                "DOCK_GRACE=5     # leave quickly when unplugged: Tailscale runs from the Kindle's storage, which a computer may want next\n")
    ts = kd / "ts"
    ts.mkdir(exist_ok=True)
    ver, cli_bin, daemon = fetch(version)
    (ts / "tailscale").write_bytes(cli_bin)
    (ts / "tailscaled").write_bytes(daemon)
    (ts / "VERSION").write_text(ver + "\n", encoding="ascii", newline="\n")
    written += [ts / "tailscale", ts / "tailscaled", ts / "VERSION"]
    key = config.resolve(t.get("authkey_file", "secrets/tailscale-authkey"))
    if key.exists() and key.read_text(encoding="utf-8").strip():
        (ts / "authkey").write_text(key.read_text(encoding="utf-8").strip() + "\n", encoding="ascii", newline="\n")
        written.append(ts / "authkey")
    return written
