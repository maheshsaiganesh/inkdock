"""Tailscale side of the wireless link (host).

The Kindle reaches this computer over the user's tailnet (WireGuard, end to end) and then speaks the SAME pinned-HTTPS + bearer-token
contract as on the cable. Nothing here starts or configures Tailscale: it only finds this machine's tailnet address so the server can
bind to it (and to nothing else), and lists the tailnet's computers when a Kindle bundle is built.
"""
from __future__ import annotations

import ipaddress
import json
import shutil
import socket
import subprocess
import sys
from pathlib import Path

CGNAT = ipaddress.ip_network("100.64.0.0/10")   # every Tailscale IPv4 address is in this block


def is_tailnet_ip(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in CGNAT
    except ValueError:
        return False


def local_ip(cfg: dict | None = None) -> str:
    """This machine's tailnet IPv4 address, or "" while Tailscale is off. `[tailnet] ip` overrides the lookup. No process is spawned."""
    fixed = str(((cfg or {}).get("tailnet") or {}).get("ip") or "")
    if fixed:
        return fixed if is_tailnet_ip(fixed) else ""
    try:
        import psutil
        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                if a.family == socket.AF_INET and is_tailnet_ip(a.address):
                    return a.address
    except Exception:
        pass
    return ""


def enabled(cfg: dict) -> bool:
    return bool((cfg.get("tailnet") or {}).get("enabled", False))


def port(cfg: dict) -> int:
    return int((cfg.get("tailnet") or {}).get("port", (cfg.get("wired") or {}).get("port", 8443)))


def cli() -> str | None:
    """Path of the `tailscale` command on this computer, if any."""
    found = shutil.which("tailscale")
    if found:
        return found
    for p in ("/Applications/Tailscale.app/Contents/MacOS/Tailscale", r"C:\Program Files\Tailscale\tailscale.exe"):
        if Path(p).exists():
            return p
    return None


def status() -> dict:
    """`tailscale status --json`, or {} when Tailscale is missing or not answering."""
    exe = cli()
    if not exe:
        return {}
    try:
        r = subprocess.run([exe, "status", "--json"], capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0)
        return json.loads(r.stdout or b"{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def computers(st: dict | None = None) -> list[str]:
    """Tailnet IPv4 addresses of this computer (first) and of the other Windows/macOS machines on the tailnet: the hosts a Kindle may ask."""
    st = status() if st is None else st
    out: list[str] = []

    def add(node: dict) -> None:
        if str(node.get("OS", "")).lower() not in ("macos", "windows"):
            return
        for ip in node.get("TailscaleIPs") or ():
            if is_tailnet_ip(ip) and ip not in out:
                out.append(ip)
                return
    add(st.get("Self") or {})
    for peer in (st.get("Peer") or {}).values():
        add(peer)
    return out


def mac_peer_ip(st: dict | None = None) -> str:
    """The sole other Mac's tailnet IPv4 address, or "" when the selection would be ambiguous.

    A PC-primary setup normally has exactly one Mac. Requiring an explicit `[peer] host` when there are several avoids silently
    sending summaries to the wrong machine.
    """
    st = status() if st is None else st
    found: list[str] = []
    for node in (st.get("Peer") or {}).values():
        if str(node.get("OS", "")).lower() != "macos":
            continue
        ip = next((ip for ip in (node.get("TailscaleIPs") or ()) if is_tailnet_ip(ip)), "")
        if ip:
            found.append(ip)
    return found[0] if len(found) == 1 else ""
