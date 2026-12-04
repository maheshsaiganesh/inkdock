#!/bin/bash
# Builds InkDock.app (a native window around the control panel; starts the server if needed). No admin needed for ~/Applications;
# /Applications works when your user is an admin. usage: bash scripts/make-mac-app.sh [destination-folder]
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"; PY="$REPO/.venv/bin/python"; [ -x "$PY" ] || PY="$(command -v python3)"
DEST="${1:-/Applications}"; [ -w "$DEST" ] || { DEST="$HOME/Applications"; mkdir -p "$DEST"; }
APP="$DEST/InkDock.app"; rm -rf "$APP"; mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
VER="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$REPO/inkdock/__init__.py")"; VER="${VER:-1.0}"   # the app shows the InkDock release it belongs to
cat > "$APP/Contents/Info.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>InkDock</string><key>CFBundleDisplayName</key><string>InkDock</string>
<key>CFBundleIdentifier</key><string>local.inkdock.app</string><key>CFBundleExecutable</key><string>InkDock</string>
<key>CFBundleIconFile</key><string>InkDock</string><key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>$VER</string><key>LSUIElement</key><false/><key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PL
printf '%s\n%s\n' "$REPO" "$PY" > "$APP/Contents/Resources/launch.txt"
swiftc -O "$REPO/scripts/InkDockApp.swift" -o "$APP/Contents/MacOS/InkDock"
"$PY" "$REPO/scripts/make_icon.py" "$APP/Contents/Resources/InkDock.icns"
codesign --force --deep -s - "$APP" >/dev/null 2>&1 || true
echo "built $APP  (it points at $REPO; rerun this script if you move the folder)"
