# Kindle models

The computer draws every view on one design canvas (1072 × 1448, portrait: the Paperwhite 3's panel) and scales the finished picture to your Kindle's panel
before sending it. All supported panels are within about 1.5 % of that shape, so nothing looks stretched. Taps are measured in
per-mille of the screen, not pixels, so menus and buttons line up on every size.

Set your model once: `install.sh --kindle <name>`, `install.ps1 -Kindle <name>`, or in `config.toml`:

```toml
[display]
kindle = "pw5"
# panel = "1236x1648"     # instead of `kindle`, for a model that is not listed: the portrait panel size in pixels
```

Then rebuild and recopy the bundle (`python -m inkdock setup`, then copy `dist/` to the Kindle as in [INSTALL.md](INSTALL.md)).
`python -m inkdock models` prints this list.

| Name | Model | Panel (portrait) | Status |
|---|---|---|---|
| `pw1` | Kindle Paperwhite (5th gen, 2012) | 758 × 1024 | expected to work, unverified |
| `pw2` | Kindle Paperwhite 2 (6th gen, 2013) | 758 × 1024 | expected to work, unverified |
| `kt2` | Kindle (7th gen, 2014) | 600 × 800 | expected to work, unverified (no frontlight) |
| `voyage` | Kindle Voyage (2014) | 1072 × 1448 | expected to work, unverified |
| `pw3` | **Kindle Paperwhite 3 (7th gen, 2015)** | 1072 × 1448 | **tested daily** (the default) |
| `kt3` | Kindle (8th gen, 2016) | 600 × 800 | expected to work, unverified (no frontlight) |
| `oasis1` | Kindle Oasis (8th gen, 2016) | 1072 × 1448 | expected to work, unverified |
| `oasis2` | Kindle Oasis 2 (9th gen, 2017) | 1264 × 1680 | expected to work, unverified |
| `pw4` | Kindle Paperwhite 4 (10th gen, 2018) | 1072 × 1448 | expected to work (same panel as the tested PW3), unverified |
| `kt4` | Kindle (10th gen, 2019) | 600 × 800 | expected to work, unverified |
| `oasis3` | Kindle Oasis 3 (10th gen, 2019) | 1264 × 1680 | expected to work, unverified |
| `pw5` | Kindle Paperwhite 5 (11th gen, 2021) | 1236 × 1648 | expected to work, unverified |
| `kt5` | Kindle (11th gen, 2022) | 1072 × 1448 | expected to work, unverified |
| `scribe` | Kindle Scribe (2022) | 1860 × 2480 | expected to work, unverified (the pen is ignored) |
| `pw6` | Kindle Paperwhite (12th gen, 2024) | 1264 × 1680 | expected to work, unverified |
| `colorsoft` | Kindle Colorsoft (2024) | 1264 × 1680 | expected to work in greyscale, unverified |

"Expected to work" means: same firmware family (5.x), the same `eips`, `lipc` and `/proc/bus/input` the dashboard uses, and the
picture and touch handling are covered by the automated tests at that size. It has **not** been run on that hardware yet. Whether a
model can be jailbroken depends on its firmware version, not on this project: check <https://kindlemodding.org>.

## What adapts by itself

* **Picture size:** from `[display] kindle` / `panel` (the bundle writes `PANEL_W` / `PANEL_H` into the Kindle's profile, and the
  computer scales every frame and menu screen to it).
* **Touchscreen:** `TOUCH_DEVICE=auto` reads `/proc/bus/input/devices` and picks the device whose name says touch (`cyttsp`,
  `zforce`, `pt_mt`, `elan`, ...) and not the pen, buttons or sensors. The choice is logged as `touch: /dev/input/eventN (name)`.
* **Partial paints:** used only if this Kindle's `eips` can paint at an offset (checked at start, logged as `region paints: on/off`).
* **Frontlight:** models without one simply ignore the brightness buttons.

## If taps land in the wrong place

Every tap is logged with its raw coordinates in `inkdock/inkdock.log` on the Kindle (read it after *Menu → USB drive*). Tap the four
corners, read the log, and set these in the profile file on the Kindle (`inkdock/wired.conf`, and `tailnet.conf` if you use it):

| Symptom | Setting |
|---|---|
| left and right are swapped / up and down swapped | `TOUCH_FLIP_X=yes` / `TOUCH_FLIP_Y=yes` |
| taps follow the wrong axis (left/right reacts to up/down) | `TOUCH_SWAP=yes` |
| taps only work on part of the screen | `TOUCH_X_MAX` / `TOUCH_Y_MAX` = the largest raw X / Y you saw at the edges |
| no taps at all | `TOUCH_DEVICE=/dev/input/eventN`: the right N is in `diag.log` under `--- touch` |
| landscape is upside down for how you stand it | `[display] landscape_rotation = 270` in `config.toml` (or Flip 180° in the menu) |

`inkdock/tools/dashboard-test.sh` (run it from kTerm, or copy it into `documents/` and tap it) writes `inkdock/diag.log` with the
firmware version, the touch devices, the framebuffer size and which tools exist. It is the best thing to attach when you report a model.

## Reporting a model

Open an issue with the model, firmware version (*Settings → Device info*), your `diag.log` (it contains no personal data, but look
it over), and whether the picture, taps, swipe menu and rotation worked. A working report moves the model to "tested" above.
