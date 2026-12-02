"""A faint street-map backdrop for the bus view, stitched from OpenStreetMap tiles.

Tiles are fetched once per area and kept in `.cache/tiles` (git-ignored), so steady-state use makes no tile requests at all
(the OSM tile policy asks for exactly that). A failed download just means no backdrop.
"""
from __future__ import annotations

import io
import math
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from PIL import Image

from .config import ROOT

ZOOM = 16
TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
CACHE = ROOT / ".cache" / "tiles"
_failed: dict[tuple, float] = {}


def _tile_xy(lat: float, lon: float, z: int = ZOOM) -> tuple[float, float]:
    n = 2.0 ** z
    return ((lon + 180.0) / 360.0 * n,
            (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)


def _tile(z: int, x: int, y: int) -> Image.Image | None:
    path = CACHE / str(z) / str(x) / f"{y}.png"
    try:
        if path.is_file():
            return Image.open(path).convert("L")
        from . import net
        raw = net.fetch(TILE_URL.format(z=z, x=x, y=y), 2_000_000, 8,
                        headers={"User-Agent": "inkdock/1 (personal e-ink dashboard; tiles cached locally)"})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return Image.open(io.BytesIO(raw)).convert("L")
    except Exception:
        return None


def backdrop(lat_top: float, lat_bottom: float, lon_left: float, lon_right: float, size: tuple[int, int],
             strength: float = 0.9) -> Image.Image | None:
    """Grayscale map of the box resized to `size`, washed out towards white so route lines stay readable."""
    key = (round(lat_top, 3), round(lat_bottom, 3), round(lon_left, 3), round(lon_right, 3))
    if time.time() - _failed.get(key, 0) < 600:
        return None
    x0, y0 = _tile_xy(lat_top, lon_left)
    x1, y1 = _tile_xy(lat_bottom, lon_right)
    tx0, tx1, ty0, ty1 = int(x0), int(x1), int(y0), int(y1)
    if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) > 64:
        return None   # absurdly large area: refuse rather than hammer the tile server
    coords = [(x, y) for y in range(ty0, ty1 + 1) for x in range(tx0, tx1 + 1)]
    with ThreadPoolExecutor(max_workers=4) as ex:
        tiles = list(ex.map(lambda c: _tile(ZOOM, *c), coords))
    if any(t is None for t in tiles):
        _failed[key] = time.time()
        return None
    mosaic = Image.new("L", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256), 255)
    for (x, y), t in zip(coords, tiles):
        mosaic.paste(t, ((x - tx0) * 256, (y - ty0) * 256))
    crop = mosaic.crop((round((x0 - tx0) * 256), round((y0 - ty0) * 256), round((x1 - tx0) * 256), round((y1 - ty0) * 256)))
    crop = crop.resize(size, Image.LANCZOS)
    return crop.point(lambda v: int(255 - (255 - v) * strength))
