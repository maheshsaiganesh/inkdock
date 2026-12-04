# Configuration

Everything lives in `config.toml` (created from [`config.example.toml`](../config.example.toml) by the installer, and fully commented
there). Most everyday settings can also be changed in the control panel's **Settings** tab, which applies them immediately. After
editing the file by hand, restart the server (control panel → **Restart**).

`config.toml` and `secrets/` are git-ignored: they hold your location, feeds and tokens. Keep them out of any repository.

## Weather
```toml
[location]
latitude = 51.5
longitude = -0.12
timezone = "Europe/London"
[units]
temperature = "celsius"     # or fahrenheit
```
Weather comes from [Open-Meteo](https://open-meteo.com): free, no account, no key. With latitude and longitude at 0, weather is off.

## Calendar and reminders
| Where | Setting | Gets you |
|---|---|---|
| **Mac** | `[calendar] source = "eventkit"` (the default on macOS) | Apple Calendar **and** Reminders, read-only, no passwords. Filter with `include` / `exclude` / `reminder_lists`. |
| **PC + a Mac** | On the Mac: `python -m inkdock export-calendar --every 300 --out <synced folder>/calendar.json`; on the PC: `source = "snapshot"`, `snapshot = "<same file>"` | Both, synced through OneDrive / iCloud Drive / Dropbox |
| **PC only** | `source = "ics"`, `ics = "https://…/calendar.ics"` | Events from any `.ics` link (Google Calendar "secret address", iCloud public calendar, Outlook published calendar). No reminders. |

`week_start = "monday" | "sunday" | "today"` sets the week view.

## Canvas assignments
In Canvas open **Calendar**, click **Calendar Feed** (bottom right) and copy the `.ics` link into a one-line file `secrets/canvas_feed`.
`python -m inkdock check-assignments` prints counts only to confirm it works. The view lists due dates for the next 30 days
(`[assignments] days_ahead`). The link is private: anyone who has it can read your Canvas calendar, so it lives in `secrets/` and never
appears in logs or pictures.

## Live buses
The bus view works with a **public, keyless JSON transit API** shaped like `<api>/routes/<CODE>` (stops + route shape) and
`<api>/routes/<CODE>/vehicles` (live buses with per-stop predictions). Many university bus systems publish one. For a different
API shape, `inkdock/bus.py` is the one adapter to change.
```toml
[bus]
api = "https://transit.example.edu/v2/bus"
routes = ["R1", "R2"]          # route codes to draw and watch
stops = ["123", "456"]         # your two stops: the A / B panels
# map_bounds = [south, west, north, east]
```
The street map behind the routes is OpenStreetMap, downloaded once into `.cache/tiles`. The API is polled only while the Kindle shows
the view, and only hourly overnight (`quiet_start` / `quiet_end`).

## PC sensors, FPS and frame pacing (Windows)
* **Sensors:** MSI Afterburner's shared memory (keep it running; tick CPU/GPU temperature and usage in its monitoring settings), or
  LibreHardwareMonitor's web server (`[pc] sensors = "lhm"`, `lhm_url`).
* **FPS / frame pacing:** Intel PresentMon. Set `[pc] presentmon = "C:/Tools/PresentMon/PresentMon-2.3.0-x64.exe"`. It needs an
  elevated server or membership of *Performance Log Users*. `fps_ignore` / `fps_only` pick which program counts as "the game".
* **Auto switching** (`[smart]`): a running game → Performance; music → Weather with the track; otherwise `idle_modes` in rotation.
  A Mac has no frame counter, so 35 % GPU load for 30 s counts as a game.

## Now playing
`[nowplaying] prefer = ["spotify", "chrome", "msedge"]` picks the session when several play. Windows reads the system media session.
macOS asks Music / Spotify / your browser via AppleScript (macOS asks permission once per app).

## The Claude Code view
```sh
python -m inkdock claude-setup          # adds hooks to ~/.claude/settings.json (a backup is made); --remove takes them out
```
While Claude Code works on this computer, the Kindle shows the task, plan step, plan usage and other sessions. When Claude asks for
permission, the request appears with **DENY / ALLOW** buttons and your tap on the Kindle answers it. Nothing is ever allowed
automatically. The hook only relays the tap, and everything stays on this computer.

Active local Codex sessions appear in this same view. When both tools are active, tap **CLAUDE** or **CODEX** at the top to switch
the task being shown. Codex session files are read locally from `~/.codex/sessions`; no setup or account data is used. Set
`[codex] enabled = false` to hide Codex, or `[codex] dir = "..."` to use another Codex home.

## Screen mirror (Windows)
Hold **two fingers for 3 s** on the Kindle to show the PC's main display (again to leave). Tap the middle to zoom, pinch to zoom
1-4×, drag to move. `[screen] enabled = false` turns it off entirely (the display is then never captured). `invert = "auto"` makes
dark themes readable on e-ink; `color`, `dither` and `contrast` tune the greys.

## Two computers (PC and Mac)

With a PC and a Mac both running InkDock, turn on `[peer]` on both (same peer token, Tailscale on both; see
`config.example.toml`). Then:

- **Performance comes from either computer.** `[performance] source = "auto"` shows the computer running a game, otherwise the
  one you used most recently; it switches only after the other one has led for 20 seconds. `pc` or `mac` fixes the choice.
  Change the persistent choice in the control panel. When both computers have fresh stats, the Performance screen on the Kindle
  shows PC and Mac buttons; selecting either temporarily overrides Auto for 20 minutes, then Auto resumes.
- **The PC gets Calendar and Reminders straight from the Mac** while the Mac is awake (read every minute). When the Mac is
  asleep, the PC falls back to the synced snapshot (`[calendar] source = "snapshot"`), if you set one up.

The computers only talk to each other while the Kindle is looking at something that needs it, over Tailscale, with the pinned
certificate and the peer token.

When KOReader is installed on the Kindle, the mirror is a **live stream**: one held connection, and a small helper on the Kindle (run by
KOReader's `luajit`) paints only the rectangles that changed. While the display changes they appear in black and white with the
panel's fast DU waveform; once it is still for `[screen] settle` seconds they are repainted in the full 16 greys, and a whole-screen
flash clears the ghosting now and then. Without KOReader (or with `[screen] stream = false`) the mirror sends pictures as before,
painted with KOReader's `fbink` and the fast waveform when it is there. Measurements are written to the Kindle's `inkdock.log`
(`mirror stream: ... paint_ms=... link_kbps=...`).

## Kindle-side settings
The profile files on the Kindle (`inkdock/wired.conf`, `tailnet.conf`) take `KEY=value` lines. They are generated by `setup` / `bundle`;
the useful ones to tweak by hand:

| Key | Default | |
|---|---|---|
| `ORIENTATION` | `landscape` | starting orientation |
| `AIRPLANE` | `off` | `on`: Wi-Fi off while the cable dashboard runs (saves battery) |
| `AUTO_DIM`, `DIM_LEVEL`, `DIM_HOURS` | `yes`, `4`, `23 1 2 6 7` | night dimming schedule (local hours) |
| `FULL_REFRESH_SECONDS` | `600` (`240` on the cable) | how often a full e-ink flash clears ghosting |
| `DEEP_CLEAN_HOUR` | `4` | the nightly black/white/picture clean |
| `TAP_FLASH` | `yes` | `no`: quicker, non-flashing taps |
| `MIRROR_STREAM` | `auto` | `no`: the screen mirror as pictures only (no live stream) |
| `MIRROR_FAST`, `MIRROR_SETTLE` | `du`, `gl16` | the mirror's waveforms while it changes (`du` / `a2`) and once still (`gl16` / `reagl`) |
| `MIRROR_PAINT` | `auto` | `eips`: mirror pictures painted by eips instead of KOReader's fbink |
| `PANEL_W`, `PANEL_H`, `TOUCH_*` | per model | see [KINDLE-MODELS.md](KINDLE-MODELS.md) |

The file is parsed with a whitelist, never executed, so a typo is logged and ignored.
