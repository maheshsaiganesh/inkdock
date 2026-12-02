#!/bin/bash
# Locks down the Kindle's USB-cable network on this Mac (macOS packet filter, pf). Run it yourself with sudo.
#   sudo bash scripts/mac-lockdown.sh apply      load the rules now (re-run if the cable's interface name ever changes)
#   sudo bash scripts/mac-lockdown.sh install    apply + re-apply automatically at boot and whenever network interfaces change
#   sudo bash scripts/mac-lockdown.sh remove     remove the rules and the automatic job
# Effect: anything arriving from the cable may do exactly two things: open TCP 8443 on 192.168.15.200 (the dashboard server) and ping it.
# Everything else from the Kindle -- including every other service on this Mac, on ANY of its addresses -- is dropped.
# Other traffic (Wi-Fi etc.) and the macOS firewall setting are untouched.
set -e
DIR="/Library/Application Support/InkDock"; CONF="$DIR/pf.conf"; PLIST=/Library/LaunchDaemons/com.inkdock.lockdown.plist
MAC_IP=192.168.15.200; KINDLE_IP=192.168.15.244; PORT=8443
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
rules() {  # $1 = cable interface
cat <<R
include "/etc/pf.conf"
pass in quick on $1 proto tcp from $KINDLE_IP to $MAC_IP port $PORT flags S/SA keep state
pass in quick on $1 inet proto icmp from $KINDLE_IP to $MAC_IP icmp-type echoreq keep state
block drop in quick on $1 all
block drop quick from $KINDLE_IP to any
R
}
find_if() { ifconfig | awk -v ip="$MAC_IP" '/^[a-z0-9]+:/{n=$1; sub(":","",n)} $1=="inet" && $2==ip {print n}' | head -1; }
case "${1:-}" in
  apply|install)
    IF="$(find_if)"; [ -n "$IF" ] || { echo "no interface has $MAC_IP yet: put the Kindle in network mode (tap InkDock) first"; exit 1; }
    mkdir -p "$DIR"; rules "$IF" > "$CONF"; pfctl -nf "$CONF"            # syntax check first
    pfctl -f "$CONF" 2>/dev/null; pfctl -E 2>/dev/null || true
    echo "rules loaded for $IF:"; sed -n '2,$p' "$CONF"
    if [ "$1" = install ]; then
      cp "$0" "$DIR/mac-lockdown.sh"
      cat > "$PLIST" <<P
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>com.inkdock.lockdown</string>
<key>ProgramArguments</key><array><string>/bin/bash</string><string>$DIR/mac-lockdown.sh</string><string>apply</string></array>
<key>RunAtLoad</key><true/><key>ThrottleInterval</key><integer>20</integer>
<key>WatchPaths</key><array><string>/Library/Preferences/SystemConfiguration/NetworkInterfaces.plist</string></array></dict></plist>
P
      chown root:wheel "$PLIST"; chmod 644 "$PLIST"; launchctl bootout system "$PLIST" 2>/dev/null || true; launchctl bootstrap system "$PLIST"
      echo "automatic re-apply installed ($PLIST)"
    fi ;;
  remove)
    launchctl bootout system "$PLIST" 2>/dev/null || true; rm -f "$PLIST"; rm -rf "$DIR"
    pfctl -f /etc/pf.conf 2>/dev/null || true; echo "removed (pf is back to the system default ruleset)" ;;
  *) sed -n '2,9p' "$0"; exit 1 ;;
esac
