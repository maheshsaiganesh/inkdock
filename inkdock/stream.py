"""The screen mirror's live stream: changed rectangles pushed to the Kindle over one held connection.

The ordinary mirror costs the Kindle a new HTTPS connection, a PNG decode and an `eips` process for every update (about 1-3 s
each). With the stream, the Kindle keeps ONE request open (`GET /stream`, same token and pinned certificate as /frame.png) and a
small painter on the Kindle (LuaJIT, embedded in inkdock.sh) writes what arrives straight into the framebuffer and refreshes only
that rectangle:

* while the display is changing, each changed rectangle is sent as 1-bit ordered-dithered black and white, refreshed with the
  fast DU waveform (~260 ms on the panel);
* once it has been still for `[screen] settle` seconds, the rectangles painted fast since the last settle are sent again in the
  full 16 greys, refreshed with a clean non-flashing waveform (GL16);
* after about two screens' worth of changed pixels, one whole-screen flash (GC16) clears the ghosting the fast paints leave.

Wire format (the body of the response; big-endian), one 16-byte header per message:

    b"ID", kind (1 byte), wave (1 byte), x, y, w, h (u16 each), length (u32), then `length` payload bytes

    kind G  geometry: w x h is the whole frame (first message; the Kindle checks it against its framebuffer)
         R  rectangle, payload = w*h grey bytes, row by row        Z  the same, zlib-compressed
         E  payload = the ETag of the picture the screen now shows (after a settle), for the Kindle's next ordinary fetch
         K  keep-alive (every few seconds: a dead connection is noticed on both sides)
         Q  the stream ends, payload = why (`view`: the host shows another view, e.g. a Claude request; `age`: time for a new
            connection; the Kindle then goes back to ordinary fetches, which start the next stream)
    wave 0 none, 1 fast (DU), 2 settle (GL16 or as the Kindle chooses), 3 flash (GC16, whole screen)

Nothing here is logged or written to disk: frames live in memory only, as everywhere else in the mirror.
"""
from __future__ import annotations

import hashlib
import io
import struct
import time
import zlib

from PIL import Image, ImageChops

from . import regions

MAGIC = b"ID"
WAVE_NONE, WAVE_FAST, WAVE_SETTLE, WAVE_FLASH = 0, 1, 2, 3
KEEPALIVE = 2.0       # seconds between keep-alives when nothing else is sent
MAX_AGE = 600.0       # a stream ends after this long; the Kindle opens the next one (bounds any one connection's life)
FLASH_SCREENS = 2.0   # one whole-screen flash after this many screens' worth of changed pixels
MAX_SETTLE_RECTS = 4  # more pending rectangles than this are settled as their bounding box
_BAYER4 = (0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5)
_THRESH: dict = {}


def header(kind: bytes, wave: int, x: int, y: int, w: int, h: int, length: int) -> bytes:
    return MAGIC + kind + bytes([wave]) + struct.pack(">HHHHI", x, y, w, h, length)


def message(kind: bytes, wave: int = 0, box: tuple[int, int, int, int] = (0, 0, 0, 0), payload: bytes = b"") -> bytes:
    return header(kind, wave, *box, len(payload)) + payload


def etag_of(png: bytes) -> str:
    """The same ETag the server gives this picture on /frame.png."""
    return '"' + hashlib.sha256(png).hexdigest()[:32] + '"'


def _threshold(size: tuple[int, int]) -> Image.Image:
    """A 4x4 Bayer threshold pattern (levels 8..248) the size of the frame, anchored at (0, 0) so neighbouring rectangles match."""
    pat = _THRESH.get(size)
    if pat is None:
        tile = Image.new("L", (4, 4))
        tile.putdata([int((v + 0.5) * 16) for v in _BAYER4])
        pat = Image.new("L", size)
        for y in range(0, size[1], 4):
            for x in range(0, size[0], 4):
                pat.paste(tile, (x, y))
        if len(_THRESH) > 4:
            _THRESH.clear()
        _THRESH[size] = pat
    return pat


def one_bit(img: Image.Image) -> Image.Image:
    """Black and white only (what the fast DU waveform can show), mid-greys as an ordered dither; black and white stay as they are."""
    lit = ImageChops.subtract(img, _threshold(img.size))   # > 0 where the grey is lighter than its threshold
    return lit.point(lambda v: 255 if v > 0 else 0)


def _union(rects: list[tuple[int, int, int, int]]) -> tuple[int, int, int, int]:
    x0 = min(r[0] for r in rects); y0 = min(r[1] for r in rects)
    x1 = max(r[0] + r[2] for r in rects); y1 = max(r[1] + r[3] for r in rects)
    return x0, y0, x1 - x0, y1 - y0


class MirrorStream:
    """One Kindle's stream. `begin()` once, then `step()` about every 0.1 s; each returns the bytes to send (may be empty)."""

    def __init__(self, provider, landscape: bool, flip: bool, base_png: bytes | None = None, compress: bool = True,
                 remember=None, clock=time.monotonic) -> None:
        self.p = provider
        self.landscape, self.flip = landscape, flip
        self.compress = compress
        self.remember = remember or (lambda etag, png: None)
        self.clock = clock
        self.base = None
        if base_png:
            try:
                self.base = Image.open(io.BytesIO(base_png)).convert("L")
            except Exception:
                self.base = None
        self.target: Image.Image | None = None   # the newest picture (16 greys)
        self.png = b""
        self.code = None
        self.pending: list[tuple[int, int, int, int]] = []   # painted fast, not settled yet
        self.changed_at = 0.0
        self.flash_px = 0
        self.started = self.last_sent = clock()
        self.updates = 0       # messages that painted something
        self.sent = 0          # bytes
        self.reason = ""
        self.done = False

    # -- what goes on the wire --------------------------------------------------------------------------------------
    def _rect(self, img: Image.Image, box: tuple[int, int, int, int], wave: int) -> bytes:
        x, y, w, h = box
        raw = img.crop((x, y, x + w, y + h)).tobytes()
        if self.compress:
            return message(b"Z", wave, box, zlib.compress(raw, 1))
        return message(b"R", wave, box, raw)

    def _out(self, data: bytes) -> bytes:
        if data:
            self.last_sent = self.clock()
            self.sent += len(data)
        return data

    def _quit(self, why: str) -> bytes:
        self.done, self.reason = True, why
        return self._out(message(b"Q", payload=why.encode()))

    def _render(self) -> bool:
        """The newest mirror picture into self.target; False when the host now shows another view (the stream must end)."""
        png, _refresh, effective = self.p.frame_response("screen", self.landscape, flip=self.flip)
        if effective != "screen":
            return False
        img = Image.open(io.BytesIO(png))
        img.load()
        self.target, self.png = img.convert("L"), png
        self.remember(etag_of(png), png)   # the Kindle's next ordinary fetch can then get a 304 or just the pieces
        return True

    # -- the stream ---------------------------------------------------------------------------------------------------
    def begin(self) -> bytes:
        self.code = self.p.watch_sig("screen")
        if not self._render():
            return self._quit("view")
        W, H = self.target.size
        out = message(b"G", 0, (0, 0, W, H))
        rects = regions.changed_rects(self.base, self.target) if self.base is not None else None
        if rects is None:   # nothing to compare with: the whole picture, cleanly (the Kindle flashed when the mirror opened)
            out += self._rect(self.target, (0, 0, W, H), WAVE_SETTLE) + message(b"E", payload=etag_of(self.png).encode())
            self.updates += 1
        elif rects:
            self.pending = list(rects)
            self.changed_at = self.clock()
            out += b"".join(self._rect(one_bit(self.target), r, WAVE_FAST) for r in rects)
            self.updates += len(rects)
        return self._out(out)

    def step(self) -> bytes:
        if self.done:
            return b""
        now = self.clock()
        if now - self.started >= MAX_AGE:
            return self._quit("age")
        code = self.p.watch_sig("screen")
        if code != self.code:
            self.code = code
            before = self.target
            if not self._render():
                return self._quit("view")
            rects = regions.changed_rects(before, self.target) if before is not None else None
            if rects is None:
                rects = [(0, 0, *self.target.size)]
            if rects:
                self.pending.extend(rects)
                self.changed_at = now
                fast = one_bit(self.target)
                self.updates += len(rects)
                return self._out(b"".join(self._rect(fast, r, WAVE_FAST) for r in rects))
        if self.pending and now - self.changed_at >= self.p.screen.opts.get("settle", 0.6):
            boxes = self.pending if len(self.pending) <= MAX_SETTLE_RECTS else [_union(self.pending)]
            self.pending = []
            self.flash_px += sum(w * h for _, _, w, h in boxes)
            W, H = self.target.size
            if self.flash_px >= FLASH_SCREENS * W * H:   # time to clear the ghosting: the whole screen, flashing
                self.flash_px = 0
                out = self._rect(self.target, (0, 0, W, H), WAVE_FLASH)
            else:
                out = b"".join(self._rect(self.target, b, WAVE_SETTLE) for b in boxes)
            self.updates += 1
            return self._out(out + message(b"E", payload=etag_of(self.png).encode()))
        if now - self.last_sent >= KEEPALIVE:
            touch = getattr(self.p, "touch_request", None)
            if callable(touch):
                touch()   # a stream is a Kindle using this host: the idle exit must not stop the server under it
            return self._out(message(b"K"))
        return b""
