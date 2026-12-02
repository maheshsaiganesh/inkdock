# Contributing

Bug reports, Kindle-model reports ([KINDLE-MODELS.md](docs/KINDLE-MODELS.md#reporting-a-model)), new views and fixes are welcome.

## Layout
```
inkdock/        Python host (3.11+): CLI (__main__), hub (data + rendering), server, cable supervisor, collectors, views (modes_*), control panel (gui.py, gui.html)
kindle/inkdock/inkdock.sh   THE Kindle client (POSIX sh for BusyBox ash)
scripts/      install/autostart helpers for Windows (.ps1/.bat) and macOS (.sh/.command), privacy_check.py, make_screenshots.py, make_demos.py
tests/        run_all.sh; test_host.py (unittest); kindle/ (a harness that runs the REAL inkdock.sh against stubbed Kindle commands)
docs/         user documentation, the README images (docs/images/) and demo clips (docs/media/)
```

## Tests
```sh
bash tests/run_all.sh          # everything: host tests, both Kindle-script suites, the privacy guard (~5 min; Git Bash works on Windows)
.venv/bin/python -m unittest tests.test_host.KindleModels     # one class while iterating
bash --posix -n kindle/inkdock/inkdock.sh                           # syntax check of the Kindle script
```
No Kindle, network or secrets are needed. CI runs the same on Windows and macOS. The gesture suite uses real-time waits and can be
flaky on a loaded machine: rerun once before digging in.

## Rules that keep Kindles safe
* `inkdock.sh` must stay **POSIX sh for BusyBox ash**: no `[[ ]]`, arrays, `local`, process substitution, `${x//a/b}`, fractional `sleep`/`timeout`.
* It must never write to the Kindle's root filesystem or install boot hooks. Everything lives in `/mnt/us/inkdock` and `/tmp/inkdock`.
* It must always give the screen back: keep the EXIT trap that restores the stock UI.
* Never switch the Kindle's USB mode while a computer has it mounted as a drive.

## Looking at your change
Render any view with made-up data and open the PNG:
```sh
python -m inkdock render calendar --mock -o /tmp/cal.png --orient portrait
python scripts/make_screenshots.py           # regenerates docs/images/ (README gallery) from synthetic data
python scripts/make_demos.py                 # regenerates the demo clips in docs/media/ (needs ffmpeg)
```

## Privacy
Never commit personal data: names, emails, locations or coordinates, hostnames, serial or MAC numbers, home paths, tokens, keys,
certificates, logs or calendar data. Run `python scripts/privacy_check.py --staged` before every commit. To guard your own strings
too, list them (one regex per line) in the git-ignored `secrets/privacy-patterns.txt`. `scripts/hooks/pre-commit` runs the check
automatically if you copy it into `.git/hooks/`.
