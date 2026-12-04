"""Simulated demo clips of the dashboard in use: docs/media/<clip>.mp4 (for websites) and .gif (for the README).

    python scripts/make_demos.py                    # every clip (needs ffmpeg on PATH)
    python scripts/make_demos.py tour claude        # just these
    python scripts/make_demos.py --cover art.jpg --track ... --bus-config my-bus.json --bus-stops A B --bus-bounds S W N E
        (the same options as make_screenshots.py: album art, a --desktop screenshot for the mirror, and a live bus map)
    python scripts/make_demos.py --site --out ../site/assets/video/inkdock tour canvas bus mirror
        (a personal website's versions: captions in the first person, the tour ends on the Canvas assignments, the `canvas` clip;
         MP4 only, written to --out)

Every picture on the simulated Kindle is rendered by the real view code from made-up data (see make_screenshots.py), and every
tap goes through the same handler a real tap reaches (calendar toggle, bus stops, Claude's buttons, the menu layout). The finger,
the e-ink flashes and the frontlight glow are drawn on top to show what happens on the device; timing is close to real, but a
real e-ink panel is slower than these clips show.
"""
from __future__ import annotations

import argparse
import io
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageOps

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import make_screenshots as ms   # noqa: E402
from inkdock import menu, mock, modes_bus, modes_claude, screen   # noqa: E402
from inkdock.canvas import font   # noqa: E402
from inkdock.hub import Hub   # noqa: E402
from inkdock.modes import Ctx   # noqa: E402

FPS = 20
SIDE = 1400                  # clip width; the height fits the device: 1120 px for landscape clips, 1500 px when it turns
CAPTION_H = 150
SCALE = 0.6                  # the drawn Kindle (2191 px wide in landscape) at this scale: the screen keeps ~870 of its 1448 px
LINGER = 1.7                 # every pause on a screen is this much longer than the bare timing, so each view can be read
F = SIDE / 1080              # overlay sizes were tuned at 1080 px
BG = (240, 237, 227)
OUT = ROOT / "docs" / "media"
WORK = ROOT / ".cache" / "demos"


# ---- the e-ink screen and the device around it ---------------------------------------------------------------------------------
def frame_of(png: bytes, landscape: bool) -> Image.Image:
    return ms.upright(png, landscape)


def invert(im: Image.Image) -> Image.Image:
    return ImageOps.invert(im.convert("L"))


def solid(like: Image.Image, v: int) -> Image.Image:
    return Image.new("L", like.size, v)


class Clip:
    """Frames of one clip. The screen content is an upright e-ink frame (L); `device_rot` turns the whole Kindle (for Rotate)."""

    def __init__(self, name: str, height: int = 1120):
        self.name, self.frames, self.height = name, [], height
        self.screen: Image.Image | None = None
        self.landscape = True     # how the device is held
        self.caption = ""
        self.glow = 0.0           # frontlight, 0..1
        self._cache: dict = {}

    # geometry: the device (scaled) is centred above the caption band
    def _device(self, scr: Image.Image, rot: float = 0.0) -> tuple[Image.Image, tuple[int, int], tuple[float, float, float, float]]:
        key = (id(scr), self.landscape, rot)
        if key not in self._cache or self._cache[key][2] is not scr:   # (an id can be reused once a picture is gone)
            shown = scr
            if self.landscape and scr.height > scr.width:      # a portrait picture on a device still held sideways
                shown = scr.rotate(-90, expand=True)
            full = ms.kindle(shown)
            img = full.resize((round(full.width * SCALE), round(full.height * SCALE)), Image.LANCZOS)
            _, _, (x, y, w, h) = ms.device(shown.width > shown.height, *sorted(shown.size))
            box = (x * SCALE, y * SCALE, w * SCALE, h * SCALE)
            if rot:
                img = img.rotate(rot, expand=True, resample=Image.BICUBIC)
            if len(self._cache) > 40:
                self._cache.clear()
            self._cache[key] = (img, box, scr)
        img, box, _ = self._cache[key]
        off = ((SIDE - img.width) // 2, (self.height - CAPTION_H - img.height) // 2 + 12)
        return img, off, box

    def point(self, vx: float, vy: float) -> tuple[float, float]:
        """Per-mille of the screen as the viewer holds it -> clip pixels."""
        _, off, (x, y, w, h) = self._device(self.screen)
        return off[0] + x + vx / 1000 * w, off[1] + y + vy / 1000 * h

    def emit(self, scr: Image.Image | None = None, fingers=(), ring: float | None = None, ripples=(), trail=None,
             rot: float = 0.0, n: int = 1) -> None:
        scr = scr or self.screen
        img, off, (x, y, w, h) = self._device(scr, rot)
        out = Image.new("RGBA", (SIDE, self.height), BG + (255,))
        out.alpha_composite(img, off)
        ov = Image.new("RGBA", (SIDE, self.height), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        if self.glow and not rot:   # the frontlight: the paper gets brighter and a touch warmer
            d.rectangle((off[0] + x, off[1] + y, off[0] + x + w, off[1] + y + h), fill=(255, 250, 235, int(70 * self.glow)))
        if trail:
            (x0, y0), (x1, y1) = trail
            for i in range(12):
                t = i / 12
                d.line((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, x0 + (x1 - x0) * (t + 1 / 12), y0 + (y1 - y0) * (t + 1 / 12)),
                       fill=(90, 140, 255, int(30 + 120 * t)), width=round(12 * F))
        for (fx, fy), r, a in ripples:
            d.ellipse((fx - r * F, fy - r * F, fx + r * F, fy + r * F), outline=(90, 140, 255, a), width=round(4 * F))
        for fx, fy in fingers:
            r = 30 * F
            d.ellipse((fx - r, fy - r + 4 * F, fx + r + 4 * F, fy + r + 8 * F), fill=(0, 0, 0, 40))     # a soft shadow
            d.ellipse((fx - r, fy - r, fx + r, fy + r), fill=(255, 255, 255, 150), outline=(60, 90, 160, 230), width=round(3 * F))
        if ring is not None and fingers:
            fx, fy = fingers[0] if len(fingers) == 1 else ((fingers[0][0] + fingers[1][0]) / 2, (fingers[0][1] + fingers[1][1]) / 2)
            r = (52 if len(fingers) == 1 else 110) * F
            d.arc((fx - r, fy - r, fx + r, fy + r), -90, -90 + 360 * ring, fill=(90, 140, 255, 235), width=round(8 * F))
        out.alpha_composite(ov)
        cd = ImageDraw.Draw(out)
        if self.caption:
            cd.text((SIDE // 2, self.height - CAPTION_H // 2 - 10), self.caption, font=font(round(40 * F), "medium"), fill=(30, 30, 32), anchor="mm")
        rgb = out.convert("RGB")
        self.frames.extend([rgb] * n)

    # ---- building blocks ----
    def hold(self, seconds: float, caption: str | None = None) -> None:
        if caption is not None:
            self.caption = caption
        self.emit(n=max(1, round(seconds * LINGER * FPS)))

    def repaint(self, new: Image.Image, flash: bool, fingers=(), ripple_at=None) -> None:
        """What the panel does: a full refresh flashes (black, then the new picture); a partial one swaps with a brief ghost."""
        old = self.screen
        steps = ([invert(old), solid(old, 0), solid(old, 0), invert(new), solid(old, 255)] if flash
                 else [Image.blend(old.convert("L"), new.convert("L"), 0.45).point(lambda v: int(v * 0.85)),
                       Image.blend(old.convert("L"), new.convert("L"), 0.85)])
        for i, s in enumerate(steps):
            rip = [(ripple_at, 30 + 7 * (i + 3), max(0, 200 - 30 * (i + 3)))] if ripple_at else []
            self.emit(s, fingers=fingers if i < 2 else (), ripples=rip)
        self.screen = new

    def tap(self, vx: float, vy: float, new: Image.Image | None, flash: bool = False, caption: str | None = None,
            after: float = 1.4) -> None:
        if caption is not None:
            self.caption = caption
        p = self.point(vx, vy)
        for i in range(4):
            self.emit(fingers=[p], ripples=[(p, 30 + 6 * i, 200 - 10 * i)])
        if new is not None:
            self.repaint(new, flash, fingers=[p], ripple_at=p)
        self.hold(after)

    def swipe(self, a: tuple[float, float], b: tuple[float, float], new: Image.Image, caption: str | None = None) -> None:
        if caption is not None:
            self.caption = caption
        pa, pb = self.point(*a), self.point(*b)
        n = 10
        for i in range(n + 1):
            t = i / n
            p = (pa[0] + (pb[0] - pa[0]) * t, pa[1] + (pb[1] - pa[1]) * t)
            self.emit(fingers=[p], trail=(pa, p))
        self.repaint(new, flash=True)
        self.hold(1.2)

    def press(self, points: list[tuple[float, float]], seconds: float, new: Image.Image | None, caption: str | None = None,
              flash: bool = True) -> None:
        """One finger (rotate, exit) or two fingers (screen mirror) held: a ring fills while the hold counts."""
        if caption is not None:
            self.caption = caption
        ps = [self.point(*q) for q in points]
        n = round(seconds * FPS)
        for i in range(n):
            self.emit(fingers=ps, ring=(i + 1) / n)
        if new is not None:
            self.repaint(new, flash, fingers=ps)

    def turn_device(self, caption: str | None = None) -> None:
        """Turn the Kindle from landscape (chin on the left) to portrait, keeping the picture just painted."""
        if caption is not None:
            self.caption = caption
        n = 14
        for i in range(1, n + 1):
            t = i / n
            ease = t * t * (3 - 2 * t)
            self.emit(rot=90 * ease)
        self.landscape = False
        self._cache.clear()
        self.emit()

    def write(self, gif_width: int = SIDE) -> None:
        if SITE["on"]:   # a website's copy: MP4 only, into --out
            return self._write_site()
        WORK.mkdir(parents=True, exist_ok=True)
        tmp = WORK / self.name
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        for i, f in enumerate(self.frames):
            f.save(tmp / f"{i:04d}.png", compress_level=1)
        OUT.mkdir(parents=True, exist_ok=True)
        mp4, gif = OUT / f"{self.name}.mp4", OUT / f"{self.name}.gif"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-framerate", str(FPS), "-i", str(tmp / "%04d.png"),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-preset", "slow", "-movflags", "+faststart",
                        str(mp4)], check=True)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-framerate", str(FPS), "-i", str(tmp / "%04d.png"), "-vf",
                        f"fps=15,scale={gif_width}:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=256:stats_mode=diff[p];"
                        "[b][p]paletteuse=dither=none:diff_mode=rectangle", "-loop", "0", str(gif)], check=True)
        shutil.rmtree(tmp, ignore_errors=True)
        kb = lambda p: f"{p.stat().st_size // 1024} KB"   # noqa: E731
        print(f"  {mp4.relative_to(ROOT)} ({kb(mp4)}), {gif.relative_to(ROOT)} ({kb(gif)}), {len(self.frames) / FPS:.1f} s")


    def _write_site(self) -> None:
        WORK.mkdir(parents=True, exist_ok=True)
        tmp = WORK / self.name
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        for i, f in enumerate(self.frames):
            f.save(tmp / f"{i:04d}.png", compress_level=1)
        out = SITE["out"]
        out.mkdir(parents=True, exist_ok=True)
        mp4 = out / f"{self.name}.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-framerate", str(FPS), "-i", str(tmp / "%04d.png"),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-preset", "slow", "-movflags", "+faststart",
                        str(mp4)], check=True)
        shutil.rmtree(tmp, ignore_errors=True)
        print(f"  {mp4} ({mp4.stat().st_size // 1024} KB), {len(self.frames) / FPS:.1f} s")


SITE = {"on": False, "out": ROOT / "docs" / "media"}   # --site: the personal-website variant (see the module docstring)


def say(readme: str, site: str) -> str:
    """A caption: the README's, or the website's first-person one."""
    return site if SITE["on"] else readme


# ---- the clips ---------------------------------------------------------------------------------------------------------------
RIGHT = (880, 560)   # a tap on the right half: the next view


def shot(hub: Hub, mode: str, landscape: bool = True) -> Image.Image:
    png, _ = hub.frame(mode, landscape, False)
    return frame_of(png, landscape)


def menu_shot(step: int, air: bool = False) -> Image.Image:
    """The Control Center as the Kindle paints it: the menu picture, then the PC / Mac states over it (on the PC, the Mac answering)."""
    im = Image.open(io.BytesIO(menu.render(True, step, air, False))).convert("L")
    for who, state in (("pc", "showing"), ("mac", "switch")):
        png, x, y = menu.render_use_button(who, state, True, False)
        im.paste(Image.open(io.BytesIO(png)).convert("L"), (x, y))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return ms.upright(buf.getvalue(), True)


def menu_center(name: str) -> tuple[float, float]:
    for line in menu.layout_lines():
        o, n, x0, y0, x1, y1 = line.split()
        if o == "landscape" and n == name:
            return (int(x0) + int(x1)) / 2, (int(y0) + int(y1)) / 2
    raise KeyError(name)


def clip_tour(hub: Hub) -> Clip:
    c = Clip("tour")
    c.screen = shot(hub, "performance")
    c.hold(1.6, "Live PC stats: FPS, frame pacing, temperatures")
    c.tap(*RIGHT, shot(hub, "weather"), caption=say("Tap the right side for the next view", "I tap the right side for the next view"), after=1.8)
    hub.set_cal_view("week")
    c.tap(*RIGHT, shot(hub, "calendar"), caption=say("Your week, with the forecast", "My week, with the forecast"), after=1.8)
    c.tap(*RIGHT, shot(hub, "bus"), caption="Live buses and arrivals", after=1.8)
    if SITE["on"]:
        hub.set_cal_view("assignments")
        c.tap(*RIGHT, shot(hub, "calendar"), caption="My CarmenCanvas assignments, soonest first", after=2.5)
        hub.set_cal_view("week")
    else:
        c.tap(*RIGHT, shot(hub, "claude"), caption="What Claude Code is doing", after=1.8)
    return c


def clip_canvas(hub: Hub) -> Clip:
    """(website) The Calendar tab's Canvas assignments, then the same due dates on the Day timeline."""
    c = Clip("canvas")
    hub.set_cal_view("week")
    c.screen = shot(hub, "calendar")
    c.hold(1.6, "My week of classes, with the forecast")
    for view, (x, y), cap, after in (("assignments", (857, 52), "One tap pulls in my CarmenCanvas assignments", 3.2),
                                     ("day", (142, 52), "Due dates land on my day timeline too", 2.6)):
        hub.cal_tap(True, x, y)
        c.tap(x, y, shot(hub, "calendar"), caption=cap, after=after)
    hub.set_cal_view("week")
    return c


def clip_control_center(hub: Hub) -> Clip:
    c = Clip("control-center")
    c.screen = shot(hub, "weather")
    c.hold(1.0, "Swipe down from the top for the Control Center")
    step = 10
    c.swipe((500, 15), (500, 330), menu_shot(step))
    for _ in range(3):
        step += 1
        c.glow = min(1.0, c.glow + 0.33)
        c.tap(*menu_center("bright_plus"), menu_shot(step), caption="Brightness, in 17 steps", after=0.5)
    c.hold(0.6)
    c.tap(*menu_center("airplane"), menu_shot(step, True), caption="Airplane mode, rotate, USB drive, PC or Mac", after=1.2)
    c.tap(*menu_center("close"), shot(hub, "weather"), flash=True, caption="Back to the dashboard", after=1.5)
    return c


def clip_calendar(hub: Hub) -> Clip:
    c = Clip("calendar")
    hub.set_cal_view("week")
    c.screen = shot(hub, "calendar")
    c.hold(1.4, "One calendar tab, four views")
    for view, (x, y), cap in (("day", (142, 52), "Day: an hourly timeline"), ("agenda", (617, 52), "Reminders, grouped by when they're due"),
                              ("assignments", (857, 52), "Canvas assignments"), ("week", (380, 52), "And back to the week")):
        hub.cal_tap(True, x, y)
        c.tap(x, y, shot(hub, "calendar"), caption=cap, after=1.6)
    return c


def clip_claude(cfg: dict) -> Clip:
    def view(**k):
        with patch.object(mock, "claude", lambda *a, **kw: ms.REAL_CLAUDE(**k)):
            return shot(Hub(cfg, use_mock=True, host="pc"), "claude")
    c = Clip("claude")
    c.screen = view()
    c.hold(1.8, "Claude Code is working on your computer")
    c.repaint(view(pending=True), flash=True)
    c.hold(2.2, "It asks for permission: the Kindle shows the command")
    allow = modes_claude.button_boxes(True)["allow"]
    vx, vy = (allow[0] + allow[2]) / 2 / 1448 * 1000, (allow[1] + allow[3]) / 2 / 1072 * 1000
    c.tap(vx, vy, view(answered="allow"), flash=True, caption="Tap Allow (or Deny) right on the Kindle", after=2.2)
    return c


def clip_rotate(hub: Hub) -> Clip:
    c = Clip("rotate", height=1500)
    c.screen = shot(hub, "weather")
    c.hold(1.0, "Hold one finger for 3 seconds to rotate")
    c.press([(500, 500)], 2.2, shot(hub, "weather", landscape=False))
    c.hold(0.4)
    c.turn_device("Every view has a portrait layout")
    c.hold(1.4)
    c.tap(880, 560, shot(hub, "day", landscape=False), caption="Taps follow the new orientation", after=1.6)
    return c


def clip_bus(hub: Hub) -> Clip:
    c = Clip("bus")
    c.screen = shot(hub, "bus")
    c.hold(1.6, "Live buses on the map, next arrivals below")
    data = hub._bus_snapshot()
    ctx = Ctx(hub.cfg, hub._now(), True, bus=data)
    target = None
    for y in range(80, 560, 6):          # find a stop on the map the way a finger would: the first spot the view says is a stop
        for x in range(40, 960, 6):
            hit = modes_bus.hit_cluster(ctx, data, x, y)
            if hit is not None and any(s.id in [str(v) for v in hub.cfg["bus"]["stops"]] for s in getattr(hit, "stops", [])):
                target = (x, y)
                break
        if target:
            break
    if target is None:
        for y in range(80, 560, 6):
            for x in range(40, 960, 6):
                if modes_bus.hit_cluster(ctx, data, x, y) is not None:
                    target = (x, y)
                    break
            if target:
                break
    if target:
        hub.bus_tap(True, *target)
        c.tap(*target, shot(hub, "bus"), caption="Tap any stop to see what is coming", after=2.4)
        hub.bus_tap(True, *target)
        c.tap(*target, shot(hub, "bus"), caption="Tap it again to close", after=1.4)
    return c


def clip_mirror(hub: Hub) -> Clip:
    c = Clip("mirror")
    c.screen = shot(hub, "performance")
    c.hold(1.0, "Hold two fingers for 3 seconds...")
    with patch.object(screen.sys, "platform", "win32"):
        mirror = shot(hub, "screen")
    c.press([(380, 500), (620, 500)], 2.2, mirror, caption="Hold two fingers for 3 seconds...")
    c.hold(2.4, "...to mirror your PC's screen in 16 greys")
    c.press([(380, 500), (620, 500)], 2.2, shot(hub, "performance"), caption="The same hold takes you back")
    c.hold(1.2)
    return c


def clip_performance(hub: Hub) -> Clip:
    """Performance while a game runs (stats changing every few seconds), then the game ends and the slots switch to apps + music."""
    import math
    from collections import deque
    from dataclasses import replace
    from inkdock import canvas
    from inkdock.hub import MODES
    from inkdock.pc_collect import HISTORY
    s0, h0, f0 = mock.pc_sample()

    def frame(k: int, playing: bool) -> Image.Image:
        n = HISTORY
        hist = {
            "cpu_util": deque((38 + 22 * math.sin((i + 6 * k) / 9) + 6 * math.sin((i + k) / 2.3) for i in range(n)), maxlen=n),
            "gpu_util": deque((min(99, 84 + 12 * math.sin((i + 6 * k) / 14) + 3 * math.sin(i / 1.7)) if playing or i < n - 8 * k
                               else 12 + 4 * math.sin(i / 3) for i in range(n)), maxlen=n),
            "cpu_temp": deque((56 + 5 * math.sin((i + 6 * k) / 11) for i in range(n)), maxlen=n),
            "gpu_temp": deque((65 + 4 * math.sin((i + 6 * k) / 13) for i in range(n)), maxlen=n),
            "ram": deque((51 + 3 * math.sin((i + 6 * k) / 20) for i in range(n)), maxlen=n),
            "down": deque((abs(math.sin((i + 6 * k) / 7)) * 14000 for i in range(n)), maxlen=n),
            "up": deque((abs(math.sin((i + 6 * k) / 5)) * 1800 for i in range(n)), maxlen=n),
        }
        fps = [144, 139, 147, 141][k % 4]
        series = [max(3.0, 1000 / fps + 0.35 * math.sin((i + 13 * k) / 1.9)) for i in range(240)]
        for i in ((40 + 25 * k) % 240, (130 + 25 * k) % 240):
            series[i] = 19.0 + 3 * (k % 2)
        sample = replace(s0, cpu_util=[34, 41, 37, 45][k % 4], gpu_util=[96, 94, 97, 95][k % 4] if playing else 11,
                         cpu_temp=[58.4, 59.1, 60.2, 59.6][k % 4], cpu_temp_now=[61, 62, 63, 61][k % 4],
                         gpu_temp=[66.2, 67.0, 67.8, 67.3][k % 4] if playing else 49.0, gpu_hotspot=[81, 82, 83, 82][k % 4],
                         net_down_kbs=[11800, 9400, 13200, 10100][k % 4], net_up_kbs=[1450, 1300, 1720, 1180][k % 4])
        fs = replace(f0, fps=fps, avg_ms=1000 / fps, low1=[118, 112, 121, 115][k % 4], low01=[44, 47, 41, 45][k % 4],
                     jitter_ms=[0.42, 0.51, 0.38, 0.47][k % 4], stutters=3 + k // 2, series=series)
        ctx = replace(hub._ctx("performance", True), sample=sample, hist=hist, frames=fs if playing else None, fps_idle=not playing,
                      top_procs=None if playing else [("Example Browser", 6.0, 3.1e9), ("Example Editor", 3.0, 1.5e9),
                                                       ("Example Player", 1.0, 4.1e8)])
        return ms.upright(canvas.finish(MODES["performance"](ctx)), True)

    c = Clip("performance")
    c.screen = frame(0, True)
    c.hold(1.6, "While you game: FPS, load and temperatures")
    for k in (1, 2, 3):
        c.repaint(frame(k, True), flash=False)
        c.hold(1.4, "Frame pacing: 1 % / 0.1 % lows, jitter, stutters" if k >= 2 else None)
    c.repaint(frame(3, False), flash=True)
    c.hold(2.4, "No game: the busiest apps and what is playing")
    return c


CLIPS = {"tour": clip_tour, "performance": clip_performance, "control-center": clip_control_center, "calendar": clip_calendar, "claude": None,
         "rotate": clip_rotate, "bus": clip_bus, "mirror": clip_mirror, "canvas": clip_canvas}
README_CLIPS = [n for n in CLIPS if n != "canvas"]   # (canvas is the website's)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clips", nargs="*", help=f"which clips (default: all): {', '.join(CLIPS)}")
    ap.add_argument("--cover"); ap.add_argument("--track"); ap.add_argument("--artist"); ap.add_argument("--album")
    ap.add_argument("--bus-config"); ap.add_argument("--bus-stops", nargs=2); ap.add_argument("--bus-bounds", nargs=4); ap.add_argument("--bus-snapshot")
    ap.add_argument("--desktop", help="a screenshot for the screen mirror instead of the synthetic editor")
    ap.add_argument("--site", action="store_true", help="the personal-website variant: first-person captions, MP4 only, into --out")
    ap.add_argument("--out", help="with --site: the folder for the MP4s")
    args = ap.parse_args()
    if args.site:
        if not args.out:
            raise SystemExit("--site needs --out <folder>")
        SITE.update(on=True, out=Path(args.out).expanduser().resolve())
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg is needed (macOS: brew install ffmpeg; Windows: winget install ffmpeg)")
    bad = [n for n in args.clips if n not in CLIPS]
    if bad:
        raise SystemExit(f"unknown clip(s): {bad}; choose from {list(CLIPS)}")
    ms.TRACK.update({k: v for k, v in (("cover", args.cover), ("title", args.track), ("artist", args.artist),
                                        ("album", args.album)) if v})
    cfg = ms.gallery_config()
    live = ms.live_bus(args) if args.bus_config else None
    patches = ms.data_patches() + ([ms.desktop_patch(args.desktop)] if args.desktop else [])
    if live:
        cfg = {**cfg, "bus": live[0]}
        patches.append(patch.object(mock, "bus", lambda: live[1]))
    for p in patches:
        p.start()
    try:
        hub = Hub(cfg, use_mock=True, host="pc")
        if live:
            hub.cfg = cfg
        for name in args.clips or (list(CLIPS) if args.site else README_CLIPS):
            clip = clip_claude(cfg) if name == "claude" else CLIPS[name](hub)
            clip.write()
    finally:
        for p in reversed(patches):
            p.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
