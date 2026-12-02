#!/bin/bash
# Mac: bring this checkout up to date and restart the live server.
#   scripts/update.sh
# 1. git pull --ff-only (stops, changing nothing, if the checkout cannot fast-forward)
# 2. pip install -r requirements.txt into .venv
# 3. inkdock doctor (prints what to compare with the other computer; it is informational)
# 4. a smoke import of the new code; if it fails the running server is left alone
# 5. launchctl kickstart -k of the live server's agent (and the calendar exporter, if installed)
# It prints the commit it started from, so a bad update can be rolled back. No sudo. Copying inkdock.sh to the Kindle is a separate,
# manual step (Menu > USB drive first); this script never touches the Kindle. The Windows equivalent is scripts/update.ps1.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || { echo "no $ROOT/.venv: create the venv first (see docs/INSTALL.md)"; exit 1; }
DOMAIN="gui/$(id -u)"

BEFORE="$(git rev-parse HEAD)"
echo "starting from commit $(git rev-parse --short HEAD)"
git pull --ff-only
AFTER="$(git rev-parse HEAD)"
if [ "$BEFORE" = "$AFTER" ]; then echo "already up to date"; else git log --oneline "$BEFORE..$AFTER"; fi

"$PY" -m pip install -q -r requirements.txt
"$PY" -m inkdock doctor

if ! "$PY" -c "import inkdock.hub, inkdock.__main__" 2>/dev/null; then
  echo "the updated code does not import: NOT restarting (the running server keeps the old code)."
  echo "roll back with: git reset --hard $BEFORE"
  exit 1
fi

for LABEL in com.inkdock.serve-wired com.inkdock.watch-usb com.inkdock.export-calendar; do
  if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
    launchctl kickstart -k "$DOMAIN/$LABEL" && echo "restarted $LABEL"
  else
    echo "$LABEL is not loaded: skipped"
  fi
done
echo "done. To roll back: git reset --hard $BEFORE, then restart the agents (launchctl kickstart -k $DOMAIN/com.inkdock.serve-wired)."
echo "A changed launchd plist is only re-read by scripts/install-mac-autostart.sh (--live or --usb)."
