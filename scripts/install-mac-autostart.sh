#!/bin/sh
# Mac: at login, run the Kindle watcher and the calendar snapshot exporter as background launchd agents (no Terminal window).
#   scripts/install-mac-autostart.sh            install / refresh both
#   scripts/install-mac-autostart.sh --remove   uninstall both
#   scripts/install-mac-autostart.sh --exporter-only   only the exporter; the watcher agent is removed if present
#   scripts/install-mac-autostart.sh --live    also install the live server's agent (com.inkdock.serve-wired, from
#                                              scripts/com.inkdock.serve-wired.plist.example: low priority, ProcessType=Background)
#   scripts/install-mac-autostart.sh --usb     the live server only while a Kindle is on the USB cable: installs com.inkdock.watch-usb
#                                              (python -m inkdock watch-usb: starts the server on plug-in, stops it 60 s after unplug)
#                                              and removes the always-on com.inkdock.serve-wired and the static watcher agents
# The watcher must not run beside the live server: their notes and ejects fight over the Kindle. When the live server's agent
# (com.inkdock.serve-wired) is installed, the watcher agent is removed instead of installed, as with --exporter-only.
# launchd runs the project's venv python directly; macOS asks once to let "Python" read Calendar/Reminders.
# Logs: logs/watch.log (watcher), logs/export.log (exporter).
# The exporter writes a calendar+reminders snapshot every 300 s to $INKDOCK_SYNC_OUT (default: the iCloud Drive
# "inkdock-sync" folder) so the PC can read it with [calendar] source = "snapshot".
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DOMAIN="gui/$(id -u)"
SYNC_OUT="${INKDOCK_SYNC_OUT:-$HOME/Library/Mobile Documents/com~apple~CloudDocs/inkdock-sync/calendar.json}"
REMOVE=0; [ "$1" = "--remove" ] && REMOVE=1
EXPORTER_ONLY=0; [ "$1" = "--exporter-only" ] && EXPORTER_ONLY=1
LIVE=0; [ "$1" = "--live" ] && LIVE=1
USB=0; [ "$1" = "--usb" ] && USB=1

# install_agent LABEL LOGFILE ARGS   (ARGS = <string> lines appended after "-m inkdock")
install_agent() {
  LABEL=$1; LOG=$2; ARGS=$3
  PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  if [ "$REMOVE" = 1 ]; then rm -f "$PLIST"; echo "removed $LABEL"; return; fi
  [ -f "$PLIST" ] && cp "$PLIST" "$PLIST.bak"
  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$ROOT/.venv/bin/python</string>
    <string>-m</string><string>inkdock</string>
$ARGS
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$ROOT/logs/$LOG</string>
  <key>StandardErrorPath</key><string>$ROOT/logs/$LOG</string>
</dict>
</plist>
EOF
  launchctl bootstrap "$DOMAIN" "$PLIST"
  echo "installed $LABEL (log: $ROOT/logs/$LOG)"
}

if [ "$REMOVE" = 1 ]; then
  launchctl bootout "$DOMAIN/com.inkdock.watch-usb" 2>/dev/null || true; rm -f "$HOME/Library/LaunchAgents/com.inkdock.watch-usb.plist"
fi

if [ "$REMOVE" = 0 ]; then
  [ -x "$ROOT/.venv/bin/python" ] || { echo "no $ROOT/.venv: create the venv first"; exit 1; }
  mkdir -p "$ROOT/logs" "$HOME/Library/LaunchAgents"
fi

if [ "$USB" = 1 ]; then
  # launchd's KeepAlive would restart a server the USB watcher stops, so the always-on server agent goes; the watcher starts the server itself.
  launchctl bootout "$DOMAIN/com.inkdock.serve-wired" 2>/dev/null || true
  rm -f "$HOME/Library/LaunchAgents/com.inkdock.serve-wired.plist"
  launchctl bootout "$DOMAIN/com.inkdock.watch-kindle" 2>/dev/null || true
  rm -f "$HOME/Library/LaunchAgents/com.inkdock.watch-kindle.plist"
  install_agent com.inkdock.watch-usb server.log "    <string>watch-usb</string>"
  install_agent com.inkdock.export-calendar export.log "    <string>export-calendar</string>
    <string>--every</string><string>300</string>
    <string>--out</string><string>$SYNC_OUT</string>"
  exit 0
fi

if [ "$LIVE" = 1 ]; then
  launchctl bootout "$DOMAIN/com.inkdock.watch-usb" 2>/dev/null || true
  rm -f "$HOME/Library/LaunchAgents/com.inkdock.watch-usb.plist"
  LABEL=com.inkdock.serve-wired; PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  [ -f "$PLIST" ] && cp "$PLIST" "$PLIST.bak"
  sed "s|/path/to/repo|$ROOT|g" "$ROOT/scripts/$LABEL.plist.example" > "$PLIST"
  launchctl bootstrap "$DOMAIN" "$PLIST"
  echo "installed $LABEL (log: $ROOT/logs/server.log)"
fi

if [ "$REMOVE" = 0 ] && { [ "$EXPORTER_ONLY" = 1 ] || [ -f "$HOME/Library/LaunchAgents/com.inkdock.serve-wired.plist" ]; }; then
  launchctl bootout "$DOMAIN/com.inkdock.watch-kindle" 2>/dev/null || true
  rm -f "$HOME/Library/LaunchAgents/com.inkdock.watch-kindle.plist"
  if [ "$EXPORTER_ONLY" = 1 ]; then echo "no watcher: --exporter-only"
  else echo "no watcher: the live server's agent (com.inkdock.serve-wired) owns the Kindle on this Mac"; fi
else
  install_agent com.inkdock.watch-kindle watch.log "    <string>watch-kindle</string>"
fi
install_agent com.inkdock.export-calendar export.log "    <string>export-calendar</string>
    <string>--every</string><string>300</string>
    <string>--out</string><string>$SYNC_OUT</string>"
