# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Screen mirror as a live stream (`/stream`, `[screen] stream`): only the changed rectangles, painted on the Kindle by a small
  LuaJIT helper (KOReader's `luajit`) with the fast DU waveform while the display changes and in 16 greys once it is still.
- Without the stream, mirror pictures are painted with KOReader's `fbink` and the fast waveform (`MIRROR_PAINT`).
- Performance from either computer: with `[peer]` on a PC and a Mac, `[performance] source = "auto"` shows the one running a game,
  otherwise the one used last. When both have fresh stats, PC and Mac buttons on the Kindle override Auto for 20 minutes.
- The PC shows Calendar and Reminders straight from the Mac while the Mac is awake.
- Resting: while nobody is at either computer, the Kindle refreshes less often, caps its frontlight and delays cleaning flashes.
- Codex sessions in the Claude task view.
- Unplugged or left on a power-only charger, a dashboard continues over Wi-Fi on the wireless profile (`WIRELESS_PROFILE`, default
  `tailnet`) until `BATTERY_MIN` %, instead of giving the screen back. `WIRELESS_PROFILE=none` keeps the old behaviour.
- The Control Center's PC button follows the link: **PC screen** while the PC answers, **Back to dashboard** while its screen is
  mirrored, **Reconnect PC** when the PC is not found (Kindle script 20261203.5, with the rebuilt menu pictures).
- A cover for InkDock in the Kindle's library, inline in the scriptlet (`# Icon:`), for the bundle and the KPM package.
- `scripts/make_panel_screenshots.py` renders the control panel screenshots with a connected (synthetic) Kindle.
- The Claude / Codex view scrolls: a long task, reply or request is no longer cut off; drag up or down on it on the Kindle (script
  20261203.6), with a scroll bar beside it. Replies keep up to 6000 characters, commands 2000 and plans 3000.
- Control Center: a **PC / Mac** row picks the computer the Kindle gets its pictures from (Kindle script 20261203.7 and the rebuilt
  menu pictures). Each says *showing*, *tap to switch* (it answers) or *not found · tap to retry*; the choice is kept, Tailscale asks
  that computer first, and from the other computer's cable it continues over Tailscale. The computers tell the Kindle which of them
  answer (`X-InkDock-Computers`, from a `ping` on the peer path every 45 s while the Kindle is asking).
- Control panel: the Carousel offers every view the Kindle can cycle through: Claude / Codex (on: always in the cycle; off: only while an
  agent works, as before), and Reminders, Week and Day on their own (also in the Calendar tab). They start switched off, so a saved
  carousel stays as it was. "On the Kindle" says which computer this is and whether the other one answers; the duplicate "Month"
  preview tab (an old name for Calendar) is gone.
- Control panel: a Resting section (on/off, when, music), the live screen-mirror switch, resting state and the other computer in
  "On the Kindle"; the Claude settings became "AI agents" (Claude Code, Codex). The Mac app gets Edit (copy / paste) and View > Reload.

### Changed
- The mirror notices display changes sooner (`[screen] poll` 0.4 s, `min_interval` 0.3 s).
- Server log lines start with the local time.
- The Kindle never accepts a client update older than the one it runs.
- The install guide's jailbreak step now links to the Kindle Modding guide instead of describing a method.
- `scripts/privacy_check.py --added` judges only the lines a change adds.
- The Kindle's own view changes (its timed carousel, Auto again after a pause) no longer count as someone touching it, so it still rests.
- Widget outlines and the calendar / reminders / assignments / bus rules are two grey steps darker, so they show on e-ink.
- `tests/run_all.sh` runs the auto-watcher scenarios in five parallel groups: a full run takes about 80 s instead of about 5 min.

### Fixed
- Control panel: every view name and setting value is shown capitalized ("Screen mirror", "Auto", "PC", "12-hour"), never as an
  internal name. The README's control panel and Control Center media show the current panel and the PC / Mac row.
- The control panel no longer calls the Kindle's files "not present" while the Kindle is not mounted as a drive.
- The "Performance shows" setting's menu is no longer squeezed to nothing by its help text.
- The change watch no longer gives up when something on the way (seen over Tailscale) drops held requests: it holds for less time.

## [1.1.0] - 2026-12-03

### Added
- A [KPM](https://kindlemodding.org/kindle-dev/kpm/) package of the Kindle side (`scripts/make-kpkg.sh`, [docs/KPM.md](docs/KPM.md)),
  attached to every GitHub release with its SHA-256, ready to submit to the KindleModding package repository.

## [1.0.0] - 2026-12-02

First public release.

### Added
- Views: Performance (PC and Mac, with FPS and frame pacing on Windows), Weather with now playing, a Calendar tab
  (Day / Week / Reminders / Assignments), live buses, Claude Code status with Allow / Deny, and a screen mirror.
- Control Center on the Kindle (brightness, airplane mode, refresh, rotate, flip, USB drive, exit), tap and hold gestures,
  night dimming and e-ink cleaning.
- USB-cable link with a pinned certificate and token; wireless link over Tailscale.
- Control panel for Windows and macOS.
- One-command installers (`install.sh`, `install.ps1`) and `python -m inkdock setup`.
- Support for other Kindle models: frames are scaled to the panel (`[display] kindle`), and the touchscreen is detected automatically.
