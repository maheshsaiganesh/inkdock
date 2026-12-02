"""Trusted cross-host control for the dashboard control panel.

The Kindle never calls this module.  The separate peer credential deliberately
cannot be used as the Kindle token.
"""
from __future__ import annotations

import http.client
import json
import socket
import ssl
import sys
import threading
import time

from . import config, tailnet

COMMAND_BYTES = 256


def command_hosts(cfg: dict) -> list[str]:
    """The one other desktop eligible to receive a panel command.

    Panel commands are symmetric: a control panel on either computer should reach
    the machine currently serving the Kindle.
    We refuse an ambiguous tailnet rather than guessing a recipient.
    """
    p = cfg.get("peer") or {}
    if not p.get("enabled"):
        return []
    explicit = str(p.get("host", ""))
    if tailnet.is_tailnet_ip(explicit):
        return [explicit]
    mine = "macos" if sys.platform == "darwin" else "windows"
    other = "windows" if mine == "macos" else "macos"
    found: list[str] = []
    for node in (tailnet.status().get("Peer") or {}).values():
        if str(node.get("OS", "")).lower() != other:
            continue
        for ip in node.get("TailscaleIPs") or ():
            if tailnet.is_tailnet_ip(ip) and ip not in found:
                found.append(ip)
                break
    return found if len(found) == 1 else []


class _PinnedHTTPS(http.client.HTTPSConnection):
    """Connect to a tailnet IP but verify the cable-IP name present in the shared pin."""
    def __init__(self, host: str, port: int, context: ssl.SSLContext, server_name: str, timeout: float):
        super().__init__(host, port, timeout=timeout, context=context)
        self._server_name = server_name

    def connect(self):
        raw = socket.create_connection((self.host, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(raw, server_hostname=self._server_name)


def send_command(host: str, port: int, token: str, cafile: str, server_name: str, body: dict,
                 timeout: float = 2.0) -> bool:
    """Send one small, fixed peer command over the existing pinned TLS path."""
    raw = json.dumps(body, separators=(",", ":")).encode("ascii")
    if len(raw) > COMMAND_BYTES:
        return False
    ctx = ssl.create_default_context(cafile=cafile)
    conn = _PinnedHTTPS(host, port, ctx, server_name, timeout)
    try:
        conn.request("POST", "/peer-command", body=raw, headers={"Authorization": "Bearer " + token,
                                                                       "Content-Type": "application/json",
                                                                       "Content-Length": str(len(raw))})
        res = conn.getresponse()
        res.read(1)
        return res.status == 204
    except (OSError, ssl.SSLError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def send_pin(host: str, port: int, token: str, cafile: str, server_name: str, mode: str | None, minutes: float = 10,
             timeout: float = 2.0) -> bool:
    body = ({"v": 1, "op": "unpin"} if mode is None else {"v": 1, "op": "pin", "mode": mode, "minutes": minutes})
    return send_command(host, port, token, cafile, server_name, body, timeout)


def relay_pin(cfg: dict, mode: str | None, minutes: float = 10) -> bool:
    """Relay a panel pin once now and once after a watcher wake-up delay.

    A sleeping peer watcher intentionally uses the first connection as its Tailscale
    knock.  Retrying in a daemon thread reaches the server it wakes without making
    the local panel wait or introducing a permanent background poller.
    """
    p, w = cfg.get("peer") or {}, cfg.get("wired") or {}
    path = config.resolve(str(p.get("token_file", "secrets/peer-token")))
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if len(token) < 32:
        return False
    hosts = command_hosts(cfg)
    if not hosts:
        return False
    port = int(p.get("port", w.get("port", 8443)))
    name = str(p.get("server_name", w.get("ip", "192.168.15.200")))
    cafile = str(config.resolve(str(p.get("cert", w.get("tls_cert", "secrets/wired/server.pem")))))

    def deliver(host: str) -> None:
        if not send_pin(host, port, token, cafile, name, mode, minutes):
            time.sleep(4)
            send_pin(host, port, token, cafile, name, mode, minutes)

    for host in hosts:
        threading.Thread(target=deliver, args=(host,), daemon=True, name="peer-pin").start()
    return True


def relay_refresh(cfg: dict) -> bool:
    """Tell the one trusted standby host to make its next Kindle frame fresh too."""
    p, w = cfg.get("peer") or {}, cfg.get("wired") or {}
    path = config.resolve(str(p.get("token_file", "secrets/peer-token")))
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if len(token) < 32:
        return False
    hosts = command_hosts(cfg)
    if not hosts:
        return False
    port = int(p.get("port", w.get("port", 8443)))
    name = str(p.get("server_name", w.get("ip", "192.168.15.200")))
    cafile = str(config.resolve(str(p.get("cert", w.get("tls_cert", "secrets/wired/server.pem")))))

    def deliver(host: str) -> None:
        if not send_command(host, port, token, cafile, name, {"v": 1, "op": "refresh"}):
            time.sleep(4)       # first contact may only wake the peer's watcher
            send_command(host, port, token, cafile, name, {"v": 1, "op": "refresh"})

    for host in hosts:
        threading.Thread(target=deliver, args=(host,), daemon=True, name="peer-refresh").start()
    return True


def relay_client_update(cfg: dict) -> bool:
    """Offer the restricted client update from the one trusted standby host too."""
    p, w = cfg.get("peer") or {}, cfg.get("wired") or {}
    path = config.resolve(str(p.get("token_file", "secrets/peer-token")))
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if len(token) < 32:
        return False
    hosts = command_hosts(cfg)
    if not hosts:
        return False
    port = int(p.get("port", w.get("port", 8443)))
    name = str(p.get("server_name", w.get("ip", "192.168.15.200")))
    cafile = str(config.resolve(str(p.get("cert", w.get("tls_cert", "secrets/wired/server.pem")))))

    def deliver(host: str) -> None:
        if not send_command(host, port, token, cafile, name, {"v": 1, "op": "client-update"}):
            time.sleep(4)
            send_command(host, port, token, cafile, name, {"v": 1, "op": "client-update"})

    for host in hosts:
        threading.Thread(target=deliver, args=(host,), daemon=True, name="peer-client-update").start()
    return True
