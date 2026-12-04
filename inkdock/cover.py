"""The InkDock cover: the picture the Kindle's library shows for the InkDock scriptlet (instead of a plain text "book").

The scriptlet carries it inline (`# Icon: data:image/png;base64,...`, KindleModding's SH_Integration reads the first 6 lines), so it
needs no file of its own on the Kindle and works whichever folder is copied first. kindle/cover.png is this picture, committed so the
KPM package (scripts/make-kpkg.sh) can be built without Pillow:  python -m inkdock.cover kindle/cover.png
"""
from __future__ import annotations

import base64
import io
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from .canvas import font

W, H = 600, 800        # a book cover's 3:4; the library scales it to its thumbnail size
INK, PAPER, GREY = 24, 245, 120
COVER = Path(__file__).resolve().parent.parent / "kindle" / "cover.png"


def render() -> bytes:
    img = Image.new("L", (W, H), PAPER)
    d = ImageDraw.Draw(img)
    # the app icon's glyph: a dark Kindle with the e-ink screen and three dashboard rows, standing on its dock
    d.rounded_rectangle((150, 70, 450, 470), 44, fill=INK)
    d.rounded_rectangle((186, 106, 414, 434), 18, fill=PAPER)
    for i, w in enumerate((0.62, 0.45, 0.55)):
        y = 160 + i * 90
        d.rounded_rectangle((222, y, 222 + int(156 * w / 0.62), y + 46), 12, fill=INK)
    d.rounded_rectangle((110, 482, 490, 512), 15, fill=INK)          # the dock
    d.text((W // 2, 600), "InkDock", font=font(96, "medium"), fill=INK, anchor="mm")
    d.text((W // 2, 676), "your PC and Mac, on e-ink", font=font(32, "regular"), fill=GREY, anchor="mm")
    d.text((W // 2, 748), "tap to start", font=font(26, "regular"), fill=GREY, anchor="mm")
    img = img.point(lambda v: min(255, int(round(v / 17.0)) * 17))  # the panel's 16 greys
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def icon_line(png: bytes | None = None) -> str:
    """The scriptlet header line that gives it the cover."""
    data = png if png is not None else COVER.read_bytes()
    return "# Icon: data:image/png;base64," + base64.b64encode(data).decode("ascii")


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else COVER
    out.write_bytes(render())
    print(f"{out} ({out.stat().st_size} bytes)")
