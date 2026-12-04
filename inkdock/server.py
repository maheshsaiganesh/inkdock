"""Frame server: serves dashboard frames and one fixed Kindle-client update behind a bearer token.

Query: /frame.png?mode=<mode>&o=<landscape|portrait>[&f=<0|1>][&tx=<0..1000>&ty=<0..1000>][&u=1] (all validated against fixed lists; f=1 turns the
picture 180 degrees; tx/ty = where the screen was tapped, per-mille, used by the bus view to pick a stop).
The response carries X-Refresh-Seconds so the server decides how often each mode is worth repainting.
/stream?o=<landscape|portrait>&f=<0|1>[&z=<0|1>]: the screen mirror as one held response of changed rectangles (inkdock/stream.py).
X-InkDock-Rest (away | sleep) is sent while nobody is at the computers, so the Kindle dims its frontlight and skips cleanup flashes.

Hardening (the Kindle will sit on shared Wi-Fi (campus, cafe, ...)):
  * binds to loopback unless told otherwise; refuses a non-loopback bind without TLS
    (override with --insecure-http, only for a trusted isolated link)
  * any request that is not an authenticated GET/HEAD fixed endpoint gets a bare 404
    (no 401/403 oracle, no directory listing, no other routes)
  * token compared in constant time; repeated failures from one IP are locked out
  * TLS >= 1.2 when a cert/key are configured
  * per-connection timeout, bounded headers, no request bodies accepted
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import ssl
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import regions, stream
from .log import log

MAX_FAILS, FAIL_WINDOW, LOCKOUT = 10, 60, 300


def make_token() -> str:
    return secrets.token_urlsafe(32)


def read_token(path: Path) -> str:
    tok = path.read_text(encoding="utf-8").strip()
    if len(tok) < 32:
        raise SystemExit(f"{path}: token too short (need >= 32 chars); run `python -m inkdock token`")
    return tok


class _Limiter:
    def __init__(self) -> None:
        self.fails: dict[str, list[float]] = {}
        self.locked: dict[str, float] = {}
        self.lock = threading.Lock()

    def blocked(self, ip: str) -> bool:
        with self.lock:
            return self.locked.get(ip, 0) > time.time()

    def fail(self, ip: str) -> None:
        now = time.time()
        with self.lock:
            lst = [t for t in self.fails.get(ip, []) if now - t < FAIL_WINDOW] + [now]
            self.fails[ip] = lst
            if len(lst) >= MAX_FAILS:
                self.locked[ip] = now + LOCKOUT
                self.fails[ip] = []
                log(f"auth: locking out {ip} for {LOCKOUT}s")


class _Srv(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process bind a port that is already listening (both then answer); POSIX only
    # allows it for TIME_WAIT leftovers. So only POSIX gets it.
    allow_reuse_address = sys.platform != "win32"
    _noted: dict[tuple[str, str], float] = {}
    _noted_lock = threading.Lock()

    def handle_error(self, request, client_address):
        """One short line per (peer, error type) per minute: no traceback, nothing from the request. A failed TLS handshake
        here is also the host's only sign of a Kindle that pins the wrong certificate."""
        ip = str(client_address[0]) if client_address else "?"
        kind = type(sys.exc_info()[1]).__name__
        now = time.monotonic()
        with self._noted_lock:
            if len(self._noted) > 256:
                self._noted.clear()
            if now - self._noted.get((ip, kind), -1e9) < 60:
                return
            self._noted[(ip, kind)] = now
        exc = sys.exc_info()[1]
        reason = getattr(exc, "reason", None) if isinstance(exc, ssl.SSLError) else None   # OpenSSL's short code, e.g. WRONG_VERSION_NUMBER
        log(f"connection from {ip} failed: {kind}" + (f" ({reason})" if isinstance(reason, str) and re.fullmatch(r"[A-Z0-9_]{1,64}", reason) else ""))


def serve(provider, token: str, bind: str, port: int, cert: str = "", key: str = "",
          insecure_http: bool = False, peer_token: str = "") -> ThreadingHTTPServer:
    """provider.frame(mode, landscape[, flip=True]) -> (png bytes, refresh seconds); provider.modes = allowed modes."""
    try:
        loopback = ipaddress.ip_address(bind).is_loopback
    except ValueError:
        loopback = bind == "localhost"
    if not cert and not loopback and not insecure_http:
        raise SystemExit("Refusing to serve plain HTTP on a non-loopback address. Configure [server] tls_cert/tls_key "
                         "(python -m inkdock cert ...), bind to 127.0.0.1 behind a TLS tunnel, or pass --insecure-http.")
    limiter = _Limiter()
    history = regions.History()   # recent pictures by ETag: what a Kindle may hold, to send it only what changed
    want, peer_want = token.encode(), peer_token.encode()
    seen: dict[str, tuple[str, str]] = {}

    class H(BaseHTTPRequestHandler):
        server_version = "inkdock"
        sys_version = ""
        timeout = 10
        protocol_version = "HTTP/1.0"

        def setup(self):
            if isinstance(self.request, ssl.SSLSocket):   # plain HTTP (loopback / tests) has no handshake
                self.request.settimeout(self.timeout)     # bounds the handshake; a stalled peer ends this thread, nobody else
                self.request.do_handshake()
            super().setup()

        def log_message(self, fmt, *a):  # never log the request line's query/headers
            pass

        def _deny(self):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()

        def _peer_command(self):
            """The small fixed peer-control path: view pins or a next-pull refresh."""
            ip = self.client_address[0]
            if limiter.blocked(ip):
                self.send_response(429); self.send_header("Content-Length", "0"); self.end_headers(); return
            if len(self.path) > 200:
                return self._deny()
            url = urllib.parse.urlsplit(self.path)
            auth = self.headers.get("Authorization", "")
            given = auth[7:].encode() if auth.startswith("Bearer ") else b""
            if url.path != "/peer-command" or url.query or not peer_want or not hmac.compare_digest(given, peer_want):
                limiter.fail(ip)
                return self._deny()
            size = self.headers.get("Content-Length", "")
            if not re.fullmatch(r"[1-9]\d{0,2}", size) or int(size) > 256:
                return self._deny()
            try:
                body = json.loads(self.rfile.read(int(size)).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return self._deny()
            if not isinstance(body, dict):
                return self._deny()
            op, mode, minutes = body.get("op"), body.get("mode"), body.get("minutes", 10)
            answer = {"sample": getattr(provider, "peer_sample", None), "calendar": getattr(provider, "peer_calendar", None),
                      "ping": getattr(provider, "peer_ping", None)}.get(op)
            if op in ("sample", "calendar", "ping"):   # the other computer reads this one's stats / calendar, or asks whether it is up
                if body.get("v") != 1 or set(body) != {"v", "op"} or not callable(answer):
                    return self._deny()
                note = getattr(provider, "note_peer", None)
                if callable(note) and op != "ping":   # a ping is no use of this server: it must not keep an idle one running
                    note()
                try:
                    data = answer()
                except Exception as e:
                    log(f"peer {op} failed: {type(e).__name__}")
                    data = None
                if data is None:
                    return self._deny()
                out = json.dumps(data, separators=(",", ":"), default=str).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(out)
                return
            if op == "source":
                setter = getattr(provider, "set_perf_source", None)
                if body.get("v") != 1 or set(body) != {"v", "op", "source"} or body.get("source") not in ("auto", "pc", "mac") or not callable(setter):
                    return self._deny()
                setter(body["source"], relay=False)
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if op == "source-temp":
                setter = getattr(provider, "set_perf_override", None)
                seconds = body.get("seconds")
                if (body.get("v") != 1 or set(body) != {"v", "op", "source", "seconds"}
                        or body.get("source") not in ("pc", "mac") or isinstance(seconds, bool)
                        or not isinstance(seconds, int) or not 60 <= seconds <= 3600 or not callable(setter)):
                    return self._deny()
                setter(body["source"], seconds, relay=False)
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            pin = getattr(provider, "set_pin", None)
            refresh = getattr(provider, "request_wireless_refresh", None)
            valid_minutes = isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and 1 <= minutes <= 240
            valid_pin = callable(pin) and ((op == "pin" and isinstance(mode, str) and valid_minutes) or (op == "unpin" and set(body) == {"v", "op"}))
            update = getattr(provider, "request_client_update", None)
            valid_refresh = callable(refresh) and op == "refresh" and set(body) == {"v", "op"}
            valid_update = callable(update) and op == "client-update" and set(body) == {"v", "op"}
            if body.get("v") != 1 or not (valid_pin or valid_refresh or valid_update):
                return self._deny()
            if op == "refresh":
                refresh()
            elif op == "client-update":
                update()
            elif not pin(mode if op == "pin" else None, minutes):
                return self._deny()
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _handle(self, head: bool):
            ip = self.client_address[0]
            if limiter.blocked(ip):
                self.send_response(429)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if len(self.path) > 200:
                return self._deny()
            url = urllib.parse.urlsplit(self.path)
            auth = self.headers.get("Authorization", "")
            given = auth[7:].encode() if auth.startswith("Bearer ") else b""
            ok = hmac.compare_digest(given, want)
            if not ok:
                limiter.fail(ip)
                return self._deny()
            if url.path == "/client/inkdock.sh":
                if url.query:
                    return self._deny()
                item = getattr(provider, "client_update", lambda: None)()
                if not item:
                    self.send_response(503)
                    self.send_header("Retry-After", "30")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body, digest = item
                if not isinstance(body, bytes) or not re.fullmatch(r"[0-9a-f]{64}", str(digest)) or not (1024 <= len(body) <= 1_000_000):
                    return self._deny()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-sh")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-InkDock-Client-Sha256", digest)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                if not head:
                    self.wfile.write(body)
                return
            if url.path == "/stream":
                return self._stream(url.query, head)
            if url.path != "/frame.png":
                return self._deny()
            q = urllib.parse.parse_qs(url.query, max_num_fields=10)
            want_regions = (q.get("r") or ["0"])[0]   # r=1: the Kindle can paint pieces at an offset (changed-region answers)
            if want_regions not in ("0", "1"):
                return self._deny()
            touched = (q.get("u") or ["0"])[0]   # u=1: the Kindle was touched while resting (someone is looking at it)
            if touched not in ("0", "1"):
                return self._deny()
            if touched == "1" and callable(getattr(provider, "kindle_touched", None)):
                provider.kindle_touched()
            cycled = (q.get("c") or ["0"])[0]   # c=1: the Kindle changed the view by itself (timed carousel, Auto after a pause): no touch
            if cycled not in ("0", "1"):
                return self._deny()
            tap = None
            if "tx" in q or "ty" in q:   # a tap on the bus map: both coordinates, 0..1000, digits only
                tx, ty = (q.get("tx") or [""])[0], (q.get("ty") or [""])[0]
                if not (re.fullmatch(r"\d{1,4}", tx) and re.fullmatch(r"\d{1,4}", ty) and int(tx) <= 1000 and int(ty) <= 1000):
                    return self._deny()
                tap = (int(tx), int(ty))
            gesture = None
            if "g" in q:   # the screen mirror: a pinch p<ratio %>_<x>_<y> or a drag m<dx>_<dy> (per-mille of the screen)
                g = (q.get("g") or [""])[0]
                mp = re.fullmatch(r"p(\d{1,3})_(\d{1,4})_(\d{1,4})", g)
                mm = re.fullmatch(r"m(-?\d{1,4})_(-?\d{1,4})", g)
                if mp and 10 <= int(mp[1]) <= 999 and int(mp[2]) <= 1000 and int(mp[3]) <= 1000:
                    gesture = ("p", int(mp[1]), int(mp[2]), int(mp[3]))
                elif mm and abs(int(mm[1])) <= 1000 and abs(int(mm[2])) <= 1000:
                    gesture = ("m", int(mm[1]), int(mm[2]))
                else:
                    return self._deny()
            mode = (q.get("mode") or [provider.modes[0]])[0]
            orient = (q.get("o") or ["landscape"])[0]
            flip = (q.get("f") or ["0"])[0]   # 1 = the picture turned 180 degrees
            if mode not in provider.modes or orient not in ("landscape", "portrait") or flip not in ("0", "1"):
                return self._deny()
            if "w" in q or "s" in q:   # the change watch: hold the request until the Claude-driven code `s` changes (204) or `w` seconds pass (304)
                inline = (q.get("i") or ["0"])[0]
                if inline not in ("0", "1"):
                    return self._deny()
                if inline == "0":
                    return self._watch(mode, (q.get("w") or [""])[0], (q.get("s") or [""])[0], head)
                # i=1: on a change, answer with the picture itself (one connection per update instead of two); quiet -> 304
                t0 = time.monotonic()
                changed = self._wait_change(mode, (q.get("w") or [""])[0], (q.get("s") or [""])[0])
                if changed is None:
                    return self._deny()
                if not changed:
                    try:
                        self.send_response(304)
                        self.send_header("Content-Length", "0")
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.flush()
                    except OSError as e:
                        self._held_lost(t0, e)
                    return
            fk = {"flip": True} if flip == "1" else {}
            if tap is not None and hasattr(provider, "bus_tap"):
                fk["tap"] = tap
            if gesture is not None and hasattr(provider, "screen"):
                fk["gesture"] = gesture
            if cycled == "1" and hasattr(provider, "frame_response"):
                fk["cycled"] = True
            ua = re.fullmatch(r"inkdock/([0-9a-z.-]{1,24})", self.headers.get("User-Agent", ""))   # the Kindle script's own version, nothing else is kept
            if hasattr(provider, "note_client"):
                provider.note_client(ua.group(1) if ua else "")
            if seen.get(ip) != (orient, flip):   # logged only when the Kindle changes orientation or flip, never per frame
                seen[ip] = (orient, flip)
                log(f"{ip} now asks for {orient}, flip={flip}")
            try:
                if hasattr(provider, "frame_response"):
                    png, refresh, effective_mode = provider.frame_response(mode, orient == "landscape", **fk)
                else:
                    png, refresh = provider.frame(mode, orient == "landscape", **fk)
                    effective_mode = mode
                spot = provider.hotspot(effective_mode, orient == "landscape") if hasattr(provider, "hotspot") else None
                tap_result = getattr(getattr(provider, "tap_result", None), "value", None) if tap is not None else None
                carousel_fn = getattr(provider, "carousel", None)
                carousel = ",".join(carousel_fn()) if callable(carousel_fn) else ""
                if not re.fullmatch(r"[a-z,]{0,120}", carousel):
                    carousel = ""
                calendar_check = getattr(provider, "calendar_available", None)
                calendar_available = calendar_check() if callable(calendar_check) else None
                interactive = bool(getattr(provider, "interactive", lambda: False)())
                update_pending = bool(getattr(provider, "client_update_pending", lambda: False)())
                update_item = getattr(provider, "client_update", lambda: None)() if update_pending else None
                update_digest = update_item[1] if update_item and isinstance(update_item[0], bytes) else ""
                if not re.fullmatch(r"[0-9a-f]{64}", update_digest):
                    update_digest = ""
                if not re.fullmatch(r"[a-z0-9_-]{1,24}", effective_mode):
                    raise ValueError("invalid effective mode")
                host_kind = getattr(provider, "host", "")
                host_kind = host_kind if host_kind in ("pc", "mac") else ""
                comps = provider.computers() if callable(getattr(provider, "computers", None)) else None   # {"pc": bool, "mac": bool}
                computers = " ".join(f"{k}={int(bool(comps.get(k)))}" for k in ("pc", "mac")) if comps else ""
                off_fn = getattr(provider, "utc_offset", None)   # local time of day for the Kindle's night dimming
                utc_off = off_fn() if callable(off_fn) else None
                if not isinstance(utc_off, int) or isinstance(utc_off, bool) or abs(utc_off) > 64800:
                    utc_off = None
                rest = getattr(provider, "rest_shown", "")   # nobody at the computers: the Kindle dims and slows down
                rest = rest if rest in ("away", "sleep") else ""
                watch_fn = getattr(provider, "watch_sig", None)
                watch = watch_fn(mode) if callable(watch_fn) else ""
                if not re.fullmatch(r"[a-z0-9]{1,16}", watch or ""):
                    watch = ""
            except Exception as e:  # never leak a traceback to the client
                log(f"render failed ({mode}/{orient}): {e}")
                self.send_response(503)
                self.send_header("Retry-After", "30")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            etag = '"' + hashlib.sha256(png).hexdigest()[:32] + '"'
            history.put(etag, png)
            held = self.headers.get("If-None-Match") or ""
            if held == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("X-Refresh-Seconds", str(refresh))
                self.send_header("X-InkDock-Mode", effective_mode)
                if calendar_available is not None:
                    self.send_header("X-InkDock-Calendar-Available", "1" if calendar_available else "0")
                if spot:
                    self.send_header("X-InkDock-Hotspot", spot)
                if tap_result:
                    self.send_header("X-InkDock-Tap-Result", tap_result)
                if carousel:
                    self.send_header("X-InkDock-Carousel", carousel)
                if interactive:
                    self.send_header("X-InkDock-Interactive", "1")
                if update_digest:
                    self.send_header("X-InkDock-Client-Update", update_digest)
                if watch:
                    self.send_header("X-InkDock-Watch", watch)
                if host_kind:
                    self.send_header("X-InkDock-Host", host_kind)
                if computers:
                    self.send_header("X-InkDock-Computers", computers)   # which computers the Kindle can switch to (Control Center)
                if utc_off is not None:
                    self.send_header("X-InkDock-Utc-Offset", str(utc_off))
                if rest:
                    self.send_header("X-InkDock-Rest", rest)
                self.end_headers()
                return
            body, ctype, region_hdr = png, "image/png", None
            if want_regions == "1" and held and not head:   # only what changed since the picture the Kindle holds, when that is smaller
                old = history.get(held)
                built = regions.build(old, png) if old is not None else None
                if built is not None:
                    body, region_hdr = built
                    ctype = "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", etag)   # always the WHOLE new picture's: after painting the pieces the Kindle holds exactly that
            if region_hdr:
                self.send_header("X-InkDock-Regions", region_hdr)
            self.send_header("X-Refresh-Seconds", str(refresh))
            self.send_header("X-InkDock-Mode", effective_mode)
            t = time.time()   # the Kindle sets its own clock from this when it has drifted (airplane mode: no network time)
            self.send_header("X-InkDock-Time", str(int(t)))
            self.send_header("X-InkDock-Time-Text", time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t)))
            if calendar_available is not None:
                self.send_header("X-InkDock-Calendar-Available", "1" if calendar_available else "0")
            if spot:
                self.send_header("X-InkDock-Hotspot", spot)
            if tap_result:
                self.send_header("X-InkDock-Tap-Result", tap_result)
            if carousel:
                self.send_header("X-InkDock-Carousel", carousel)
            if interactive:
                self.send_header("X-InkDock-Interactive", "1")
            if update_digest:
                self.send_header("X-InkDock-Client-Update", update_digest)
            if watch:
                self.send_header("X-InkDock-Watch", watch)
            if host_kind:
                self.send_header("X-InkDock-Host", host_kind)   # pc | mac: on the Mac the two-finger hold hops to the PC over Tailscale
            if computers:
                self.send_header("X-InkDock-Computers", computers)
            if utc_off is not None:
                self.send_header("X-InkDock-Utc-Offset", str(utc_off))
            if rest:
                self.send_header("X-InkDock-Rest", rest)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def _watch(self, mode: str, wait: str, sig: str, head: bool):
            """Answer 204 as soon as provider.watch_sig(mode) differs from `sig`, else 304 after `wait` seconds. No picture is
            rendered here: on 204 the Kindle fetches the frame the normal way. Same authentication as /frame.png (checked above)."""
            t0 = time.monotonic()
            changed = self._wait_change(mode, wait, sig)
            if changed is None:
                return self._deny()
            try:
                self.send_response(204 if changed else 304)
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.flush()
            except OSError as e:   # (ssl errors are OSErrors too)
                self._held_lost(t0, e)

        def _held_lost(self, t0: float, e: BaseException) -> None:
            """A held request whose connection was gone when the answer was ready: something on the way (a relay, a proxy) closed
            it while it waited. Logged so the Kindle's "Empty reply" (curl rc=52) can be matched with this side."""
            self.close_connection = True
            log(f"watch: the held request from {self.client_address[0]} was gone after {time.monotonic() - t0:.0f} s ({type(e).__name__})")

        def _stream(self, query: str, head: bool):
            """The screen mirror as one held response of changed rectangles (inkdock/stream.py). Same token as every request."""
            q = urllib.parse.parse_qs(query, max_num_fields=4)
            orient = (q.get("o") or ["landscape"])[0]
            flip = (q.get("f") or ["0"])[0]
            z = (q.get("z") or ["1"])[0]
            ok = getattr(provider, "stream_ok", lambda: False)
            if head or orient not in ("landscape", "portrait") or flip not in ("0", "1") or z not in ("0", "1") or not ok():
                return self._deny()   # (an older Kindle script never asks; a host with [screen] stream = false says no)
            base = history.get(self.headers.get("If-None-Match") or "")   # what the Kindle shows now: only changes are sent
            st = stream.MirrorStream(provider, orient == "landscape", flip == "1", base, compress=z == "1", remember=history.put)
            ip = self.client_address[0]
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            t0 = time.monotonic()
            try:
                self.wfile.write(st.begin())
                self.wfile.flush()
                while not st.done:
                    data = st.step()
                    if data:
                        self.wfile.write(data)
                        self.wfile.flush()
                    time.sleep(0.1)
                why = st.reason
            except OSError as e:
                why = f"the Kindle went away: {type(e).__name__}"
            except Exception as e:   # never a traceback to the client; the Kindle falls back to ordinary fetches
                why = f"failed: {type(e).__name__}"
            log(f"stream: {ip} {time.monotonic() - t0:.0f} s, {st.updates} updates, {st.sent // 1024} KB ({why})")

        def _wait_change(self, mode: str, wait: str, sig: str):
            """True as soon as provider.watch_sig(mode) differs from `sig`, False after `wait` seconds, None for a bad request."""
            fn = getattr(provider, "watch_sig", None)
            limit = getattr(provider, "watch_max", 30)
            if not callable(fn) or not re.fullmatch(r"\d{1,2}", wait) or not 1 <= int(wait) <= limit or not re.fullmatch(r"[a-z0-9]{1,16}", sig):
                return None
            end = time.monotonic() + int(wait)
            try:
                while True:
                    if fn(mode) != sig:
                        return True
                    if time.monotonic() >= end:
                        return False
                    time.sleep(0.1 if mode == "screen" else 0.25)   # the mirror: a change goes out within ~0.1 s of being seen
            except Exception as e:
                log(f"watch failed: {type(e).__name__}")
            return False

        def do_GET(self):
            self._handle(False)

        def do_HEAD(self):
            self._handle(True)

        def do_POST(self):
            self._peer_command()

        def _no(self):
            self._deny()

        do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _no

    httpd = _Srv((bind, port), H)
    if cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key or None)
        # The handshake runs in the handler thread (H.setup), not in accept(): a peer that connects and then goes silent
        # (a cable pulled mid-handshake) used to freeze the single acceptor thread, and with it shutdown().
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
    scheme = "https" if cert else "http"
    log(f"serving {scheme}://{bind}:{port}/frame.png?mode=... (token required)")
    return httpd
