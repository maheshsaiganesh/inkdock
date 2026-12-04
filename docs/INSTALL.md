# Installing InkDock

About 20 minutes the first time. You need:

* a **jailbroken Kindle** on firmware 5.x ([step 0](#0-jailbreak-the-kindle)),
* a **Windows 10/11 PC or a Mac**, with Python 3.11 or newer,
* the Kindle's **USB cable** (a data cable, not a charge-only one).

Nothing in this guide changes the Kindle's system files. Everything lives in one folder on its storage (`inkdock/`) plus one
"book" in its library (`InkDock`), and deleting those removes it completely ([uninstall](#uninstall)).

---

## 0. Jailbreak the Kindle

InkDock needs a jailbreak that lets you **run `.sh` scriptlets from the Kindle's library** (tap a "book" and it runs as
a script). Use the current method for your model and firmware from the community guide at **<https://kindlemodding.org>**
(for example WinterBreak on firmware 5.16.x and older, with the hotfix installed so it survives updates).

Recommended, but optional: install **KOReader** through the jailbreak's package manager. The dashboard borrows its `luajit` to
take the touchscreen exclusively, so taps never reach the frozen Kindle UI underneath. Without KOReader everything still works.

Check your model in [KINDLE-MODELS.md](KINDLE-MODELS.md) and note its short name (`pw3`, `pw5`, `oasis3`, ...).

## 1. Install on the computer

Download the project (`git clone`, or *Code → Download ZIP* on GitHub and unzip it), open a terminal **in that folder**, and run
the installer for your system. It creates a private Python environment in `.venv/`, so it does not touch your system Python.

### macOS

```sh
./install.sh --kindle pw3 --autostart --app
```

### Windows (PowerShell, not as administrator)

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 -Kindle pw3 -Autostart -App
```

Optional answers you can add (all can be changed later in `config.toml` or the control panel):

| macOS / Linux | Windows | What |
|---|---|---|
| `--lat 51.5 --lon -0.12` | `-Lat 51.5 -Lon -0.12` | your location, for the weather (stays on your computer; rounded to ~10 m) |
| `--timezone Europe/London` | `-TimeZone Europe/London` | time zone name |
| `--units metric` | `-Units metric` | °C, km/h, 24 h clock (default: imperial) |
| `--orientation portrait` | `-Orientation portrait` | start in portrait (hold 3 s on the Kindle to rotate any time) |
| `--autostart` | `-Autostart` | start the server automatically whenever the Kindle is plugged in |
| `--app` | `-App` | install the **InkDock** control panel (an app on macOS, Start-menu/Desktop shortcuts on Windows) |

What you get:

* `config.toml`: your settings (git-ignored; never commit it),
* `secrets/`: the token the Kindle sends and the cable certificate it pins (git-ignored; keep private),
* `dist/`: exactly what goes on the Kindle.

> Prefer doing it by hand? `python -m venv .venv`, install `requirements.txt` (Mac) or `requirements-pc.txt` (Windows) into it,
> then `python -m inkdock setup --kindle pw3`. `setup` is safe to run again: it keeps your config, token and certificate and only
> rebuilds `dist/`.

## 2. Copy the bundle to the Kindle

1. Plug the Kindle into the computer. It shows up as a drive called **Kindle**.
2. Copy:
   * `dist/inkdock/` → the Kindle's `inkdock/` folder (create it at the top level of the drive),
   * `dist/documents/InkDock.sh` → the Kindle's `documents/` folder.

   Copy `inkdock/auto.conf` **last**: once it is on the Kindle, your computer hands the Kindle over by itself whenever it appears as a
   drive. On a Mac, use Finder or `cp -X` (no `._` files).
3. **Eject** the Kindle (Finder ⏏ / Windows "Eject"), and leave it plugged in.

> **KPM:** if the Kindle has [KPM](https://kindlemodding.org/kindle-dev/kpm/), you can install the **InkDock** package from it as well.
> It keeps the Kindle client and the library entry up to date; the pairing files above still come from the computer. See [KPM.md](KPM.md).

## 3. One-time network setup for the cable

The dashboard turns the Kindle's USB port into a tiny private network: the Kindle is `192.168.15.244` and your computer is
`192.168.15.200` (these are the Kindle firmware's own defaults). Your computer needs that address once. **This is the only step
that needs administrator rights**, so you run it yourself:

### macOS

Tap **InkDock** on the Kindle once (next step) so the Mac sees the Kindle's network adapter, then:
```sh
sudo networksetup -setmanual "RNDIS/Ethernet Gadget" 192.168.15.200 255.255.255.0
```
macOS has the driver built in. The setting persists across replugs. (The control panel's **Fix / Resume** button can also do this:
it shows the macOS password prompt.)

### Windows

With the Kindle on the cable and the dashboard started (next step), in an **administrator** PowerShell in the project folder:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-rndis-driver.ps1   # the USB network driver, from Windows Update
scripts\wired-setup.bat                                                      # the fixed address + ONE firewall rule for the Kindle only
```
If Windows bound a serial-port driver instead, `wired-setup.bat` tells you how to pick *Remote NDIS Compatible Device* by hand.
Re-run `wired-setup.bat` if the Kindle ever times out after a replug (Windows sometimes forgets the address).

> **VPNs:** a VPN that takes over all traffic (a "kill switch" or full-tunnel mode) can block the cable network. If the Kindle cannot
> reach the computer, try with the VPN off or allow local networks in the VPN's settings.

## 4. First run

1. On the Kindle open the **library** and tap **InkDock**. (Do this once after every Kindle reboot. Jailbroken Kindles have no
   safe boot hook, so the dashboard never starts itself after a reboot.)
2. Within about a minute the Kindle switches to USB networking and the first picture appears.
3. Try the gestures: tap left/right, swipe down from the top-center for the menu, hold 3 s to rotate.

Nothing appears? See [TROUBLESHOOTING.md](TROUBLESHOOTING.md). The Kindle writes `inkdock/inkdock.log` (readable once it is a drive again:
*Menu → USB drive*), and `inkdock/tools/dashboard-test.sh` runs a safe one-shot test that also writes `diag.log`.

## 5. Make it yours

* Open the control panel: the **InkDock** app (Mac) / the Start-menu shortcut (Windows), or `python -m inkdock gui`.
  Reorder the carousel, switch views off, change refresh rates, preview everything.
* Turn on the optional views in `config.toml` ([CONFIGURATION.md](CONFIGURATION.md)): calendar sources, Canvas assignments, buses,
  PC sensors and FPS, the Claude Code view (`python -m inkdock claude-setup`), the screen mirror.
* Want it wireless as well? [WIRELESS.md](WIRELESS.md).

Run the server by hand (instead of `--autostart`) with `python -m inkdock serve --wired`. It waits for the Kindle's cable network to
appear, serves pictures while it is there, and logs to `logs/server.log`.

### Mac extras
* **Calendar and Reminders** are read with Apple's EventKit (read-only). macOS asks for permission the first time. If it never asks,
  double-click `scripts/grant-calendar.command`.
* The Mac shows its own stats (battery, CPU, GPU, thermal state, memory) on the Performance view; FPS needs Windows.

### Windows extras
* **Temperatures and load**: keep **MSI Afterburner** running (tick CPU/GPU temperature and usage under *Settings → Monitoring*),
  or LibreHardwareMonitor with its web server on localhost.
* **FPS and frame pacing**: install Intel **PresentMon** and set `[pc] presentmon = "C:/path/PresentMon-x.y.z-x64.exe"`. It needs
  the server to run elevated, or your user in the *Performance Log Users* group.
* **Now playing** uses Windows' media session (Spotify, browsers, most players).

## Updating

```sh
git pull
./install.sh --kindle pw3          # or: install.ps1 -Kindle pw3   (keeps config, token and certificate)
```
Then restart the server: control panel → **Restart**, or log out and in. If `kindle/inkdock/inkdock.sh` changed, copy the new
`dist/inkdock/inkdock.sh`, `menu.layout`, `menu.sum` and `menu/` to the Kindle (*Menu → USB drive* first; never overwrite `auto.conf`,
`wired.*`, `state/` or `inbox/` on the Kindle), then *Menu → Refresh* on the Kindle loads it. On a Mac `sh scripts/deploy-kindle.sh`
does that copy safely. `scripts/update.sh` (Mac) and `scripts/update.ps1` (Windows) do the pull, install and restart in one go.

## Uninstall

* **Kindle:** delete the `inkdock/` folder and `documents/InkDock.sh`. Nothing else on the device was changed. (Installed with KPM:
  uninstall the InkDock package first, then delete `inkdock/`.)
* **Mac:** `bash scripts/install-mac-autostart.sh --remove`, delete `InkDock.app`, then the project folder. Optionally reset the cable
  address: `sudo networksetup -setdhcp "RNDIS/Ethernet Gadget"`.
* **Windows:** `powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1 -Remove`, delete the InkDock shortcuts and the
  project folder. The firewall rules start with *inkdock* in Windows Defender Firewall if you want them gone.
