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
MAX_ANSWER = 2_000_000     # bytes: a stats reading is ~10 KB, the Mac's calendar ~50 KB
HOSTS_TTL = 60.0           # seconds the other computer's Tailscale address is remembered (`tailscale status` is a subprocess)
SAMPLE_EVERY = 3.0         # seconds between stats readings from the other computer while Performance is wanted
SAMPLE_IDLE = 60.0         # stop reading this long after Performance was last wanted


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


def params(cfg: dict, hosts: list[str] | None = None) -> tuple[list[str], int, str, str, str] | None:
    """(peer hosts, port, peer token, pinned certificate, TLS server name), or None when peering is off or not set up."""
    p, w = cfg.get("peer") or {}, cfg.get("wired") or {}
    if not p.get("enabled"):
        return None
    try:
        token = config.resolve(str(p.get("token_file", "secrets/peer-token"))).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if len(token) < 32:
        return None
    hosts = command_hosts(cfg) if hosts is None else hosts
    if not hosts:
        return None
    port = int(p.get("port", w.get("port", 8443)))
    name = str(p.get("server_name", w.get("ip", "192.168.15.200")))
    cafile = str(config.resolve(str(p.get("cert", w.get("tls_cert", "secrets/wired/server.pem")))))
    return hosts, port, token, cafile, name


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


def fetch_json(host: str, port: int, token: str, cafile: str, server_name: str, body: dict,
               timeout: float = 4.0, limit: int = MAX_ANSWER) -> dict | None:
    """One fixed peer request that answers with JSON (`sample`, `calendar`). None on any failure: the caller falls back."""
    raw = json.dumps(body, separators=(",", ":")).encode("ascii")
    if len(raw) > COMMAND_BYTES:
        return None
    ctx = ssl.create_default_context(cafile=cafile)
    conn = _PinnedHTTPS(host, port, ctx, server_name, timeout)
    try:
        conn.request("POST", "/peer-command", body=raw, headers={"Authorization": "Bearer " + token,
                                                                       "Content-Type": "application/json",
                                                                       "Content-Length": str(len(raw))})
        res = conn.getresponse()
        if res.status != 200 or "application/json" not in (res.getheader("Content-Type") or ""):
            return None
        data = res.read(limit + 1)
        if len(data) > limit:
            return None
        out = json.loads(data.decode("utf-8"))
        return out if isinstance(out, dict) else None
    except (OSError, ssl.SSLError, ValueError, http.client.HTTPException):
        return None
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
    link = params(cfg)
    if link is None:
        return False
    hosts, port, token, cafile, name = link

    def deliver(host: str) -> None:
        if not send_pin(host, port, token, cafile, name, mode, minutes):
            time.sleep(4)
            send_pin(host, port, token, cafile, name, mode, minutes)

    for host in hosts:
        threading.Thread(target=deliver, args=(host,), daemon=True, name="peer-pin").start()
    return True


def relay_refresh(cfg: dict) -> bool:
    """Tell the one trusted standby host to make its next Kindle frame fresh too."""
    link = params(cfg)
    if link is None:
        return False
    hosts, port, token, cafile, name = link

    def deliver(host: str) -> None:
        if not send_command(host, port, token, cafile, name, {"v": 1, "op": "refresh"}):
            time.sleep(4)       # first contact may only wake the peer's watcher
            send_command(host, port, token, cafile, name, {"v": 1, "op": "refresh"})

    for host in hosts:
        threading.Thread(target=deliver, args=(host,), daemon=True, name="peer-refresh").start()
    return True


def relay_client_update(cfg: dict) -> bool:
    """Offer the restricted client update from the one trusted standby host too."""
    link = params(cfg)
    if link is None:
        return False
    hosts, port, token, cafile, name = link

    def deliver(host: str) -> None:
        if not send_command(host, port, token, cafile, name, {"v": 1, "op": "client-update"}):
            time.sleep(4)
            send_command(host, port, token, cafile, name, {"v": 1, "op": "client-update"})

    for host in hosts:
        threading.Thread(target=deliver, args=(host,), daemon=True, name="peer-client-update").start()
    return True


def relay_source(cfg: dict, source: str) -> bool:
    """Tell the other computer about a new Performance source (Auto / PC / Mac), so whichever one the Kindle reaches next agrees."""
    link = params(cfg)
    if link is None or source not in ("auto", "pc", "mac"):
        return False
    hosts, port, token, cafile, name = link
    body = {"v": 1, "op": "source", "source": source}

    def deliver(host: str) -> None:
        if not send_command(host, port, token, cafile, name, body):
            time.sleep(4)
            send_command(host, port, token, cafile, name, body)

    for host in hosts:
        threading.Thread(target=deliver, args=(host,), daemon=True, name="peer-source").start()
    return True


def relay_source_override(cfg: dict, source: str, seconds: int) -> bool:
    """Relay the Kindle's temporary Performance source choice without persisting it as a config setting."""
    link = params(cfg)
    if link is None or source not in ("pc", "mac") or isinstance(seconds, bool) or not isinstance(seconds, int) or not 60 <= seconds <= 3600:
        return False
    hosts, port, token, cafile, name = link
    body = {"v": 1, "op": "source-temp", "source": source, "seconds": seconds}

    def deliver(host: str) -> None:
        if not send_command(host, port, token, cafile, name, body):
            time.sleep(4)
            send_command(host, port, token, cafile, name, body)

    for host in hosts:
        threading.Thread(target=deliver, args=(host,), daemon=True, name="peer-source-override").start()
    return True


class PeerLink:
    """The other computer, as seen from this one: its stats (polled in the background only while Performance is wanted) and, on a PC,
    the Mac's calendar (asked for when the calendar is due). Never blocks a Kindle request on the network."""

    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self._hosts: tuple[float, list[str]] | None = None
        self._lock = threading.Lock()
        self._sample: tuple[float, dict] | None = None    # (monotonic time received, answer)
        self._wanted = 0.0
        self._thread: threading.Thread | None = None

    @property
    def enabled(self) -> bool:
        return bool((self.cfg.get("peer") or {}).get("enabled"))

    def _link(self):
        now = time.monotonic()
        if self._hosts is None or now - self._hosts[0] > HOSTS_TTL:
            try:
                self._hosts = (now, command_hosts(self.cfg))
            except Exception:
                self._hosts = (now, [])
        return params(self.cfg, self._hosts[1])

    def ask(self, op: str, timeout: float = 4.0) -> dict | None:
        link = self._link() if self.enabled else None
        if link is None:
            return None
        hosts, port, token, cafile, name = link
        return fetch_json(hosts[0], port, token, cafile, name, {"v": 1, "op": op}, timeout)

    def sample(self, fresh: float) -> dict | None:
        """The other computer's newest stats reading if it is younger than `fresh` seconds, else None. Marks stats as wanted, which
        starts (or keeps) the background reader; the first call after a pause returns None until the first answer lands."""
        if not self.enabled:
            return None
        with self._lock:
            self._wanted = time.monotonic()
            if not (self._thread and self._thread.is_alive()):
                self._thread = threading.Thread(target=self._loop, daemon=True, name="peer-sample")
                self._thread.start()
            have = self._sample
        if have is None or time.monotonic() - have[0] > fresh:
            return None
        return have[1]

    def _loop(self) -> None:
        while time.monotonic() - self._wanted < SAMPLE_IDLE:
            got = self.ask("sample", timeout=8.0)    # the first answer after a pause may wait for the other side to start sampling
            if got is not None:
                with self._lock:
                    self._sample = (time.monotonic(), got)
            time.sleep(SAMPLE_EVERY)
