# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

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
