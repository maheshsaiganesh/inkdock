# Third-party notices and acknowledgements

InkDock's own code is MIT licensed ([LICENSE](LICENSE)). It stands on the work below. Nothing here is affiliated with
or endorsed by Amazon; "Kindle" is a trademark of Amazon.com, Inc., used here only to say which devices this runs on.

## Shipped in this repository
| Component | Use | License |
|---|---|---|
| [Poppins](https://github.com/itfoundry/Poppins) font (Indian Type Foundry) | every view's typeface (`inkdock/fonts/`) | SIL Open Font License 1.1 ([OFL.txt](inkdock/fonts/OFL.txt)) |

## Installed by `pip` (not copied into this repository)
| Package | Use | License |
|---|---|---|
| [Pillow](https://python-pillow.org) | drawing every picture | MIT-CMU |
| [psutil](https://github.com/giampaolo/psutil) | CPU, memory, network, processes | BSD-3-Clause |
| [cryptography](https://github.com/pyca/cryptography) | the self-signed certificate | Apache-2.0 OR BSD-3-Clause |
| [icalendar](https://github.com/collective/icalendar) | calendar and Canvas feeds | BSD-2-Clause |
| [recurring-ical-events](https://github.com/niccokunzmann/python-recurring-ical-events) (+ x-wr-timezone) | repeating events | LGPL-3.0-or-later (used unmodified, as a library) |
| [PyJWT](https://github.com/jpadilla/pyjwt) | Apple WeatherKit (optional) | MIT |
| [tzdata](https://github.com/python/tzdata) | time zones on Windows | Apache-2.0 |
| [PyWinRT](https://github.com/pywinrt/pywinrt) (`winrt-*`, Windows only) | now playing (media session) | MIT |

## Downloaded at install time / used at run time
| Project | Use | License |
|---|---|---|
| [Tailscale](https://github.com/tailscale/tailscale) | optional wireless link; `bundle tailnet` downloads the official static ARM build, checksum-verified | BSD-3-Clause |
| [KOReader](https://github.com/koreader/koreader) | if installed on the Kindle, its `luajit` holds the touchscreen for the dashboard (nothing of KOReader is shipped) | AGPL-3.0 |
| [Intel PresentMon](https://github.com/GameTechDev/PresentMon) | optional FPS and frame pacing on Windows (installed by you) | MIT |
| [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) | optional PC sensors (installed by you) | MPL-2.0 |
| MSI Afterburner | optional PC sensors, read from its shared memory (installed by you) | freeware |

## Data
* Weather: [Open-Meteo](https://open-meteo.com), licensed [CC BY 4.0](https://open-meteo.com/en/license).
* Bus map backdrop: © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, ODbL; tiles from the OpenStreetMap
  Foundation's tile servers, fetched sparingly and cached, per their [tile usage policy](https://operations.osmfoundation.org/policies/tiles/).
* The bus screenshots and clips show live data from Ohio State University's public campus bus feed.

## Ideas and approaches
* [Kindle Modding](https://kindlemodding.org) (jailbreaks, [scriptlets / SH_Integration](https://github.com/KindleModding/sh_integration),
  [KPM](https://kindlemodding.org/kindle-dev/kpm/)) and the [MobileRead](https://www.mobileread.com/forums/forumdisplay.php?f=150)
  Kindle developer community, whose documentation of `eips`, `lipc` and the input devices made the Kindle side possible.
* [Kindle Mod Shelf](https://kindlemodshelf.me) and [Awesome Kindle](https://github.com/KindleTweaks/Awesome-Kindle), where Kindle mods are collected.
* [Stats](https://github.com/exelban/stats) (MIT): the approach for reading Mac GPU load, temperatures and fans without root.
* Apple's iPhone *StandBy* mode, for the idea of a glanceable docked screen.
* The JSAUX-style faceplate look (hairline graphs, dotted panels, bracketed numbers).

## Images in this repository
The screenshots and clips in `docs/` were rendered by this project from made-up data. The album cover in them (alt-J,
*The Dream*, 2022, shown with the track "Philadelphia") belongs to its rights holders. It is shown only to demonstrate the now-playing card, and is
not covered by this project's license.
