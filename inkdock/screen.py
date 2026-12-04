"""Screen mirror: this computer's main display as a Kindle view (`screen`).

Not part of the carousel and never chosen by Auto: on the Kindle, two fingers held for 3 s open it and close it again (a tap on
the left or right edge also leaves). A tap in the middle zooms in around the finger (another one zooms back out); a pinch zooms
1x..4x around the fingers and a one-finger drag moves the zoomed area. Windows only by default ([screen] enabled); the PC pays
for it only while the Kindle is on this view, over the cable or over Tailscale alike.

Cost is paid only while the Kindle is on this view: a grab of a 4K display is ~65 ms (Pillow's ImageGrab: GDI on Windows,
`screencapture` on macOS, which needs the Screen Recording permission). While zoomed only the visible part is grabbed (1/16 of the
display at 4x). The change watch (long poll) and the live stream (inkdock/stream.py) ask `sig()` every 0.1 s; a grab is reused
for an adaptive interval (about six times what the last grab took, at least 0.25 s, at most `poll`: ~0.4 s and a sixth of one
core for a 4K display, less while zoomed); its thumbnail is computed once per grab. The code changes at most every `min_interval`
seconds, and only when more than `noise` thumbnail pixels changed, so a blinking text cursor does not keep the e-ink repainting.
All of this runs only while a Kindle has the mirror open.

Privacy: a capture lives in memory only (the frame cache and the server's short ETag history). Nothing is written to disk or logged.
"""
from __future__ import annotations

import sys
import threading
import time

from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat

THUMB = 8          # the change signature compares the display reduced this many times (4K -> 480x270)
MAX_ZOOM = 4.0     # a pinch zooms up to this
MIN_POLL = 0.25    # seconds: the shortest a grab is reused (adaptive, see grab())
GRAB_SHARE = 6     # a grab is reused for this many times what it took (a sixth of a core at most)
CAPTION_H = 44     # px of the full view's caption line (only when there is room under the picture)


def settings(cfg: dict) -> dict:
    s = cfg.get("screen", {}) if isinstance(cfg.get("screen", {}), dict) else {}

    def num(key, default, lo, hi):
        try:
            v = float(s.get(key, default))
        except (TypeError, ValueError):
            return default
        return min(hi, max(lo, v))
    inv = s.get("invert", "auto")
    inv = inv if inv in (True, False) else ("auto" if str(inv).lower() not in ("true", "false") else str(inv).lower() == "true")
    return {"enabled": bool(s.get("enabled", sys.platform == "win32")), "invert": inv, "zoom": num("zoom", 2.0, 1.25, 4.0),
            "poll": num("poll", 0.4, MIN_POLL, 10.0), "min_interval": num("min_interval", 0.3, 0.2, 60.0),
            "stream": bool(s.get("stream", True)), "settle": num("settle", 0.6, 0.2, 5.0),
            "noise": int(num("noise", 6, 0, 10000)), "sharpen": bool(s.get("sharpen", True)),
            "contrast": bool(s.get("contrast", True)), "color": num("color", 1.0, 0.0, 2.0),
            "dither": bool(s.get("dither", True))}


# ---- colour -> 16 greys ------------------------------------------------------------------------------------------------
# Grey is CIELAB lightness (L*: perceptual, so equal steps look equal), not Rec.601 luma. Colour then only ever ADDS ink, by a
# different amount per hue, so colours that are equally light on the monitor still come out as different greys and coloured
# text never gets fainter than it was: red/magenta darken most, then green, then blue; yellow (already light) not at all.
# Per Lab unit of each half-axis (a+ red, a- green, b+ yellow, b- blue), times [screen] color (0 = plain lightness).
HUE_INK = {"a+": 0.9, "a-": 0.6, "b+": 0.0, "b-": 0.5}
GAMMA = 1.25        # mid-tone darkening so thin text keeps its weight on e-ink (was 1.35 before dithering kept photos' tones)
_BAYER4 = (0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5)
_LAB: list = []     # the sRGB -> Lab transform, built once ([None] if ImageCms is missing: plain luma then)
_PATTERN: dict = {}


def _lab(rgb: Image.Image) -> tuple[Image.Image, Image.Image, Image.Image] | None:
    """L*, a*, b* planes (L 0..255 = L* 0..100; a and b offset by 128), or None without LittleCMS."""
    if not _LAB:
        try:
            from PIL import ImageCms
            _LAB.append(ImageCms.buildTransform(ImageCms.createProfile("sRGB"), ImageCms.createProfile("LAB"), "RGB", "LAB"))
        except Exception:
            _LAB.append(None)
    if _LAB[0] is None:
        return None
    from PIL import ImageCms
    return ImageCms.applyTransform(rgb, _LAB[0]).split()


def colour_ink(a: Image.Image, b: Image.Image, strength: float) -> Image.Image:
    """How much darker each pixel gets for its colour (0 for greys)."""
    def half(ch, w, positive):
        w *= strength
        return ch.point([min(255, int(max(0, (v - 128) if positive else (128 - v)) * w)) for v in range(256)])
    return ImageChops.add(ImageChops.add(half(a, HUE_INK["a+"], True), half(a, HUE_INK["a-"], False)),
                          ImageChops.add(half(b, HUE_INK["b+"], True), half(b, HUE_INK["b-"], False)))


def paper_levels(pic: Image.Image) -> Image.Image:
    """Stretch the greys: the darkest 0.1 % become black; the page's background (the most common light grey, when it covers at
    least 15 % of the picture) becomes paper white, so a grey or inverted-dark-theme page is clean white instead of a dithered
    tint; without such a background the brightest 1 % become white."""
    h = pic.histogram()
    n = sum(h)
    lo = acc = 0
    for v in range(256):
        acc += h[v]
        if acc > n * 0.001:
            lo = v
            break
    mode = max(range(256), key=h.__getitem__)
    if mode >= 160 and h[mode] > n * 0.15:
        hi = mode
        lo = min(lo, hi - 64)   # an (almost) empty page is still made white
    else:
        acc, hi = 0, 255
        for v in range(255, -1, -1):
            acc += h[v]
            if acc > n * 0.01:
                hi = v
                break
        hi = max(hi, lo + 64)
    if hi > 255:
        return pic
    return pic.point([0 if v <= lo else 255 if v >= hi else int((v - lo) * 255 / (hi - lo) + 0.5) for v in range(256)])


def ordered_dither(pic: Image.Image) -> Image.Image:
    """A 4x4 Bayer offset of -8..+8 grey levels, so canvas.finish()'s rounding to 16 greys dithers instead of banding.
    Pixels already on one of the 16 greys (text, white paper, black) are untouched, and unlike error diffusion the pattern is
    fixed in place, so an unchanged part of the display stays bit-identical (changed-region frames, no e-ink shimmer)."""
    pat = _PATTERN.get(pic.size)
    if pat is None:
        tile = Image.new("L", (4, 4))
        tile.putdata([int((v + 0.5) * 17 / 16) for v in _BAYER4])
        row = Image.new("L", (pic.size[0], 4))
        for x in range(0, pic.size[0], 4):
            row.paste(tile, (x, 0))
        pat = Image.new("L", pic.size)
        for y in range(0, pic.size[1], 4):
            pat.paste(row, (0, y))
        if len(_PATTERN) > 8:
            _PATTERN.clear()
        _PATTERN[pic.size] = pat
    return ImageChops.add(pic, pat, 1.0, -8)


def to_eink(rgb: Image.Image, invert: bool, o: dict) -> Image.Image:
    """A (resized) capture as greys for the 16-grey panel: lightness, inverted for a dark theme, colour as extra ink,
    levels + mid-tone curve, sharpening, ordered dither."""
    rgb = rgb.convert("RGB") if rgb.mode != "RGB" else rgb
    planes = _lab(rgb)
    light = planes[0] if planes else rgb.convert("L")
    pic = ImageOps.invert(light) if invert else light
    if planes and o.get("color", 1.0) > 0:
        pic = ImageChops.subtract(pic, colour_ink(planes[1], planes[2], o["color"]))   # in paper space: colour is darker ink either way
    if o.get("contrast", True):
        pic = paper_levels(pic)
        pic = pic.point([int(255 * (v / 255) ** GAMMA + 0.5) for v in range(256)])
    if o.get("sharpen", True):
        pic = pic.filter(ImageFilter.UnsharpMask(radius=1.2, percent=90, threshold=2))
    if o.get("dither", True):
        pic = ordered_dither(pic)
    return pic


def _grab(bbox: tuple[int, int, int, int] | None = None) -> Image.Image | None:
    """The primary display at its native resolution (or the `bbox` part of it), or None (locked workstation, no display, no permission)."""
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=bbox) if bbox else ImageGrab.grab()
    except Exception:
        return None
    if img is None or img.size[0] < 16 or img.size[1] < 16:
        return None
    return img


class Screen:
    def __init__(self, cfg: dict, grab=_grab) -> None:
        self.cfg = cfg
        self._grab_fn = grab
        self._lock = threading.Lock()
        self._raw: tuple[float, tuple | None, Image.Image | None, Image.Image | None] | None = None   # (time, bbox, image, its thumbnail)
        self._thumb: Image.Image | None = None     # what the current signature was taken from
        self._grab_s = 0.05                         # how long the last grab took (adaptive reuse interval)
        self.size: tuple[int, int] | None = None    # the whole display, from the last whole grab
        self.canvas: tuple[int, int] = (1448, 1072) # the last canvas rendered (what the visible part is computed for)
        self.factor = 1.0                           # zoom factor while zoomed (1.25..MAX_ZOOM)
        self._sig_n = 0                             # bumped when the display changed enough
        self._sig_at = 0.0
        self.zoom: tuple[float, float] | None = None   # centre of the zoomed area, as fractions of the display; None = whole display
        self.error = ""
        self._dark = False                          # auto invert: the whole display is dark (decided with hysteresis)

    @property
    def opts(self) -> dict:
        return settings(self.cfg)

    def reuse_for(self) -> float:
        """Seconds a grab is reused: GRAB_SHARE x what grabbing costs here, within MIN_POLL..[screen] poll."""
        return min(self.opts["poll"], max(MIN_POLL, GRAB_SHARE * self._grab_s))

    def _bbox(self) -> tuple[int, int, int, int] | None:
        """While zoomed: the visible part of the display (display px), so only that is grabbed. None = the whole display."""
        if self.zoom is None or self.size is None:
            return None
        return self.layout(self.size, self.canvas)[0]

    def _grab_part(self, bbox: tuple[int, int, int, int]) -> Image.Image | None:
        try:
            return self._grab_fn(bbox)
        except TypeError:   # a capture function without a bbox (mock, tests): grab it all and crop
            full = self._grab_fn()
            return full.crop(bbox) if full is not None else None

    def grab(self, max_age: float | None = None) -> Image.Image | None:
        """The latest capture (the visible part while zoomed), reused for `max_age` seconds (adaptive by default)."""
        age = self.reuse_for() if max_age is None else max_age
        bbox = self._bbox()
        with self._lock:
            now = time.monotonic()
            if self._raw is not None and self._raw[1] == bbox and now - self._raw[0] < age:
                return self._raw[2]
            t0 = time.monotonic()
            img = self._grab_part(bbox) if bbox else self._grab_fn()
            self._grab_s = 0.7 * self._grab_s + 0.3 * (time.monotonic() - t0)
            self.error = "" if img is not None else "The display could not be captured (locked, asleep or switched off?)"
            if img is not None and bbox is None:
                self.size = img.size
            thumb = None if img is None else (img.reduce(THUMB).convert("L") if min(img.size) >= THUMB * 8 else img.convert("L"))
            self._raw = (now, bbox, img, thumb)   # the thumbnail once per grab, not on every 0.25 s look
            return img

    def sig(self) -> str:
        """A short code that changes when the display changed visibly (rate-limited): the Kindle's change watch waits on it."""
        o = self.opts
        self.grab()
        with self._lock:
            thumb = self._raw[3] if self._raw else None
            if thumb is not None and thumb is self._thumb:
                return self._code()   # the same grab as last time: nothing to compare
            now = time.monotonic()
            if (thumb is None) != (self._thumb is None):
                changed = True
            elif thumb is None:
                changed = False
            elif thumb.size != self._thumb.size:
                changed = True
            else:
                diff = ImageChops.difference(thumb, self._thumb).point(lambda v: 255 if v > 24 else 0)
                changed = diff.histogram()[255] > o["noise"]
            if changed and now - self._sig_at >= o["min_interval"]:
                self._thumb, self._sig_n, self._sig_at = thumb, self._sig_n + 1, now
            return self._code()

    def state_key(self) -> str:
        """What the picture depends on besides the display's content: the zoom (centre and factor)."""
        z = self.zoom
        return "f" if z is None else f"{int(z[0] * 1000)}x{int(z[1] * 1000)}z{int(self.factor * 100)}"

    def _code(self) -> str:
        return f"{self._sig_n % 46656:x}{self.state_key()}"

    def render_key(self) -> str:
        """The frame cache key: the change counter (moves only when the display changed visibly) and the zoom."""
        return f"{self._sig_n}|{self.state_key()}"

    # -- geometry: which part of the display goes where on the canvas ----------------------------------------------
    def layout(self, src: tuple[int, int], canvas: tuple[int, int]) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
        """(crop box in display px, destination box on the canvas) for the current zoom."""
        sw, sh = src
        cw, ch = canvas
        fit = min(cw / sw, ch / sh)
        if self.zoom is None:
            dw, dh = int(sw * fit), int(sh * fit)
            if dh + CAPTION_H <= ch:
                y0 = (ch - CAPTION_H - dh) // 2
            else:
                y0 = (ch - dh) // 2
            x0 = (cw - dw) // 2
            return (0, 0, sw, sh), (x0, y0, x0 + dw, y0 + dh)
        scale = fit * self.factor
        vw, vh = min(sw, cw / scale), min(sh, ch / scale)   # display area shown, in display px
        cx, cy = self.zoom[0] * sw, self.zoom[1] * sh
        x0 = min(max(0.0, cx - vw / 2), sw - vw)
        y0 = min(max(0.0, cy - vh / 2), sh - vh)
        crop = (int(x0), int(y0), int(x0 + vw), int(y0 + vh))
        dw, dh = int((crop[2] - crop[0]) * scale), int((crop[3] - crop[1]) * scale)
        dx, dy = (cw - dw) // 2, (ch - dh) // 2
        return crop, (dx, dy, dx + dw, dy + dh)

    def tap(self, canvas: tuple[int, int], tx: int, ty: int) -> str:
        """A tap at (tx, ty) per-mille of the canvas inside the zoom zone: zoom in around it, or back out. Always 'hit'."""
        if self.zoom is not None:
            self.zoom = None
            return "hit"
        self.canvas = canvas
        if self.size is None and self.grab() is None:
            return "miss"
        p = self._display_point(canvas, tx, ty)
        self.factor = self.opts["zoom"]
        self.zoom = self._clamp(p[0] / self.size[0], p[1] / self.size[1])
        return "hit"

    def _display_point(self, canvas: tuple[int, int], tx: int, ty: int) -> tuple[float, float]:
        """The display pixel under (tx, ty) per-mille of the canvas, for the current zoom."""
        crop, dest = self.layout(self.size, canvas)
        px, py = tx * canvas[0] / 1000, ty * canvas[1] / 1000
        fx = min(1.0, max(0.0, (px - dest[0]) / max(1, dest[2] - dest[0])))
        fy = min(1.0, max(0.0, (py - dest[1]) / max(1, dest[3] - dest[1])))
        return crop[0] + fx * (crop[2] - crop[0]), crop[1] + fy * (crop[3] - crop[1])

    def _clamp(self, fx: float, fy: float) -> tuple[float, float]:
        """A zoom centre (fractions of the display) kept where the visible area stays on the display, so a drag past the edge
        does not have to be undone before the opposite drag moves anything."""
        sw, sh = self.size
        cw, ch = self.canvas
        scale = min(cw / sw, ch / sh) * self.factor
        hw, hh = min(0.5, cw / scale / sw / 2), min(0.5, ch / scale / sh / 2)
        return min(1 - hw, max(hw, fx)), min(1 - hh, max(hh, fy))

    def gesture(self, canvas: tuple[int, int], g: tuple) -> str:
        """('p', ratio %, x, y): a pinch, distance ratio between the fingers, centred at (x, y) per-mille: zoom 1..MAX_ZOOM keeping
        the display point under the fingers in place. ('m', dx, dy): a one-finger drag by (dx, dy) per-mille: the picture follows."""
        self.canvas = canvas
        if self.size is None and self.grab() is None:
            return "miss"
        sw, sh = self.size
        if g[0] == "p":
            ratio, x, y = g[1] / 100, g[2], g[3]
            anchor = self._display_point(canvas, x, y)
            new = min(MAX_ZOOM, max(1.0, self.factor * ratio if self.zoom is not None else ratio))
            if new < 1.15:
                self.zoom, self.factor = None, 1.0
                return "hit"
            self.factor = round(new, 2)
            scale = min(canvas[0] / sw, canvas[1] / sh) * self.factor
            # keep `anchor` under the fingers: the visible area's centre sits at the canvas centre
            cx = anchor[0] + (canvas[0] / 2 - x * canvas[0] / 1000) / scale
            cy = anchor[1] + (canvas[1] / 2 - y * canvas[1] / 1000) / scale
            self.zoom = self._clamp(cx / sw, cy / sh)
            return "hit"
        if g[0] == "m":
            if self.zoom is None:
                return "miss"   # nothing to move on the whole display
            scale = min(canvas[0] / sw, canvas[1] / sh) * self.factor
            cx = self.zoom[0] * sw - g[1] * canvas[0] / 1000 / scale
            cy = self.zoom[1] * sh - g[2] * canvas[1] / 1000 / scale
            self.zoom = self._clamp(cx / sw, cy / sh)
            return "hit"
        return "miss"

    def is_dark(self, raw: Image.Image) -> bool:
        """Auto invert, judged on the WHOLE display (zooming never flips it), with hysteresis so it does not flicker."""
        small = raw.reduce(THUMB) if min(raw.size) >= THUMB * 8 else raw
        mean = ImageStat.Stat(small.convert("L")).mean[0]
        if mean < 95:
            self._dark = True
        elif mean > 125:
            self._dark = False
        return self._dark

    def render(self, canvas: tuple[int, int], caption: str = "") -> Image.Image:
        """The display prepared for 16-gray e-ink on a canvas of `canvas` px (white letterbox)."""
        from .canvas import DARK, WHITE, font, new_canvas
        o = self.opts
        img, d = new_canvas(*canvas)
        self.canvas = canvas
        raw = self.grab()
        if not o["enabled"] or raw is None:
            W, H = canvas
            if not o["enabled"] and sys.platform == "darwin":
                title, sub = "The mirror shows the PC", "This Kindle is on the Mac: the two-finger hold reaches the PC over Tailscale"
            elif not o["enabled"]:
                title, sub = "Screen mirror is off", "Set [screen] enabled = true in config.toml"
            else:
                title, sub = "No picture from the display", self.error
            d.text((W // 2, H // 2 - 40), title, font=font(64, "medium"), fill=0, anchor="mm")
            d.text((W // 2, H // 2 + 40), sub, font=font(32, "regular"), fill=DARK, anchor="mm")
            d.text((W // 2, H - 60), "Hold two fingers for 3 seconds to go back", font=font(28, "regular"), fill=DARK, anchor="mm")
            return img
        whole = self._raw is not None and self._raw[1] is None
        crop, dest = self.layout(self.size or raw.size, canvas)
        size = (dest[2] - dest[0], dest[3] - dest[1])
        if not whole:   # a grab of just the visible part: crop is relative to it
            crop = (0, 0, raw.size[0], raw.size[1])
        pic = raw.convert("RGB") if raw.mode != "RGB" else raw   # colour is kept until to_eink() turns it into grey + ink
        pic = pic.resize(size, Image.LANCZOS, box=crop, reducing_gap=2.0)
        invert = o["invert"]
        if invert == "auto":   # a dark theme reads better (and ghosts less) as dark-on-white on e-ink
            invert = self.is_dark(raw) if whole else self._dark   # judged on the whole display only (zooming never flips it)
        img.paste(to_eink(pic, bool(invert), o), dest[:2])
        if caption and self.zoom is None and canvas[1] - dest[3] >= CAPTION_H:
            d.text((canvas[0] // 2, canvas[1] - CAPTION_H // 2 - 6), caption, font=font(26, "regular"), fill=DARK, anchor="mm")
        if self.zoom is not None and self.size:   # a badge and a small map, so a zoomed picture is not mistaken for the whole display
            W = canvas[0]
            d.rounded_rectangle((W - 132, 12, W - 12, 56), radius=12, fill=WHITE, outline=0, width=2)
            d.text((W - 72, 34), f"{self.factor:.1f}x".replace(".0x", "x"), font=font(26, "medium"), fill=0, anchor="mm")
            sw, sh = self.size
            mw = 120; mh = max(24, int(mw * sh / sw))
            m0 = (W - 132, 64)
            d.rectangle((m0[0], m0[1], m0[0] + mw, m0[1] + mh), fill=WHITE, outline=0, width=2)
            vis = self.layout(self.size, canvas)[0]
            d.rectangle((m0[0] + int(vis[0] * mw / sw), m0[1] + int(vis[1] * mh / sh),
                         m0[0] + max(int(vis[2] * mw / sw), int(vis[0] * mw / sw) + 3), m0[1] + max(int(vis[3] * mh / sh), int(vis[1] * mh / sh) + 3)),
                        fill=DARK)
        return img


def zone(landscape: bool) -> tuple[int, int, int, int]:
    """Per-mille of the screen where a tap zooms (the middle); the outer fifths keep their usual job (here: go back)."""
    return (200, 0, 800, 1000)


def view(ctx) -> Image.Image:
    """The `screen` view's renderer (hub.VIEWS)."""
    caption = f"Screen mirror  ·  {ctx.now.strftime('%H:%M' if ctx.h24 else '%I:%M %p').lstrip('0')}  ·  pinch or tap to zoom, drag to move  ·  two fingers 3 s to go back"
    return ctx.screen.render(ctx.size, caption)


def mock_grab() -> Image.Image:
    """A synthetic dark-theme editor at 4K (render screen --mock): no real display is read."""
    from PIL import ImageDraw
    from .canvas import font
    img = Image.new("RGB", (3840, 2160), (30, 30, 30))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, 3840, 60), fill=(50, 50, 50))
    d.rectangle((0, 60, 520, 2100), fill=(37, 37, 38))
    d.rectangle((0, 2100, 3840, 2160), fill=(0, 122, 204))
    f, small = font(30), font(26)
    for i, name in enumerate(["inkdock", "  hub.py", "  screen.py", "  server.py", "kindle", "  inkdock.sh", "tests", "  test_host.py"]):
        d.text((24, 100 + i * 48), name, font=small, fill=(204, 204, 204))
    code = ["def render(self, canvas):", "    raw = self.grab()", "    if raw is None:", "        return placeholder()",
            "    crop, dest = self.layout(raw.size, canvas)", "    pic = raw.convert('L').resize(size)", "    if invert:",
            "        pic = ImageOps.invert(pic)", "    return pic", "", "# Claude: running tests (412 passed)"]
    for i, line in enumerate(code * 3):
        d.text((600, 100 + i * 54), f"{i + 1:>3}   {line}", font=f, fill=(212, 212, 212) if not line.startswith("#") else (106, 153, 85))
    d.rectangle((2700, 100, 3800, 2060), fill=(37, 37, 38))
    d.text((2740, 130), "CLAUDE CODE", font=f, fill=(204, 204, 204))
    for i, line in enumerate(["Edited inkdock/screen.py (+180)", "Ran bash tests/run_all.sh", "  all suites passed", "Waiting for your input"]):
        d.text((2740, 220 + i * 60), line, font=small, fill=(180, 180, 180))
    return img
