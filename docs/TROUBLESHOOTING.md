# Troubleshooting

Start with the control panel's **Fix / Resume** button on the computer the Kindle is plugged into. It checks the cable, the
adapter address, drive mode, Kindle traffic and calendar permission, and repairs what it can.

To read the Kindle's own log: *swipe down → USB drive*, then open `inkdock/inkdock.log` on the drive (and `diag.log` after running
`inkdock/tools/dashboard-test.sh`). On the computer: `logs/server.log`.

## The Kindle shows nothing / its normal home screen

| Check | Fix |
|---|---|
| Did you tap **InkDock** since the Kindle last rebooted? | Tap it. A reboot always returns the Kindle to normal. |
| Is the server running? (`logs/server.log`, or the control panel loads) | Start it: the InkDock app, `python -m inkdock serve --wired`, or `--autostart` in the installer |
| Is `inkdock/auto.conf` on the Kindle? | Copy the bundle again ([INSTALL.md](INSTALL.md#2-copy-the-bundle-to-the-kindle)) |
| The computer keeps the Kindle mounted as a drive | It leaves the drive alone if `inkdock/keep` exists (*Menu → USB drive* writes it on purpose). Eject by hand; delete `inkdock/keep` first if you're done copying files. |
| Windows says "There's a problem with this drive" | Click the notification → *Scan and fix*, or run `scripts\fix-kindle-drive.bat` (admin). Common after unplugging without ejecting. |

## The Kindle shows a "no signal" screen or an old picture

`inkdock.log` shows `fetch ... rc=28` (timeout) or `rc=7` (refused):

* **Windows forgot the cable address.** Windows sometimes treats the replugged Kindle as a new adapter. Run `scripts\wired-setup.bat`
  (admin) again.
* **macOS:** check the address: `networksetup -getinfo "RNDIS/Ethernet Gadget"` should show `192.168.15.200`.
* **A VPN** with a kill switch or full tunnel can swallow the cable network. Turn it off, or allow local network access in the VPN.
* **The firewall** blocked port 8443: re-run `wired-setup.bat` (Windows). On a Mac, allow Python if the firewall asks.

Other curl codes: `rc=60` = certificate mismatch (the Kindle's `wired.pem` is not this computer's `secrets/wired/server.pem`. Copy
the bundle again, or copy `secrets/` from the computer that made it); `rc=22` = token mismatch (same fix).

## It starts the "away" profile (static pictures) instead of the live view
The Kindle trusts the computer's "I'm here" note for 5 minutes only. If you ejected long after plugging in, it falls back. Run
`python -m inkdock handback` while the Kindle is mounted (fresh note + eject), or unplug and replug.

## Taps go to the wrong place / nothing reacts
See [KINDLE-MODELS.md → If taps land in the wrong place](KINDLE-MODELS.md#if-taps-land-in-the-wrong-place). If taps also open
things in the frozen Kindle UI underneath, install KOReader (the dashboard uses its `luajit` to take the touchscreen exclusively).

## The picture is smeared / ghosted
*Menu → Refresh* does a deep clean (black, white, picture). One also runs every night at `DEEP_CLEAN_HOUR`. Lower
`FULL_REFRESH_SECONDS` in the profile for more frequent full flashes.

## Getting the stock Kindle UI back
* **Hold one finger 7 s** on the dashboard, or *Menu → Exit*. The stock UI takes up to ~30 s to come back.
* Unplug the cable. After 15 s the Kindle returns to normal by itself.
* Stuck on a black or frozen screen: **hold the power button ~40 s** to reboot. Nothing the dashboard does survives a reboot.
* To stop it starting by itself when docked: delete `inkdock/auto.conf` on the Kindle, or run `inkdock/tools/dashboard-stop.sh`.

## Pictures don't show a change you just made
The server keeps running the code it started with. After editing anything under `inkdock/` (or `git pull`), restart it: control panel →
**Restart**, or stop and start `serve --wired`. Kindle-side files (`inkdock.sh`, the menu pictures) need a copy to the Kindle ([INSTALL.md → Updating](INSTALL.md#updating)).

## PC values show "–"
* Temperatures: MSI Afterburner must be running with the sensors ticked under *Settings → Monitoring* (or LibreHardwareMonitor's web server on).
* FPS: PresentMon path set in `[pc] presentmon`, and the server elevated or your user in *Performance Log Users*.

## Calendar is empty (Mac)
Run `scripts/grant-calendar.command` and click **Allow** for Calendars and Reminders. `python -m inkdock check-calendar` prints counts only.
