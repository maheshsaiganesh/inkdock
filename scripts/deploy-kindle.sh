#!/bin/sh
# Mac: copy the built bundle (dist/inkdock) onto a Kindle that is mounted as a drive, verify every file, and hand it back.
#   1. on the Kindle: swipe down from the top-center > USB drive      (the Kindle must show up as /Volumes/Kindle)
#   2. python -m inkdock bundle auto --auto-wifi tailnet --out dist && python -m inkdock bundle tailnet --out dist    (if not built yet)
#   3. sh scripts/deploy-kindle.sh            (add --no-handback to leave the drive mounted afterwards)
# Copies ONLY: inkdock.sh, menu.layout, menu.sum, menu/*.png, documents/InkDock.sh (the library entry, with its cover), and (when built)
# the wireless profile tailnet.conf/.hdr/.pem and ts/.
# Never touches: wired.*, away.conf, inbox/, state/, inkdock.log, or the Kindle's Tailscale identity (ts/tailscaled.state).
# auto.conf is not overwritten: the one line AUTO_WIFI=tailnet is appended if the wireless profile is being installed and it is missing.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VOL="${INKDOCK_VOLUME:-/Volumes/Kindle}"
SRC="$ROOT/dist/inkdock"; DST="$VOL/inkdock"
HANDBACK=1; [ "$1" = "--no-handback" ] && HANDBACK=0

[ -f "$DST/auto.conf" ] || { echo "No Kindle with a inkdock folder at $VOL. On the Kindle: swipe down from the top-center > USB drive, then run this again."; exit 1; }
[ -f "$SRC/inkdock.sh" ] || { echo "Nothing built in $SRC. Run: python -m inkdock bundle auto --auto-wifi tailnet --out dist"; exit 1; }
cmp -s "$SRC/inkdock.sh" "$ROOT/kindle/inkdock/inkdock.sh" || { echo "dist/inkdock/inkdock.sh is older than kindle/inkdock/inkdock.sh: rebuild the bundle first."; exit 1; }
sh -n "$SRC/inkdock.sh" 2>/dev/null || bash --posix -n "$SRC/inkdock.sh"

n=0
put() {  # $1 = path relative to inkdock/
    mkdir -p "$(dirname "$DST/$1")"
    if ! cmp -s "$SRC/$1" "$DST/$1"; then
        cp -X "$SRC/$1" "$DST/$1.new" && mv -f "$DST/$1.new" "$DST/$1"
        cmp -s "$SRC/$1" "$DST/$1" || { echo "VERIFY FAILED: $1"; exit 1; }
        n=$((n + 1))
    fi
}
put inkdock.sh
put menu.layout
[ -f "$SRC/menu.sum" ] && put menu.sum
for f in "$SRC"/menu/*.png; do put "menu/$(basename "$f")"; done
if [ -f "$SRC/tailnet.conf" ]; then
    for f in tailnet.conf tailnet.hdr tailnet.pem ts/tailscale ts/tailscaled ts/VERSION; do put "$f"; done
    [ -f "$SRC/ts/authkey" ] && put ts/authkey
    if ! grep -q '^AUTO_WIFI=' "$DST/auto.conf"; then
        printf 'AUTO_WIFI=tailnet\n' >> "$DST/auto.conf"; n=$((n + 1))
        echo "added AUTO_WIFI=tailnet to the Kindle's auto.conf"
    fi
fi
# the library entry (its cover is inline): only when it changed, so the Kindle does not re-index it for nothing
if [ -f "$ROOT/dist/documents/InkDock.sh" ] && [ -d "$VOL/documents" ] && ! cmp -s "$ROOT/dist/documents/InkDock.sh" "$VOL/documents/InkDock.sh"; then
    cp -X "$ROOT/dist/documents/InkDock.sh" "$VOL/documents/InkDock.sh.new" && mv -f "$VOL/documents/InkDock.sh.new" "$VOL/documents/InkDock.sh"
    cmp -s "$ROOT/dist/documents/InkDock.sh" "$VOL/documents/InkDock.sh" || { echo "VERIFY FAILED: documents/InkDock.sh"; exit 1; }
    n=$((n + 1))
fi
find "$DST" -name '._*' -delete 2>/dev/null || true   # macOS AppleDouble droppings
sync
echo "copied and verified $n file(s) to $DST"
if [ "$HANDBACK" = 1 ]; then
    "$ROOT/.venv/bin/python" -m inkdock handback
fi
