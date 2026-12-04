"""Shared drawing helpers and e-ink output preparation.

Every mode is composed on one design canvas, the Paperwhite 3's panel (landscape 1448x1072 or
portrait 1072x1448, 8-bit grayscale, 16 usable levels). `finish()` rotates landscape frames into
the portrait framebuffer, scales the picture to the panel of the Kindle in use (PANEL, see
inkdock/models.py; a no-op on 1072x1448 models) and quantises to 16 grays, because `eips -g` paints
a PNG at exactly the framebuffer's geometry.

Visual language follows the JSAUX-style faceplate: Poppins (bundled, OFL),
hairline graphs, dotted rounded panels, bracket-cornered value tiles.
"""
from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .log import log   # noqa: F401  (re-exported: older imports use canvas.log)

NATIVE_W, NATIVE_H = 1072, 1448      # the design canvas (portrait)
PANEL = [NATIVE_W, NATIVE_H]          # the Kindle's own panel (portrait); set_panel() from [display] kindle / panel
BLACK, DARK, MID, LIGHT, PALE, WHITE = 0, 68, 136, 204, 238, 255
# Lines that frame and divide (on the panel's 16 greys, 17 apart): two steps darker than MID / LIGHT, which looked washed out on e-ink.
BORDER = 102   # the dotted outline of every widget panel (was MID)
RULE = 170     # grid lines, row separators and title rules (calendar, reminders, assignments, bus, charts) (was LIGHT)

FONT_DIR = Path(__file__).resolve().parent / "fonts"
_WEIGHTS = {"light": "Poppins-Light.ttf", "regular": "Poppins-Regular.ttf",
            "medium": "Poppins-Medium.ttf", "bold": "Poppins-SemiBold.ttf"}


@lru_cache(maxsize=256)
def font(size: int, weight: str = "regular") -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(str(FONT_DIR / _WEIGHTS[weight]), size)
    except OSError:
        return ImageFont.load_default(size)


def tw(d: ImageDraw.ImageDraw, s: str, f) -> int:
    return int(d.textlength(" ".join(s.split()) if ("\n" in s or "\t" in s) else s, font=f))


def fit(d: ImageDraw.ImageDraw, s: str, f, max_w: int) -> str:
    """Truncate with an ellipsis so the text fits max_w pixels."""
    if tw(d, s, f) <= max_w:
        return s
    while s and tw(d, s + "…", f) > max_w:
        s = s[:-1]
    return s.rstrip() + "…"


def new_canvas(w: int, h: int) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("L", (w, h), WHITE)
    return img, ImageDraw.Draw(img)


def finish(img: Image.Image, flip: bool = False) -> bytes:
    """Landscape frames are rotated 90 degrees CCW into the native portrait framebuffer
    (device turned clockwise); `[display] flip = true` rotates the other way.
    `flip` turns the finished picture a further 180 degrees (the menu's Flip 180)."""
    if img.size == (NATIVE_H, NATIVE_W):
        img = img.rotate((FLIP[0] + (180 if flip else 0)) % 360, expand=True)
    elif flip and img.size == (NATIVE_W, NATIVE_H):
        img = img.rotate(180)
    if img.size != (NATIVE_W, NATIVE_H):
        raise ValueError(f"frame is {img.size}, the panel needs {(NATIVE_W, NATIVE_H)}")
    if (PANEL[0], PANEL[1]) != (NATIVE_W, NATIVE_H):
        img = img.convert("L").resize((PANEL[0], PANEL[1]), Image.LANCZOS)
    img = img.convert("L").point(lambda v: min(255, int(round(v / 17.0)) * 17))
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=6)  # optimize=True was 70-98% of render time for ~5-10% size
    return buf.getvalue()


FLIP = [90]  # rotation applied to landscape frames; set via set_landscape_rotation()


def set_panel(w: int, h: int) -> None:
    """The portrait panel size finished frames are scaled to (inkdock/models.py)."""
    PANEL[0], PANEL[1] = int(w), int(h)


def set_landscape_rotation(deg: int) -> None:
    FLIP[0] = 270 if int(deg) == 270 else 90


# ---- primitives -------------------------------------------------------------

def dotted_line(d, p0, p1, fill=BORDER, dash=4, gap=5, width=1) -> None:
    (x0, y0), (x1, y1) = p0, p1
    if y0 == y1:
        x = x0
        while x < x1:
            d.line([x, y0, min(x + dash, x1), y0], fill=fill, width=width)
            x += dash + gap
    else:
        y = y0
        while y < y1:
            d.line([x0, y, x0, min(y + dash, y1)], fill=fill, width=width)
            y += dash + gap


def dotted_rrect(d, box, radius=18, fill=BORDER, dash=4, gap=5) -> None:
    """Dotted rounded rectangle (the faceplate's panel outline)."""
    x0, y0, x1, y1 = box
    r = radius
    dotted_line(d, (x0 + r, y0), (x1 - r, y0), fill, dash, gap)
    dotted_line(d, (x0 + r, y1), (x1 - r, y1), fill, dash, gap)
    dotted_line(d, (x0, y0 + r), (x0, y1 - r), fill, dash, gap)
    dotted_line(d, (x1, y0 + r), (x1, y1 - r), fill, dash, gap)
    for (cx, cy, a) in ((x0 + r, y0 + r, 180), (x1 - r, y0 + r, 270), (x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90)):
        d.arc([cx - r, cy - r, cx + r, cy + r], a, a + 90, fill=fill, width=1)


def brackets(d, box, size=14, fill=BLACK, width=3) -> None:
    """Corner brackets around a value (the faceplate's FPS / session-time tiles)."""
    x0, y0, x1, y1 = box
    for (x, y, sx, sy) in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
        d.line([x, y, x + sx * size, y], fill=fill, width=width)
        d.line([x, y, x, y + sy * size], fill=fill, width=width)


def line_graph(d, box, values, lo=None, hi=None, *, width=3, color=BLACK, fill_under=False) -> None:
    """Hairline graph; None values break the line. Pass lo/hi to share an axis."""
    x0, y0, x1, y1 = box
    vals = [v for v in values if v is not None]
    if len(vals) < 2:
        return
    lo = min(vals) if lo is None else lo
    hi = max(vals) if hi is None else hi
    if hi - lo < 1e-6:
        hi = lo + 1
    n, w, h = len(values), x1 - x0, y1 - y0
    seg: list[tuple[float, float]] = []
    segs = []
    for i, v in enumerate(values):
        if v is None:
            if len(seg) > 1:
                segs.append(seg)
            seg = []
            continue
        seg.append((x0 + w * i / (n - 1), y1 - (h - 2) * (min(max(v, lo), hi) - lo) / (hi - lo) - 1))
    if len(seg) > 1:
        segs.append(seg)
    for s in segs:
        if fill_under:
            d.polygon(s + [(s[-1][0], y1), (s[0][0], y1)], fill=PALE)
        d.line(s, fill=color, width=width, joint="curve")


def bar_history(d, box, values, hi=100.0, *, gap=2) -> None:
    """Vertical-bar history (the faceplate's RAM panel)."""
    x0, y0, x1, y1 = box
    width = x1 - x0
    values = list(values)[-max(1, width // (3 + gap)):]  # only as many bars as fit at >= 3 px each
    vals = [v for v in values if v is not None]
    if not vals:
        return
    n = len(values)
    bw = min(16, max(3, (width - gap * (n - 1)) // n))
    total = bw * n + gap * (n - 1)
    x = x0 + (width - total)
    for v in values:
        if v is not None:
            h = int((y1 - y0) * max(0.02, min(1.0, v / hi)))
            d.rectangle([x, y1 - h, x + bw - 1, y1], fill=BLACK)
        x += bw + gap


def hbar(d, x, y, w, h, frac, *, ticks=0) -> None:
    frac = max(0.0, min(1.0, frac))
    d.rounded_rectangle([x, y, x + w, y + h], radius=h // 2, outline=BLACK, width=2, fill=WHITE)
    if frac > 0:
        d.rounded_rectangle([x + 3, y + 3, x + 3 + max(h - 6, int((w - 6) * frac)), y + h - 3],
                            radius=max(1, h // 2 - 3), fill=BLACK)

