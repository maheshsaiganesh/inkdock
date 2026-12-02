"""Changed-region frames: send the Kindle only the parts of a picture that changed since the one it holds.

A refresh of a live view changes little of the screen (Performance: ~5 % every 5 s, the weather clock: ~2 % a minute), yet every
fetch carried the whole 1072x1448 picture. When the Kindle says which picture it holds (its If-None-Match ETag) and that it can
paint at an offset (`r=1`), the server compares that picture with the new one and answers with a few small PNG pieces instead:

    X-InkDock-Regions: x,y,w,h,offset,length;...      (pixels of the native portrait frame; byte ranges of the body)
    body:            the pieces' PNG files back to back

The Kindle cuts the pieces out with head/tail and paints each with `eips -g piece -x X -y Y`. Anything unusual (picture not in
the history, most of the screen changed, too many pieces) gets the whole frame, exactly as before.
"""
from __future__ import annotations

import io
import threading
from collections import OrderedDict

from PIL import Image, ImageChops

TILE = 32            # comparison grid, in pixels; also keeps every piece aligned to 8 px (1072 and 1448 are multiples of 8)
MAX_RECTS = 6        # more separate pieces than this are merged; the Kindle paints each with its own eips call
MAX_SHARE = 0.5      # more than half of the screen changed: the whole frame is smaller to describe and as quick to paint
HISTORY = 16         # recent pictures kept (by ETag) to compare with; a Kindle holding an older one simply gets a whole frame


class History:
    """The last few pictures served, by ETag. Bytes only (decoded on demand), so 16 entries are ~1-3 MB."""

    def __init__(self, size: int = HISTORY) -> None:
        self.size = size
        self._d: OrderedDict[str, bytes] = OrderedDict()
        self._lock = threading.Lock()

    def put(self, etag: str, png: bytes) -> None:
        with self._lock:
            self._d[etag] = png
            self._d.move_to_end(etag)
            while len(self._d) > self.size:
                self._d.popitem(last=False)

    def get(self, etag: str) -> bytes | None:
        with self._lock:
            return self._d.get(etag)


def changed_rects(old: Image.Image, new: Image.Image, tile: int = TILE) -> list[tuple[int, int, int, int]] | None:
    """Rectangles (x, y, w, h) covering every changed pixel, at most MAX_RECTS of them; [] if nothing changed; None if the sizes differ."""
    if old.size != new.size:
        return None
    diff = ImageChops.difference(old.convert("L"), new.convert("L"))
    box = diff.getbbox()
    if not box:
        return []
    W, H = new.size
    x0, y0 = box[0] // tile, box[1] // tile
    x1, y1 = (box[2] - 1) // tile, (box[3] - 1) // tile
    changed = {(cx, cy) for cy in range(y0, y1 + 1) for cx in range(x0, x1 + 1)
               if diff.crop((cx * tile, cy * tile, min(W, (cx + 1) * tile), min(H, (cy + 1) * tile))).getbbox()}
    # connected groups of changed tiles (8-neighbourhood) -> one box each, in tile units
    boxes, seen = [], set()
    for start in sorted(changed):
        if start in seen:
            continue
        stack, bx0, by0, bx1, by1 = [start], start[0], start[1], start[0], start[1]
        seen.add(start)
        while stack:
            cx, cy = stack.pop()
            bx0, by0, bx1, by1 = min(bx0, cx), min(by0, cy), max(bx1, cx), max(by1, cy)
            for nx in (cx - 1, cx, cx + 1):
                for ny in (cy - 1, cy, cy + 1):
                    if (nx, ny) in changed and (nx, ny) not in seen:
                        seen.add((nx, ny))
                        stack.append((nx, ny))
        boxes.append([bx0, by0, bx1, by1])

    def area(b):
        return (b[2] - b[0] + 1) * (b[3] - b[1] + 1)

    def union(a, b):
        return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]

    def overlap(a, b):
        return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])

    # merge boxes that overlap (a merged box may now cover another) or that cost almost nothing to join; then cap the count
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                u = union(boxes[i], boxes[j])
                if overlap(boxes[i], boxes[j]) or area(u) <= area(boxes[i]) + area(boxes[j]) + 2:
                    boxes[i] = u
                    del boxes[j]
                    merged = True
                    break
            if merged:
                break
    while len(boxes) > MAX_RECTS:   # join the pair whose union wastes the least area
        best = min(((i, j) for i in range(len(boxes)) for j in range(i + 1, len(boxes))),
                   key=lambda p: area(union(boxes[p[0]], boxes[p[1]])) - area(boxes[p[0]]) - area(boxes[p[1]]))
        boxes[best[0]] = union(boxes[best[0]], boxes[best[1]])
        del boxes[best[1]]
    out = []
    for bx0, by0, bx1, by1 in sorted(boxes, key=lambda b: (b[1], b[0])):
        x, y = bx0 * tile, by0 * tile
        out.append((x, y, min(W, (bx1 + 1) * tile) - x, min(H, (by1 + 1) * tile) - y))
    return out


def build(old_png: bytes, new_png: bytes) -> tuple[bytes, str] | None:
    """(body, header value) for a region answer, or None when the whole frame should go instead."""
    try:
        old, new = Image.open(io.BytesIO(old_png)), Image.open(io.BytesIO(new_png))
        old.load(); new.load()
    except Exception:
        return None
    rects = changed_rects(old, new)
    if not rects:   # None (different size) or [] (same pixels, different bytes): nothing a piece could say better
        return None
    if sum(w * h for _, _, w, h in rects) > MAX_SHARE * new.size[0] * new.size[1]:
        return None
    new = new.convert("L")
    body, parts = bytearray(), []
    for x, y, w, h in rects:
        buf = io.BytesIO()
        new.crop((x, y, x + w, y + h)).save(buf, format="PNG", compress_level=6)
        piece = buf.getvalue()
        parts.append(f"{x},{y},{w},{h},{len(body)},{len(piece)}")
        body += piece
    if len(body) >= len(new_png):   # (no saving after all)
        return None
    return bytes(body), ";".join(parts)
