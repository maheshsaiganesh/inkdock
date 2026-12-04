<div align="center">

# InkDock

**Turn a jailbroken Kindle into an always-on e-ink dashboard for your PC or Mac.**

Mirror your PC's screen · a desktop app to run it all · live bus stops · FPS and system stats while you game.<br>
Plus Claude Code with tap-to-approve, weather and now playing, and your calendar. Like iPhone StandBy, on paper.

[![Tests](https://github.com/maheshsaiganesh/inkdock/actions/workflows/tests.yml/badge.svg)](https://github.com/maheshsaiganesh/inkdock/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![Windows | macOS](https://img.shields.io/badge/host-Windows%20%7C%20macOS-555)
![Kindle firmware 5.x](https://img.shields.io/badge/Kindle-jailbroken%2C%20firmware%205.x-222)

<img src="docs/media/tour.gif" alt="Tapping through the views on a Kindle: PC stats, weather with now playing, the week, live buses, Claude Code" width="860">

[Highlights](#highlights) · [Everything else](#everything-else) · [Quick start](#quick-start) · [Compatibility](#compatibility) · [Documentation](#documentation) · [How it works](#how-it-works) · [Contributing](#contributing)

</div>

---

Your computer draws every picture; the Kindle only downloads it and paints it with its built-in `eips`. So the Kindle runs
nothing heavy, sips battery, and works over a **plain USB cable** (no Wi-Fi at all) or wirelessly through **Tailscale**.
Unplug it and it is a normal Kindle again after 15 seconds.

## Highlights

<table>
<tr>
<td width="55%"><img src="docs/media/mirror.gif" alt="Holding two fingers mirrors the PC's screen on the Kindle, and the same hold goes back"></td>
<td>

### Screen mirror

Hold two fingers on the Kindle for 3 seconds and it shows your **PC's screen** in 16 greys. Keep an eye on a long build,
a render or a download from across the desk. Tap or pinch to zoom, drag to move, and the same hold takes you back.
Dark themes are turned into dark-on-paper automatically.
</td>
</tr>
<tr>
<td width="55%"><img src="docs/images/control-panel-dashboard.png" alt="The InkDock app: a live preview of the Kindle and the order of its views"></td>
<td>

### The InkDock app

A control panel for **Windows and macOS** (an app on the Mac, Start-menu shortcuts on Windows):

- a **live preview** of every view, exactly as the Kindle will show it, and *Show on Kindle* to pin one
- **drag-and-drop** order for the views your taps visit
- **every setting**, applied immediately ([Settings tab](docs/images/control-panel-settings.png))
- **health checks with one-click repair**, a security self-check, and the Kindle's files and log
  ([System tab](docs/images/control-panel-system.png))
</td>
</tr>
<tr>
<td width="55%"><img src="docs/media/bus.gif" alt="Tapping a stop on the live Ohio State bus map shows its arrivals"></td>
<td>

### Live bus stops

Your campus or city buses **live on a street map**: every route, every bus with its heading, and the next arrivals at your
two stops. **Tap any stop on the map** to see what is coming there; tap again to close. Shown: the Ohio State campus,
with the stops by the Ohio Union.
</td>
</tr>
<tr>
<td width="55%"><img src="docs/media/performance.gif" alt="The Performance view updating while a game runs, then showing the busiest apps and the song that is playing"></td>
<td>

### Performance

While you game: **FPS and frame pacing** (1% / 0.1% lows, jitter, stutters, via PresentMon), CPU and GPU load and
temperatures, RAM and network, repainted every few seconds. When the game ends, the same panels show your busiest apps and
what is playing. On a Mac: battery and charger, thermal state, memory pressure and top apps.
</td>
</tr>
</table>

## Everything else

Click one to open it; its clip plays when it opens.

<details>
<summary><b>Claude Code on your desk</b>: approve Claude's requests by tapping Allow or Deny on the Kindle</summary>
<br>

The task, its plan step, your plan usage and your other sessions. When Claude asks permission to run something, the command
appears on the Kindle and you answer it there. Nothing is ever allowed on its own. A long task, reply or command scrolls: drag up or
down on it. Codex tasks show in the same view. Set up with `python -m inkdock claude-setup`.

<img src="docs/media/claude.gif" width="820" alt="Claude Code asks permission to run a command; tapping Allow answers it">
</details>

<details>
<summary><b>The calendar</b>: Day, Week, Reminders and Assignments in one tab</summary>
<br>

Apple Calendar and Reminders (Mac), any `.ics` feed, and Canvas LMS due dates, with a tappable toggle at the top.

<img src="docs/media/calendar.gif" width="820" alt="Tapping Day, Reminders, Assignments and Week in the calendar toggle bar">
</details>

<details>
<summary><b>Weather and now playing</b>: a big clock, the forecast, and the song that is playing</summary>
<br>

Weather from Open-Meteo (no account or key); the track and its album art from Spotify, your browser, Apple Music or any
Windows media session. Auto mode switches here while music plays.

<img src="docs/images/weather.png" width="820" alt="The weather view with the clock, temperature, forecast and the album art of the song that is playing">
</details>

<details>
<summary><b>The Control Center</b>: swipe down from the top</summary>
<br>

Brightness in 17 steps, airplane mode, refresh, rotate, Flip 180°, USB drive (to copy files) and exit, all on the Kindle.
The PC button follows the link: **PC screen** while the PC is answering, **Back to dashboard** while its screen is mirrored, and
**Reconnect PC** when the PC is not found. With a PC and a Mac, the **PC / Mac** row picks the computer the Kindle gets its pictures
(and its Claude / Codex view) from: the one showing is filled, the other says *tap to switch* when it answers and *not found · tap to
retry* when it does not.

<img src="docs/media/control-center.gif" width="820" alt="Swiping down opens the Control Center; tapping + raises the brightness; airplane mode turns on; the menu closes">
</details>

<details>
<summary><b>Portrait and landscape</b>: hold one finger for 3 seconds to rotate</summary>
<br>

Every view has both layouts, and taps follow the orientation. Hold 7 seconds to give the Kindle its normal screen back.

<img src="docs/media/rotate.gif" width="560" alt="Holding one finger rotates the dashboard; the Kindle turns to portrait">
</details>

<details>
<summary><b>Screenshots of every view</b></summary>
<br>

| | |
|:-:|:-:|
| ![Performance (PC)](docs/images/performance-pc.png) | ![Performance (Mac), portrait](docs/images/performance-mac.png) |
| Performance (PC) | Performance (Mac), portrait |
| ![Calendar week](docs/images/calendar-week.png) | ![Reminders](docs/images/reminders.png) |
| Calendar: week | Reminders |
| ![Assignments](docs/images/assignments.png) | ![Day, portrait](docs/images/calendar-day.png) |
| Canvas assignments | Day view, portrait |
| ![Live buses](docs/images/bus.png) | ![Claude Code asks](docs/images/claude-approval.png) |
| Live buses (Ohio State campus) | Claude Code asks permission |
| ![Screen mirror](docs/images/screen-mirror.png) | ![Control Center](docs/images/control-center.png) |
| Screen mirror | The Control Center |
| ![InkDock app: settings](docs/images/control-panel-settings.png) | ![InkDock app: system](docs/images/control-panel-system.png) |
| The app: Settings | The app: System |

</details>

**Also:** Auto mode picks the view for you (a game, music, Claude working, otherwise your views take turns) · only the changed
parts of the e-ink screen are repainted, with regular full flashes and a nightly deep clean against ghosting · night dimming ·
HTTPS with a pinned certificate and token even on the cable, and the Kindle opens no ports.

<sub>All clips are simulated: every picture is the real renderer's output from made-up data (the bus view uses live public
transit data), and every tap goes through the same code a real tap reaches. MP4 versions are in [`docs/media/`](docs/media).</sub>

## Quick start

**You need:** a jailbroken Kindle ([how](https://kindlemodding.org/jailbreaking/index.html)), its USB cable, a Windows 10/11 PC or a Mac, and
[Python 3.11+](https://www.python.org/downloads/).

**macOS**
```sh
git clone https://github.com/maheshsaiganesh/inkdock.git && cd inkdock
./install.sh --kindle pw3 --autostart --app        # ./install.sh --models lists the Kindle models
```

**Windows** (PowerShell)
```powershell
git clone https://github.com/maheshsaiganesh/inkdock.git; cd inkdock
powershell -ExecutionPolicy Bypass -File install.ps1 -Kindle pw3 -Autostart -App
```

Then copy `dist/inkdock/` to the Kindle's `inkdock/` folder and `dist/documents/InkDock.sh` to its `documents/` folder, eject, and
tap **InkDock** in the Kindle's library. A one-time network step (one admin prompt) is printed by the installer;
[docs/INSTALL.md](docs/INSTALL.md) walks through all of it.

**Just looking?** No Kindle needed:
```sh
.venv/bin/python -m inkdock render weather --mock -o weather.png      # any view, made-up data
```

## Compatibility

| | |
|---|---|
| **Kindle** | Jailbroken, firmware 5.x, with scriptlet support ([Kindle Modding](https://kindlemodding.org/jailbreaking/index.html)). Tested daily on a **Paperwhite 3**; 15 other models have their screen sizes built in and are expected to work ([list and status](docs/KINDLE-MODELS.md)). The Kindle side is a POSIX shell script, so it runs on both `kindlepw2` and `kindlehf` (armhf) firmware. |
| **Windows 10/11** | Full support: cable link, PC sensors, FPS / frame pacing, screen mirror, control panel |
| **macOS** (Apple silicon or Intel) | Full support: cable link, Mac sensors, Apple Calendar + Reminders, control panel |
| **Linux (Untested)** | Previews and the frame server; the cable helpers are Windows/macOS only |

## Documentation

| Guide | |
|---|---|
| [Install](docs/INSTALL.md) | Prerequisites, Windows and Mac setup, first run, updating, uninstalling |
| [Configuration](docs/CONFIGURATION.md) | Weather, calendar sources, Canvas, buses, PC sensors and FPS, Claude Code, the screen mirror |
| [Kindle models](docs/KINDLE-MODELS.md) | Supported models, touch calibration, reporting a model |
| [Wireless](docs/WIRELESS.md) | The Kindle over Tailscale, away from the cable |
| [Troubleshooting](docs/TROUBLESHOOTING.md) | When the Kindle shows nothing or old data, eject problems, getting the stock UI back |
| [Security](SECURITY.md) | The security model and how to report a vulnerability |

## How it works

```
 Windows PC / Mac                                             Kindle (jailbroken)
 ┌──────────────────────────────┐   USB cable as a network    ┌───────────────────────────────┐
 │ python -m inkdock serve        │ ◄── GET /frame.png ──────── │ inkdock.sh (POSIX sh, BusyBox)  │
 │  collectors → views → PNG    │ ── 16-grey PNG ───────────► │  eips paints it; touch input  │
 │  control panel (localhost)   │   HTTPS, pinned cert, token │  → next view / menu / taps    │
 └──────────────────────────────┘   (or Tailscale, wireless)  └───────────────────────────────┘
```

When the Kindle appears as a USB drive, the computer leaves it a note and ejects it; the Kindle switches its port to USB networking
and starts pulling pictures. Only changed regions are sent where the Kindle's `eips` supports it.
The Python package is called `inkdock`, and so is the Kindle script (`inkdock.sh`).

## Roadmap

- [ ] Reports from more Kindle models ([help wanted](docs/KINDLE-MODELS.md#reporting-a-model))
- [x] A [KPM](https://kindlemodding.org/kindle-dev/kpm/) package for the Kindle side ([docs/KPM.md](docs/KPM.md))
- [ ] On-device pairing instead of copying files
- [ ] Windows: an end-to-end run of the installer and control panel on more PCs
- [ ] More data sources (Home Assistant, GitHub notifications, ...)

## Contributing

Issues and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md).
The test suite needs no Kindle: `bash tests/run_all.sh`. The screenshots and clips above are generated by
`scripts/make_screenshots.py` and `scripts/make_demos.py`.

## Acknowledgements

Built on the work of the [Kindle Modding](https://kindlemodding.org) community (jailbreaks, scriptlets, KPM) and the
[MobileRead](https://www.mobileread.com/forums/forumdisplay.php?f=150) Kindle developers, [KOReader](https://github.com/koreader/koreader),
[Tailscale](https://github.com/tailscale/tailscale), [Intel PresentMon](https://github.com/GameTechDev/PresentMon),
[Stats](https://github.com/exelban/stats), [Open-Meteo](https://open-meteo.com), [OpenStreetMap](https://www.openstreetmap.org/copyright),
[Pillow](https://python-pillow.org), [psutil](https://github.com/giampaolo/psutil) and the [Poppins](https://github.com/itfoundry/Poppins) font.
Full list with licenses: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Find more Kindle mods on [Kindle Mod Shelf](https://kindlemodshelf.me).

## License

[MIT](LICENSE). Not affiliated with Amazon; "Kindle" is a trademark of Amazon.com, Inc. Jailbreaking your Kindle is at your own risk.
