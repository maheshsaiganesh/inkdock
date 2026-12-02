#!/bin/bash
# InkDock: one-command install on macOS (also runs on Linux for previews and the frame server; the cable helpers are Mac/Windows).
#
#   ./install.sh --kindle pw3                         # the minimum: your Kindle model (./install.sh --models lists them)
#   ./install.sh --kindle pw5 --lat 48.85 --lon 2.35 --timezone Europe/Paris --units metric --autostart --app
#
# What it does (no admin rights, nothing outside this folder unless you add --autostart / --app):
#   1. checks for Python 3.11+, makes .venv/ and installs requirements.txt into it
#   2. python -m inkdock setup ...   -> config.toml, secrets/ (token + cable certificate), dist/ (what you copy to the Kindle)
#   3. --autostart: a login agent that starts the server whenever the Kindle is plugged in (scripts/install-mac-autostart.sh --usb)
#   4. --app:       builds InkDock.app, the control panel, into /Applications (or ~/Applications)
# Safe to run again: config.toml, the token and the certificate are kept; dist/ is rebuilt.
set -e
cd "$(dirname "$0")"
AUTOSTART=0; APP=0; ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --autostart) AUTOSTART=1 ;;
    --app) APP=1 ;;
    --models) MODELS=1 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) ARGS+=("$1") ;;
  esac
  shift
done

PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3.11 or newer is needed. On a Mac: install it from https://www.python.org/downloads/ or run: brew install python"
  exit 1
fi
echo "==> Python: $("$PY" --version)"

if [ ! -x .venv/bin/python ]; then
  echo "==> creating .venv"
  "$PY" -m venv .venv
fi
echo "==> installing dependencies (requirements.txt)"
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt

if [ "${MODELS:-0}" = 1 ]; then .venv/bin/python -m inkdock models; exit 0; fi

echo "==> setting up"
.venv/bin/python -m inkdock setup "${ARGS[@]}"

if [ "$AUTOSTART" = 1 ]; then
  if [ "$(uname)" = Darwin ]; then
    echo "==> login agent (starts the server when the Kindle is plugged in)"
    bash scripts/install-mac-autostart.sh --usb
  else
    echo "(--autostart is for macOS; on Linux run '.venv/bin/python -m inkdock serve --wired' from your own service manager)"
  fi
fi
if [ "$APP" = 1 ]; then
  if [ "$(uname)" = Darwin ]; then
    echo "==> building InkDock.app"
    bash scripts/make-mac-app.sh
  else
    echo "(--app is for macOS; open the panel with '.venv/bin/python -m inkdock gui')"
  fi
fi
echo
echo "Done. Preview any view without a Kindle:  .venv/bin/python -m inkdock render weather --mock -o /tmp/weather.png"
echo "Full guide: docs/INSTALL.md"
