"""python -m inkdock <command>

  setup [--kindle MODEL] ...     first install: config.toml, token, cable certificate and the Kindle bundle in dist/ (safe to rerun)
  models                        list the supported Kindle models and their panel sizes
  token                         create secrets/token (bearer token the Kindle sends)
  cert --name HOST [--name IP]  create the pinned self-signed TLS cert
  serve [--mock]                run the data sources + the authenticated frame server
  watch-usb                     (Windows, Mac) start `serve --wired` when a Kindle is plugged in, stop it 60 s after it is unplugged
  render MODE -o FILE           render one frame (--orient landscape|portrait, --flip, --mock, --host pc|mac)
  push [--mock]                 offline mode: write the Mac stats, calendar and weather frames to the USB-mounted Kindle
  flip-inbox --dest DIR         make the Flip-180 (-f) copy of every pushed frame that lacks one (frames pushed before Flip existed)
  export-calendar --out FILE    (Mac) write a calendar+reminders snapshot for another machine to read
  check-calendar                EventKit access self-test (counts only)
  doctor                        commit, dependencies, shared folder, cert and token fingerprints, autostart: compare both computers
  check-assignments             fetch the Canvas calendar feed and print counts only (no titles, no URL)
  bundle PROFILE ...            build a ready-to-copy Kindle folder in dist/
  claude-setup [--remove]       add (remove) the Claude view's hooks in ~/.claude/settings.json (backup first)
Modes: performance weather bus assignments calendar claude (day/week/reminders/assignments toggle) (agenda week day still work on their own)
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from . import config
from .log import log

OFFLINE_MODES = ["performance", "weather", "agenda", "day", "week", "assignments"]
# performance = this Mac's stats snapshot; weather carries the media card, so what is playing is a snapshot from push time


def _cfg(args) -> dict:
    return config.load(args.config)


def _hub(cfg, mock, host=None):
    from .hub import Hub
    return Hub(cfg, use_mock=mock, host=host)


def cmd_token(args) -> int:
    from .server import make_token
    cfg = _cfg(args)
    path = config.resolve(cfg["server"]["token_file"])
    if path.exists() and not args.force:
        log(f"{path} exists (use --force to replace it)")
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(make_token() + "\n")
    print(f"token written to {path}")
    return 0


def cmd_peer_token(args) -> int:
    """Generate a separate credential for host-to-host summaries, never for the Kindle."""
    from .server import make_token
    path = config.resolve(args.out)
    if path.exists() and not args.force:
        print(f"{path} exists (use --force to replace it)")
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(make_token() + "\n")
    print(f"peer token written to {path}; copy it securely to the other host")
    return 0


def cmd_cert(args) -> int:
    from .certs import make_cert
    cert, key, fp = make_cert(config.resolve(args.out), args.name, args.days)
    print(f"cert : {cert}\nkey  : {key}\nsha256 fingerprint: {fp}\n"
          f"Copy {cert.name} (NOT the key) to the Kindle as /mnt/us/inkdock/<profile>.pem")
    return 0


def cmd_serve(args) -> int:
    from .server import read_token, serve
    cfg = _cfg(args)
    s = cfg["server"]
    if args.wired:
        from . import wired
        if not wired.single_instance():
            log("another `serve --wired` is already running on this machine; this one exits")
            return 0
    token = read_token(config.resolve(s["token_file"]))
    peer_cfg = cfg.get("peer") or {}
    peer_token = ""
    if peer_cfg.get("enabled"):
        peer_path = config.resolve(str(peer_cfg.get("token_file", "secrets/peer-token")))
        if peer_path.exists():
            peer_token = read_token(peer_path)
        else:
            log("peer: disabled on this host (peer token file is missing)")
    from . import gui, metrics
    metrics.install_spawn_counter()   # only with INKDOCK_METRICS=1
    gui.apply_overrides(cfg)
    hub = _hub(cfg, args.mock)
    hub.start()
    if args.wired or args.gui:
        panel_port = int(cfg.get("gui", {}).get("port", 8787))
        if gui.start(hub, cfg.get("wired", {}).get("ip", "192.168.15.200"), panel_port):
            log(f"control panel: http://127.0.0.1:{panel_port}")
    cert = str(config.resolve(args.cert or s["tls_cert"])) if (args.cert or s.get("tls_cert")) else ""
    key = str(config.resolve(args.key or s["tls_key"])) if (args.key or s.get("tls_key")) else ""
    if args.wired:
        from . import tailnet, wired
        w = cfg.get("wired", {})
        wired.EJECT_FALLBACK[0] = bool(w.get("eject_fallback", False))
        wired.run(hub, token, w.get("ip", "192.168.15.200"), int(args.port or w.get("port", 8443)),
                  str(config.resolve(args.cert or w.get("tls_cert", "secrets/wired/server.pem"))),
                  str(config.resolve(args.key or w.get("tls_key", "secrets/wired/server.key"))),
                  auto_eject=bool(w.get("auto_eject", False)),
                  tailnet_ip=(lambda: tailnet.local_ip(cfg)) if tailnet.enabled(cfg) else None, tailnet_port=tailnet.port(cfg),
                  idle_exit=float(args.idle_exit or 0), peer_token=peer_token)
        return 0
    httpd = serve(hub, token, args.bind or s["bind"], args.port or int(s["port"]), cert, key, args.insecure_http, peer_token)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def cmd_watch_usb(args) -> int:
    from . import usbwatch
    return usbwatch.run(poll=args.poll, grace=args.grace)


def cmd_handback(args) -> int:
    """Hand a Kindle that is mounted as a drive (Menu > USB drive) back to its dashboard: leave a fresh note and eject, retrying."""
    from . import wired
    wired.EJECT_FALLBACK[0] = bool(config.load(getattr(args, "config", None)).get("wired", {}).get("eject_fallback", False))
    ok, message = wired.handback(attempts=args.attempts)
    print(message, flush=True)
    return 0 if ok else 1


def cmd_doctor(args) -> int:
    from . import doctor
    return doctor.run(_cfg(args))


def cmd_gui(args) -> int:
    from . import gui, launcher
    port = int(_cfg(args).get("gui", {}).get("port", 8787))
    if args.print_url:   # used by the native Mac app: start the server if needed, print the sign-in URL, open nothing
        if not launcher.ensure_server(port):
            return 1
        print(gui.open_url(port))
        return 0
    return launcher.open_panel(port)


def cmd_render(args) -> int:
    from .hub import MODES   # imported here, not at start-up: the small commands (watch-usb, handback) must not load the renderer
    if args.mode not in MODES:
        raise SystemExit(f"unknown mode {args.mode!r}; choose from {', '.join(MODES)}")
    hub = _hub(_cfg(args), args.mock, args.host)
    png, _ = hub.frame(args.mode, args.orient == "landscape", args.flip)   # sources are fetched lazily on first use
    Path(args.out).write_bytes(png)
    print(f"wrote {args.out} ({len(png)} bytes)")
    return 0


def cmd_push(args) -> int:
    """Offline mode: render every static mode, both orientations, into the Kindle's inbox."""
    hub = _hub(_cfg(args), args.mock)
    hub.stamp = True
    hub.prerender_on = False   # a one-shot render: no background thread to keep re-rendering four orientations for ten minutes
    dest = Path(args.dest)
    if not dest.parent.exists():
        log(f"{dest.parent} not found: is the Kindle mounted?")
        return 1
    dest.mkdir(exist_ok=True)
    n = 0
    for mode in OFFLINE_MODES:
        if mode == "performance" and hub.host != "mac":
            continue   # a PC has no static stats frame: its Performance is live over the cable
        from . import assignments
        if mode == "assignments" and not (args.mock or assignments.configured(hub.cfg)):
            continue   # no Canvas feed set up: there is nothing worth pushing
        for orient, flip in (("landscape", False), ("portrait", False), ("landscape", True), ("portrait", True)):
            png, _ = hub.frame(mode, orient == "landscape", flip)
            name = f"{mode}.{orient}{'-f' if flip else ''}"   # -f = turned 180 degrees (the Kindle's menu > Flip 180)
            tmp = dest / f".{name}.tmp"
            tmp.write_bytes(png)
            tmp.replace(dest / f"{name}.png")  # atomic: the Kindle never sees a half-written file
            n += 1
    _strip_appledouble(dest)
    print(f"pushed {n} frames to {dest}")
    return 0


def cmd_flip_inbox(args) -> int:
    """A flipped frame is the upright one turned 180 degrees, so frames pushed before Flip 180 existed can be completed in place
    (no sources needed, and the pushed calendar/media content is kept)."""
    from PIL import Image
    dest = Path(args.dest)
    if not dest.is_dir():
        log(f"{dest} not found: is the Kindle mounted?")
        return 1
    n = 0
    for up in sorted(dest.glob("*.png")):
        if up.name.startswith(".") or up.stem.endswith("-f"):
            continue
        out = up.with_name(up.stem + "-f.png")
        if out.exists() and out.stat().st_mtime >= up.stat().st_mtime:
            continue
        tmp = dest / f".{out.stem}.tmp"
        with Image.open(up) as im:
            im.rotate(180).save(tmp, format="PNG", optimize=True)
        tmp.replace(out)
        n += 1
    print(f"wrote {n} flipped frame(s) in {dest}")
    return 0


def _strip_appledouble(dest: Path) -> None:
    """macOS drops `._name` stubs next to files written to FAT; the Kindle would list them as junk books."""
    for d in (dest, dest.parent, dest.parent.parent):
        try:
            for f in d.glob("._*"):
                if f.is_file():
                    f.unlink()
        except OSError:
            pass


def cmd_watch_kindle(args) -> int:
    """Run inside Terminal.app (it holds the Calendar permission): push when the Kindle is plugged in,
    and every --every seconds while it stays mounted, so the frames are fresh whenever you unplug."""
    import subprocess
    if not args.once:
        from . import gui
        auto_eject = gui._read_json(gui.STORE).get("wired.auto_eject", _cfg(args).get("wired", {}).get("auto_eject", False))
        if auto_eject is True:   # exit 0: the login agent's KeepAlive (SuccessfulExit=false) does not start it again
            print("watch-kindle: the live server owns the Kindle here ([wired] auto_eject is on), so the static watcher stands down. "
                  "Its notes and ejects would fight `serve --wired`. Turn auto_eject off to use static mode.", flush=True)
            return 0
    lock = Path(__file__).resolve().parent.parent / ".cache" / "watch.pid"
    try:
        other = int(lock.read_text().strip())
        import psutil   # (not os.kill(pid, 0): on Windows that would terminate the other process)
        if other != os.getpid() and psutil.pid_exists(other):
            print(f"already running (pid {other}); exiting")
            return 0
    except (OSError, ValueError):
        pass
    lock.parent.mkdir(exist_ok=True)
    lock.write_text(str(os.getpid()))
    vol = Path(args.volume)
    dest = vol / "inkdock" / "inbox"
    mounted, last, last_media = False, 0.0, 0.0
    print(f"watching {vol} (push on plug-in, then every {args.every // 60} min while mounted). Ctrl-C to stop.", flush=True)
    while True:
        present = (vol / "inkdock").is_dir()
        if present and (not mounted or time.time() - last >= args.every):
            if not mounted:
                time.sleep(6)  # let the volume settle
            ns = argparse.Namespace(config=args.config, mock=False, dest=str(dest))
            try:
                rc = cmd_push(ns)
            except Exception as e:
                log(f"push failed: {e}")
                rc = 1
            last = time.time()
            if rc == 0:
                wants_files = (vol / "inkdock" / "keep").exists()   # the Kindle's menu > USB drive: leave it mounted
                auto = (vol / "inkdock" / "auto.conf").exists() and not args.no_eject and not wants_files
                eject = args.eject or auto
                if auto:  # tell the Kindle which computer this is, so it starts the Mac (calendar) view by itself
                    tmp = vol / "inkdock" / ".host.tmp"
                    tmp.write_text(f"mac {int(time.time())}\n", encoding="ascii")
                    tmp.replace(vol / "inkdock" / "host")
                subprocess.run(["sync"], check=False)
                note = "Kindle updated" + (" - starting the calendar view" if auto else " - safe to unplug" if eject else "")
                subprocess.run(["osascript", "-e", f'display notification "{note}" with title "inkdock"'], check=False,
                               capture_output=True)
                if eject:
                    subprocess.run(["diskutil", "eject", str(vol)], check=False, capture_output=True)
                    present = False
        mounted = present
        if time.time() - last_media >= 20:   # remember the last Spotify cover so a quiet moment still shows something
            last_media = time.time()
            try:
                from . import nowplaying
                nowplaying.remember_spotify()
            except Exception:
                pass
        if args.once:
            try:
                if lock.read_text().strip() == str(os.getpid()):
                    lock.unlink()
            except OSError:
                pass
            return 0
        time.sleep(5)


def cmd_export_calendar(args) -> int:
    from .calendar_src import export_snapshot_status
    cfg = _cfg(args)
    out = Path(args.out).expanduser()
    while True:
        try:
            n, wrote = export_snapshot_status(cfg, out)
            if wrote:                          # an unchanged calendar writes nothing and logs nothing
                print(time.strftime("%H:%M:%S"), f"exported {n} items to {out}", flush=True)
        except Exception as e:
            log(f"export failed: {e}")
            if not args.every:
                return 1
        if not args.every:
            return 0
        from . import mac_collect
        time.sleep(max(args.every, mac_collect.BATTERY_EXPORT_EVERY) if mac_collect.on_battery() else args.every)   # on battery: effectively every 15 min


def cmd_check_calendar(args) -> int:
    from .calendar_src import eventkit_selftest
    print(eventkit_selftest())
    return 0


def cmd_check_assignments(args) -> int:
    from . import assignments
    print(assignments.diagnose(_cfg(args)))
    return 0


def cmd_claude_setup(args) -> int:
    from . import claude_setup
    return claude_setup.run(remove=args.remove, statusline=not args.no_statusline)


def cmd_setup(args) -> int:
    from . import setup
    return setup.run(args)


def cmd_models(args) -> int:
    from . import models
    print(models.table())
    return 0


def cmd_bundle(args) -> int:
    from . import canvas, models
    from .bundle import build, build_auto
    cfg = _cfg(args)
    if args.kindle:   # --kindle overrides [display] kindle / panel for this bundle
        cfg = {**cfg, "display": {**cfg.get("display", {}), "kindle": args.kindle, "panel": ""}}
    panel = models.panel(cfg)
    canvas.set_panel(*panel)   # the menu pictures are drawn at the Kindle's own size
    print(f"Kindle panel: {panel[0]}x{panel[1]} ({models.model(cfg).name if not cfg.get('display', {}).get('panel') else 'custom'})")
    if args.profile == "tailnet":   # the wireless profile: Tailscale binaries + tailnet.conf (see docs/WIRELESS.md)
        from .bundle import build_tailnet
        files = build_tailnet(cfg, config.resolve(args.out), hosts=args.hosts or None, version=args.ts_version or "")
        for f in files:
            print("  ", f)
        have_key = any(f.name == "authkey" for f in files)
        print(f"\nCopy {args.out}/inkdock/tailnet.* and {args.out}/inkdock/ts/ to the Kindle's /inkdock, and add the line AUTO_WIFI=tailnet to its auto.conf."
              + ("" if have_key else "\nNo secrets/tailscale-authkey found: the Kindle will show a login address on its screen the first time instead."))
        return 0
    if args.profile == "auto":
        files = build_auto(config.resolve(args.out), pc=args.auto_pc, mac=args.auto_mac, wifi=args.auto_wifi)
        for f in files:
            print("  ", f)
        print(f"\nCopy {args.out}/inkdock/* to the Kindle's /inkdock and {args.out}/documents/*.sh to /documents (auto.conf last)")
        return 0
    files = build(cfg, args.profile, args.url or "", args.cert, args.public_ca, args.offline, args.refresh,
                  config.resolve(args.out), modes=args.modes, orientation=args.orientation, max_hours=args.max_hours,
                  suspend=args.suspend, net_check=args.net_check, auto_cycle=args.auto_cycle, link=args.link, panel=panel)
    for f in files:
        print("  ", f)
    print(f"\nCopy {args.out}/inkdock -> Kindle /inkdock and {args.out}/documents/*.sh -> Kindle /documents")
    return 0


def _log_to_file_if_headless() -> None:
    """Started at login with pythonw (no console): send output to logs/server.log instead of nowhere."""
    if sys.stderr is not None and sys.stdout is not None:
        return
    logs = config.ROOT / "logs"
    logs.mkdir(exist_ok=True)
    path = logs / "server.log"
    if path.exists() and path.stat().st_size > 1_000_000:
        path.write_text("", encoding="utf-8")
    f = open(path, "a", buffering=1, encoding="utf-8", errors="replace")
    sys.stdout = sys.stderr = f
    print(time.strftime("--- %Y-%m-%d %H:%M:%S started"), flush=True)


def main(argv=None) -> int:
    _log_to_file_if_headless()
    ap = argparse.ArgumentParser(prog="inkdock", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-c", "--config", help="config.toml path (default: ./config.toml)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("token"); t.add_argument("--force", action="store_true"); t.set_defaults(fn=cmd_token)
    pt = sub.add_parser("peer-token", help="create the separate host-to-host summary credential")
    pt.add_argument("--out", default="secrets/peer-token"); pt.add_argument("--force", action="store_true"); pt.set_defaults(fn=cmd_peer_token)
    c = sub.add_parser("cert"); c.add_argument("--name", action="append", required=True, help="DNS name or IP (repeatable)")
    c.add_argument("--out", default="secrets"); c.add_argument("--days", type=int, default=1825); c.set_defaults(fn=cmd_cert)
    g = sub.add_parser("gui", help="open the control panel of the running server"); g.add_argument("--print-url", action="store_true"); g.set_defaults(fn=cmd_gui)
    s = sub.add_parser("serve"); s.add_argument("--mock", action="store_true")
    s.add_argument("--bind"); s.add_argument("--port", type=int); s.add_argument("--cert"); s.add_argument("--key"); s.add_argument("--insecure-http", action="store_true")
    s.add_argument("--gui", action="store_true", help="also start the local control panel (always on with --wired)")
    s.add_argument("--wired", action="store_true", help="serve on the Kindle USB-network address (192.168.15.200) while it exists")
    s.add_argument("--idle-exit", type=int, default=0, help="with --wired: stop after this many seconds with no Kindle on the cable and no request (used by watch-usb for a Kindle on Tailscale)")
    s.set_defaults(fn=cmd_serve)
    r = sub.add_parser("render"); r.add_argument("mode", help="a view name, e.g. performance, weather, bus, calendar"); r.add_argument("-o", "--out", required=True)
    r.add_argument("--orient", choices=["landscape", "portrait"], default="landscape"); r.add_argument("--mock", action="store_true")
    r.add_argument("--flip", action="store_true", help="turn the picture 180 degrees")
    r.add_argument("--host", choices=["pc", "mac"], help="whose stats Performance shows (default: the computer you run this on)")
    r.set_defaults(fn=cmd_render)
    u = sub.add_parser("push"); u.add_argument("--mock", action="store_true")
    u.add_argument("--dest", default="/Volumes/Kindle/inkdock/inbox"); u.set_defaults(fn=cmd_push)
    fi = sub.add_parser("flip-inbox", help="create the Flip-180 copies of frames already in the Kindle's inbox")
    fi.add_argument("--dest", required=True); fi.set_defaults(fn=cmd_flip_inbox)
    w = sub.add_parser("watch-kindle", help="push automatically when the Kindle is plugged in (run in Terminal.app)")
    w.add_argument("--volume", default="/Volumes/Kindle"); w.add_argument("--every", type=int, default=900,
                   help="re-push every N seconds while mounted"); w.add_argument("--no-eject", action="store_true", help="do not eject even if the Kindle has the auto profile")
    w.add_argument("--eject", action="store_true",
                   help="eject after pushing (the Kindle then stays in USB mode until unplugged)")
    w.add_argument("--once", action="store_true", help="push once if mounted, then exit (testing)")
    w.set_defaults(fn=cmd_watch_kindle)
    e = sub.add_parser("export-calendar"); e.add_argument("--out", required=True)
    e.add_argument("--every", type=int, default=0, help="repeat every N seconds (keep running in Terminal.app)")
    e.set_defaults(fn=cmd_export_calendar)
    k = sub.add_parser("check-calendar"); k.set_defaults(fn=cmd_check_calendar)
    wu = sub.add_parser("watch-usb", help="Windows, Mac: run `serve --wired` only while a Kindle is on the USB cable (started at login)")
    wu.add_argument("--poll", type=float, default=2.0, help="seconds between USB checks")
    wu.add_argument("--grace", type=float, default=60.0, help="seconds without a Kindle before the server is stopped")
    wu.set_defaults(fn=cmd_watch_usb)
    hb = sub.add_parser("handback", help="give a Kindle that is mounted as a drive back to its dashboard (fresh note + eject, retried)")
    hb.add_argument("--attempts", type=int, default=None, help="eject rounds before giving up (default 3)"); hb.set_defaults(fn=cmd_handback)
    sub.add_parser("doctor", help="print what differs between computers: commit, dependencies, shared folder, cert/token fingerprints").set_defaults(fn=cmd_doctor)
    ka = sub.add_parser("check-assignments"); ka.set_defaults(fn=cmd_check_assignments)
    cs = sub.add_parser("claude-setup", help="add the Claude view's hooks to Claude Code's user settings (backup first)")
    cs.add_argument("--remove", action="store_true", help="take them out again")
    cs.add_argument("--no-statusline", action="store_true", help="do not add the status line (plan usage then shows 'not reported')")
    cs.set_defaults(fn=cmd_claude_setup)
    b = sub.add_parser("bundle")
    b.add_argument("profile", help="profile name, e.g. desk or away (becomes <profile>.conf on the Kindle)")
    b.add_argument("--url", help="https://host:port/frame.png"); b.add_argument("--cert", help="pinned self-signed server.pem")
    b.add_argument("--public-ca", action="store_true", help="trust Mozilla's public CA bundle (tunnel) instead of pinning")
    b.add_argument("--offline", action="store_true", help="no network: show frames pushed over USB")
    b.add_argument("--modes", help="space-separated, in cycle order (defaults to auto modes for online profiles and static modes offline)")
    b.add_argument("--orientation", choices=["landscape", "portrait"], default="landscape")
    b.add_argument("--refresh", type=int, default=0, help="override refresh seconds (0 = server decides)")
    b.add_argument("--max-hours", type=int, default=None, help="hours before the dashboard hands the screen back (default 24; 0 = never, the default on the cable, --link usb)"); b.add_argument("--suspend", choices=["yes", "no"], default="no")
    b.add_argument("--auto-pc", default="wired", help="profile to start when the cable goes to the PC (bundle auto)")
    b.add_argument("--auto-mac", default="away", help="profile to start when the cable goes to the Mac (bundle auto)")
    b.add_argument("--auto-wifi", default="", help="profile to start on a charger with no computer on the cable, e.g. tailnet (bundle auto)")
    b.add_argument("--hosts", nargs="*", help="bundle tailnet: Tailscale addresses of the computers to ask (default: this one and the tailnet's other Macs/PCs)")
    b.add_argument("--ts-version", default="", help="bundle tailnet: a specific Tailscale version for the Kindle, e.g. 1.80.3 (default: current stable)")
    b.add_argument("--link", choices=["wifi", "usb"], default="wifi", help="usb: fetch over the USB cable (Kindle USB-network mode)")
    b.add_argument("--net-check", choices=["wifi", "none"], default="wifi", help="'none' when the link is USB, not Wi-Fi")
    b.add_argument("--auto-cycle", type=int, default=0, help="seconds between automatic mode changes (0 = tap only)")
    b.add_argument("--kindle", help="Kindle model, e.g. pw3, pw5, oasis3, scribe (default: [display] kindle in config.toml; list: python -m inkdock models)")
    b.add_argument("--out", default="dist")
    b.set_defaults(fn=cmd_bundle)
    sub.add_parser("models", help="list the Kindle models and their panel sizes").set_defaults(fn=cmd_models)
    su = sub.add_parser("setup", help="first install: config.toml, token, cable certificate and the Kindle bundle (safe to rerun)")
    su.add_argument("--kindle", help="your Kindle model (python -m inkdock models), e.g. pw3, pw5, oasis3, scribe")
    su.add_argument("--lat", type=float, help="latitude for the weather (rounded to 4 decimals; stays on this computer)")
    su.add_argument("--lon", type=float, help="longitude for the weather")
    su.add_argument("--timezone", help="e.g. Europe/Paris, America/Chicago")
    su.add_argument("--units", choices=["metric", "imperial"])
    su.add_argument("--orientation", choices=["landscape", "portrait"], default="landscape")
    su.add_argument("--out", default="dist")
    su.set_defaults(fn=cmd_setup)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
