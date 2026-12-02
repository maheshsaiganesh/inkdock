"""Monochrome weather icons drawn with Pillow primitives (no assets, no licences).

Kinds: clear, partly, cloudy, fog, drizzle, rain, snow, thunder, unknown.
`night=True` swaps sun for moon in clear/partly.
"""
from __future__ import annotations

import math

from PIL import ImageDraw

BLACK, WHITE = 0, 255


def _circle(d, cx, cy, r, fill, outline=None, width=0):
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill, outline=outline, width=width)


def sun(d: ImageDraw.ImageDraw, cx: float, cy: float, s: float) -> None:
    w = max(2, int(s * 0.045))
    r = s * 0.17
    _circle(d, cx, cy, r, WHITE, BLACK, w)
    for i in range(8):
        a = math.radians(i * 45)
        d.line([cx + math.cos(a) * s * 0.26, cy + math.sin(a) * s * 0.26,
                cx + math.cos(a) * s * 0.40, cy + math.sin(a) * s * 0.40], fill=BLACK, width=w)


def moon(d: ImageDraw.ImageDraw, cx: float, cy: float, s: float) -> None:
    r = s * 0.28
    _circle(d, cx, cy, r, BLACK)
    _circle(d, cx + r * 0.55, cy - r * 0.35, r * 0.88, WHITE)
    for sx, sy, sr in ((0.30, -0.30, 0.025), (0.18, 0.12, 0.018)):
        _circle(d, cx + s * sx, cy + s * sy, s * sr, BLACK)


def cloud(d: ImageDraw.ImageDraw, cx: float, cy: float, s: float, *, outline_only: bool = False) -> None:
    """Outlined cloud: draw the silhouette in black, then a slightly smaller white one."""
    w = max(2, int(s * 0.045))

    def shape(grow: float, color: int) -> None:
        g = grow
        for dx, dy, r in ((-0.20, 0.06, 0.15), (-0.03, -0.06, 0.21), (0.17, 0.02, 0.17)):
            _circle(d, cx + dx * s, cy + dy * s, r * s + g, color)
        d.rounded_rectangle([cx - 0.35 * s - g, cy + 0.02 * s, cx + 0.33 * s + g, cy + 0.21 * s + g],
                            radius=0.10 * s, fill=color)

    shape(w, BLACK)
    shape(0, WHITE)


def _drops(d, cx, cy, s, n=3, length=0.14):
    w = max(2, int(s * 0.05))
    for i in range(n):
        x = cx + (i - (n - 1) / 2) * s * 0.20
        d.line([x + s * 0.03, cy + s * 0.27, x - s * 0.03, cy + s * (0.27 + length)], fill=BLACK, width=w)


def _flakes(d, cx, cy, s):
    w = max(2, int(s * 0.035))
    for i in range(3):
        x = cx + (i - 1) * s * 0.22
        y = cy + s * 0.36
        for a in (0, 60, 120):
            ar = math.radians(a)
            d.line([x - math.cos(ar) * s * 0.06, y - math.sin(ar) * s * 0.06,
                    x + math.cos(ar) * s * 0.06, y + math.sin(ar) * s * 0.06], fill=BLACK, width=w)


def _bolt(d, cx, cy, s):
    pts = [(0.04, 0.22), (-0.07, 0.38), (0.0, 0.38), (-0.05, 0.52), (0.10, 0.33), (0.02, 0.33), (0.09, 0.22)]
    d.polygon([(cx + x * s, cy + y * s) for x, y in pts], fill=BLACK)


def _fog(d, cx, cy, s):
    w = max(3, int(s * 0.05))
    for i, (dy, half) in enumerate(((-0.18, 0.32), (-0.04, 0.38), (0.10, 0.30), (0.24, 0.22))):
        shift = 0.05 * (1 if i % 2 else -1)
        d.line([cx + (shift - half) * s, cy + dy * s, cx + (shift + half) * s, cy + dy * s], fill=BLACK, width=w)


def draw_icon(d: ImageDraw.ImageDraw, kind: str, cx: float, cy: float, size: float, night: bool = False) -> None:
    body = moon if night else sun
    if kind == "clear":
        body(d, cx, cy, size)
    elif kind == "partly":
        body(d, cx - size * 0.20, cy - size * 0.18, size * 0.72)
        cloud(d, cx + size * 0.10, cy + size * 0.10, size * 0.82)
    elif kind == "cloudy":
        cloud(d, cx - size * 0.10, cy - size * 0.08, size * 0.60)
        cloud(d, cx + size * 0.05, cy + size * 0.06, size * 0.90)
    elif kind == "fog":
        _fog(d, cx, cy, size)
    elif kind == "drizzle":
        cloud(d, cx, cy - size * 0.10, size * 0.95)
        _drops(d, cx, cy - size * 0.10, size * 0.95, n=3, length=0.08)
    elif kind == "rain":
        cloud(d, cx, cy - size * 0.10, size * 0.95)
        _drops(d, cx, cy - size * 0.10, size * 0.95)
    elif kind == "snow":
        cloud(d, cx, cy - size * 0.12, size * 0.95)
        _flakes(d, cx, cy - size * 0.12, size * 0.95)
    elif kind == "thunder":
        cloud(d, cx, cy - size * 0.12, size * 0.95)
        _bolt(d, cx, cy - size * 0.12, size * 0.95)
    else:  # unknown
        cloud(d, cx, cy, size * 0.9)
