"""Shared media-card artwork helpers (the weather card and the performance strip)."""
from __future__ import annotations

import hashlib
import io
from collections import OrderedDict
from PIL import Image, ImageDraw, ImageOps

from .canvas import BLACK, DARK, LIGHT, MID, dotted_rrect, font, fit, tw


_DITHER_CACHE: "OrderedDict[tuple[bytes, tuple[int, int]], Image.Image | None]" = OrderedDict()
_DITHER_CACHE_MAX = 8
ARTIST_INK = 102                      # the channel / artist line on the card: between MID (136) and DARK (68), on the 16-gray grid
MAT_GRAY = 238         # PALE: the light mat around a picture that is not square
MAX_COVER_SIDE = 4000   # px; real album art is 300-3000


def dither_cover(raw: bytes | None, size: tuple[int, int]) -> Image.Image | None:
    """Decode, fit, and Floyd-Steinberg dither cover art to the Kindle's 16 gray values.

    The dither is pure Python (slow), and the same cover is re-rendered every few seconds while media plays, so results
    are cached by (cover bytes, size). Callers only read or resize the returned image, never draw on it."""
    if not raw:
        return None
    key = (hashlib.blake2b(raw, digest_size=16).digest(), (int(size[0]), int(size[1])))
    if key in _DITHER_CACHE:
        _DITHER_CACHE.move_to_end(key)
        return _DITHER_CACHE[key]
    out = _dither_cover_uncached(raw, size)
    _DITHER_CACHE[key] = out
    while len(_DITHER_CACHE) > _DITHER_CACHE_MAX:
        _DITHER_CACHE.popitem(last=False)
    return out


def _dither_cover_uncached(raw: bytes, size: tuple[int, int]) -> Image.Image | None:
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            if max(opened.size) > MAX_COVER_SIDE:   # read from the header, before anything is decoded (a 20000 x 20000 header is a decompression bomb)
                return None
            scale = min(1.0, 512 / max(size))
            target = (max(1, int(size[0] * scale)), max(1, int(size[1] * scale)))
            gray = opened.convert("L")
            shape = (gray.width / max(1, gray.height)) / (target[0] / target[1])   # the picture's shape relative to the tile's: 1.0 = the same
            if 0.8 <= shape <= 1.25:             # close to the tile's shape (square art in a square tile, a 16:9 thumbnail in a 16:9 tile): fill it
                im = ImageOps.fit(gray, target, method=Image.Resampling.LANCZOS)
            else:                                # a different shape: show ALL of it on a light mat, never cut it off
                im = ImageOps.pad(gray, target, method=Image.Resampling.LANCZOS, color=MAT_GRAY)
        w, h = im.size
        src = im.tobytes()   # works on every Pillow version (get_flattened_data is new, getdata is deprecated)
        out = Image.new("L", (w, h))
        dst = out.load()
        current = [0.0] * (w + 2)
        following = [0.0] * (w + 2)
        for y in range(h):
            for x in range(w):
                value = max(0.0, min(255.0, src[y * w + x] + current[x + 1]))
                level = max(0, min(15, int(value / 17.0 + 0.5)))
                quantized = level * 17
                dst[x, y] = quantized
                error = value - quantized
                current[x + 2] += error * 7 / 16
                following[x] += error * 3 / 16
                following[x + 1] += error * 5 / 16
                following[x + 2] += error / 16
            current, following = following, [0.0] * (w + 2)
        return out
    except Exception:   # a broken or hostile cover (DecompressionBombError, truncated data, odd mode ...) just means no art
        return None


def cover_aspect(raw: bytes | None) -> float:
    """Width / height of a cover, read from its header only (1.0 when missing or unreadable)."""
    try:
        with Image.open(io.BytesIO(raw)) as im:
            return im.width / im.height if im.height and max(im.size) <= MAX_COVER_SIDE else 1.0
    except Exception:
        return 1.0


def art_size(raw: bytes | None, max_w: int, max_h: int) -> tuple[int, int]:
    """The tile a cover gets inside a (max_w x max_h) space. Near-square art keeps a square tile; a wide picture (a 16:9 video thumbnail) gets a
    tile of its own shape, as wide as the space allows and never taller than it, so it shows whole with no bands above and below."""
    aspect = cover_aspect(raw)
    if 0.8 <= aspect <= 1.25:
        side = max(1, min(max_w, max_h))
        return side, side
    w = max(1, min(max_w, int(max_h * aspect)))
    return w, max(1, int(w / aspect))


def art_radius(side: int) -> int:
    """Corner radius for a cover of `side` px: gentle, and growing with the picture (8 px on a thumbnail, up to 40 on the big card)
    so every size keeps the same soft look as the dotted rounded panels around it."""
    return int(max(8, min(40, round(side * 0.075))))


def paste_rounded(img: Image.Image, art: Image.Image, xy: tuple[int, int], radius: int | None = None) -> None:
    """Paste `art` with rounded corners (the corner mask is drawn 4x larger and shrunk, so the edge is smooth)."""
    w, h = art.size
    r = art_radius(min(w, h)) if radius is None else radius
    ss = 4
    mask = Image.new("L", (w * ss, h * ss), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w * ss - 1, h * ss - 1], r * ss, fill=255)
    img.paste(art, xy, mask.resize((w, h), Image.Resampling.LANCZOS))


def draw_media_card(img: Image.Image, d: ImageDraw.ImageDraw, box: tuple[int, int, int, int], media, frame: bool = True) -> None:
    """Draw the current media item in the spacious header area of the weather view."""
    x0, y0, x1, y1 = box
    width, height = x1 - x0, y1 - y0
    pad = 14
    title = getattr(media, "title", "") if media else ""
    artist = getattr(media, "artist", "") if media else ""
    title_font = font(40, "medium")
    title_lines = _wrap(d, title, title_font, width - 2 * pad, 2) if title else []
    artist_font = font(28, "regular")
    text_h = (len(title_lines) * (title_font.size + 6) + (6 + artist_font.size if artist else 0)
              if title else font(30).size)
    text_gap = 10
    raw = getattr(media, "image", None) if media else None
    room_h = height - 2 * pad - text_gap - text_h
    aw, ah = art_size(raw, width - 2 * pad, room_h)          # square for album art; 16:9 and as wide as the card for a video thumbnail
    art_x = x0 + (width - aw) // 2
    art_y = y0 + max(pad, (height - (ah + text_gap + text_h)) // 2)   # a shorter picture: the picture and text are centred in the card together
    art = dither_cover(raw, (aw, ah))
    art_box = (art_x, art_y, art_x + aw, art_y + ah)
    if art:
        if art.size != (aw, ah):
            art = art.resize((aw, ah), Image.Resampling.LANCZOS)
        paste_rounded(img, art, art_box[:2])
    else:
        d.rounded_rectangle(art_box, art_radius(min(aw, ah)), fill=LIGHT)
        d.text((art_x + aw // 2, art_y + ah // 2), "NO COVER", font=font(23, "medium"),
               fill=MID, anchor="mm")

    text_y = art_y + ah + text_gap
    cx = (x0 + x1) // 2
    if title:
        for line in title_lines:
            d.text((cx, text_y), line, font=title_font, fill=DARK, anchor="mt")
            text_y += title_font.size + 6
        if artist:
            text_y += 6
            d.text((cx, text_y), fit(d, artist, artist_font, width - 2 * pad),
                   font=artist_font, fill=ARTIST_INK, anchor="mt")
    else:
        d.text((cx, text_y), "No media playing", font=font(30, "regular"), fill=MID, anchor="mt")
    if frame:   # a caller that supplies its own panel frame passes frame=False
        dotted_rrect(d, box)


def has_track(media) -> bool:
    return bool(media is not None and getattr(media, "title", ""))


def draw_media_strip(img: Image.Image, d: ImageDraw.ImageDraw, box: tuple[int, int, int, int], media, label: str = "NOW PLAYING") -> None:
    """A compact now-playing panel (the stats view): small cover, then label, title and artist. The title takes the largest font
    that shows it in full in up to three lines, so a long song name is never cut off unless even the smallest size cannot fit."""
    x0, y0, x1, y1 = box
    dotted_rrect(d, box)
    pad = 14
    side = max(48, min(y1 - y0 - 2 * pad, 150))
    raw = getattr(media, "image", None)
    aw, ah = art_size(raw, max(side, int((x1 - x0) * 0.45)), side)   # square art stays `side`; a video thumbnail is wider, within the strip
    ax, ay = x0 + pad + 6, y0 + (y1 - y0 - ah) // 2
    art = dither_cover(raw, (aw, ah))
    if art:
        paste_rounded(img, art.resize((aw, ah), Image.Resampling.LANCZOS) if art.size != (aw, ah) else art, (ax, ay))
    else:
        d.rounded_rectangle((ax, ay, ax + side, ay + side), art_radius(side), fill=LIGHT)
        d.text((ax + side // 2, ay + side // 2), "NO COVER", font=font(20, "medium"), fill=MID, anchor="mm")
        aw, ah = side, side
    tx, room = ax + aw + 20, x1 - (ax + aw + 20) - 18
    lf, af = font(19, "medium"), font(26 if y1 - y0 >= 150 else 22)
    avail = (y1 - y0) - 2 * pad - lf.size - af.size - 14
    lines, tf = [], font(20, "medium")
    for px in (36, 32, 28, 25, 22, 20):
        tf = font(px, "medium")
        lines = _wrap(d, media.title, tf, room, 3)
        if len(lines) * (px + 4) <= avail and not lines[-1].endswith("…"):
            break
    artist = getattr(media, "artist", "")
    block = lf.size + 6 + len(lines) * (tf.size + 4) + ((af.size + 8) if artist else 0)
    y = y0 + max(pad, (y1 - y0 - block) // 2)
    d.text((tx, y), label + ("  ·  paused" if not getattr(media, "playing", True) else ""), font=lf, fill=DARK, anchor="lt")
    y += lf.size + 6
    for ln in lines:
        d.text((tx, y), ln, font=tf, fill=BLACK, anchor="lt")
        y += tf.size + 4
    if artist:
        d.text((tx, y + 2), fit(d, artist, af, room), font=af, fill=DARK, anchor="lt")


def _wrap(d, text: str, f, width: int, limit: int) -> list[str]:
    words = text.split()
    rows: list[str] = []
    line = ""
    for word in words:
        candidate = f"{line} {word}".strip()
        if not line and tw(d, candidate, f) > width:
            rows.append(fit(d, candidate, f, width))
            continue
        if line and tw(d, candidate, f) > width:
            rows.append(line)
            line = word
        else:
            line = candidate
    if line:
        rows.append(line)
    if len(rows) > limit:
        rows = rows[:limit]
        rows[-1] = fit(d, rows[-1] + "…", f, width)
    return rows
