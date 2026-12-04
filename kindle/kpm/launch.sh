#!/bin/sh
# KPM launch hook: `kpm launch inkdock` (the InkDock scriptlet in the library) runs this from the unpacked package folder.
# Starts the one watcher that picks the right dashboard by itself (PC on the cable, Mac on the cable, or Wi-Fi), as the
# InkDock.sh scriptlet from the computer's bundle does.
DST=/mnt/us/inkdock

# put the client back if it was deleted by hand
[ -f "$DST/inkdock.sh" ] || { mkdir -p "$DST" && cp -f payload/inkdock.sh "$DST/inkdock.sh"; } || exit 1

if [ ! -f "$DST/auto.conf" ]; then
    /usr/sbin/eips 1 3 "InkDock is not paired with a computer yet." >/dev/null 2>&1
    /usr/sbin/eips 1 4 "On the computer run: python -m inkdock setup" >/dev/null 2>&1
    /usr/sbin/eips 1 5 "then copy dist/inkdock to the Kindle's inkdock folder." >/dev/null 2>&1
    echo "InkDock: $DST/auto.conf is missing; run 'python -m inkdock setup' on the computer and copy dist/inkdock to the Kindle"
    exit 1
fi

exec sh "$DST/inkdock.sh" autostart
