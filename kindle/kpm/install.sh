#!/bin/sh
# KPM install hook. KPM runs it from the unpacked package folder; $1 is "upgrade" when this replaces an older version.
# Puts the Kindle client (payload/inkdock.sh) in /mnt/us/inkdock, the folder the computer's `python -m inkdock setup` bundle also
# fills, and one "InkDock" entry in the library. Writes nothing outside /mnt/us/inkdock and /mnt/us/documents, never touches the
# root filesystem, and never touches the pairing files the computer writes (*.conf, *.hdr, *.pem, auto.conf, state/, inbox/).
DST=/mnt/us/inkdock
DOCS=/mnt/us/documents

ver() { sed -n 's/^INKDOCK_VERSION="\([0-9]*\.[0-9]*\)".*/\1/p' "$1" 2>/dev/null | head -n 1; }
newer_or_same() {  # $1 >= $2 for client versions YYYYMMDD.N; a missing $2 (nothing installed yet) always is
    case "$2" in *.*) ;; *) return 0 ;; esac
    [ "${1%%.*}" -gt "${2%%.*}" ] && return 0
    [ "${1%%.*}" -eq "${2%%.*}" ] && [ "${1#*.}" -ge "${2#*.}" ]
}

[ -f payload/inkdock.sh ] || { echo "InkDock: payload/inkdock.sh is missing from the package"; exit 1; }
mkdir -p "$DST" "$DOCS" || { echo "InkDock: cannot create $DST"; exit 1; }

have="$(ver "$DST/inkdock.sh")"; ship="$(ver payload/inkdock.sh)"
if newer_or_same "$ship" "$have"; then
    # copy, then rename: an interrupted write never leaves a half-written client behind
    cp -f payload/inkdock.sh "$DST/inkdock.sh.new" && mv -f "$DST/inkdock.sh.new" "$DST/inkdock.sh" || { echo "InkDock: copying the client failed"; exit 1; }
    echo "InkDock: installed client $ship in $DST"
else
    # the computer can update the client on its own; never roll the Kindle back to an older one
    echo "InkDock: keeping client $have in $DST (newer than the packaged $ship)"
fi

cp -f scriptlets/InkDock.sh "$DOCS/InkDock.sh" || { echo "InkDock: copying the scriptlet failed"; exit 1; }

if [ ! -f "$DST/auto.conf" ]; then
    echo "InkDock: not paired with a computer yet. On the computer, install InkDock and run 'python -m inkdock setup',"
    echo "InkDock: then copy its dist/inkdock folder to the Kindle's inkdock folder (see docs/INSTALL.md)."
fi
exit 0
