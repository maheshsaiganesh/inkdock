"""One careful way to download something small over HTTPS (second review, R25).

The plain `urllib.request.urlopen` follows redirects to any scheme or address, reads without a size limit, and its timeout applies to each
read, so a server that sends one byte at a time can hold a fetch forever. `fetch` refuses anything but https (also across redirects, and
redirects to loopback / private / link-local addresses), caps the body, and gives the whole download a deadline.
Not used for the local LibreHardwareMonitor poll (plain http to 127.0.0.1 by design).
"""
from __future__ import annotations

import ipaddress
import time
import urllib.error
import urllib.parse
import urllib.request

CHUNK = 64 * 1024


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            _check(urllib.parse.urljoin(req.full_url, newurl))
        except ValueError as e:
            raise urllib.error.URLError(f"redirect refused: {e}") from None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check(url: str) -> None:
    """Raise ValueError unless `url` is an https URL to a name or a public address."""
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" or not p.hostname:
        raise ValueError("only https:// addresses are allowed")
    try:
        ip = ipaddress.ip_address(p.hostname)
    except ValueError:
        return    # a name: resolved by the OS as usual
    if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
        raise ValueError("local addresses are not allowed")


def fetch(url: str, max_bytes: int, timeout: float, deadline: float | None = None, headers: dict | None = None,
          content_type: str | None = None) -> bytes:
    """The body of `url`. Raises ValueError (not https, too large, wrong content type), TimeoutError (deadline) or the usual URLError/OSError.
    `deadline` is the total seconds allowed for the whole download (default: twice `timeout`)."""
    _check(url)
    end = time.monotonic() + (2 * timeout if deadline is None else deadline)
    opener = urllib.request.build_opener(_HttpsOnly)
    req = urllib.request.Request(url, headers=headers or {})
    with opener.open(req, timeout=timeout) as r:
        if content_type and not r.headers.get("Content-Type", "").startswith(content_type):
            raise ValueError("unexpected content type")
        out = bytearray()
        read = getattr(r, "read1", None) or r.read   # read1: one socket read at most, so the deadline is checked often
        while True:
            chunk = read(min(CHUNK, max_bytes + 1 - len(out)))
            if not chunk:
                return bytes(out)
            out += chunk
            if len(out) > max_bytes:
                raise ValueError("response too large")
            if time.monotonic() > end:
                raise TimeoutError("download took too long")
