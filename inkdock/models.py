"""Kindle models: the panel each one has, so the host can send pictures of the right size.

Every view is drawn on one design canvas (1072x1448 portrait, the Paperwhite 3's panel) and `canvas.finish()` scales the finished
picture to the panel named here. All of these panels are close to 3:4, so the scaling never distorts by more than about 1.5 %, and
taps line up on every model: the Kindle reports touches in per-mille of the screen, not in pixels.

Choose one in config.toml:

    [display]
    kindle = "pw5"            # a name from MODELS below (default: pw3)
    # panel = "1236x1648"     # or the exact portrait size, if your model is missing (diag.log prints it)

Panel sizes come from public specifications. Only the Paperwhite 3 has been run on real hardware; the others are expected to work
(same firmware family, same `eips`) but are UNVERIFIED. docs/KINDLE-MODELS.md explains how to check and calibrate one.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

DESIGN = (1072, 1448)   # the canvas every view is drawn on (portrait): the 6" 300 ppi panel of the Paperwhite 3 (and 4)


@dataclass(frozen=True)
class Model:
    name: str
    width: int          # portrait pixels
    height: int
    verified: bool = False


MODELS: dict[str, Model] = {
    "pw1": Model("Kindle Paperwhite (5th gen, 2012)", 758, 1024),
    "pw2": Model("Kindle Paperwhite 2 (6th gen, 2013)", 758, 1024),
    "kt2": Model("Kindle (7th gen, 2014)", 600, 800),
    "voyage": Model("Kindle Voyage (2014)", 1072, 1448),
    "pw3": Model("Kindle Paperwhite 3 (7th gen, 2015)", 1072, 1448, verified=True),
    "kt3": Model("Kindle (8th gen, 2016)", 600, 800),
    "oasis1": Model("Kindle Oasis (8th gen, 2016)", 1072, 1448),
    "oasis2": Model("Kindle Oasis 2 (9th gen, 2017)", 1264, 1680),
    "pw4": Model("Kindle Paperwhite 4 (10th gen, 2018)", 1072, 1448),
    "kt4": Model("Kindle (10th gen, 2019)", 600, 800),
    "oasis3": Model("Kindle Oasis 3 (10th gen, 2019)", 1264, 1680),
    "pw5": Model("Kindle Paperwhite 5 (11th gen, 2021)", 1236, 1648),
    "kt5": Model("Kindle (11th gen, 2022)", 1072, 1448),
    "scribe": Model("Kindle Scribe (2022)", 1860, 2480),
    "pw6": Model("Kindle Paperwhite (12th gen, 2024)", 1264, 1680),
    "colorsoft": Model("Kindle Colorsoft (2024)", 1264, 1680),
}
DEFAULT = "pw3"


def parse_panel(text: str) -> tuple[int, int] | None:
    """"1236x1648" -> (1236, 1648), portrait (the smaller number first); None if it does not look like a sane panel."""
    m = re.fullmatch(r"\s*(\d{3,4})\s*[xX×]\s*(\d{3,4})\s*", str(text or ""))
    if not m:
        return None
    a, b = sorted((int(m.group(1)), int(m.group(2))))
    if a < 400 or b > 4000 or not 0.6 <= a / b <= 0.9:
        return None
    return a, b


def panel(cfg: dict) -> tuple[int, int]:
    """The portrait panel size the config asks for: [display] panel = "WxH" wins over [display] kindle = "<model>"."""
    d = (cfg or {}).get("display", {}) or {}
    if d.get("panel"):
        p = parse_panel(d["panel"])
        if p is None:
            raise SystemExit(f"[display] panel = {d['panel']!r}: expected the portrait size, e.g. \"1236x1648\"")
        return p
    return model(cfg).width, model(cfg).height


def model(cfg: dict) -> Model:
    key = str(((cfg or {}).get("display", {}) or {}).get("kindle", DEFAULT) or DEFAULT).strip().lower()
    if key not in MODELS:
        raise SystemExit(f"[display] kindle = {key!r} is not a known model; choose one of: {', '.join(MODELS)} "
                         "(or set [display] panel = \"WxH\")")
    return MODELS[key]


def table() -> str:
    """The list `python -m inkdock models` prints."""
    rows = [f"  {k:<10} {m.width:>4}x{m.height:<5} {m.name}{'  (tested)' if m.verified else ''}" for k, m in MODELS.items()]
    return "Kindle models ([display] kindle = \"<name>\" in config.toml, or --kindle <name> for bundle):\n" + "\n".join(rows)
