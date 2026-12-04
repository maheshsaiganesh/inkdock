"""Mode registry, shared render context, and layout helpers."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .calendar_src import CalendarData
from .frames import FrameStats
from .mac_collect import MacSample
from .pc_collect import Sample
from .weather import Weather

LANDSCAPE = (1448, 1072)
PORTRAIT = (1072, 1448)
M = 36      # outer margin
GAP = 18    # gap between panels


@dataclass
class Ctx:
    cfg: dict
    now: datetime
    landscape: bool
    sample: Sample | None = None
    hist: dict | None = None
    frames: FrameStats | None = None
    frames_hint: str = ""
    weather: Weather | None = None
    cal: CalendarData | None = None
    media: object | None = None
    notes: list[str] = field(default_factory=list)
    stamp: bool = False   # offline snapshot: show 'updated <time>' in the footer
    top_procs: list | None = None   # idle PC Performance: [(app, cpu %, rss bytes)] busiest first
    fps_idle: bool = False   # PC Performance: no game for a while, so FPS and Frame Pacing give way to other facts
    mac: MacSample | None = None   # set when the host is a Mac: Performance then draws the Mac layout
    bus: object | None = None   # inkdock.bus.BusData snapshot for the bus view
    assign: object | None = None   # inkdock.assignments.AssignmentData snapshot for the assignments view
    bus_pick: str | None = None   # key of the tapped stop group (inkdock.bus.Cluster.key) the bus view shows predictions for
    cal_view: str = "day"   # Calendar tab: which of day|week|agenda|assignments is showing
    claude: object | None = None   # inkdock.claude_state.Snapshot for the Claude view
    task_provider: str = "claude" # selected source in the shared Claude / Codex task view
    task_switch: bool = False     # show the provider selector when both have active sessions
    task_scroll: dict | None = None   # Claude view: {"title": lines, "reading": px} each too-long section is scrolled (a vertical drag)
    screen: object | None = None   # inkdock.screen.Screen for the screen-mirror view
    source_label: str = ""   # Performance: after "PC STATS" / "MAC STATS", e.g. "AUTO" or "MAC ASLEEP" (inkdock/activity.py)
    perf_sources_available: bool = False   # both PC and Mac have fresh Performance readings: show the temporary source selector
    perf_source: str = "pc"   # source currently drawn: pc | mac
    perf_source_setting: str = "auto"   # persistent setting: auto | pc | mac
    perf_override_seconds: int = 0   # time left on a Kindle-selected temporary source override
    size_override: tuple[int, int] | None = None   # render a view into a smaller canvas (the Calendar tab puts its toggle above it)

    @property
    def size(self) -> tuple[int, int]:
        return self.size_override or (LANDSCAPE if self.landscape else PORTRAIT)

    @property
    def units(self) -> dict:
        return self.cfg.get("units", {})

    @property
    def h24(self) -> bool:
        return self.units.get("time_format", "12h") == "24h"


def grid(W: int, H: int, cols: int, row_fracs: list[float], *, top: int = M, bottom: int = M):
    """Return cell(col,row,colspan=1,rowspan=1) -> (x0,y0,x1,y1) for a margin/gap grid."""
    cw = (W - 2 * M - (cols - 1) * GAP) / cols
    avail = H - top - bottom - (len(row_fracs) - 1) * GAP
    total = sum(row_fracs)
    heights = [avail * f / total for f in row_fracs]
    ys = [top]
    for h in heights[:-1]:
        ys.append(ys[-1] + h + GAP)

    def cell(c, r, cs=1, rs=1):
        x0 = M + c * (cw + GAP)
        x1 = x0 + cs * cw + (cs - 1) * GAP
        y0 = ys[r]
        y1 = ys[r + rs - 1] + heights[r + rs - 1]
        return int(x0), int(y0), int(x1), int(y1)

    return cell


def fmt_time(dt: datetime, h24: bool) -> str:
    if h24:
        return dt.strftime("%H:%M")
    s = dt.strftime("%I:%M%p").lstrip("0").lower()
    return s.replace(":00", "").replace("am", "a").replace("pm", "p")
