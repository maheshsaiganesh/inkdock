"""The on-device menu (opened by swiping) as pre-rendered screens plus a button layout the Kindle hit-tests.

The Kindle cannot draw text, so every state the menu can be in is rendered here and shipped to /inkdock/menu:
  menu/<landscape|portrait>[-f].b<0..16>.a<0|1>.png brightness step (LEVELS[step], 0..24) x airplane mode off/on;
                                                     -f = the same screen turned 180 degrees (Flip 180 is on)
  menu.layout                                        '<orient> <button> x0 y0 x1 y1' in per-mille of the viewer's screen
                                                     (the viewer's screen, so it is the same flipped or not)
"""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

from PIL import Image

from . import canvas
from .canvas import BLACK, DARK, MID, WHITE, dotted_rrect, finish, font, new_canvas

# Frontlight levels the menu steps through (the panel has 0..24). Single steps while the light is dim, where each level is a big
# change to the eye; steps of 2 above 8. kindle/inkdock/inkdock.sh has the same list (FL_LEVELS): keep them in sync.
LEVELS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 14, 16, 18, 20, 22, 24)
STEPS = len(LEVELS)
M = 56                # outer margin, px


def _grid(landscape: bool) -> dict[str, tuple[int, int, int, int]]:
    """Button rectangles in px of the viewer's canvas (1448x1072 landscape, 1072x1448 portrait)."""
    W, H = (1448, 1072) if landscape else (1072, 1448)
    g = 26
    if landscape:
        top, rh = 170, 190
        r1 = top
        r2 = r1 + rh + g
        r3 = r2 + rh + g
        r4, rh4 = r3 + rh + g, 150          # the computers: PC / Mac
        w4 = (W - 2 * M - 3 * g) // 4
        c4 = [(M + i * (w4 + g), M + i * (w4 + g) + w4) for i in range(4)]
        return {
            "bright_minus": (M, r1, M + 230, r1 + rh), "bright_plus": (W - M - 230, r1, W - M, r1 + rh),
            "bright_bar": (M + 230 + g, r1, W - M - 230 - g, r1 + rh),
            "airplane": (c4[0][0], r2, c4[0][1], r2 + rh), "refresh": (c4[1][0], r2, c4[1][1], r2 + rh),
            "rotate": (c4[2][0], r2, c4[2][1], r2 + rh), "reconnect": (c4[3][0], r2, c4[3][1], r2 + rh),
            "files": (c4[0][0], r3, c4[0][1], r3 + rh), "exit": (c4[1][0], r3, c4[1][1], r3 + rh),
            "flip": (c4[2][0], r3, c4[2][1], r3 + rh), "close": (c4[3][0], r3, c4[3][1], r3 + rh),
            "use_pc": (c4[0][0], r4, c4[1][1], r4 + rh4), "use_mac": (c4[2][0], r4, c4[3][1], r4 + rh4),
        }
    rh = 170
    r1 = 190
    r2 = r1 + rh + g
    r3 = r2 + rh + g
    r4 = r3 + rh + g
    r5 = r4 + rh + g
    r6 = r5 + rh + g
    w2 = (W - 2 * M - g) // 2
    return {
        "bright_minus": (M, r1, M + 220, r1 + rh), "bright_plus": (W - M - 220, r1, W - M, r1 + rh),
        "bright_bar": (M + 220 + g, r1, W - M - 220 - g, r1 + rh),
        "airplane": (M, r2, M + w2, r2 + rh), "reconnect": (M + w2 + g, r2, W - M, r2 + rh),
        "refresh": (M, r3, M + w2, r3 + rh), "rotate": (M + w2 + g, r3, W - M, r3 + rh),
        "files": (M, r4, M + w2, r4 + rh), "exit": (M + w2 + g, r4, W - M, r4 + rh),
        "flip": (M, r5, M + w2, r5 + rh), "close": (M + w2 + g, r5, W - M, r5 + rh),
        "use_pc": (M, r6, M + w2, r6 + rh), "use_mac": (M + w2 + g, r6, W - M, r6 + rh),
    }


def layout_lines() -> list[str]:
    out = []
    for name, landscape in (("landscape", True), ("portrait", False)):
        W, H = (1448, 1072) if landscape else (1072, 1448)
        for btn, (x0, y0, x1, y1) in _grid(landscape).items():
            if btn == "bright_bar":
                continue  # display only
            out.append(f"{name} {btn} {x0 * 1000 // W} {y0 * 1000 // H} {x1 * 1000 // W} {y1 * 1000 // H}")
    return out


def _button(d, box, label, sub="", *, filled=False, size=44):
    x0, y0, x1, y1 = box
    d.rounded_rectangle(box, radius=26, outline=BLACK, width=4, fill=BLACK if filled else WHITE)
    fg = WHITE if filled else BLACK
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    d.text((cx, cy - (18 if sub else 0)), label, font=font(size, "medium"), fill=fg, anchor="mm")
    if sub:
        d.text((cx, cy + 34), sub, font=font(26, "regular"), fill=WHITE if filled else DARK, anchor="mm")


# The PC button follows the link: the menu picture carries "reconnect"; the Kindle paints one of the others over it (a small piece,
# menu/btn-<state>.<orientation>[-f].x<X>.y<Y>.png, at panel pixels X,Y) and does what that label says. kindle/inkdock/inkdock.sh
# picks the state when the menu opens (menu_btn_state).
PC_BUTTON = {
    "reconnect": ("Reconnect PC", "look for the PC now"),   # the PC is not answering, or this is the Mac's view
    "back": ("Back to dashboard", "leave the PC screen"),   # the PC screen mirror is up
    "pcscreen": ("PC screen", "mirror the PC's display"),   # the PC is answering: the button opens its screen
}


# The computer the Kindle gets its pictures from: one button each, PC and Mac. The menu picture carries the neutral "tap to use"; the Kindle
# paints the state over it (menu/use-<pc|mac>-<state>.<orientation>[-f].x<X>.y<Y>.png): "showing" (it is on that computer now),
# "switch" (that one answers too: tap to change), "retry" (it is not answering: tap to look for it again). Tapping does the same in
# every state (use that computer); the label only says what to expect. kindle/inkdock/inkdock.sh: use_btn_state / use_computer.
COMPUTERS = {"pc": "PC", "mac": "Mac"}
USE_STATES = {"use": "tap to use", "showing": "showing now", "switch": "tap to switch", "retry": "not found · tap to retry"}


def _use_button(d, box, who: str, state: str) -> None:
    _button(d, box, COMPUTERS[who], USE_STATES[state], filled=state == "showing", size=40)
    if state == "retry":   # a dashed outline for the one that is not answering
        d.rounded_rectangle(box, radius=26, outline=WHITE, width=4)
        dotted_rrect(d, box, radius=26, fill=BLACK, dash=10, gap=8)


def render(landscape: bool, step: int, airplane: bool, flip: bool = False) -> bytes:
    W, H = (1448, 1072) if landscape else (1072, 1448)
    img, d = new_canvas(W, H)
    g = _grid(landscape)
    d.text((M, 60), "Menu", font=font(64, "medium"), fill=BLACK)
    d.text((W - M, 84), "swipe or tap Close to return", font=font(28, "regular"), fill=DARK, anchor="rm")

    # brightness: [-]  ####......  [+]
    for key, sign in (("bright_minus", -1), ("bright_plus", 1)):
        x0, y0, x1, y1 = g[key]
        d.rounded_rectangle(g[key], radius=26, outline=BLACK, width=4, fill=WHITE)
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        d.line([cx - 42, cy, cx + 42, cy], fill=BLACK, width=10)
        if sign > 0:
            d.line([cx, cy - 42, cx, cy + 42], fill=BLACK, width=10)
    bx0, by0, bx1, by1 = g["bright_bar"]
    d.text(((bx0 + bx1) // 2, by0 + 34), f"Brightness  {LEVELS[step]} / 24", font=font(36, "medium"), fill=BLACK, anchor="mm")
    segs = STEPS - 1   # one segment per step: step n fills n of them (0 = empty)
    seg_w = (bx1 - bx0 - 16) / segs
    for i in range(segs):
        sx0 = bx0 + 8 + i * seg_w
        d.rectangle([int(sx0) + 2, by0 + 80, int(sx0 + seg_w) - 3, by1 - 24], outline=BLACK, width=3,
                    fill=BLACK if i < step else WHITE)

    _button(d, g["airplane"], "Airplane mode", "ON  -  Wi-Fi off" if airplane else "OFF", filled=airplane, size=38)
    _button(d, g["refresh"], "Refresh", "reload + clear screen", size=42)
    _button(d, g["rotate"], "Rotate", "landscape / portrait", size=42)
    _button(d, g["reconnect"], *PC_BUTTON["reconnect"], size=40)
    _button(d, g["files"], "USB drive", "access files", size=42)
    _button(d, g["exit"], "Exit", "back to Home", size=42)
    _button(d, g["flip"], "Flip 180°", size=42)
    _button(d, g["close"], "Close menu", "", filled=True, size=42)
    for who in COMPUTERS:
        _use_button(d, g[f"use_{who}"], who, "use")

    foot = "hold two fingers for 3 s: PC screen mirror  ·  hold one finger for 7 s to exit"
    d.text((W // 2, H - 44), foot, font=font(24, "regular"), fill=MID, anchor="mm")
    return finish(img, flip)


def render_pc_button(state: str, landscape: bool, flip: bool = False) -> tuple[bytes, int, int]:
    """The PC button alone, as it sits in the finished (rotated, flipped, scaled) menu picture: (png, x, y) in panel pixels."""
    W, H = (1448, 1072) if landscape else (1072, 1448)
    box = _grid(landscape)["reconnect"]
    img, d = new_canvas(W, H)
    _button(d, box, *PC_BUTTON[state], size=40)
    return _piece(img, box, landscape, flip)


def render_use_button(who: str, state: str, landscape: bool, flip: bool = False) -> tuple[bytes, int, int]:
    """A computer button (PC / Mac) alone, as it sits in the finished menu picture: (png, x, y) in panel pixels."""
    W, H = (1448, 1072) if landscape else (1072, 1448)
    box = _grid(landscape)[f"use_{who}"]
    img, d = new_canvas(W, H)
    _use_button(d, box, who, state)
    return _piece(img, box, landscape, flip)


def _piece(img, box, landscape: bool, flip: bool) -> tuple[bytes, int, int]:
    """Cut `box` (viewer pixels of `img`) out of its finished picture (rotated, flipped, scaled): (png, x, y) in panel pixels."""
    W, H = img.size
    mask, md = new_canvas(W, H)
    md.rectangle(box, fill=BLACK)
    full = Image.open(io.BytesIO(finish(img, flip))).convert("L")
    x0, y0, x1, y1 = Image.open(io.BytesIO(finish(mask, flip))).convert("L").point(lambda v: 255 if v < 250 else 0).getbbox()
    x0, y0, x1, y1 = max(0, x0 - 2), max(0, y0 - 2), min(full.width, x1 + 2), min(full.height, y1 + 2)
    buf = io.BytesIO()
    full.crop((x0, y0, x1, y1)).save(buf, format="PNG", compress_level=9)
    return buf.getvalue(), x0, y0


def render_waiting(landscape: bool, flip: bool = False) -> bytes:
    """Shown instead of an old pushed frame (offline profile) until the computer syncs fresh data."""
    W, H = (1448, 1072) if landscape else (1072, 1448)
    img, d = new_canvas(W, H)
    d.text((W // 2, H // 2 - 70), "Waiting to sync", font=font(84, "medium"), fill=BLACK, anchor="mm")
    d.text((W // 2, H // 2 + 20), "No current data yet", font=font(40, "regular"), fill=DARK, anchor="mm")
    d.text((W // 2, H // 2 + 80), "Keep the cable connected to your computer.", font=font(32, "regular"), fill=MID, anchor="mm")
    d.text((W // 2, H // 2 + 125), "This screen updates by itself.", font=font(32, "regular"), fill=MID, anchor="mm")
    return finish(img, flip)


def render_lost(landscape: bool, flip: bool = False) -> bytes:
    """Shown on the cable profile when the computer has not answered for a couple of minutes, instead of an old picture passing as current."""
    W, H = (1448, 1072) if landscape else (1072, 1448)
    img, d = new_canvas(W, H)
    d.text((W // 2, H // 2 - 70), "No signal", font=font(96, "medium"), fill=BLACK, anchor="mm")
    d.text((W // 2, H // 2 + 25), "The computer is not answering", font=font(40, "regular"), fill=DARK, anchor="mm")
    d.text((W // 2, H // 2 + 85), "Check the cable and that the computer is on.", font=font(32, "regular"), fill=MID, anchor="mm")
    d.text((W // 2, H // 2 + 130), "This screen updates by itself.", font=font(32, "regular"), fill=MID, anchor="mm")
    return finish(img, flip)


HOPS = {   # shown while one dashboard hands over to another (the screen mirror's hop): the stock UI stays frozen behind it
    "pc": ("Opening the PC screen", "Connecting to the PC over Tailscale", "This takes 5 to 30 seconds."),
    "back": ("Back to the dashboard", "Reconnecting to the Mac", "One moment."),
    "wireless": ("Continuing over Wi-Fi", "No computer on the cable: reaching it over Tailscale", "This takes 5 to 30 seconds."),
    "to-pc": ("Switching to the PC", "Reaching it over Tailscale", "This takes 5 to 30 seconds."),
    "to-mac": ("Switching to the Mac", "Reaching it over Tailscale", "This takes 5 to 30 seconds."),
}


def render_hop(kind: str, landscape: bool, flip: bool = False) -> bytes:
    title, sub, note = HOPS[kind]
    W, H = (1448, 1072) if landscape else (1072, 1448)
    img, d = new_canvas(W, H)
    d.text((W // 2, H // 2 - 70), title, font=font(80, "medium"), fill=BLACK, anchor="mm")
    d.text((W // 2, H // 2 + 20), sub, font=font(40, "regular"), fill=DARK, anchor="mm")
    d.text((W // 2, H // 2 + 80), note, font=font(32, "regular"), fill=MID, anchor="mm")
    return finish(img, flip)


def write_assets(out: Path) -> list[Path]:
    """menu/*.png + menu.layout under `out` (the Kindle's /inkdock)."""
    menu = out / "menu"
    menu.mkdir(parents=True, exist_ok=True)
    written = []
    for name, landscape in (("landscape", True), ("portrait", False)):
        for flip in (False, True):
            for step in range(STEPS):
                for air in (0, 1):
                    p = menu / f"{name}{'-f' if flip else ''}.b{step}.a{air}.png"
                    p.write_bytes(render(landscape, step, bool(air), flip))
                    written.append(p)
            p = menu / f"waiting.{name}{'-f' if flip else ''}.png"
            p.write_bytes(render_waiting(landscape, flip))
            written.append(p)
            p = menu / f"lost.{name}{'-f' if flip else ''}.png"
            p.write_bytes(render_lost(landscape, flip))
            written.append(p)
            for state in PC_BUTTON:
                if state == "reconnect":
                    continue   # already in the menu picture
                png, x, y = render_pc_button(state, landscape, flip)
                p = menu / f"btn-{state}.{name}{'-f' if flip else ''}.x{x}.y{y}.png"
                p.write_bytes(png)
                written.append(p)
            for who in COMPUTERS:
                for state in ("showing", "switch", "retry"):   # ("use" is in the menu picture)
                    png, x, y = render_use_button(who, state, landscape, flip)
                    p = menu / f"use-{who}-{state}.{name}{'-f' if flip else ''}.x{x}.y{y}.png"
                    p.write_bytes(png)
                    written.append(p)
            for kind in HOPS:
                p = menu / f"hop-{kind}.{name}{'-f' if flip else ''}.png"
                p.write_bytes(render_hop(kind, landscape, flip))
                written.append(p)
    # Deep clean (menu > Refresh, and once a night): a full black screen, then a full white one, then the picture. One file each.
    for name, level in (("black", 0), ("white", 255)):
        buf = io.BytesIO()
        Image.new("L", (canvas.PANEL[0], canvas.PANEL[1]), level).save(buf, format="PNG", compress_level=9)
        p = menu / f"{name}.png"
        p.write_bytes(buf.getvalue())
        written.append(p)
    # One small file that changes whenever any menu picture does: the Kindle compares it instead of re-copying ~4 MB into RAM at every start.
    digest = hashlib.sha256()
    for p in sorted(written, key=lambda q: q.name):
        digest.update(p.name.encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    (out / "menu.sum").write_text(digest.hexdigest() + "\n", encoding="ascii", newline="\n")
    lay = out / "menu.layout"
    lay.write_text("# inkdock menu buttons: <orientation> <button> x0 y0 x1 y1  (per-mille of the viewer's screen)\n"
                   + "\n".join(layout_lines()) + "\n", encoding="utf-8", newline="\n")
    return written + [lay]
