"""Draws the InkDock app icon. usage: python scripts/make_icon.py out.icns|out.ico|out.png"""
import sys
from PIL import Image, ImageDraw

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((60, 60, S - 60, S - 60), 190, fill=(24, 24, 28, 255))
d.rounded_rectangle((230, 170, S - 230, S - 170), 46, fill=(245, 245, 247, 255))            # the e-ink screen
for i, w in enumerate((0.62, 0.45, 0.55)):                                                   # three dashboard "rows"
    y = 300 + i * 150
    d.rounded_rectangle((300, y, 300 + int(424 * w / 0.62), y + 70), 20, fill=(24, 24, 28, 255))
out = sys.argv[1]
img.save(out, **({"sizes": [(256, 256), (64, 64), (32, 32), (16, 16)]} if out.endswith(".ico") else {}))
