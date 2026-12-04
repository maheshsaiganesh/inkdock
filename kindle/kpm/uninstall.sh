#!/bin/sh
# KPM uninstall hook. KPM runs it from the unpacked package folder and deletes the package folder itself afterwards.
# $1 is "upgrade" when a newer version is about to be installed: then nothing is stopped or removed (install.sh replaces the client,
# and a running dashboard keeps going, because it runs from a copy in /tmp).
DST=/mnt/us/inkdock
DOCS=/mnt/us/documents

[ "$1" = "upgrade" ] && exit 0

# stop the auto watcher and every dashboard, and give the screen back to the Kindle
if [ -f "$DST/inkdock.sh" ]; then
    sh "$DST/inkdock.sh" autostop >/dev/null 2>&1
    for c in "$DST"/*.conf; do
        [ -f "$c" ] || continue
        p="$(basename "$c" .conf)"
        [ "$p" = auto ] && continue
        sh "$DST/inkdock.sh" stop "$p" >/dev/null 2>&1
    done
fi

# remove only what this package put there, unchanged: a scriptlet or client written by the computer's bundle stays
same() { [ -f "$1" ] && [ "$(md5sum < "$1")" = "$(md5sum < "$2")" ]; }
same "$DOCS/InkDock.sh" scriptlets/InkDock.sh && rm -f "$DOCS/InkDock.sh"
same "$DST/inkdock.sh" payload/inkdock.sh && rm -f "$DST/inkdock.sh"

echo "InkDock: removed. Your pairing files, settings and logs stay in $DST; delete that folder to remove them too."
exit 0
