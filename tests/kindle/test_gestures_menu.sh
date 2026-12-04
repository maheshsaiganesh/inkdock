#!/bin/bash
# Gesture reader, viewer-coordinate mapping, menu hit-testing and actions, reload, crash cleanup, USB drive mode, status bar.
# Runs the REAL kindle/inkdock/inkdock.sh functions against stubbed Kindle commands (lipc-*, eips, ifconfig, ...). No device needed.
HERE="$(cd "$(dirname "$0")" && pwd)"; P="$(cd "$HERE/../.." && pwd)"
PY="${PYTHON:-$P/.venv/Scripts/python.exe}"; [ -x "$PY" ] || PY="${PYTHON:-$P/.venv/bin/python}"; [ -x "$PY" ] || PY="${PYTHON:-python3}"; command -v "$PY" >/dev/null 2>&1 || PY=python
export PYTHONPATH="$P"
winpath() { if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s' "$1"; fi; }
M="$(mktemp -d)"; trap 'rm -rf "$M"' EXIT; mkdir -p "$M"/{bin,src,base/state,base/cache,docs,st}
ST=$M/st
mkmenu() { "$PY" -c "from inkdock import menu; import pathlib,sys; menu.write_assets(pathlib.Path(sys.argv[1]))" "$(winpath "$M/base")"; }

# od-shim: BSD/macOS od has no -w (the Kindle's BusyBox does), but its default line is already 16 bytes: drop -w16 and run the real
# one (a shell wrapper: the Python stand-in it replaces cost a Python start-up on every touch read)
if ! od -An -tu4 -w16 /dev/null >/dev/null 2>&1; then
cat > $M/bin/od <<'EOS'
#!/bin/sh
n=$#; while [ "$n" -gt 0 ]; do x="$1"; shift; [ "$x" = -w16 ] || set -- "$@" "$x"; n=$((n - 1)); done
exec /usr/bin/od "$@"
EOS
chmod +x $M/bin/od
fi
if ! command -v timeout >/dev/null 2>&1; then   # macOS has no timeout(1); BusyBox (the Kindle) does. A shell stand-in (was Python: a start-up per call)
cat > $M/bin/timeout <<'EOS'
#!/bin/sh
# timeout SECONDS COMMAND...: exit 124 when the time ran out, like BusyBox / coreutils
t="$1"; shift
"$@" <&0 &
p=$!
( sleep "$t"; kill -TERM "$p" 2>/dev/null ) </dev/null >/dev/null 2>&1 &
w=$!
wait "$p"; rc=$?
pkill -P "$w" sleep 2>/dev/null; kill "$w" 2>/dev/null   # (the timer's sleep first: killed after its parent it would linger)
[ "$rc" -eq 143 ] && rc=124
exit "$rc"
EOS
chmod +x $M/bin/timeout
fi
# ---- stubs ---------------------------------------------------------------------------------------------------------
cat > $M/bin/lipc-get-prop <<EOF
#!/bin/sh
case "\$1 \$2" in
 "com.lab126.cmd wirelessEnable") cat $ST/wireless 2>/dev/null || echo 1;;
 "com.lab126.volumd driveModeState") cat $ST/drive 2>/dev/null || echo 0;;
 "com.lab126.volumd useUsbForNetwork") cat $ST/net 2>/dev/null || echo 0;;
 "com.lab126.powerd isCharging") cat $ST/charging 2>/dev/null || echo 0;;
 "com.lab126.powerd flIntensity") cat $ST/fl 2>/dev/null || echo 7;;
 *) echo 0;;
esac
EOF
cat > $M/bin/lipc-set-prop <<EOF
#!/bin/sh
echo "lipc-set \$*" >> $M/calls.log
[ "\$2" = wirelessEnable ] && echo "\$3" > $ST/wireless
[ "\$2" = flIntensity ] && echo "\$3" > $ST/fl
[ "\$2" = useUsbForNetwork ] && echo "\$3" > $ST/net
exit 0
EOF
cat > $M/bin/ifconfig <<EOF
#!/bin/sh
[ "\$(cat $ST/net 2>/dev/null)" = 1 ] && { echo "usb0 Link"; echo "  inet addr:192.168.15.244"; exit 0; }
exit 1
EOF
cat > $M/bin/eips <<EOF
#!/bin/sh
echo "eips \$*" >> $M/calls.log
EOF
cat > $M/bin/sh <<EOF
#!/bin/bash
# stand-in for /bin/sh: real syntax checks, but a restart (exec sh inkdock.sh loop ...) is only logged
if [ "\$1" = "-n" ]; then exec bash --posix -n "\$2"; fi
echo "RESTART INKDOCK_RESTART=\${INKDOCK_RESTART:-} sh \$*" >> $M/calls.log; exit 0
EOF
for c in lsmod rmmod modprobe stop start killall; do printf '#!/bin/sh\necho "%s $*" >> %s/calls.log\n' "$c" "$M" > $M/bin/$c; done
chmod +x $M/bin/*

export PATH="$M/bin:$PATH" INKDOCK_SRC=$M/src INKDOCK_BASE=$M/base INKDOCK_DOCS=$M/docs INKDOCK_EIPS=$M/bin/eips INKDOCK_LIB=1
. $P/kindle/inkdock/inkdock.sh
BASE=$M/base; STATE=$M/base/state; CACHE=$M/base/cache; LOG=$M/base/inkdock.log; SRC=$M/src; PROFILE=wired
TOUCH_X_MAX=1071; TOUCH_Y_MAX=1447; LANDSCAPE_ROTATION=90; EIPS=$M/bin/eips; DRY=; EXIT_HOLD=7; ROTATE_HOLD=3
: > $M/calls.log

pass=0; fail=0
check() { if [ "$2" = "$3" ]; then echo "  PASS  $1"; pass=$((pass+1)); else echo "  FAIL  $1 (got '$2', want '$3')"; fail=$((fail+1)); fi; }
gest() {  # orient kind args... -> runs wait_gesture on a fake touch file, prints "GESTURE SIDE"
    orient=$1; shift; TOUCH=$M/touch.bin; "$PY" "$HERE/mkevents.py" "$TOUCH" "$orient" "$@"
    wait_gesture 4; tap_side; echo "$GESTURE $SIDE"
}

echo "== gestures (the finger path as the viewer sees it; both orientations)"
check "landscape tap left   -> tap/prev"  "$(gest landscape tap 200 500)" "tap prev"
check "landscape tap right  -> tap/next"  "$(gest landscape tap 800 500)" "tap next"
check "portrait  tap left   -> tap/prev"  "$(gest portrait tap 200 500)" "tap prev"
check "portrait  tap right  -> tap/next"  "$(gest portrait tap 800 500)" "tap next"
check "landscape top-center down swipe opens Control Center" "$(gest landscape swipe 500 50 500 500 30 | cut -d' ' -f1)" swipe
check "portrait top-center down swipe opens Control Center" "$(gest portrait swipe 500 50 500 500 30 | cut -d' ' -f1)" swipe
check "landscape sideways swipe no longer opens Control Center" "$(gest landscape swipe 850 500 150 520 30 | cut -d' ' -f1)" none
check "portrait sideways swipe no longer opens Control Center" "$(gest portrait swipe 150 500 850 480 30 | cut -d' ' -f1)" none
check "a down swipe away from top-center is ignored" "$(gest portrait swipe 100 200 100 700 30 | cut -d' ' -f1)" none
check "quick top-center down flick -> swipe" "$(gest landscape swipe 500 50 500 500 4 | cut -d' ' -f1)" swipe
check "small wobble during a tap stays a tap" "$(gest portrait swipe 300 500 330 510 6 | cut -d' ' -f1)" tap
check "vertical drag is ignored (not a tap, not a swipe)" "$(gest portrait drag 500 200 520 900 30 | cut -d' ' -f1)" none
check "diagonal drag is ignored" "$(gest landscape drag 300 200 800 900 30 | cut -d' ' -f1)" none

echo "== responsiveness: batch touch reads, a held touchscreen, queued and stale touches, the tap timing line"
# milliseconds now: bash 5's own clock where there is one (no process start inside the measurement: a Python start is ~300 ms on a
# Windows runner, which made the "fast" checks below fail there), else Python
ms() { if [ -n "${EPOCHREALTIME:-}" ]; then e="${EPOCHREALTIME/[.,]/}"; echo $(( ${e%???} )); else "$PY" -c 'import time; print(int(time.time() * 1000))'; fi; }
TOUCH=$M/touch.bin; "$PY" "$HERE/mkevents.py" "$TOUCH" landscape realtap 800 500 8
t0=$(ms); wait_gesture 4; t1=$(ms); tap_side
check "a PW3-like tap (70 events, far past the old 14-event limit) is a tap on the right" "$GESTURE $SIDE" "tap next"
check "... and is recognised without the old fixed one-second wait ($(( t1 - t0 )) ms)" "$([ $(( t1 - t0 )) -lt 900 ] && echo fast || echo slow)" fast
orient=portrait; "$PY" "$HERE/mkevents.py" "$TOUCH" portrait realtap 200 500 12; wait_gesture 4; tap_side; orient=landscape
check "a longer PW3-like tap on the left (106 events) is still a tap, previous" "$GESTURE $SIDE" "tap prev"
now=$(date +%s)
MKEV_T0=$(( now - 12 )) "$PY" "$HERE/mkevents.py" "$TOUCH" landscape tap 800 500; : > $LOG; TAP_MAX_AGE=3; wait_gesture 4
check "a touch that ended 12 s ago (queued while the screen was busy) is ignored and logged" "$GESTURE $(grep -c 'touch ignored' $LOG)" "none 1"
MKEV_T0=$(( now - 1 )) "$PY" "$HERE/mkevents.py" "$TOUCH" landscape tap 800 500; wait_gesture 4
check "a queued touch that ended a second ago is still acted on" "$GESTURE" tap
# real time through a pipe: a hold is the time between the events, and a touch made while nobody reads (a fetch) waits in the queue
FIFO=$M/touch.fifo; rm -f $FIFO; mkfifo $FIFO; TOUCH=$FIFO
"$PY" "$HERE/mkevents.py" $M/land.bin landscape land 500 500; "$PY" "$HERE/mkevents.py" $M/lift.bin landscape lift
( cat $M/land.bin; sleep 3.6; cat $M/lift.bin ) > $FIFO &
wait_gesture 8; wait
check "a finger resting ~3.6 s (no events in between) is the rotate hold" "$GESTURE" rotate
"$PY" "$HERE/mkevents.py" $M/land2.bin landscape land2 400 500; "$PY" "$HERE/mkevents.py" $M/lift2.bin landscape lift2
t0=$(date +%s); ( cat $M/land2.bin; sleep 6; cat $M/lift2.bin ) > $FIFO & wait_gesture 10; t1=$(date +%s)
check "two fingers held 3 s are the screen-mirror gesture, recognised while still held ($(( t1 - t0 )) s, lifted at 6)" "$GESTURE $g_fm $([ $(( t1 - t0 )) -lt 6 ] && echo early)" "mirror 2 early"
wait; ( cat $M/lift2.bin ) > $FIFO & wait_gesture 2; wait
check "... and the lift that follows is not taken for a new touch" "$GESTURE" none
"$PY" "$HERE/mkevents.py" $TOUCH.2 landscape tap2 400 500; OLDT=$TOUCH; TOUCH=$TOUCH.2; wait_gesture 3; TOUCH=$OLDT
check "a quick two-finger tap is still an ordinary tap" "$GESTURE $g_fm" "tap 2"
"$PY" "$HERE/mkevents.py" $TOUCH.1 landscape tap 400 500; OLDT=$TOUCH; TOUCH=$TOUCH.1; wait_gesture 3; TOUCH=$OLDT
check "a one-finger tap counts one finger" "$GESTURE $g_fm" "tap 1"
"$PY" "$HERE/mkevents.py" $M/tapl.bin landscape tap 200 500; "$PY" "$HERE/mkevents.py" $M/tapr.bin landscape tap 800 500
( cat $M/tapr.bin; sleep 1; cat $M/tapl.bin; sleep 3 ) > $FIFO &
touch_hold; wait_gesture 4; g1="$GESTURE"; tap_side; s1=$SIDE
sleep 2   # "fetching and painting": nobody reads the touchscreen now; the second tap arrives meanwhile
wait_gesture 4; tap_side
check "with the touchscreen held, a tap made during a fetch is queued and handled next" "$g1 $s1 $GESTURE $SIDE" "tap next tap prev"
exec 3<&-; TOUCH_HELD=0; wait; TOUCH=$M/touch.bin
check "the touchscreen is opened once for the dashboard (run_loop holds it)" "$(grep -c '^    touch_hold ' $P/kindle/inkdock/inkdock.sh)" 1
echo "100.07 5.00" > $M/uptime; UPTIME_FILE=$M/uptime; cs_now
check "uptime is read without a process, in centiseconds (100.07 s)" "$CS" 10007
check "centiseconds print as seconds" "$(cs_fmt 7) $(cs_fmt 123) $(cs_fmt 1000)" "0.07 1.23 10.00"
: > $LOG; TAP_TIMING=yes; shown_mode=weather; TAP_T0=10000; TAP_REC_CS=10012; TAP_PRE_CS=10040; TAP_FETCH_CS=10095
echo "101.30 5.00" > $M/uptime; tap_timing
check "one tap timing line: recognised, own copy, answer, painted" "$(grep -o 'tap timing.*' $LOG)" \
  "tap timing (weather): recognised 0.12s, own copy painted 0.40s, answer 0.95s, painted 1.30s after the finger landed"
: > $LOG; tap_timing; check "... once per tap" "$(grep -c 'tap timing' $LOG)" 0
: > $LOG; TAP_TIMING=no; TAP_T0=10000; tap_timing; check "TAP_TIMING=no keeps the log quiet" "$(grep -c 'tap timing' $LOG) $TAP_T0" "0 "
TAP_TIMING=yes; UPTIME_FILE=/nonexistent/uptime; cs_now; check "no /proc/uptime: no timing, no error" "[$CS]" "[]"

echo "== the Kindle's own copy of each view: shown at once on a tap, then brought up to date"
VIEW_CACHE_SECONDS=900; LOCAL_DIR=""; orient=landscape; FSFX=""; FLIP=0; rm -f $CACHE/view-*
printf 'PICTURE-A' > $CACHE/current.png; ETAG_CUR='"aaaa"'; SERVER_MODE=weather; view_save weather
check "a shown picture is kept for its slot, with time, view and ETag" "$(cat $CACHE/view-weather.landscape.png) $(cut -d' ' -f2- $CACHE/view-weather.landscape.meta)" 'PICTURE-A weather "aaaa"'
printf 'PICTURE-B' > $CACHE/current.png; ETAG_CUR='"bbbb"'; SERVER_MODE=bus; view_save bus
: > $M/calls.log; shown_mode=bus; force_full=1; partials_since_full=3; DEEP_REQ=0; view_preview weather; rc=$?; paint_wait
check "a tap onto weather paints its copy at once (with the tap's flash) and sends its ETag next" \
  "$rc $(cat $CACHE/current.png) $ETAG_CUR $(grep -c 'eips -f -g' $M/calls.log) $force_full $partials_since_full" '0 PICTURE-A "aaaa" 1 0 0'
: > $M/calls.log; force_full=0; shown_mode=weather; view_preview bus; rc=$?; paint_wait; check "TAP_FLASH=no style (no force_full): the copy is painted without a flash" "$rc $(grep -c 'eips -g' $M/calls.log) $(grep -c 'eips -f' $M/calls.log)" "0 1 0"
shown_mode=weather; view_preview weather; check "never the view just left (auto showing the same view): the fetch decides" $? 1
echo "$(( $(date +%s) - 1000 )) weather \"aaaa\"" > $CACHE/view-weather.landscape.meta; shown_mode=bus
view_preview weather; check "a copy older than VIEW_CACHE_SECONDS is not shown" $? 1
SERVER_MODE=weather; view_save weather; view_preview weather; check "... until it is saved again" $? 0
ETAG_CUR='"aaaa"'; printf 'PICTURE-A' > $CACHE/current.png; view_save weather
cp $CACHE/view-weather.landscape.png $M/before.png; touch -t 202001010000 $CACHE/view-weather.landscape.png
ETAG_CUR='"aaaa"'; printf 'PICTURE-A' > $CACHE/current.png; view_save weather
check "an unchanged picture (same ETag) is not copied again" "$(find $CACHE/view-weather.landscape.png -newer $M/before.png | wc -l | tr -d ' ')" 0
orient=portrait; view_preview weather; check "orientation is part of the key" $? 1; orient=landscape
VIEW_CACHE_SECONDS=0; view_preview weather; check "VIEW_CACHE_SECONDS=0 turns it off" $? 1; VIEW_CACHE_SECONDS=900
LOCAL_DIR=$M/inbox; view_preview weather; check "offline profiles never need it (their frames are local files)" $? 1; LOCAL_DIR=""
TAP_FLASH=yes; idx=1; MODES="weather bus"; n_modes=2; SIDE=next; force_full=0; VIEW_PREVIEW=0; NAV_FETCH=0; nav_tap
check "a tap asks for the copy, marks the fetch as someone waiting, and flashes" "$VIEW_PREVIEW $NAV_FETCH $force_full" "1 1 1"
TAP_FLASH=no; force_full=0; nav_tap; check "TAP_FLASH=no: a tap does not force the flash" "$force_full" 0; TAP_FLASH=yes

echo "== the copy is painted in the background while the host is asked"
cat > $M/bin/eips_slow <<EOS
#!/bin/sh
sleep 1; echo "eips \$*" >> $M/calls.log
EOS
chmod +x $M/bin/eips_slow; EIPS_SAVED=$EIPS; EIPS=$M/bin/eips_slow
SERVER_MODE=weather; ETAG_CUR='"aaaa"'; printf 'PICTURE-A' > $CACHE/current.png; view_save weather
: > $M/calls.log; shown_mode=bus; force_full=1; DEEP_REQ=0; t0=$(ms); view_preview weather; rc=$?; t1=$(ms)
check "the copy's flash (1 s here) no longer holds up the fetch: view_preview returns at once ($(( t1 - t0 )) ms)" "$rc $([ $(( t1 - t0 )) -lt 600 ] && echo quick) $(grep -c eips $M/calls.log)" "0 quick 0"
PREVIEW_TIMED=1; TAP_PRE_CS=""; echo "50.00 1.00" > $M/uptime; UPTIME_FILE=$M/uptime; paint_wait
check "paint_wait waits for it, and stamps when the copy was really on screen" "$(grep -c 'eips -f -g' $M/calls.log) $TAP_PRE_CS $PREVIEW_PID" "1 5000 "
: > $M/calls.log; view_preview weather; printf 'PICTURE-NEW' > $CACHE/next.png; ETAG_NEXT='"cccc"'; paint_next "$(date +%s)"
check "a fresh picture is painted only after the copy: never out of order" "$(sed 's/.*-g //' $M/calls.log | tr '\n' ' ')" "$CACHE/current.png $CACHE/current.png "
check "... and current.png holds the fresh picture" "$(cat $CACHE/current.png)" PICTURE-NEW
: > $M/calls.log; DEEP_REQ=1; view_preview weather; check "a pending deep clean is never run in the background (no copy then)" "$? $(grep -c eips $M/calls.log)" "1 0"
DEEP_REQ=0; EIPS=$EIPS_SAVED; UPTIME_FILE=/nonexistent/uptime
check "every other painter waits for a background paint first" "$(grep -c '^    paint_wait' $P/kindle/inkdock/inkdock.sh)" 6   # (the mirror's stream too)

echo "== settle flash: one full flash after the last tap when taps paint without a flash"
printf 'PICTURE' > $CACHE/current.png; TAP_CLEAN_SECONDS=20
TAP_FLASH=yes; TAP_CLEAN_AT=0; tap_clean_arm; check "with the tap flash on, nothing is armed" "$TAP_CLEAN_AT" 0
TAP_FLASH=no; t=$(date +%s); tap_clean_arm
check "TAP_FLASH=no: a tap arms it TAP_CLEAN_SECONDS ahead" "$([ $(( TAP_CLEAN_AT - t )) -ge 19 ] && [ $(( TAP_CLEAN_AT - t )) -le 21 ] && echo armed)" armed
: > $M/calls.log; : > $LOG; partials_since_full=3; last_full=0
tap_clean_due $(( TAP_CLEAN_AT - 1 )); check "not before the time" "$? $(grep -c eips $M/calls.log) $partials_since_full" "1 0 3"
tap_clean_arm; t2=$TAP_CLEAN_AT
check "another tap pushes it back (one flash after the LAST tap)" "$([ "$t2" -ge "$TAP_CLEAN_AT" ] && echo yes)" yes
tap_clean_due "$TAP_CLEAN_AT"; rc=$?
check "when due: one full flash of the picture, counters reset, logged" "$rc $(grep -c 'eips -f -g' $M/calls.log) $partials_since_full $TAP_CLEAN_AT $(grep -c 'settle flash' $LOG)" "0 1 0 0 1"
: > $M/calls.log; tap_clean_arm; partials_since_full=0; tap_clean_due $(( TAP_CLEAN_AT + 5 ))
check "nothing painted without a flash since (a regular flash already cleaned it): no extra flash" "$? $(grep -c eips $M/calls.log) $TAP_CLEAN_AT" "1 0 0"
TAP_CLEAN_SECONDS=0; TAP_CLEAN_AT=0; tap_clean_arm; check "TAP_CLEAN_SECONDS=0 turns it off" "$TAP_CLEAN_AT" 0
check "both kinds of tap arm it, and the wait loop checks it and wakes up for it" \
  "$(grep -c 'tap_clean_arm$' $P/kindle/inkdock/inkdock.sh) $(grep -c 'NAV_FETCH=1; tap_clean_arm' $P/kindle/inkdock/inkdock.sh) $(grep -c 'tap_clean_due "$now"; case "$?" in 0) continue' $P/kindle/inkdock/inkdock.sh) $(grep -c 'for the settle flash' $P/kindle/inkdock/inkdock.sh)" "2 1 1 1"
TAP_FLASH=yes; TAP_CLEAN_SECONDS=20

echo "== changed regions: only the changed pieces are fetched and painted in place"
mkdir -p $M/fake
"$PY" - "$M/fake" <<'EOS'
import sys, io
from pathlib import Path
from PIL import Image, ImageDraw
from inkdock import canvas, regions
d = Path(sys.argv[1])
def pic(spot):
    img = Image.new("L", (1072, 1448), 255)
    if spot: ImageDraw.Draw(img).rectangle(spot, fill=0)
    return canvas.finish(img)
a, b = pic(None), pic((500, 700, 540, 730))
(d / "a.png").write_bytes(a); (d / "b.png").write_bytes(b)
body, hdr = regions.build(a, b)
(d / "regions.bin").write_bytes(body); (d / "regions.hdr").write_text(hdr)
EOS
cat > $M/bin/curlfake <<EOS
#!/bin/sh
echo "\$*" >> $M/curl.args
out=""; hdr=""
while [ \$# -gt 0 ]; do case "\$1" in -o) out="\$2"; shift;; -D) hdr="\$2"; shift;; esac; shift; done
cp $M/fake/resp.hdr "\$hdr"; [ -f $M/fake/resp.body ] && cp $M/fake/resp.body "\$out"
exit 0
EOS
chmod +x $M/bin/curlfake
fake_resp() {  # $1 = status line code, $2 = etag, $3 = body file or "", $4 = X-InkDock-Regions value or ""
    { printf 'HTTP/1.0 %s X\r\nETag: "%s"\r\nX-Refresh-Seconds: 5\r\nX-InkDock-Mode: performance\r\n' "$1" "$2"
      [ -n "$4" ] && printf 'X-InkDock-Regions: %s\r\n' "$4"; printf '\r\n'; } > $M/fake/resp.hdr
    rm -f $M/fake/resp.body; [ -n "$3" ] && cp "$3" $M/fake/resp.body
}
SAVED_CURL=$CURL; CURL=$M/bin/curlfake; LINK=usb; LOCAL_DIR=""; URL="https://192.168.15.200:8443/frame.png"; HDR_FILE=$M/base/wired.hdr; : > $HDR_FILE; CA_FILE=""
TAP_QS=""; REGION_QS=""; FLIP=0; FSFX=""; orient=landscape; CUR_STALE=0; REGION_FULL_NEXT=0; NEXT_REGIONS=0
FULL_REFRESH_SECONDS=240; FULL_AFTER_PARTIALS=8; DEEP_REQ=0; force_full=0; partials_since_full=0
# probe
printf '#!/bin/sh\necho "usage: eips [-f] [-g file] [-x xpos] [-y ypos] ..."\n' > $M/bin/eipsx; chmod +x $M/bin/eipsx
printf '#!/bin/sh\necho "usage: eips [-f] [-g file]"\n' > $M/bin/eipsnox; chmod +x $M/bin/eipsnox
EIPS_SAVED=$EIPS
REGIONS=auto; EIPS=$M/bin/eipsx; regions_probe; r1=$REGION_OK; EIPS=$M/bin/eipsnox; regions_probe; r2=$REGION_OK
REGIONS=no; EIPS=$M/bin/eipsx; regions_probe; r3=$REGION_OK; REGIONS=yes; EIPS=$M/bin/eipsnox; regions_probe; r4=$REGION_OK
check "region paints: on only when eips lists -x (or REGIONS=yes), never with REGIONS=no" "$r1 $r2 $r3 $r4" "1 0 0 1"
EIPS=$EIPS_SAVED; REGIONS=auto; REGION_OK=1
# a whole first picture
cp $M/fake/a.png $CACHE/current.png; ETAG_CUR='"aaaa"'; last_full=$(date +%s)
region_wanted "$(date +%s)"; check "holding a picture, nothing due: ask for pieces" "$REGION_QS" "&r=1"
fake_resp 200 bbbb $M/fake/regions.bin "$(cat $M/fake/regions.hdr)"; : > $M/curl.args
fetch_frame performance landscape; rc=$?
check "the request carries r=1 and the held picture's ETag" "$(grep -c 'r=1' $M/curl.args) $(grep -c 'If-None-Match: \"aaaa\"' $M/curl.args)" "1 1"
check "a region answer is cut into pieces" "$rc $NEXT_REGIONS $(echo $REG_LIST | wc -w | tr -d ' ') $(cmp -s $CACHE/reg-1.png $M/fake/b.png && echo whole || echo piece)" "0 1 1 piece"
: > $M/calls.log; paint_next "$(date +%s)"
X=$(cut -d, -f1 $M/fake/regions.hdr); Y=$(cut -d, -f2 $M/fake/regions.hdr)
check "each piece is painted in place, no flash; the screen is now ahead of current.png" \
  "$(grep -c -- "-g $CACHE/reg-1.png -x $X -y $Y" $M/calls.log) $(grep -c 'eips -f' $M/calls.log) $CUR_STALE $ETAG_CUR $partials_since_full $(cmp -s $CACHE/current.png $M/fake/a.png && echo old)" '1 0 1 "bbbb" 1 old'
view_save performance; check "the older whole picture is not stored as the view's copy" "$(ls $CACHE/view-performance.* 2>/dev/null | wc -l | tr -d ' ')" 0
# a whole picture is needed (a flash): no r=1, no ETag (a 304 would hand back the old picture), and it is painted
force_full=1; region_wanted "$(date +%s)"; fake_resp 200 bbbb $M/fake/b.png ""; : > $M/curl.args; : > $M/calls.log
fetch_frame performance landscape; paint_next "$(date +%s)"
check "when the whole picture is wanted after pieces: no r=1, no If-None-Match, flashed, back in step" \
  "[$REGION_QS] $(grep -c 'If-None-Match' $M/curl.args) $(grep -c 'eips -f -g' $M/calls.log) $CUR_STALE $(cmp -s $CACHE/current.png $M/fake/b.png && echo current)" "[] 0 1 0 current"
force_full=0
# the settle flash and the menu close fetch the whole picture first while the screen is ahead
CUR_STALE=1; TAP_CLEAN_AT=1; partials_since_full=2; : > $M/calls.log; tap_clean_due 5; rc=$?
check "settle flash with pieces on screen: fetch the whole picture (code 2), nothing flashed yet" "$rc $force_full $(grep -c eips $M/calls.log)" "2 1 0"
check "the menu's close repaints by fetching too, and the wait loop breaks for it" \
  "$(grep -c '\[ "$CUR_STALE" = 1 \]; then force_full=1; break; fi' $P/kindle/inkdock/inkdock.sh) $(grep -c 'tap_clean_due "$now"; case "$?" in 0) continue ;; 2) break ;; esac' $P/kindle/inkdock/inkdock.sh)" "1 1"
force_full=0; CUR_STALE=0
# a regular flash coming due: whole picture
partials_since_full=3; last_full=$(( $(date +%s) - 300 )); region_wanted "$(date +%s)"; check "a cleanup flash due: no pieces" "[$REGION_QS]" "[]"
last_full=$(date +%s); REGION_FULL_NEXT=1; region_wanted "$(date +%s)"; check "after a rejected answer: one whole picture" "[$REGION_QS] $REGION_FULL_NEXT" "[] 0"
# malformed answers are rejected
cp $M/fake/b.png $CACHE/current.png; ETAG_CUR='"bbbb"'
for bad in "1000,0,100,8,0,100" "0,0,8,8,0,999999" "0,0,0,8,0,100" "0,0,8,8,0,1;2"; do
    fake_resp 200 cccc $M/fake/regions.bin "$bad"; REGION_FULL_NEXT=0; fetch_frame performance landscape
    check "rejected: $bad" "$? $NEXT_REGIONS $REGION_FULL_NEXT" "1 0 1"
done
fake_resp 200 cccc $M/fake/regions.bin "0,0,8,8,a,1"; fetch_frame performance landscape
check "letters in the header: dropped by the parser, the body is not taken as a picture" "$? $NEXT_REGIONS" "1 0"
fake_resp 200 cccc $M/fake/b.png "$(cat $M/fake/regions.hdr | sed 's/,[0-9]*,[0-9]*$/,10,200/')"; fetch_frame performance landscape
check "a piece that is not a PNG is rejected" "$? $NEXT_REGIONS" "1 0"
# eips refusing a piece: whole pictures from then on
printf '#!/bin/sh\nexit 1\n' > $M/bin/eipsfail; chmod +x $M/bin/eipsfail; EIPS=$M/bin/eipsfail; REGION_OK=1; force_full=0
fake_resp 200 dddd $M/fake/regions.bin "$(cat $M/fake/regions.hdr)"; fetch_frame performance landscape; paint_next "$(date +%s)"
check "eips refuses a piece: regions off, the next fetch brings the whole picture" "$REGION_OK $force_full [$ETAG_CUR]" "0 1 []"
EIPS=$EIPS_SAVED; CURL=$SAVED_CURL; force_full=0; REGION_OK=0; CUR_STALE=0
# a 304 while the screen is ahead keeps everything as is
CUR_STALE=1; REGION_QS="&r=1"; ETAG_CUR='"bbbb"'; fake_resp 304 bbbb "" ""; CURL=$M/bin/curlfake; : > $M/calls.log
fetch_frame performance landscape; paint_next "$(date +%s)"
check "unchanged (304) while pieces are on screen: nothing painted, still ahead" "$(grep -c eips $M/calls.log) $CUR_STALE" "0 1"
CURL=$SAVED_CURL; CUR_STALE=0; REGION_QS=""
# the tap copy of a view makes current.png whole again
SERVER_MODE=weather; ETAG_CUR='"aaaa"'; cp $M/fake/a.png $CACHE/current.png; view_save weather; CUR_STALE=1; shown_mode=bus; VIEW_CACHE_SECONDS=900
view_preview weather; paint_wait; check "showing a view's own copy puts current.png back in step" "$CUR_STALE" 0

echo "== the log keeps its length check off the hot path"
: > $LOG; i=0; while [ $i -lt 450 ]; do log "line $i"; i=$((i+1)); done
check "450 lines logged: the file stays bounded (<= 310)" "$([ $(wc -l < $LOG) -le 310 ] && echo bounded)" bounded

echo "== menu hit-testing (button centres from the real layout file, mapped back to raw panel coordinates)"
mkmenu
check "layout + 198 pictures installed (136 menu + 8 PC-button + 24 PC/Mac pieces + 4 waiting + 4 no-signal + 20 hop + black/white for the deep clean) + the checksum file" "$(ls $M/base/menu | wc -l | tr -d " ") $([ -f $M/base/menu.layout ] && echo layout) $([ -s $M/base/menu.sum ] && echo sum)" "198 layout sum"
hit() { orient=$1; TOUCH=$M/touch.bin; "$PY" "$HERE/mkevents.py" "$TOUCH" "$orient" tap "$2" "$3"; wait_gesture 4; menu_hit; }
for o in landscape portrait; do
  while read -r name x0 y0 x1 y1; do
    cx=$(( (x0 + x1) / 2 )); cy=$(( (y0 + y1) / 2 ))
    check "$o: centre of '$name' hits '$name'" "$(hit $o $cx $cy)" "$name"
  done < <(grep "^$o " $M/base/menu.layout | cut -d' ' -f2-)
  check "$o: the empty gap below the buttons hits nothing" "$(hit $o 500 995)" ""
done

echo "== menu actions (scripted taps)"
fake_gestures() {  # replaces wait_gesture with a queue of "button" taps (viewer centre of that button)
    MENU_Q=("$@"); QI=0
    wait_gesture() {
        GESTURE=none; TX=""; TY=""
        if [ "$QI" -ge "${#MENU_Q[@]}" ]; then GESTURE=none; return 0; fi
        b="${MENU_Q[$QI]}"; QI=$((QI+1))
        if [ "$b" = swipe ]; then GESTURE=swipe; return 0; fi
        read -r x0 y0 x1 y1 < <(grep "^$orient $b " $M/base/menu.layout | cut -d' ' -f3-)
        cx=$(( (x0 + x1) / 2 )); cy=$(( (y0 + y1) / 2 ))
        # viewer -> raw (rotation 90 landscape / identity portrait) so menu_hit's own mapping is exercised
        if [ "$orient" = portrait ]; then TX=$(( cx * 1071 / 1000 )); TY=$(( cy * 1447 / 1000 )); else TX=$(( cy * 1071 / 1000 )); TY=$(( (1000 - cx) * 1447 / 1000 )); fi
        if [ "${FLIP:-0}" = 1 ]; then TX=$(( 1071 - TX )); TY=$(( 1447 - TY )); fi   # the panel sees the flipped screen turned 180
        GESTURE=tap
    }
}
MENU_IDLE=60
orient=portrait; rm -f $STATE/fl_dash $STATE/air $STATE/fl_hold $STATE/tz_off; echo 1 > $ST/wireless; echo 7 > $ST/fl; : > $M/calls.log
FRONTLIGHT=4; AUTO_DIM=no   # (these steps must not depend on the wall clock; night dimming has its own tests below)
fake_gestures bright_plus bright_plus bright_minus close; menu_loop
check "brightness: start 4, +1 +1 -1 -> 5 (single steps while dim)" "$(fl_get)" 5
check "brightness really applied to the frontlight" "$(cat $ST/fl)" 5
fake_gestures bright_minus bright_minus bright_minus bright_minus bright_minus bright_minus close; menu_loop
check "brightness clamps at 0" "$(fl_get)" 0
echo 24 > $STATE/fl_dash; fake_gestures bright_plus close; menu_loop
check "brightness clamps at 24" "$(fl_get)" 24
echo 8 > $STATE/fl_dash; fake_gestures bright_plus close; menu_loop; check "above 8 the steps are 2 (8 -> 10)" "$(fl_get)" 10
fake_gestures bright_minus close; menu_loop; check "and back down (10 -> 8)" "$(fl_get)" 8
echo 9 > $STATE/fl_dash; check "an in-between level maps onto the step below it" "$(fl_idx 9)" 8
fake_gestures bright_minus close; menu_loop; check "and stepping down from it goes to the next lower step" "$(fl_get)" 7
echo 1 > $STATE/fl_dash; fake_gestures bright_minus close; menu_loop; check "dim end: 1 -> 0" "$(fl_get)" 0
# ---- night dimming: day level 10, DIM_LEVEL 4, hours "23 1 2 6 7"; tz_off 0 so an epoch's time of day is its local time
AUTO_DIM=yes; DIM_LEVEL=4; DIM_HOURS="23 1 2 6 7"; echo 10 > $STATE/fl_dash; echo 0 > $STATE/tz_off; rm -f $STATE/fl_hold
D0=1764547200   # a midnight (UTC)
at() { fl_want $(( D0 + ($1) * 60 )); echo "$FL_WANT $DIM_PHASE"; }
check "dim: midday is the day level" "$(at 12*60)" "10 day"
check "dim: 22:59 still day" "$(at 22*60+59)" "10 day"
check "dim: 23:00 starts the fade" "$(at 23*60)" "10 dusk"
check "dim: midnight is half way to 4" "$(at 0)" "7 dusk"
check "dim: 01:00 reaches 4" "$(at 60)" "4 night"
check "dim: 01:30 half way to 0" "$(at 90)" "2 night"
check "dim: 02:00-06:00 off" "$(at 120) / $(at 5*60+59)" "0 dark / 0 dark"
check "dim: 06:30 half way back up" "$(at 6*60+30)" "5 dawn"
check "dim: 07:00 day again" "$(at 7*60)" "10 day"
echo 3 > $STATE/fl_dash; check "dim: a day level below 4 is never raised at night" "$(at 60)" "3 night"
echo 10 > $STATE/fl_dash
echo -18000 > $STATE/tz_off; check "dim: the host's UTC offset moves the schedule (05:00 UTC = 00:00 at -5 h)" "$(at 5*60)" "7 dusk"
echo 0 > $STATE/tz_off
AUTO_DIM=no; check "dim: AUTO_DIM=no keeps the day level all night" "$(at 3*60)" "10 day"; AUTO_DIM=yes
: > $M/calls.log; FL_SET=""; FL_AUTO_AT=0
fl_auto $(( D0 + 90*60 )); check "fl_auto sets the scheduled level" "$(cat $ST/fl)" 2
fl_auto $(( D0 + 91*60 )); check "fl_auto waits a minute before looking again" "$(grep -c flIntensity $M/calls.log)" 1
fl_auto $(( D0 + 95*60 )); check "fl_auto does not re-set an unchanged level (01:35 is still 2)" "$(grep -c flIntensity $M/calls.log)" 1
fl_auto $(( D0 + 115*60 )); check "fl_auto follows the fade" "$(cat $ST/fl)" 0
check "fl_auto logs the change" "$(grep -c 'night dimming (night): brightness -> 0' $LOG)" 1
# header: a plausible offset is kept, junk is not
rm -f $STATE/tz_off; tz_note 3600; check "tz_note keeps the host offset" "$(cat $STATE/tz_off)" 3600
tz_note abc; tz_note 99999; tz_note ""; check "tz_note ignores junk and out-of-range values" "$(cat $STATE/tz_off)" 3600
printf 'HTTP/1.1 200 OK\r\nX-InkDock-Utc-Offset: -25200\r\n\r\n' > $CACHE/hdr; parse_response_headers
check "the X-InkDock-Utc-Offset header is read" "$(cat $STATE/tz_off)" -25200
# ---- resting (X-InkDock-Rest): nobody at the computers -> frontlight capped, cleanup flashes rarer, a touch ends it
echo 0 > $STATE/tz_off; REST_LIGHT=0; REST_FULL_SECONDS=21600; SERVER_REST=""; FULL_EVERY=""; REST_QS=""
printf 'HTTP/1.1 200 OK\r\nX-InkDock-Rest: away\r\n\r\n' > $CACHE/hdr; parse_response_headers
check "rest: the X-InkDock-Rest header is read, and cleanup flashes wait REST_FULL_SECONDS" "$SERVER_REST $FULL_EVERY $(grep -c 'resting: no -> away' $LOG)" "away 21600 1"
check "rest: midday frontlight is capped at REST_LIGHT" "$(at 12*60)" "0 rest"
REST_LIGHT=6; check "rest: REST_LIGHT=6 caps the day level at 6" "$(at 12*60)" "6 rest"
check "rest: a night level already below the cap is left alone" "$(at 90)" "2 night"
REST_LIGHT=off; check "rest: REST_LIGHT=off leaves the frontlight to the schedule" "$(at 12*60)" "10 day"; REST_LIGHT=0
: > $M/calls.log; FL_SET=""; FL_AUTO_AT=0; fl_auto $(( D0 + 12*3600 ))
check "rest: fl_auto turns the light down and says why" "$(cat $ST/fl) $(grep -c 'resting (away): brightness -> 0' $LOG)" "0 1"
printf 'HTTP/1.1 200 OK\r\nX-InkDock-Rest: nonsense\r\n\r\n' > $CACHE/hdr; parse_response_headers
check "rest: a junk value means not resting" "$SERVER_REST|$FULL_EVERY" "|"
printf 'HTTP/1.1 200 OK\r\nX-InkDock-Rest: sleep\r\n\r\n' > $CACHE/hdr; parse_response_headers
rdnow=$(date +%s); echo $(( 12*3600 - rdnow % 86400 )) > $STATE/tz_off   # make NOW midday local, so the day level applies
FL_SET=""; rest_end
check "rest: a touch ends it at once, light back to the day level, and the next fetch says so" "$SERVER_REST|$FULL_EVERY|$REST_QS|$(cat $ST/fl)" "||&u=1|10"
rest_end; check "rest: a touch while not resting changes nothing" "$REST_QS" "&u=1"
CURL=$M/bin/curlfake; fake_resp 200 eeee "" ""; : > $M/curl.args
fetch_frame weather landscape; fetch_frame weather landscape
check "rest: u=1 goes out with the next fetch only" "$(grep -c 'u=1' $M/curl.args) $(wc -l < $M/curl.args | tr -d ' ') $REST_QS" "1 2 "
CURL=$SAVED_CURL
# a resting Kindle repaints without the regular cleanup flash (FULL_REFRESH_SECONDS 240 is long past, but REST_FULL_SECONDS is not)
SERVER_REST=""; rest_note sleep; EIPS_R=$EIPS; EIPS=$M/bin/eips; : > $M/calls.log
echo PICTURE-R1 > $CACHE/current.png; echo PICTURE-R2 > $CACHE/next.png; CUR_STALE=0; FETCH_304=0; force_full=0
rnow=$(date +%s); last_full=$(( rnow - 1000 )); partials_since_full=20; paint_next "$rnow"; paint_wait 2>/dev/null
check "rest: a changed picture is painted without the cleanup flash" "$(grep -c 'eips -f' $M/calls.log) $partials_since_full" "0 21"
rest_note ""; echo PICTURE-R3 > $CACHE/next.png; : > $M/calls.log; paint_next "$rnow"; paint_wait 2>/dev/null
check "rest: awake again, the overdue cleanup flash happens" "$(grep -c 'eips -f' $M/calls.log) $partials_since_full" "1 0"
EIPS=$EIPS_R; SERVER_REST=""; FULL_EVERY=""; REST_QS=""; FL_SET=""; FL_AUTO_AT=0; echo 0 > $STATE/tz_off
# a menu change at night is held until the day starts; the day level is untouched. Use an offset that makes NOW 03:00 local.
dnow=$(date +%s); doff=$(( 3*3600 - dnow % 86400 )); [ "$doff" -lt -64800 ] && doff=$(( doff + 86400 )); echo "$doff" > $STATE/tz_off
echo 10 > $STATE/fl_dash; rm -f $STATE/fl_hold
fake_gestures bright_plus bright_plus close; menu_loop
check "night menu +2: frontlight 0 -> 2" "$(cat $ST/fl)" 2
check "night menu change leaves the day level alone" "$(fl_get)" 10
check "night menu change is held (fl_now)" "$(fl_now)" 2
read -r hl hu < $STATE/fl_hold; check "the hold ends at 07:00 local (4 h away)" "$(( (hu - dnow + 30) / 3600 ))" 4
fl_want $(( hu + 1 )); check "after the hold the schedule is back (day level)" "$FL_WANT $DIM_PHASE" "10 day"
# daytime: a menu change sets the day level
doff=$(( 12*3600 - dnow % 86400 )); [ "$doff" -lt -64800 ] && doff=$(( doff + 86400 )); echo "$doff" > $STATE/tz_off
fake_gestures bright_minus close; menu_loop
check "day menu -1: day level 10 -> 8" "$(fl_get) $(cat $ST/fl)" "8 8"
rm -f $STATE/fl_hold $STATE/tz_off; AUTO_DIM=no
echo 24 > $STATE/fl_dash
fake_gestures airplane close; menu_loop
check "airplane on  -> wirelessEnable 0" "$(cat $ST/wireless)" 0
check "airplane state reads back as on" "$(air_get)" 1
fake_gestures airplane close; menu_loop
check "airplane off -> wirelessEnable 1" "$(cat $ST/wireless)" 1
check "menu screen follows the state (airplane on, level 24)" "$([ "$(grep -c 'portrait.b16.a1.png' $M/calls.log)" -ge 1 ] && echo drawn)" drawn
# airplane mode by default on the cable profile, restored afterwards; never on Wi-Fi profiles
echo 1 > $ST/wireless; rm -f $STATE/air.prev; LINK=usb; AIRPLANE=on; air_default
check "cable profile: Wi-Fi radio switched off" "$(cat $ST/wireless)" 0
air_default; check "second call is idempotent (prev state kept)" "$(cat $STATE/air.prev)" 0
air_restore; check "exit: Wi-Fi restored to its prior state" "$(cat $ST/wireless)" 1
echo 0 > $ST/wireless; air_default; air_restore; check "was already in airplane mode: left in airplane mode" "$(cat $ST/wireless)" 0
echo 1 > $ST/wireless; LINK=wifi; air_default; check "Wi-Fi profile: radio untouched" "$(cat $ST/wireless)" 1
LINK=usb; AIRPLANE=off; air_default; check "AIRPLANE=off: radio untouched" "$(cat $ST/wireless)" 1; AIRPLANE=on; LINK=wifi
check "airplane mode is opt-in: the script's default is off" "$(grep -c '^AIRPLANE=off ' $P/kindle/inkdock/inkdock.sh) $(grep -c 'AIRPLANE=off ;; esac' $P/kindle/inkdock/inkdock.sh)" "1 1"
echo 1 > $ST/wireless; rm -f $STATE/air.prev $SRC/state/air.ours; LINK=usb; AIRPLANE=on; air_default
check "switching the radio off leaves a mark on the storage (survives a restart)" "$(cat $ST/wireless) $([ -f $SRC/state/air.ours ] && echo marked)" "0 marked"
rm -f $STATE/air.prev; : > $LOG; air_recover   # a restart: the RAM state is gone, the mark is not
check "after a restart the next start puts Wi-Fi back on" "$(cat $ST/wireless) $([ -f $SRC/state/air.ours ] && echo marked) $(grep -c 'Wi-Fi back on' $LOG)" "1  1"
echo 1 > $ST/wireless; air_default; air_recover
check "... but never while a running dashboard still owns it" "$(cat $ST/wireless)" 0
air_restore; check "a clean exit restores it and clears the mark" "$(cat $ST/wireless) $([ -f $SRC/state/air.ours ] && echo marked)" "1 "
check "run_loop and the auto watcher both recover" "$(grep -c '^    air_recover$' $P/kindle/inkdock/inkdock.sh) $(grep -c 'then grab_orphan; air_recover; fi' $P/kindle/inkdock/inkdock.sh)" "1 1"
LINK=wifi
check "the radio is switched only after the screen is taken (no stock Wi-Fi prompt caught by the freeze)" \
    "$(awk '/^run_loop\(\)/{f=1} f&&/^    take_screen$/{t=NR} f&&/^    air_default$/{a=NR} f&&/^}/{exit} END{print (t&&a&&a>t)?"after":"before"}' $P/kindle/inkdock/inkdock.sh)" after
orient=portrait; fake_gestures rotate close; menu_loop
check "rotate switches orientation" "$orient $MENU_ROTATED" "landscape 1"
check "rotation remembered for next time" "$(cat $STATE/wired.orient)" landscape
echo "== Flip 180 (menu > Flip 180)"
FLIP=0; FSFX=""; rm -f $STATE/wired.flip
for o in landscape portrait; do
    orient=$o; FLIP=0; view_xy 300 900; a="$VX $VY"; FLIP=1; view_xy 300 900
    check "$o: a flipped touch lands on the opposite point of the screen" "$(( VX + ${a% *} )) $(( VY + ${a#* } ))" "1000 1000"
done
FLIP=0
orient=portrait; : > $M/calls.log; fake_gestures flip close; menu_loop
check "flip on: remembered, menu redrawn upside down, picture refetched" "$FLIP '$FSFX' $MENU_ROTATED $(cat $STATE/wired.flip) $([ "$(grep -c 'menu/portrait-f.b' $M/calls.log)" -ge 1 ] && echo drawn)" "1 '-f' 1 1 drawn"
read -r fx0 fy0 fx1 fy1 < <(grep "^portrait close " $M/base/menu.layout | cut -d' ' -f3-)
fcx=$(( (fx0 + fx1) / 2 )); fcy=$(( (fy0 + fy1) / 2 ))
TX=$(( 1071 - fcx * 1071 / 1000 )); TY=$(( 1447 - fcy * 1447 / 1000 ))
check "flipped: a tap on the (upside-down) Close button still hits Close" "$(menu_hit)" close
fake_gestures flip close; menu_loop
check "flip off again" "$FLIP '$FSFX' $(cat $STATE/wired.flip)" "0 '' 0"
echo 1 > $STATE/wired.flip; load_flip; check "flip is restored from the state file" "$FLIP $FSFX" "1 -f"
rm -f $M/src/state/wired.flip; persist_state; check "flip survives a reboot (copied to the drive's state folder)" "$(cat $M/src/state/wired.flip 2>/dev/null)" 1
echo 0 > $STATE/wired.flip; load_flip; check "flip state 0 -> upright" "$FLIP '$FSFX'" "0 ''"

echo "== the PC button follows the link"
s_sh="$SERVER_HOST"; s_fn="${fail_n:-}"; s_ld="$LOCAL_DIR"; s_so="$SCREEN_ON"
SCREEN_ON=1; check "mirror up -> Back to dashboard" "$(menu_btn_state)" back
SCREEN_ON=0; LOCAL_DIR=""; SERVER_HOST=pc; fail_n=0; check "the PC answering -> PC screen" "$(menu_btn_state)" pcscreen
fail_n=3; check "the PC not answering -> Reconnect PC" "$(menu_btn_state)" reconnect
fail_n=0; SERVER_HOST=mac; check "the Mac's live view -> Reconnect PC" "$(menu_btn_state)" reconnect
SERVER_HOST=pc; LOCAL_DIR=inbox; check "pushed pictures -> Reconnect PC" "$(menu_btn_state)" reconnect
LOCAL_DIR=""; orient=landscape; FSFX=""; FLIP=0
MENU_XY=1; : > $M/calls.log; menu_btn_paint pcscreen
check "the PC screen piece is painted at its place, and the button now means it" "$MENU_BTN $(grep -c 'eips -g .*/menu/btn-pcscreen.landscape.x[0-9]*.y[0-9]*.png -x [0-9][0-9]* -y [0-9][0-9]*' $M/calls.log)" "pcscreen 1"
orient=portrait; FSFX="-f"; : > $M/calls.log; menu_btn_paint back
check "flipped portrait uses its own piece" "$MENU_BTN $(grep -c 'btn-back.portrait-f.x' $M/calls.log)" "back 1"
: > $M/calls.log; menu_btn_paint reconnect; check "Reconnect PC is already in the menu picture: nothing extra painted" "$MENU_BTN $(grep -c btn- $M/calls.log)" "reconnect 0"
MENU_XY=0; menu_btn_paint pcscreen; check "an eips without -x/-y keeps the picture's Reconnect PC (label and action agree)" "$MENU_BTN" reconnect
MENU_XY=1; hidden="$(ls $M/base/menu/btn-back.portrait-f.x*)"; mv "$hidden" $M/hide.png
menu_btn_paint back; check "an older menu folder without the pieces keeps Reconnect PC" "$MENU_BTN" reconnect
mv $M/hide.png "$hidden"
orient=portrait; FSFX=""; FLIP=0; MENU_XY=""
SERVER_HOST="$s_sh"; fail_n="$s_fn"; LOCAL_DIR="$s_ld"; SCREEN_ON="$s_so"
# the picture itself: offline files carry a -f suffix; online requests carry f=0|1
mkdir -p $M/inbox; cp $M/base/menu/landscape.b0.a0.png $M/inbox/weather.landscape.png; cp $M/base/menu/landscape-f.b0.a0.png $M/inbox/weather.landscape-f.png
LOCAL_DIR=$M/inbox; FLIP=0; FSFX=""; fetch_frame weather landscape; check "offline: upright file used" "$(cmp -s $CACHE/next.png $M/inbox/weather.landscape.png && echo same)" same
FLIP=1; FSFX="-f"; fetch_frame weather landscape; check "offline: flipped file used" "$(cmp -s $CACHE/next.png $M/inbox/weather.landscape-f.png && echo same)" same
rm -f $M/inbox/weather.landscape-f.png $CACHE/offline-*; fetch_frame weather landscape; check "offline: flipped file missing -> failure, not the upright picture" "$? $(ls $CACHE/next.png 2>/dev/null | wc -l | tr -d ' ')" "1 0"
LOCAL_DIR=""
printf '#!/bin/sh\necho "curl $*" >> %s/calls.log\nexit 22\n' "$M" > $M/bin/curlstub; chmod +x $M/bin/curlstub
CURL=$M/bin/curlstub; URL=https://192.168.15.200:8443/frame.png; HDR_FILE=$M/hdr; : > $M/calls.log
FLIP=1; FSFX="-f"; fetch_frame clock portrait; FLIP=0; FSFX=""; fetch_frame clock portrait
check "online: the request carries f=1 / f=0" "$(grep -o 'o=portrait&f=[01]' $M/calls.log | tr '\n' ' ')" "o=portrait&f=1 o=portrait&f=0 "
: > $LOG; fetch_fail_rc=""; fetch_fail_log=0
for i in 1 2 3 4 5 6 7 8 9 10; do fetch_frame clock portrait; done
check "ten identical failures log once" "$(grep -c 'fetch clock/portrait failed rc=22' $LOG)" 1
printf '#!/bin/sh
exit 28
' > $M/bin/curlstub28; chmod +x $M/bin/curlstub28; CURL=$M/bin/curlstub28; fetch_frame clock portrait; fetch_frame clock portrait
check "a different reason is logged straight away (once)" "$(grep -c 'fetch clock/portrait failed rc=28' $LOG)" 1
fetch_fail_log=$(( $(date +%s) - 601 )); fetch_frame clock portrait
check "and the same reason again after 10 minutes" "$(grep -c 'fetch clock/portrait failed rc=28' $LOG)" 2
lost_shown=0; signal_back; CURL=$M/bin/curlstub; fetch_frame clock portrait
check "after a good picture the next failure is logged again" "$(grep -c 'fetch clock/portrait failed rc=22' $LOG)" 2
fail_n=3; LINK=usb; lost_shown=0
check "cable retries: 3 + failures, at most 12 s" "$(failure_wait) $(fail_n=40; failure_wait)" "6 12"
fail_n=3; lost_shown=1
check "after the no-signal screen the retry is 30 s" "$(failure_wait)" 30
LINK=wifi; fail_n=2; check "Wi-Fi keeps its own back-off (10 s per failure)" "$(failure_wait)" 20
lost_shown=0; fail_n=0
CURL="${INKDOCK_CURL:-/usr/bin/curl}"; URL=""; HDR_FILE=""; FLIP=0; FSFX=""; rm -f $STATE/wired.flip $CACHE/offline-*
fake_gestures refresh;  menu_loop; check "refresh result"  "$MENU_RESULT" refresh
fake_gestures files;    menu_loop; check "files result"    "$MENU_RESULT" files
fake_gestures exit;     menu_loop; check "exit result"     "$MENU_RESULT" exit
fake_gestures reconnect; menu_loop; check "reconnect result" "$MENU_RESULT" reconnect
fake_gestures close;    menu_loop; check "close result"    "$MENU_RESULT" close
fake_gestures swipe;    menu_loop; check "a second swipe closes the menu" "$MENU_RESULT" close
MENU_IDLE=1; fake_gestures; menu_loop; check "idle menu closes itself" "$MENU_RESULT" close; MENU_IDLE=60
rm -rf $M/base/menu; fake_gestures close; menu_loop; check "missing menu screens: no crash, logged" "$(grep -c 'menu: missing' $LOG)" 1
mkmenu

echo "== refresh / reload"
cp $P/kindle/inkdock/inkdock.sh $M/base/inkdock.sh; cp $M/base/inkdock.sh $M/src/inkdock.sh; : > $M/calls.log
PROFILE=wired; load_config() { :; }
( reload_now ); check "same script: no restart" "$(grep -c RESTART $M/calls.log)" 0
echo "# newer" >> $M/src/inkdock.sh; ( reload_now )
check "newer valid script: restarted with INKDOCK_RESTART=1" "$(grep -c "RESTART INKDOCK_RESTART=1 sh $M/base/inkdock.sh loop wired" $M/calls.log)" 1
: > $M/calls.log; printf 'if [ then\n' >> $M/src/inkdock.sh; echo x > $M/base/inkdock.sh; ( reload_now )
check "broken new script is NOT run" "$(grep -c RESTART $M/calls.log)" 0
echo x > $M/base/cache/offline-a.png; ( reload_now ); check "offline frame cache cleared" "$(ls $M/base/cache | grep -c offline)" 0
# a full or failing flash: the copy writes part of the file and then fails. The running script must survive that untouched.
cat > $M/bin/cp <<EOS
#!/bin/sh
case "\$3" in *inkdock.sh*) head -n 1 "\$2" > "\$3"; exit 1 ;; esac
exec /bin/cp "\$@"
EOS
chmod +x $M/bin/cp; hash -r   # (bash remembers where it found cp; forget that so the stub is used)
printf 'echo original\n' > $M/base/inkdock.sh; printf 'echo newer\necho second line\n' > $M/src/inkdock.sh; : > $M/calls.log; ( reload_now )
check "a failed copy leaves the running script intact" "$(cat $M/base/inkdock.sh)" "echo original"
check "... and does not restart into it" "$(grep -c RESTART $M/calls.log)" 0
check "... and leaves no temporary file behind" "$(ls -A $M/base | grep -c 'inkdock.sh.new')" 0
rm -f $M/bin/cp; hash -r

echo "== crash-report cleanup"
touch "$M/docs/book.epub" "$M/docs/Sysmon.sh" "$M/docs/KPPMainAppV2_1_x_crash_Nov_01.tgz" "$M/docs/KPPMainAppV2_1_x_crash_Nov_01.txt"; mkdir "$M/docs/KPPMainAppV2_1_x_crash_Nov_01.sdr"
purge_crash_reports; check "crash files gone, everything else kept" "$(LC_ALL=C ls $M/docs | tr '\n' ' ')" "Sysmon.sh book.epub "

echo "== USB drive mode (menu > USB drive)"
: > $M/calls.log; echo 0 > $ST/net; echo 0 > $ST/drive; rm -f $STATE/usbnet.on
usb_drive_mode; check "normal mode: briefly network, then drive" "$(grep -c 'useUsbForNetwork' $M/calls.log) $(cat $ST/net)" "2 0"
: > $M/calls.log; echo 1 > $ST/net; : > $STATE/usbnet.on; usb_drive_mode
check "network mode: straight back to drive" "$(grep 'useUsbForNetwork' $M/calls.log | tr '\n' ' ')" "lipc-set com.lab126.volumd useUsbForNetwork 0 "
echo 1 > $ST/drive; echo 0 > $ST/net; rm -f $STATE/usbnet.on; : > $M/calls.log; usb_drive_mode
check "a computer already has the drive: nothing touched" "$(grep -c useUsbForNetwork $M/calls.log)" 0

echo "== wired disconnect handling"
LINK=usb; echo 0 > "$ST/net"; echo 0 > "$ST/charging"; : > "$M/calls.log"
if link_ready; then link_state=ready; else link_state=down; fi
check "does not re-enable USB networking while unplugged" "$link_state $(grep -c 'useUsbForNetwork' "$M/calls.log")" "down 0"
echo 0 > "$ST/drive"; echo 1 > "$ST/charging"
if link_ready; then link_state=ready; else link_state=down; fi
check "retries USB networking while still docked" "$link_state $(cat "$ST/net")" "ready 1"
rm -f "$STATE/usbnet.on"; echo 0 > "$ST/net"; LINK=wifi

echo "== status bar, shutdown order, and never sitting inside the storage"
cat > $M/bin/status <<EOS
#!/bin/sh
echo "statusbar stop/waiting"
EOS
cat > $M/bin/ps <<EOS
#!/bin/sh
echo "  101 root JunoStatusBarDriver"
EOS
chmod +x $M/bin/status $M/bin/ps
check "the script moves its working directory off the storage" "$(pwd)" "/"
: > $M/calls.log; HIDE_STATUSBAR=yes; STOP_FRAMEWORK=yes; UI_FREEZE=no; FRONTLIGHT=0; rm -f $STATE/statusbar.off; unset INKDOCK_RESTART
take_screen
check "reader AND status bar stopped" "$(grep -c -E '^(stop framework|stop statusbar)' $M/calls.log)" 2
check "system-UI pill disabled too" "$(grep -c 'disableEnablePillow disable' $M/calls.log)" 1
check "remembered that the status bar must come back" "$([ -f $STATE/statusbar.off ] && echo yes)" yes
touch "$M/docs/KPPMainAppV2_7_x_crash_Nov_02.txt"; : > $M/calls.log
release_screen
check "crash report deleted before the reader restarts" "$(ls $M/docs | grep -c crash)" 0
check "status bar restored" "$(grep -c -E '^start statusbar' $M/calls.log) $([ -f $STATE/statusbar.off ] && echo flag-left)" "1 "
check "status bar comes back BEFORE the reader" "$(grep -n -E '^start (statusbar|framework)' $M/calls.log | cut -d: -f2 | tr '\n' ' ')" "start statusbar start framework "
: > $M/calls.log; HIDE_STATUSBAR=no; rm -f $STATE/statusbar.off; take_screen
check "HIDE_STATUSBAR=no leaves the status bar alone" "$(grep -c 'statusbar' $M/calls.log)" 0
HIDE_STATUSBAR=yes
INKDOCK_RESTART=1; : > $M/calls.log; take_screen; check "menu 'Refresh' restart does not re-stop anything" "$(grep -c -E '^stop' $M/calls.log)" 0; unset INKDOCK_RESTART

echo "== UI_FREEZE: SIGSTOP the window manager instead of restarting the framework"
UI_FREEZE=yes; HIDE_STATUSBAR=yes; STOP_FRAMEWORK=yes; rm -f $STATE/ui.frozen $STATE/statusbar.off; : > $M/calls.log; INKDOCK_FB=$M/fakefb; echo pixels > $INKDOCK_FB
take_screen
check "awesome frozen, framework NOT stopped" "$(grep -c '^killall -STOP awesome' $M/calls.log) $(grep -c -E '^stop' $M/calls.log)" "1 0"
check "pillow disabled and freeze recorded" "$(grep -c 'disableEnablePillow disable' $M/calls.log) $([ -f $STATE/ui.frozen ] && echo flag)" "1 flag"
: > $M/calls.log; echo overwritten > $INKDOCK_FB; release_screen
check "awesome resumed, framework NOT restarted" "$(grep -c '^killall -CONT awesome' $M/calls.log) $(grep -c -E '^start framework' $M/calls.log)" "1 0"
check "pillow re-enabled and home requested" "$(grep -c 'disableEnablePillow enable' $M/calls.log) $(grep -c 'booklet.home' $M/calls.log)" "1 1"
check "last screen restored, flag cleared" "$(cat $INKDOCK_FB) $([ -f $STATE/ui.frozen ] && echo flag-left)" "pixels "
: > $M/calls.log; thaw_ui; check "thaw without a freeze is a no-op" "$(wc -l < $M/calls.log | tr -d ' ')" 0
INKDOCK_RESTART=1; : > $M/calls.log; take_screen; check "menu Refresh restart does not re-freeze" "$(grep -c STOP $M/calls.log)" 0; unset INKDOCK_RESTART
UI_FREEZE=yes; rm -f $STATE/ui.frozen; : > $M/calls.log; take_screen; : > $M/calls.log
echo "$$" > $STATE/auto.watch   # the auto watcher is running (this shell stands in for it)
SYNC_REQ=1; release_screen; SYNC_REQ=0
check "refresh sync: UI stays frozen behind a message" "$(grep -c '^killall -CONT' $M/calls.log) $(grep -c 'Syncing with your computer' $M/calls.log) $([ -f $STATE/ui.frozen ] && echo frozen)" "0 1 frozen"
: > $M/calls.log; thaw_ui
check "later thaw restores the UI" "$(grep -c '^killall -CONT awesome' $M/calls.log) $([ -f $STATE/ui.frozen ] && echo flag-left)" "1 "
rm -f $STATE/auto.watch; : > $M/calls.log; take_screen; : > $M/calls.log
SYNC_REQ=1; release_screen; SYNC_REQ=0
check "refresh sync WITHOUT an auto watcher: nothing would thaw the UI, so it is thawed at once" "$(grep -c '^killall -CONT' $M/calls.log) $(grep -c 'Syncing with your computer' $M/calls.log) $([ -f $STATE/ui.frozen ] && echo frozen)" "1 0 "
unset INKDOCK_FB; UI_FREEZE=no

echo "== e-ink flashes: a full flash only when it can clean something"
cat > $M/bin/eips <<EOS
#!/bin/sh
echo "eips \$*" >> $M/calls.log
exit 0
EOS
chmod +x $M/bin/eips
printf 'frame-a' > $CACHE/current.png; flashes() { grep -c '^eips -f -g' $M/calls.log; }; paints() { grep -c -E '^eips (-f )?-g' $M/calls.log; }   # a flash is ONE full update (eips -f -g), not clear-then-paint
FULL_REFRESH_SECONDS=600; force_full=0; partials_since_full=0; last_full=$(( $(date +%s) - 10000 )); : > $M/calls.log
printf 'frame-a' > $CACHE/next.png; paint_next
check "an unchanged frame with nothing to clean paints nothing, even long after the last flash" "flashes=$(flashes) paints=$(paints) next=$([ -e $CACHE/next.png ] && echo left)" "flashes=0 paints=0 next="
printf 'frame-b' > $CACHE/next.png; : > $M/calls.log; last_full=$(( $(date +%s) - 10 )); paint_next
check "a changed frame soon after a flash is a partial paint" "flashes=$(flashes) paints=$(paints) partials=$partials_since_full" "flashes=0 paints=1 partials=1"
printf 'frame-b' > $CACHE/next.png; : > $M/calls.log; paint_next
check "the same frame again, interval not over: nothing" "flashes=$(flashes) paints=$(paints)" "flashes=0 paints=0"
printf 'frame-b' > $CACHE/next.png; : > $M/calls.log; last_full=$(( $(date +%s) - 10000 )); paint_next
check "same frame, interval over, partial paints happened: one clearing flash, then the count restarts" "flashes=$(flashes) paints=$(paints) partials=$partials_since_full" "flashes=1 paints=1 partials=0"
printf 'frame-b' > $CACHE/next.png; : > $M/calls.log; last_full=$(( $(date +%s) - 10000 )); paint_next
check "and with nothing painted since, no second flash" "flashes=$(flashes) paints=$(paints)" "flashes=0 paints=0"
partials_since_full=$FULL_AFTER_PARTIALS
printf 'frame-c' > $CACHE/next.png; : > $M/calls.log; last_full=$(( $(date +%s) - 10000 )); paint_next
check "a changed frame after the interval is a full flash" "flashes=$(flashes) paints=$(paints) partials=$partials_since_full" "flashes=1 paints=1 partials=0"
FULL_AFTER_PARTIALS=8; partials_since_full=0; last_full=$(( $(date +%s) - 10000 )); : > $M/calls.log
for i in 1 2 3 4 5 6 7 8; do printf "slow-$i" > $CACHE/next.png; paint_next; done
check "eight slow changes (interval long over) stay partial" "flashes=$(flashes) paints=$(paints) partials=$partials_since_full" "flashes=0 paints=8 partials=8"
printf 'slow-9' > $CACHE/next.png; paint_next
check "the ninth changed frame (after 8 partials) flashes and the count restarts" "flashes=$(flashes) paints=$(paints) partials=$partials_since_full" "flashes=1 paints=9 partials=0"
printf 'frame-c' > $CACHE/next.png; : > $M/calls.log; force_full=1; paint_next
check "force_full (menu closed, view changed) always flashes, even for the same bytes" "flashes=$(flashes) paints=$(paints)" "flashes=1 paints=1"
force_full=0
cat > $M/bin/eips <<EOS
#!/bin/sh
echo "eips \$*" >> $M/calls.log
exit 0
EOS

echo "== smart auto mode response handling"
MODES="auto performance clock"; AUTO_PAUSE_SECONDS=77; LOCAL_DIR=""
check "auto is accepted in the mode list" "$(mode_index auto) $(nth_mode 1)" "1 auto"
STATE=$M/base/state; PROFILE=wired; auto_pause_start 100
check "a manual tap pauses auto for the configured interval" "$auto_pause_until" 177
idx=3; : > "$STATE/$PROFILE.mode"; auto_pause_resume 176; check "pause remains active before its deadline" "$idx $auto_pause_until" "3 177"
auto_pause_resume 177; check "auto resumes and updates the saved mode at expiry" "$idx $auto_pause_until $(cat "$STATE/$PROFILE.mode")" "1 0 1"
check "... and that fetch tells the host it was the Kindle's own step, not a touch" "$CYCLE_QS" "&c=1"
S_CURL=$CURL; CURL=$M/bin/curlfake; fake_resp 200 eeee "" ""; : > $M/curl.args
fetch_frame weather landscape; fetch_frame weather landscape
check "c=1 goes out with the next fetch only" "$(grep -c 'c=1' $M/curl.args) $(wc -l < $M/curl.args | tr -d ' ') $CYCLE_QS" "1 2 "
CURL=$S_CURL
printf 'HTTP/1.0 200 OK\r\nX-Refresh-Seconds: 12\r\nX-InkDock-Mode: performance\r\n\r\n' > "$CACHE/hdr"
SERVER_REFRESH=""; SERVER_MODE=""; parse_response_headers
check "refresh header still controls cadence" "$SERVER_REFRESH" 12
check "effective mode header is read and whitelisted" "$SERVER_MODE" performance
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Interactive: 1\r\n\r\n' > "$CACHE/hdr"
SERVER_INTERACTIVE=""; parse_response_headers
check "interactive marker is read only when it is exactly 1" "$SERVER_INTERACTIVE" 1
upd_sha="$(printf '%064d' 1)"
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Client-Update: %s\r\n\r\n' "$upd_sha" > "$CACHE/hdr"
SERVER_CLIENT_UPDATE=""; parse_response_headers
check "client update marker accepts only a SHA-256 digest" "$SERVER_CLIENT_UPDATE" "$upd_sha"
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Client-Update: 0123; reboot\r\n\r\n' > "$CACHE/hdr"
parse_response_headers; check "malformed client update marker is ignored" "[$SERVER_CLIENT_UPDATE]" "[]"
# A remote client update is deliberately one fixed, verified script—not a general
# file transfer.  Exercise its real downloader/install path with a tiny curl stub.
printf '#!/bin/sh\necho old-client\n' > "$SRC/inkdock.sh"; cp "$SRC/inkdock.sh" "$BASE/inkdock.sh"
printf '#!/bin/sh\nINKDOCK_VERSION="99991231.1"\necho verified-new-client\n' > "$M/new-client.sh"
cat > "$M/bin/curl-update" <<EOS
#!/bin/sh
out=""; previous=""
for arg in "\$@"; do [ "\$previous" = -o ] && out="\$arg"; previous="\$arg"; done
cp "$M/new-client.sh" "\$out"
EOS
chmod +x "$M/bin/curl-update"
update_sha="$(sha256sum "$M/new-client.sh" | awk '{print $1}')"
test_tail_ip="100.64.0.""1"
LINK=tailnet; LOCAL_DIR=""; TS_HOST_CUR="$test_tail_ip"; TS_PORT=1055; URL="https://$test_tail_ip:8443/frame.png"; HDR_FILE="$M/hdr"; CA_FILE=""; CURL="$M/bin/curl-update"
client_update "$update_sha"; update_rc=$?
check "fixed client update verifies, stages, and replaces both runnable copies" "$update_rc $(cmp -s "$SRC/inkdock.sh" "$M/new-client.sh" && echo source) $(cmp -s "$BASE/inkdock.sh" "$M/new-client.sh" && echo run) $(grep -qx 'echo old-client' "$SRC/inkdock.sh.prev" && echo backup)" "0 source run backup"
client_update "$update_sha"; check "same client offer does not restart or rewrite it" "$?" 2
check "version_ge: newer day, same day higher, equal, older, malformed" \
  "$(version_ge 20261204.1 20261203.9 && echo a)$(version_ge 20261203.10 20261203.9 && echo b)$(version_ge 20261203.1 20261203.1 && echo c)$(version_ge 20261202.9 20261203.1 || echo d)$(version_ge '' 20261203.1 || echo e)$(version_ge x.1 20261203.1 || echo f)" "abcdef"
# Two computers: the one whose checkout is behind must not roll the Kindle back (lab autosync keeps them level; this is the backstop).
printf '#!/bin/sh\necho old-client\n' > "$SRC/inkdock.sh"; cp "$SRC/inkdock.sh" "$BASE/inkdock.sh"
printf '#!/bin/sh\nINKDOCK_VERSION="20200101.1"\necho stale-host-client\n' > "$M/new-client.sh"
old_sha="$(sha256sum "$M/new-client.sh" | awk '{print $1}')"; : > "$LOG"; CU_REFUSED=""
client_update "$old_sha"; old_rc=$?
check "an older client offer is refused and nothing is replaced" "$old_rc $(grep -qx 'echo old-client' "$SRC/inkdock.sh" && echo kept) $(grep -c 'older than this one' "$LOG")" "1 kept 1"
rm -f "$M/new-client.sh"; client_update "$old_sha"; check "a refused offer is not downloaded again" "$? $(grep -c 'download failed' "$LOG")" "1 0"
printf '#!/bin/sh\necho no-version-client\n' > "$M/new-client.sh"; nov_sha="$(sha256sum "$M/new-client.sh" | awk '{print $1}')"
client_update "$nov_sha"; check "an offer without a version is refused" "$? $(grep -qx 'echo old-client' "$SRC/inkdock.sh" && echo kept)" "1 kept"
LINK=tailnet; LOCAL_DIR=""; MIN_REFRESH=15; MAX_REFRESH=3600; REFRESH_SECONDS=60; REFRESH_OVERRIDE=0; SERVER_REFRESH=""; CHARGING_REFRESH=10; INTERACTIVE_REFRESH=5; INKDOCK_DOCKED=1
SERVER_INTERACTIVE=""; check "docked tailnet caps ordinary refreshes at 10 s" "$(refresh_for)" 10
SERVER_INTERACTIVE=1; check "a panel command gets a brief 5 s docked follow-up" "$(refresh_for)" 5
INKDOCK_DOCKED=0; check "undocked tailnet keeps its old refresh cadence" "$(refresh_for)" 60
unset INKDOCK_DOCKED; LINK=wifi; MIN_REFRESH=5; CHARGING_REFRESH=0; INTERACTIVE_REFRESH=5
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Calendar-Available: 0\r\n\r\n' > "$CACHE/hdr"
SERVER_CALENDAR_AVAILABLE=""; parse_response_headers
check "calendar availability header is read" "$SERVER_CALENDAR_AVAILABLE" 0
MODES="auto"; printf 'HTTP/1.0 200 OK\r\nX-InkDock-Mode: agenda\r\nX-InkDock-Calendar-Available: 0\r\n\r\n' > "$CACHE/hdr"
SERVER_MODE=""; parse_response_headers
check "effective calendar mode is preserved for an auto-only profile" "$SERVER_MODE" agenda
if frame_calendar_unavailable auto; then unavailable=yes; else unavailable=no; fi
check "auto response detects an unavailable effective calendar mode" "$unavailable" yes
MODES="auto performance clock weather day agenda week"; n_modes=$(mode_count); SERVER_CALENDAR_AVAILABLE=0
next_idx=$(next_mode_index next 4 1); check "carousel skips duplicate auto weather and unavailable calendar slots" "$(nth_mode "$next_idx")" performance
SERVER_CALENDAR_AVAILABLE=1; next_idx=$(next_mode_index next 4 1)
check "calendar slot rejoins carousel when its data becomes available" "$(nth_mode "$next_idx")" day
MODES="clock weather day agenda"; n_modes=$(mode_count); SERVER_CALENDAR_AVAILABLE=0
next_idx=$(next_mode_index next 2); check "calendar modes are skipped after weather" "$(nth_mode "$next_idx")" clock
SERVER_CALENDAR_AVAILABLE=1; next_idx=$(next_mode_index next 2)
check "calendar modes return when the host has them" "$(nth_mode "$next_idx")" day
MODES="auto performance clock"; n_modes=$(mode_count)

echo "== bus view: tapping a stop on the map"
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Mode: bus\r\nX-InkDock-Hotspot: 26,36,973,592\r\n\r\n' > "$CACHE/hdr"
SERVER_MODE=""; SERVER_HOTSPOT=""; parse_response_headers
check "bus mode is accepted and its map zone is read" "$SERVER_MODE|$SERVER_HOTSPOT" "bus|26 36 973 592"
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Mode: bus\r\nX-InkDock-Hotspot: 1,2,x,4\r\n\r\n' > "$CACHE/hdr"
SERVER_HOTSPOT=""; parse_response_headers; check "a malformed zone is ignored" "[$SERVER_HOTSPOT]" "[]"
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Mode: bus\r\nX-InkDock-Hotspot: 26,36,973,592\r\n\r\n' > "$CACHE/hdr"
parse_response_headers; orient=landscape; FLIP=0
TX=321; TY=723; bus_tap_hit; check "landscape tap inside the zone is a stop tap (view ~500,300)" "$? $VX $VY" "0 501 299"
TX=857; TY=723; bus_tap_hit; check "a tap below the zone still navigates" "$?" 1
TX=321; TY=723; SERVER_MODE=weather; bus_tap_hit; check "outside the bus view no zone applies" "$?" 1
SERVER_MODE=bus; SERVER_HOTSPOT=""; bus_tap_hit; check "no zone sent, no stop tap" "$?" 1
SERVER_HOTSPOT="26 36 973 592"; FLIP=1; bus_tap_hit; check "Flip 180 maps the tap into the same zone (view ~500,700 is outside)" "$? $VX $VY" "1 499 701"
FLIP=0; SERVER_MODE=calendar; SERVER_HOTSPOT="26 36 973 592"; TX=321; TY=723; bus_tap_hit; check "calendar toggle zone works like the bus map" "$?" 0
SERVER_MODE=weather; bus_tap_hit; check "a view without a zone (weather): a tap navigates" "$?" 1
printf 'X-InkDock-Mode: calendar\r\nX-InkDock-Hotspot: 24,20,975,85\r\n' > $CACHE/hdr; SERVER_MODE=""; SERVER_HOTSPOT=""; parse_response_headers
check "calendar and its toggle zone are read from the response" "$SERVER_MODE|$SERVER_HOTSPOT" "calendar|24 20 975 85"
calendar_mode calendar; check "calendar counts as a calendar view (host without a calendar skips it)" "$?" 0

echo "== Claude view: its buttons and the change watch"
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Mode: claude\r\nX-InkDock-Hotspot: 620,110,985,290\r\nX-InkDock-Watch: c0a1b2c3d4e5\r\nX-InkDock-Carousel: auto,claude,weather\r\n\r\n' > "$CACHE/hdr"
SERVER_MODE=""; SERVER_HOTSPOT=""; SERVER_WATCH=""; SERVER_CAROUSEL=""; parse_response_headers
check "claude view, its button zone, change code and carousel slot are accepted" "$SERVER_MODE|$SERVER_HOTSPOT|$SERVER_WATCH|$SERVER_CAROUSEL" "claude|620 110 985 290|c0a1b2c3d4e5|auto claude weather"
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Watch: bad;code\r\n\r\n' > "$CACHE/hdr"; parse_response_headers
check "a malformed change code is ignored" "[$SERVER_WATCH]" "[]"
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Watch: abcdefghijklmnopq\r\n\r\n' > "$CACHE/hdr"; parse_response_headers
check "an over-long change code is ignored" "[$SERVER_WATCH]" "[]"
SERVER_MODE=claude; SERVER_HOTSPOT="620 110 985 290"; orient=landscape; FLIP=0
VX=""; TX=200; TY=150; bus_tap_hit; check "a tap on the buttons goes to the host" "$?" 0
TX=900; TY=500; bus_tap_hit; check "a tap elsewhere on the Claude view navigates" "$?" 1
SERVER_MODE=performance; SERVER_HOTSPOT="722 1 964 23"; orient=portrait; FLIP=0
# a 1000x1000 touch range makes raw = per-mille here; the tests after this one expect the panel's own range, so it is put back
s_xm="$TOUCH_X_MAX"; s_ym="$TOUCH_Y_MAX"; s_sw="$TOUCH_SWAP"; s_fx="$TOUCH_FLIP_X"; s_fy="$TOUCH_FLIP_Y"
TOUCH_X_MAX=1000; TOUCH_Y_MAX=1000; TOUCH_SWAP=no; TOUCH_FLIP_X=no; TOUCH_FLIP_Y=no
TX=850; TY=12; bus_tap_hit; check "a Performance source-button tap goes to the host" "$? $VX $VY" "0 850 12"
TX=500; TY=12; bus_tap_hit; check "a tap outside the Performance toggle navigates" "$?" 1
TOUCH_X_MAX="$s_xm"; TOUCH_Y_MAX="$s_ym"; TOUCH_SWAP="$s_sw"; TOUCH_FLIP_X="$s_fx"; TOUCH_FLIP_Y="$s_fy"
check "a Performance source tap does not pin the Auto carousel view" "$(grep -c 'SERVER_MODE.*!= performance.*stay put' $P/kindle/inkdock/inkdock.sh)" 1
# watch_poll reads only the status line curl wrote; the background curl itself is a stub here
printf '#!/bin/sh\nexit 0\n' > $M/bin/curlwatch; chmod +x $M/bin/curlwatch; OLDCURL="$CURL"; CURL=$M/bin/curlwatch
SERVER_WATCH=abc; LOCAL_DIR=""; WATCH_OFF_UNTIL=0; watch_start auto landscape; check "a watch starts when the host sent a change code" "$([ -n "$WATCH_PID" ] && echo yes)" yes
printf 'HTTP/1.1 204 No Content\r\n\r\n' > "$CACHE/watch.hdr"; watch_poll; check "204: the picture changed, fetch now" "$? [$WATCH_PID]" "0 []"
WATCH_PID=1; printf 'HTTP/1.1 304 Not Modified\r\n\r\n' > "$CACHE/watch.hdr"; watch_poll; check "304: nothing changed, the watch is re-armed" "$? $([ -n "$WATCH_PID" ] && echo armed)" "1 armed"
WATCH_PID=1; printf 'HTTP/1.1 404 Not Found\r\n\r\n' > "$CACHE/watch.hdr"; watch_poll
check "an error turns the watch off for a minute" "$? [$WATCH_PID] $([ "$WATCH_OFF_UNTIL" -gt "$(date +%s)" ] && echo off)" "1 [] off"
watch_start auto landscape; check "no new watch while it is off" "$?" 1
WATCH_OFF_UNTIL=0; SERVER_WATCH=""; watch_start auto landscape; check "no change code, no watch" "$?" 1
SERVER_WATCH=abc; LOCAL_DIR=inbox; watch_start auto landscape; check "offline (inbox) profiles never watch" "$?" 1
LOCAL_DIR=""; watch_stop; CURL="$OLDCURL"
# a watch that fails says why: curl's exit code and message reach the log (the device logged only "no answer")
printf '#!/bin/sh\necho "curl: (35) OpenSSL SSL_connect: SSL_ERROR_SYSCALL" >&2\nexit 35\n' > $M/bin/curlfail; chmod +x $M/bin/curlfail
CURL=$M/bin/curlfail; : > $LOG; watch_fail_n=0; WATCH_OFF_UNTIL=0; SERVER_WATCH=abc; watch_start auto landscape
"$PY" -c 'import time; time.sleep(0.5)'; watch_poll
check "a failed watch logs curl's exit code and message" "$(grep -o 'change watch unavailable.*' $LOG)" \
  "change watch unavailable (no answer, curl rc=35: curl: (35) OpenSSL SSL_connect: SSL_ERROR_SYSCALL ); using the normal refresh"
for i in 1 2 3; do WATCH_OFF_UNTIL=0; watch_start auto landscape; "$PY" -c 'import time; time.sleep(0.3)'; watch_poll; done
check "... at most three lines per run" "$(grep -c 'change watch unavailable' $LOG)" 3
CURL="$OLDCURL"; watch_stop; WATCH_OFF_UNTIL=0
echo "== screen mirror (two-finger hold), zoom taps go to the host, an edge tap returns to the dashboard; Menu > Reconnect PC"
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Mode: screen\r\nX-InkDock-Hotspot: 200,0,800,1000\r\nX-InkDock-Watch: s0a1b2c3\r\n\r\n' > "$CACHE/hdr"
SERVER_MODE=""; SERVER_HOTSPOT=""; SERVER_WATCH=""; parse_response_headers
check "the screen view, its zoom zone and change code are accepted" "$SERVER_MODE|$SERVER_HOTSPOT|$SERVER_WATCH" "screen|200 0 800 1000|s0a1b2c3"
orient=landscape; FLIP=0; TX=""; TY=""
for btn in reconnect; do check "menu.layout has the $btn button in both orientations" "$(grep -c " $btn " $BASE/menu.layout)" 2; done
MODES="auto weather performance"; n_modes=3; idx=2; SCREEN_ON=1; VIEW_PREVIEW=0; TAP_FROM=x; : > $LOG
SIDE=prev; nav_tap
check "in the mirror an edge tap leaves it and keeps the carousel position (own copy of that view goes up)" \
  "$SCREEN_ON $idx $VIEW_PREVIEW [$TAP_FROM] $(grep -c 'screen mirror off' $LOG)" "0 2 1 [] 1"
SIDE=next; nav_tap; check "out of the mirror, taps navigate the carousel again" "$SCREEN_ON $idx" "0 3"
check "the main loop fetches the screen view while the mirror is on" "$(grep -c '\[ "\$SCREEN_ON" = 1 \] && { mode=screen; slot=screen; }' $P/kindle/inkdock/inkdock.sh)" 1
check "the two-finger gesture toggles it in the main loop" "$(grep -c 'two-finger hold -> screen mirror on' $P/kindle/inkdock/inkdock.sh)" 1
SCREEN_ON=0
rc_out="$(
  ts_stop() { echo ts_stop >> $M/calls.log; }; usb_net_off() { echo usb_net_off >> $M/calls.log; }; usb_net_on() { echo usb_net_on >> $M/calls.log; }
  : > $M/calls.log; : > $LOG; fail_n=0; LINK=tailnet; reconnect_link
  echo "A=$(wc -l < $M/calls.log | tr -d ' ') $(grep -c 'the PC is answering' $LOG)"
  fail_n=4; ts_next=999999; WATCH_OFF_UNTIL=999999; reconnect_link
  echo "B=$(cat $M/calls.log) $fail_n $ts_next $WATCH_OFF_UNTIL"
  : > $M/calls.log; fail_n=2; LINK=usb; reconnect_link
  echo "C=$(tr '\n' ' ' < $M/calls.log)"
)"
check "reconnect while pictures arrive: nothing restarted, just a fresh picture" "$(echo "$rc_out" | sed -n 's/^A=//p')" "0 1"
check "reconnect on the wireless profile while failing: Tailscale restarted at once, the retry counter and watch cleared" "$(echo "$rc_out" | sed -n 's/^B=//p')" "ts_stop 0 0 0"
check "reconnect on the cable while failing: the USB network is brought down and up" "$(echo "$rc_out" | sed -n 's/^C=//p')" "usb_net_off usb_net_on "
check "on pushed pictures the menu hands over to the auto watcher" "$(grep -c 'echo "$PROFILE" > "$STATE/reconnect.req"; return 0' $P/kindle/inkdock/inkdock.sh)" 1
echo "== the hop: on the Mac the two-finger hold continues on the Tailscale profile with the mirror on, and the same hold comes back"
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Host: mac\r\n\r\n' > "$CACHE/hdr"; SERVER_HOST=""; parse_response_headers; h1=$SERVER_HOST
printf 'HTTP/1.0 200 OK\r\n\r\n' > "$CACHE/hdr"; parse_response_headers; h2=$SERVER_HOST
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Host: evil\r\n\r\n' > "$CACHE/hdr"; parse_response_headers; h3=$SERVER_HOST
check "X-InkDock-Host is read, kept when a picture omits it, and only pc|mac is accepted" "$h1 $h2 $h3" "mac mac mac"
SERVER_HOST=""
hop_out="$(
  rm -f $BASE/tailnet.conf $STATE/mirror.on $STATE/handoff; : > $LOG; PROFILE=wired; HOP_NOW=0; HANDOFF_TO=""
  mirror_hop; echo "A=$? $HOP_NOW [$HANDOFF_TO] $([ -f $STATE/mirror.on ] && echo req || echo none) $(grep -c "no 'tailnet' profile" $LOG)"
  : > $BASE/tailnet.conf; SERVER_HOST=mac; mirror_hop; echo "B=$? $HOP_NOW $HANDOFF_TO $(cut -d' ' -f1 $STATE/mirror.on) $(handoff_fresh && echo marked)"; rm -f $STATE/handoff
  PROFILE=tailnet; SCREEN_ON=0; MIRROR_BACK=""; mirror_resume; echo "C=$SCREEN_ON $MIRROR_BACK $([ -f $STATE/mirror.on ] && echo kept || echo gone)"
  HOP_NOW=0; HANDOFF_TO=""; screen_leave; echo "D=$SCREEN_ON $HOP_NOW $HANDOFF_TO $(handoff_fresh && echo marked)"; rm -f $STATE/handoff
  echo "wired $(( $(date +%s) - 600 ))" > $STATE/mirror.on; SCREEN_ON=0; MIRROR_BACK=""; mirror_resume
  echo "E=$SCREEN_ON [$MIRROR_BACK] $([ -f $STATE/mirror.on ] && echo kept || echo gone)"
  date +%s > $STATE/handoff; handoff_fresh; r1=$?; echo $(( $(date +%s) - 120 )) > $STATE/handoff; handoff_fresh; r2=$?
  echo "F=$r1 $r2 $([ -f $STATE/handoff ] && echo kept || echo gone)"
  rm -f $BASE/tailnet.conf $STATE/handoff
)"
hv() { echo "$hop_out" | sed -n "s/^$1=//p"; }
check "no Tailscale profile on the Kindle: the hold says why and stays put" "$(hv A)" "1 0 [] none 1"
check "with one: hand over to 'tailnet', remembering where it came from; the watcher is kept out from that moment" "$(hv B)" "0 1 tailnet wired marked"
check "the Tailscale loop starts with the mirror on and knows the way back" "$(hv C)" "1 wired gone"
check "the hold there hands back to the Mac's profile" "$(hv D)" "0 1 wired marked"
check "a request older than two minutes (a hop that failed) is forgotten" "$(hv E)" "0 [] gone"
check "the auto watcher stays out of a hop for a minute, and a stale marker is removed" "$(hv F)" "0 1 gone"
check "a hop keeps the USB network up and the ending loop starts the next one last" \
  "$(grep -c 'elif \[ -z "$HANDOFF_TO" \]; then usb_net_off; fi; purge_crash_reports; rm -f "$STATE/$PROFILE.pid"; handoff_spawn' $P/kindle/inkdock/inkdock.sh)" 1
check "on the Mac (or pushed pictures) the gesture hops instead of asking the Mac for the PC's screen" \
  "$(grep -c 'elif \[ -n "$LOCAL_DIR" \] || { \[ "$SERVER_HOST" = mac \] && \[ "$LINK" != tailnet \]; }; then mirror_hop || continue' $P/kindle/inkdock/inkdock.sh)" 1
echo "== power: unplugged or on a charger, the dashboard continues wirelessly instead of stopping"
pw_out="$(
  : > $BASE/tailnet.conf; rm -f $STATE/handoff; : > $LOG; DOCK_ONLY=yes; DOCK_GRACE=15; CHARGER_GRACE=20; BATTERY_MIN=15; WIRELESS_PROFILE=tailnet
  t=$(date +%s); echo 1 > $M/carrier; USB_CARRIER=$M/carrier
  PROFILE=wired; LINK=usb; LOCAL_DIR=""; fail_since=0; undocked_since=0; on_battery=0; HOP_NOW=0; HANDOFF_TO=""
  INKDOCK_DOCKED=0; power_step $t; a1=$?; power_step $(( t + 14 )); a2=$?; echo "A=$a1 $a2 [$HANDOFF_TO]"
  power_step $(( t + 15 )); echo "B=$? $HOP_NOW $HANDOFF_TO $HOP_KIND $(handoff_fresh && echo marked) $(grep -c "unplugged: continuing on 'tailnet'" $LOG)"; rm -f $STATE/handoff
  HANDOFF_TO=""; HOP_NOW=0; undocked_since=0; INKDOCK_DOCKED=1
  power_step $t; c1=$?; fail_since=$(( t - 30 )); power_step $t; c2=$?; echo 0 > $M/carrier; fail_since=$(( t - 5 )); power_step $t; c3=$?
  echo "C=$c1 $c2 $c3 [$HANDOFF_TO]"
  fail_since=$(( t - 25 )); power_step $t; echo "D=$? $HANDOFF_TO $(grep -c 'a charger) and no pictures for 25s' $LOG)"; rm -f $STATE/handoff; HANDOFF_TO=""
  LOCAL_DIR=inbox; power_step $t; d2=$?; LOCAL_DIR=""; echo 1 > $M/carrier; echo "D2=$d2 [$HANDOFF_TO]"
  PROFILE=tailnet; LINK=tailnet; fail_since=0; INKDOCK_DOCKED=0; INKDOCK_BATT=80; undocked_since=0
  power_step $t; e1=$?; power_step $(( t + 3600 )); e2=$?; echo "E=$e1 $e2 $on_battery [$HANDOFF_TO] $(grep -c 'on battery: the wireless dashboard stays up' $LOG)"
  INKDOCK_BATT=14; power_step $(( t + 3610 )); f1=$?; batt_next=0; power_step $(( t + 3620 )); f2=$?
  echo "F=$f1 $f2 $(grep -c 'battery at 14% (below 15%): giving the screen back' $LOG)"
  INKDOCK_BATT=80; on_battery=1; INKDOCK_DOCKED=1; power_step $t; g1=$?; power_step $t; g2=$?; echo "G=$g1 $g2 $on_battery $(grep -c 'plugged in again' $LOG)"
  rm -f $BASE/tailnet.conf; PROFILE=wired; LINK=usb; INKDOCK_DOCKED=0; undocked_since=0; : > $LOG
  power_step $(( t + 100 )); power_step $(( t + 120 )); echo "H=$? [$HANDOFF_TO] $(grep -c 'undocked: giving the screen back' $LOG)"
  : > $BASE/tailnet.conf; WIRELESS_PROFILE=none; undocked_since=0; power_step $(( t + 100 )); power_step $(( t + 120 )); echo "I=$? [$HANDOFF_TO]"
  DOCK_ONLY=no; WIRELESS_PROFILE=tailnet; power_step $(( t + 999 )); echo "J=$? [$HANDOFF_TO]"
  rm -f $BASE/tailnet.conf $STATE/handoff
)"
pv() { echo "$pw_out" | sed -n "s/^$1=//p"; }
check "unplugged: the cable profile waits out DOCK_GRACE (a wiggle of the cable is not a hop)" "$(pv A)" "0 0 []"
check "... then hands over to the wireless profile (marked, so the watcher stays out) instead of giving the screen back" "$(pv B)" "1 1 tailnet wireless marked 1"
check "docked to a computer: nothing, also with no pictures (the computer still has its carrier), or a charger only briefly" "$(pv C)" "0 0 0 []"
check "a power-only charger (no carrier) and no pictures for CHARGER_GRACE: wireless (the screen stuck at 12:45 on 2026-12-02)" "$(pv D)" "1 tailnet 1"
check "the pushed-pictures profile needs no computer: it stays on a charger" "$(pv D2)" "0 []"
check "the wireless profile stays up on battery (logged once)" "$(pv E)" "0 0 1 [] 1"
check "below BATTERY_MIN it gives the screen back (looked at once a minute)" "$(pv F)" "0 1 1"
check "plugged in again after battery: it ends, so the cable or the charger decides" "$(pv G)" "1 0 0 1"
check "no wireless profile on the Kindle: the old behaviour (screen back after DOCK_GRACE)" "$(pv H)" "1 [] 1"
check "WIRELESS_PROFILE=none: the old behaviour too" "$(pv I)" "1 []"
check "DOCK_ONLY=no: power is never looked at" "$(pv J)" "0 []"
check "the loop asks power_step on every slice" "$(grep -c 'power_step "$now" || return 0' $P/kindle/inkdock/inkdock.sh)" 1
check "the watcher never thaws the screen in the middle of a hand-over" \
  "$(grep -c 'ui.frozen" \] && ! loop_alive "$AUTO_PC" && ! loop_alive "$AUTO_MAC" && ! loop_alive "$AUTO_WIFI" && ! handoff_fresh; then' $P/kindle/inkdock/inkdock.sh)" 1
echo "== carousel set by the host"
printf 'X-InkDock-Carousel: auto,weather,performance\r\n' > $CACHE/hdr; SERVER_CAROUSEL=""; parse_response_headers
check "the host's carousel is read" "$SERVER_CAROUSEL" "auto weather performance"
printf 'X-InkDock-Carousel: auto,evil\r\n' > $CACHE/hdr; parse_response_headers; check "an unknown view name voids the whole list" "[$SERVER_CAROUSEL]" "[]"
printf 'X-InkDock-Carousel: auto;reboot\r\n' > $CACHE/hdr; parse_response_headers; check "odd characters void the list" "[$SERVER_CAROUSEL]" "[]"
# R12: the headers are read with shell builtins in one pass. A shim stands in for awk and sed and records every call: parsing a full answer
# and checking a PNG must not start the processes they used to (eight awk, then tr and sed per picture).
mkdir -p $M/shim; for c in awk sed; do printf '#!/bin/sh\necho "%s $*" >> %s/spawn.log\nexec %s "$@"\n' "$c" "$M" "$(command -v $c)" > $M/shim/$c; chmod +x $M/shim/$c; done
: > $M/spawn.log; OLDPATH="$PATH"; PATH="$M/shim:$PATH"
printf 'HTTP/1.0 200 OK\r\nx-refresh-seconds: 1x2\r\nX-Refresh-Seconds: 99\r\nx-inkdock-mode: weather\r\nX-InkDock-Time: 1793825561\r\nX-InkDock-Time-Text: 2026-11-04 20:52:41\r\nX-InkDock-Tap-Result: hit\r\nX-InkDock-Calendar-Available: 1\r\nX-InkDock-Content-Length: 5\r\n\r\n' > "$CACHE/hdr"
SERVER_REFRESH=""; parse_response_headers
check "R12: lower-case header names parse; digits-only refresh; the first header wins" "[$SERVER_REFRESH][$SERVER_MODE][$SERVER_TIME][$SERVER_TIME_TEXT][$SERVER_TAP_RESULT][$SERVER_CALENDAR_AVAILABLE]" "[12][weather][1793825561][2026-11-04 20:52:41][hit][1]"
"$PY" -c "import sys; sys.stdout.buffer.write(b'\x89PNG\r\n\x1a\n' + b'0' * 1200)" > $M/ok.png
validate_png $M/ok.png; check "R12: a PNG signature is accepted" "$?" 0
"$PY" -c "import sys; sys.stdout.buffer.write(b'GIF89a  ' + b'0' * 1200)" > $M/bad.png
validate_png $M/bad.png >/dev/null 2>&1; check "R12: anything else is refused" "$?" 1
PATH="$OLDPATH"
check "R12: parsing headers and checking a PNG start no awk and no sed" "$(wc -l < $M/spawn.log | tr -d ' ')" 0
rm -f "$CACHE/hdr"; SERVER_MODE=weather; parse_response_headers; check "R12: a missing header file empties everything" "[$SERVER_MODE][$SERVER_TIME_TEXT]" "[][]"
MODES="auto performance clock weather"; n_modes=4; idx=4; SERVER_CAROUSEL="auto weather performance"; apply_carousel
check "carousel applied; the view on screen keeps its place" "$MODES|$idx|$n_modes" "auto weather performance|2|3"
check "the position is remembered" "$(cat $STATE/$PROFILE.mode)" 2
MODES="auto performance clock weather"; n_modes=4; idx=3; SERVER_CAROUSEL="auto weather"; apply_carousel
check "the view on screen was switched off: back to the first" "$idx|$n_modes" "1|2"
SERVER_CAROUSEL=""; apply_carousel; check "no header: the list is untouched" "$MODES" "auto weather"
FLIP=0

cat > $M/bin/curl <<EOF
#!/bin/sh
# stub: remember the URL, write a PNG-looking body and the headers
out=""; hdr=""
while [ \$# -gt 0 ]; do case "\$1" in -A) echo "\$2" >> $M/curl.ua; shift;; -o) out="\$2"; shift;; -D) hdr="\$2"; shift;; --) shift; echo "\$1" >> $M/curl.log; break;; esac; shift; done
printf '\\211PNG\\r\\n\\032\\n' > "\$out"; head -c 2000 /dev/zero >> "\$out"
printf 'HTTP/1.0 200 OK\\r\\nX-InkDock-Mode: bus\\r\\nX-InkDock-Hotspot: 26,36,973,592\\r\\n\\r\\n' > "\$hdr"
EOF
chmod +x $M/bin/curl; : > $M/curl.log
CURL=$M/bin/curl; URL=https://h/frame.png; HDR_FILE=$M/hdr.txt; CA_FILE=""; LINK=wifi; LOCAL_DIR=""; FLIP=0
TAP_QS="&tx=500&ty=300"; fetch_frame bus landscape; fetch_frame bus landscape
check "the tap rides on one request only" "$(sed -n 1p $M/curl.log) $(sed -n 2p $M/curl.log)" "https://h/frame.png?mode=bus&o=landscape&f=0&tx=500&ty=300 https://h/frame.png?mode=bus&o=landscape&f=0"
check "R23: the fetch names its script version in the User-Agent (inkdock/<date>, nothing else)" "$(sed -n 1p $M/curl.ua)" "inkdock/$INKDOCK_VERSION"
check "R23: the version is a plain date-like token the host will accept" "$(echo "$INKDOCK_VERSION" | grep -cE '^[0-9a-z.-]{1,24}$')" 1
check "the fetch refreshes the zone from the response" "$SERVER_HOTSPOT" "26 36 973 592"

echo "== tap navigation (previous/next order, the auto slot, bus-map taps that miss)"
MODES="auto performance clock weather bus day agenda week"; n_modes=$(mode_count); SERVER_CALENDAR_AVAILABLE=0
AUTO_CYCLE_SECONDS=0; TX=""; TY=""
idx=4; shown_mode=weather; SIDE=next; nav_tap; check "next from weather is bus" "$(nth_mode $idx)" bus
shown_mode=bus; SIDE=next; nav_tap; check "next from bus wraps to auto (calendar views are skipped) and remembers where it came from" "$(nth_mode $idx) from=$TAP_FROM side=$TAP_SIDE" "auto from=bus side=next"
shown_mode=bus; SIDE=next; nav_tap stepon; check "auto that showed bus again is stepped past: next is performance, no second step-on" "$(nth_mode $idx) from=[$TAP_FROM]" "performance from=[]"
idx=2; shown_mode=performance; SIDE=prev; nav_tap; check "prev from performance lands on auto" "$(nth_mode $idx) from=$TAP_FROM side=$TAP_SIDE" "auto from=performance side=prev"
idx=1; shown_mode=weather; SIDE=prev; nav_tap; check "prev from the auto slot (which shows weather) goes to the entry BEFORE auto: bus, not clock" "$(nth_mode $idx)" bus
idx=1; shown_mode=bus; SIDE=prev; nav_tap; check "prev from auto showing bus also lands on bus (the same picture), remembered for a step-on" "$(nth_mode $idx) from=$TAP_FROM" "bus from=bus"
shown_mode=bus; SIDE=prev; nav_tap stepon; check "the step-on carries on to weather" "$(nth_mode $idx)" weather
# walking back through the whole carousel must reach every live view and come round (auto showing weather throughout)
idx=2; seen=""; n=0
while [ "$n" -lt 8 ]; do shown_mode="$(nth_mode $idx)"; [ "$shown_mode" = auto ] && shown_mode=weather; SIDE=prev; nav_tap; seen="$seen $(nth_mode $idx)"; n=$((n+1)); done
check "eight taps back from performance visit auto, bus, weather, clock and performance again" "$seen" " auto bus weather clock performance auto bus weather"
idx=5; shown_mode=bus; SIDE=prev; nav_tap; check "prev from bus is weather" "$(nth_mode $idx)" weather
SERVER_CALENDAR_AVAILABLE=1; idx=5; shown_mode=bus; SIDE=next; nav_tap; check "with calendar data the cycle continues into day" "$(nth_mode $idx)" day
printf 'HTTP/1.0 200 OK
X-InkDock-Mode: bus
X-InkDock-Tap-Result: miss

' > "$CACHE/hdr"; parse_response_headers
check "the host's answer to a bus-map tap is read" "$SERVER_TAP_RESULT" miss
printf 'HTTP/1.0 200 OK
X-InkDock-Tap-Result: bogus

' > "$CACHE/hdr"; parse_response_headers
check "an unknown answer is ignored" "[$SERVER_TAP_RESULT]" "[]"

echo "== cable profile: the host's clock, the no-signal screen and the link check"
near() { if [ "$1" -ge $(( $2 - 4 )) ] && [ "$1" -le $(( $2 + 4 )) ]; then echo ok; else echo "got $1 want $2"; fi; }
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Time: 1793825561\r\nX-InkDock-Time-Text: 2026-11-04 20:52:41\r\nX-InkDock-Mode: weather\r\n\r\n' > "$CACHE/hdr"; parse_response_headers
check "the host's time is read as an epoch" "$SERVER_TIME" 1793825561
check "... and as the text date -s takes" "$SERVER_TIME_TEXT" "2026-11-04 20:52:41"
check "the Mode header next to it still parses" "$SERVER_MODE" weather
printf 'HTTP/1.0 200 OK\nX-InkDock-Time: soon\nX-InkDock-Time-Text: $(reboot) 2026\n\n' > "$CACHE/hdr"; parse_response_headers
check "a garbage time is ignored, never passed to date" "[$SERVER_TIME][$SERVER_TIME_TEXT]" "[][]"
printf 'HTTP/1.0 200 OK\nX-InkDock-Time-Text: 2026-11-04 20:52:41 ; reboot\n\n' > "$CACHE/hdr"; parse_response_headers
check "anything after the time is dropped: only the strictly formatted date and time can reach date -s" "[$SERVER_TIME_TEXT]" "[2026-11-04 20:52:41]"

# a fake Kindle clock: `date +%s` is the real time plus $clockoff; setting it (the test hook) puts it right. No real clock is ever touched.
clockoff=0
date() { if [ "$1" = "+%s" ]; then echo $(( $(command date +%s) + clockoff )); else command date "$@"; fi; }
fakeset() { echo "setclock $*" >> $M/calls.log; clockoff=0; }
failset() { echo "setclock-refused $*" >> $M/calls.log; return 1; }
INKDOCK_DATE_SET=fakeset
clock_setup() {  # $1 = how far ahead (+) or behind (-) the Kindle clock is
    clockoff=$1; LINK=usb; LOCAL_DIR=; SET_CLOCK=yes; CLOCK_TOLERANCE=120; clock_tries=0
    k=$(date +%s); last_full=$(( k - 100 )); cycle_at=$(( k + 500 )); auto_pause_until=$(( k + 900 )); undocked_since=0; fail_since=$(( k - 20 ))
    start_ts=$(( k - 5000 )); last_ok=$(( k - 30 )); link_check_at=$(( k + 60 ))
    SERVER_TIME=$(command date +%s); SERVER_TIME_TEXT="2026-11-04 20:52:41"; : > $M/calls.log
}
setcalls() { grep -c '^setclock ' $M/calls.log; }
clock_setup 10800; sync_clock
check "a Kindle clock 3 h ahead is set from the host (UTC text)" "$(grep -c '^setclock -u -s 2026-11-04 20:52:41' $M/calls.log) off=$clockoff" "1 off=0"
now_k=$(date +%s)
check "the loop's timestamps moved with it: last flash" "$(near $(( now_k - last_full )) 100)" ok
check "... the auto-cycle deadline" "$(near $(( cycle_at - now_k )) 500)" ok
check "... the auto-pause deadline" "$(near $(( auto_pause_until - now_k )) 900)" ok
check "... the loop start and the last-picture time" "$(near $(( now_k - start_ts )) 5000) $(near $(( now_k - last_ok )) 30)" "ok ok"
check "... and the failure clock" "$(near $(( now_k - fail_since )) 20)" ok
check "the correction is logged" "$(grep -c 'clock: was 10[0-9][0-9][0-9]s off' $LOG | awk '{print ($1>=1)}')" 1
clock_setup -9000; sync_clock
check "a Kindle clock 2.5 h behind is set forward too" "$(setcalls) off=$clockoff" "1 off=0"
clock_setup 60; sync_clock
check "a clock within the tolerance is left alone" "$(setcalls)" 0
clock_setup 10800; SET_CLOCK=no; sync_clock
check "SET_CLOCK=no never sets it" "$(setcalls)" 0
clock_setup 10800; LINK=wifi; sync_clock
check "only the cable profile sets it (Wi-Fi has network time)" "$(setcalls)" 0
clock_setup 10800; LOCAL_DIR=inbox; sync_clock
check "an offline profile (no host) never sets it" "$(setcalls)" 0
clock_setup 10800; SERVER_TIME=1000; sync_clock
check "a host whose clock says 1970 cannot drag the Kindle back" "$(setcalls)" 0
clock_setup 10800; SERVER_TIME_TEXT=""; sync_clock
check "no text date from the host: nothing to set" "$(setcalls)" 0
clock_setup 10800; INKDOCK_DATE_SET=failset; for i in 1 2 3 4 5; do sync_clock; done
check "a clock that refuses to be set is tried three times, not for ever" "$(grep -c '^setclock-refused' $M/calls.log)" 3
check "and the failure is logged" "$(grep -c 'setting it failed' $LOG | awk '{print ($1>=3)}')" 1
INKDOCK_DATE_SET=fakeset
clock_setup 10800; SERVER_TIME=1650000000; sync_clock
check "a host clock of 2022 (before the certificate exists) is refused" "$(setcalls)" 0
clock_setup 10800; SERVER_TIME=3800000000; sync_clock
check "a host clock of 2090 is refused" "$(setcalls)" 0
clock_setup 10800; for i in 1 2 3 4 5; do clockoff=10800; SERVER_TIME=$(command date +%s); sync_clock; done
check "verified corrections do not use up the tries" "$(setcalls) tries=$clock_tries" "5 tries=0"
nosetset() { echo "setclock-noop $*" >> $M/calls.log; return 0; }
clock_setup 10800; INKDOCK_DATE_SET=nosetset; sync_clock
check "a set that does not take is logged as a warning and keeps counting" "tries=$clock_tries $(grep -c 'WARNING after setting it' $LOG | awk '{print ($1>=1)}')" "tries=1 1"
INKDOCK_DATE_SET=fakeset
unset -f date failset fakeset nosetset; clockoff=0

# the no-signal screen
LINK=usb; LOCAL_DIR=; LOST_SCREEN_SECONDS=120; orient=landscape; FSFX=""; fail_since=0; lost_shown=0; force_full=0; EIPS=$M/bin/eips
rm -f $BASE/menu/lost.*.png; : > $M/calls.log
show_lost
check "the picture missing on the Kindle: nothing painted, the log says what to copy" "paints=$(paints) $(grep -c 'lost.landscape.png is not on the Kindle' $LOG | awk '{print ($1>=1)}')" "paints=0 1"
printf x > $BASE/menu/lost.landscape.png; printf x > $BASE/menu/lost.landscape-f.png; : > $M/calls.log
show_lost
check "the no-signal picture: one full flash" "flashes=$(flashes) paints=$(paints) file=$(grep '^eips -f -g' $M/calls.log | sed 's/.*\(lost[^ ]*\)$/\1/')" "flashes=1 paints=1 file=lost.landscape.png"
FSFX=-f; : > $M/calls.log; show_lost
check "Flip 180 gets its own turned picture" "$(grep '^eips -f -g' $M/calls.log | sed 's/.*\(lost[^ ]*\)$/\1/')" lost.landscape-f.png
FSFX=""
: > $M/calls.log; fail_since=0; lost_shown=0
lost_tick
check "the first failed fetch starts the clock and paints nothing" "paints=$(paints) lost=$lost_shown since_set=$([ $fail_since -gt 0 ] && echo yes)" "paints=0 lost=0 since_set=yes"
fail_since=$(( $(date +%s) - 119 )); lost_tick
check "119 s without a picture: still nothing" "paints=$(paints) lost=$lost_shown" "paints=0 lost=0"
fail_since=$(( $(date +%s) - 121 )); lost_tick
check "past 120 s: the no-signal screen appears" "paints=$(paints) lost=$lost_shown" "paints=1 lost=1"
fail_since=$(( $(date +%s) - 600 )); : > $M/calls.log; lost_tick; lost_tick
check "and only once however long it lasts (e-ink: one paint, not one per retry)" "paints=$(paints)" "paints=0"
force_full=0; signal_back
check "when the computer answers again the next picture is forced onto the screen" "lost=$lost_shown force_full=$force_full since=$fail_since" "lost=0 force_full=1 since=0"
force_full=0; signal_back
check "a normal good fetch changes nothing" "force_full=$force_full" "force_full=0"
LOST_SCREEN_SECONDS=0; fail_since=$(( $(date +%s) - 9999 )); lost_shown=0; : > $M/calls.log; lost_tick
check "LOST_SCREEN_SECONDS=0 turns it off" "paints=$(paints) lost=$lost_shown" "paints=0 lost=0"
LOST_SCREEN_SECONDS=120; LINK=wifi; lost_tick
check "Wi-Fi profiles never show it (they have their own failure handling)" "paints=$(paints) lost=$lost_shown" "paints=0 lost=0"
LINK=usb; LOCAL_DIR=inbox; lost_tick
check "an offline profile never shows it (it has the waiting screen)" "paints=$(paints) lost=$lost_shown" "paints=0 lost=0"
LOCAL_DIR=

# the physical link check
INKDOCK_DOCKED=1; echo 1 > $ST/net; fail_n=0; last_ok=$(( $(date +%s) - 5 )); link_state=""; link_beats=0; : > $LOG
link_check "$(date +%s)"
check "the first link check is logged: docked, USB network up, pictures ok" "$(grep -c 'link check: docked, USB network up, pictures ok' $LOG)" 1
link_check "$(date +%s)"; link_check "$(date +%s)"
check "an unchanged link is not logged again" "$(grep -c 'link check:' $LOG)" 1
fail_n=3; link_check "$(date +%s)"
check "pictures going missing is logged" "$(grep -c 'pictures missing' $LOG)" 1
INKDOCK_DOCKED=0; link_check "$(date +%s)"
check "an unplugged cable is logged" "$(grep -c 'link check: unplugged' $LOG)" 1
INKDOCK_DOCKED=1; echo 0 > $ST/net; link_check "$(date +%s)"
check "a dropped USB network is logged" "$(grep -c 'USB network down' $LOG)" 1
link_beats=35; link_check "$(date +%s)"
check "an unchanged link is still logged about every 6 hours (36 checks)" "$(grep -c 'link check:' $LOG)" 5
INKDOCK_DOCKED=; echo 0 > $ST/net

# the new keys are known, numbers are checked, and an old config without them keeps working
mkdir -p $M/src/inbox
printf 'LOCAL_DIR=inbox\nSET_CLOCK=no\nCLOCK_TOLERANCE=30\nLOST_SCREEN_SECONDS=45\nLINK_CHECK_SECONDS=0\n' > $M/base/cfgtest.conf
check "the new config keys are read" "$( ( . $P/kindle/inkdock/inkdock.sh; BASE=$M/base; STATE=$M/base/state; LOG=$M/base/inkdock.log; SRC=$M/src; PROFILE=cfgtest; load_config; echo "$SET_CLOCK $CLOCK_TOLERANCE $LOST_SCREEN_SECONDS $LINK_CHECK_SECONDS" ) 2>&1 | tail -1)" "no 30 45 0"
printf 'LOCAL_DIR=inbox\n' > $M/base/cfgtest.conf
check "an older profile without them gets the defaults" "$( ( . $P/kindle/inkdock/inkdock.sh; BASE=$M/base; STATE=$M/base/state; LOG=$M/base/inkdock.log; SRC=$M/src; PROFILE=cfgtest; load_config; echo "$SET_CLOCK $CLOCK_TOLERANCE $LOST_SCREEN_SECONDS $LINK_CHECK_SECONDS" ) 2>&1 | tail -1)" "yes 120 120 600"
printf 'LOCAL_DIR=inbox\nAUTO_DIM=no\nDIM_LEVEL=6\nDIM_HOURS=22 0 1 5 6\n' > $M/base/cfgtest.conf
check "night dimming keys are read" "$( ( . $P/kindle/inkdock/inkdock.sh; BASE=$M/base; STATE=$M/base/state; LOG=$M/base/inkdock.log; SRC=$M/src; PROFILE=cfgtest; load_config; echo "$AUTO_DIM $DIM_LEVEL $DIM_HOURS" ) 2>&1 | tail -1)" "no 6 22 0 1 5 6"
printf 'LOCAL_DIR=inbox\nDIM_HOURS=23 7 2 6 1\n' > $M/base/cfgtest.conf
check "out-of-order DIM_HOURS turns night dimming off (logged)" "$( ( . $P/kindle/inkdock/inkdock.sh; BASE=$M/base; STATE=$M/base/state; LOG=$M/base/inkdock.log; SRC=$M/src; PROFILE=cfgtest; load_config; echo "$AUTO_DIM" ) 2>&1 | tail -1) $(grep -c 'DIM_HOURS must be' $M/base/inkdock.log)" "no 1"
printf 'LOCAL_DIR=inbox\nLOST_SCREEN_SECONDS=soon\n' > $M/base/cfgtest.conf
check "a bad number is refused like the other numbers" "$( ( . $P/kindle/inkdock/inkdock.sh; BASE=$M/base; STATE=$M/base/state; LOG=$M/base/inkdock.log; SRC=$M/src; PROFILE=cfgtest; load_config ) 2>&1 | grep -c 'LOST_SCREEN_SECONDS must be a whole number')" 1
# other Kindle models: the panel size bounds the region pieces, and the touchscreen is found by its name (pen, buttons and sensors skipped)
mkdir -p $M/dev; : > $M/dev/event2
printf 'I: Bus=0019\nN: Name="gpio-keys"\nH: Handlers=kbd event0\n\nN: Name="wacom_i2c"\nH: Handlers=event1\n\nN: Name="pt_mt"\nH: Handlers=event2\n' > $M/input-devices
printf 'LOCAL_DIR=inbox\nPANEL_W=1236\nPANEL_H=1648\n' > $M/base/cfgtest.conf
check "PANEL_W/PANEL_H are read and bound the region pieces" "$( ( . $P/kindle/inkdock/inkdock.sh; BASE=$M/base; STATE=$M/base/state; LOG=$M/base/inkdock.log; SRC=$M/src; PROFILE=cfgtest; load_config; echo "$SCREEN_W $SCREEN_H" ) 2>&1 | tail -1)" "1236 1648"
check "TOUCH_DEVICE=auto finds the touchscreen by name, not the pen" "$( ( unset INKDOCK_TOUCH; export INKDOCK_INPUT_DEVICES=$M/input-devices INKDOCK_INPUT_DIR=$M/dev; . $P/kindle/inkdock/inkdock.sh; BASE=$M/base; STATE=$M/base/state; LOG=$M/base/inkdock.log; SRC=$M/src; PROFILE=cfgtest; load_config; echo "$TOUCH" ) 2>&1 | tail -1)" "$M/dev/event2"
printf 'LOCAL_DIR=inbox\nTOUCH_DEVICE=/dev/input/event3\n' > $M/base/cfgtest.conf
check "a named TOUCH_DEVICE is used as given" "$( ( unset INKDOCK_TOUCH; export INKDOCK_INPUT_DEVICES=$M/input-devices INKDOCK_INPUT_DIR=$M/dev; . $P/kindle/inkdock/inkdock.sh; BASE=$M/base; STATE=$M/base/state; LOG=$M/base/inkdock.log; SRC=$M/src; PROFILE=cfgtest; load_config; echo "$TOUCH" ) 2>&1 | tail -1)" "/dev/input/event3"
printf 'LOCAL_DIR=inbox\nPANEL_W=12\n' > $M/base/cfgtest.conf
check "a nonsense panel size is refused" "$( ( . $P/kindle/inkdock/inkdock.sh; BASE=$M/base; STATE=$M/base/state; LOG=$M/base/inkdock.log; SRC=$M/src; PROFILE=cfgtest; load_config ) 2>&1 | grep -c 'PANEL_W/PANEL_H must be')" 1
rm -f $M/base/cfgtest.conf

echo "== smear fix: a true full flash, the deep clean, the nightly schedule"
cat > $M/bin/eips <<EOS
#!/bin/sh
echo "eips \$*" >> $M/calls.log
exit 0
EOS
chmod +x $M/bin/eips; EIPS=$M/bin/eips; FULL_FLASH=yes; DEEP_CLEAN=yes; DEEP_REQ=0
printf 'frame-z' > $CACHE/current.png; : > $M/calls.log; paint full
check "a full paint is ONE flashing update of every pixel, no separate clear" "$(tr '\n' '|' < $M/calls.log)" "eips -f -g $CACHE/current.png|"
: > $M/calls.log; paint partial
check "a partial paint is unchanged" "$(tr '\n' '|' < $M/calls.log)" "eips -g $CACHE/current.png|"
sleep() { :; }   # the deep clean pauses 1 s between flashes: not in a test
DEEP_REQ=1; : > $M/calls.log; paint full
check "deep clean: black, white, then the picture, each a full flash" "$(sed 's|.*/||' $M/calls.log | tr '\n' ' ')req=$DEEP_REQ flashes=$(grep -c '^eips -f -g' $M/calls.log)" "black.png white.png current.png req=0 flashes=3"
: > $M/calls.log; paint full
check "the request is used up: the next full paint is a single flash" "$(grep -c . $M/calls.log)" 1
mv $M/base/menu/black.png $M/base/menu/black.keep; DEEP_REQ=1; : > $M/calls.log; paint full
check "without the black/white pictures (older menu folder) it is skipped, the picture still flashes" "$(sed 's|.*/||' $M/calls.log | tr '\n' ' ')$(grep -c 'deep clean skipped' $LOG)" "current.png 1"
mv $M/base/menu/black.keep $M/base/menu/black.png
DEEP_CLEAN=no; DEEP_REQ=1; : > $M/calls.log; paint full
check "DEEP_CLEAN=no: never" "$(grep -c . $M/calls.log)" 1
DEEP_CLEAN=yes; unset -f sleep
cat > $M/bin/eips <<EOS
#!/bin/sh
echo "eips \$*" >> $M/calls.log
[ "\$1" = "-f" ] && exit 1
exit 0
EOS
: > $M/calls.log; DEEP_REQ=0; paint full
check "an eips that refuses -f falls back to clear-then-paint" "$(sed 's| /.*||' $M/calls.log | tr '\n' '|')" "eips -f -g|eips -c|eips -g|"
FULL_FLASH=no; : > $M/calls.log; paint full
check "FULL_FLASH=no never tries -f" "$(sed 's| /.*||' $M/calls.log | tr '\n' '|')" "eips -c|eips -g|"
FULL_FLASH=yes
cat > $M/bin/eips <<EOS
#!/bin/sh
echo "eips \$*" >> $M/calls.log
exit 0
EOS
dn=$(date +%s); DEEP_CLEAN_HOUR=$(date +%H); DEEP_CLEAN_HOUR=${DEEP_CLEAN_HOUR#0}; DEEP_CLEAN_HOUR=${DEEP_CLEAN_HOUR:-0}
last_deep=$(( dn - 3600 )); deep_due $dn; check "nightly: not within 20 h of the last one, even at the hour" $? 1
last_deep=$(( dn - 80000 )); deep_due $dn; check "nightly: due at the configured hour once 20 h have passed" $? 0
DEEP_CLEAN_HOUR=$(( (DEEP_CLEAN_HOUR + 5) % 24 )); deep_due $dn; check "nightly: not at another hour" $? 1
last_deep=$(( dn - 110000 )); deep_due $dn; check "nightly: after 30 h whatever the hour" $? 0
DEEP_CLEAN=no; deep_due $dn; check "nightly: off with DEEP_CLEAN=no" $? 1; DEEP_CLEAN=yes

echo "== menu pictures are copied into RAM only when the host's checksum changed"
rm -rf $M/src/menu $M/src/menu.sum; mkdir -p $M/src/menu; printf 'v1' > $M/src/menu/a.png; echo sum1 > $M/src/menu.sum
rm -rf $M/base/menu.keep; mv $M/base/menu $M/base/menu.keep; rm -f $M/base/menu.sum
sync_from_src; check "first sync copies" "$(cat $M/base/menu/a.png) $(cat $M/base/menu.sum)" "v1 sum1"
printf 'v2' > $M/src/menu/a.png; sync_from_src; check "same checksum: not copied again" "$(cat $M/base/menu/a.png)" v1
echo sum2 > $M/src/menu.sum; sync_from_src; check "new checksum: copied" "$(cat $M/base/menu/a.png) $(cat $M/base/menu.sum)" "v2 sum2"
rm -f $M/src/menu.sum; printf 'v3' > $M/src/menu/a.png; sync_from_src; check "an older bundle without menu.sum is copied every time" "$(cat $M/base/menu/a.png)" v3
rm -rf $M/base/menu $M/src/menu; mv $M/base/menu.keep $M/base/menu

echo "== ETag: an unchanged picture is not downloaded again"
cat > $M/bin/curl <<EOS
#!/bin/sh
out=""; hdr=""; inm=""
echo "\$*" >> $M/curl.args
while [ \$# -gt 0 ]; do case "\$1" in -o) out="\$2"; shift;; -D) hdr="\$2"; shift;; -H) case "\$2" in If-None-Match:*) inm="\${2#If-None-Match: }";; esac; shift;; --) break;; esac; shift; done
if [ "\$inm" = "\$(cat $M/etag.srv)" ]; then printf 'HTTP/1.0 304 Not Modified\r\nETag: %s\r\nX-Refresh-Seconds: 77\r\nX-InkDock-Mode: weather\r\n\r\n' "\$inm" > "\$hdr"; echo 304 >> $M/curl.codes; exit 0; fi
printf 'HTTP/1.0 200 OK\r\nETag: %s\r\nX-Refresh-Seconds: 60\r\nX-InkDock-Mode: weather\r\n\r\n' "\$(cat $M/etag.srv)" > "\$hdr"
{ printf '\211PNG\r\n\032\n'; cat $M/body.srv; head -c 2000 /dev/zero; } > "\$out"; echo 200 >> $M/curl.codes
EOS
chmod +x $M/bin/curl; CURL=$M/bin/curl; URL=https://192.168.15.200:8443/frame.png; HDR_FILE=$M/hdr.txt; : > $M/hdr.txt; CA_FILE=""; LINK=usb; LOCAL_DIR=""; FLIP=0; TAP_QS=""
rm -f $CACHE/current.png $CACHE/next.png; ETAG_CUR=""; ETAG_NEXT=""; : > $M/curl.codes; : > $M/curl.args
echo '"00aa11bb22cc33dd44ee55ff66778899"' > $M/etag.srv; echo one > $M/body.srv
force_full=0; partials_since_full=0; last_full=$(date +%s); : > $M/calls.log
fetch_frame weather landscape; check "first fetch: a full download, no If-None-Match sent" "$? $(cat $M/curl.codes) $(grep -c If-None-Match $M/curl.args)" "0 200 0"
paint_next; check "painting it makes its ETag the current one" "$ETAG_CUR" '"00aa11bb22cc33dd44ee55ff66778899"'
: > $M/calls.log; fetch_frame weather landscape; rc=$?
check "second fetch: 304, the headers still apply, the held picture stands in" "$rc $(tail -1 $M/curl.codes) $SERVER_REFRESH $SERVER_MODE $(cmp -s $CACHE/next.png $CACHE/current.png && echo same)" "0 304 77 weather same"
paint_next; check "and nothing is repainted" "$(grep -c '^eips' $M/calls.log)" 0
echo '"ffaa11bb22cc33dd44ee55ff66778800"' > $M/etag.srv; echo two > $M/body.srv; fetch_frame weather landscape; paint_next
check "a changed picture downloads and its ETag replaces the old one" "$(tail -1 $M/curl.codes) $ETAG_CUR" '200 "ffaa11bb22cc33dd44ee55ff66778800"'
echo '"zz; rm -rf /"' > $M/etag.srv; echo three > $M/body.srv; fetch_frame weather landscape; paint_next
check "an ETag that is not the host's quoted-hex form is dropped (nothing odd reaches the next curl)" "[$ETAG_CUR]" "[]"
rm -f $CACHE/current.png; ETAG_CUR='"00aa"'; : > $M/curl.args; fetch_frame weather landscape
check "no picture held: no If-None-Match (a 304 would leave nothing to show)" "$(grep -c If-None-Match $M/curl.args)" 0

echo "== Tailscale link: config, the curl route, host failover"
TN=100.64.0   # example tailnet addresses, assembled here (the privacy guard rejects literal IP addresses in tracked files)
printf 'LINK=tailnet\nURL=https://192.168.15.200:8443/frame.png\nTS_HOSTS="%s %s"\nTS_PORT=1055\nTS_NAME=inkdock\n' $TN.1 $TN.2 > $M/base/tn.conf; : > $M/base/tn.hdr
tncfg() { ( . $P/kindle/inkdock/inkdock.sh; BASE=$M/base; STATE=$M/base/state; LOG=$M/base/inkdock.log; SRC=$M/src; PROFILE=tn; load_config; echo "$LINK|$TS_HOSTS|$TS_PORT|$NET_CHECK" ) 2>&1 | tail -1; }
check "a tailnet profile loads (and needs Wi-Fi)" "$(tncfg)" "tailnet|$TN.1 $TN.2|1055|wifi"
printf 'LINK=tailnet\nURL=https://192.168.15.200:8443/frame.png\nTS_HOSTS="%s; reboot"\n' $TN.1 > $M/base/tn.conf
check "TS_HOSTS takes addresses only" "$(tncfg | grep -c 'TS_HOSTS must list')" 1
printf 'LINK=tailnet\nURL=https://192.168.15.200:8443/frame.png\n' > $M/base/tn.conf
check "a tailnet profile without TS_HOSTS is refused" "$(tncfg | grep -c 'TS_HOSTS must list')" 1
rm -f $M/base/tn.conf $M/base/tn.hdr
cat > $M/bin/curl <<EOS
#!/bin/sh
echo "\$*" >> $M/curl.args
out=""; hdr=""; to=""
while [ \$# -gt 0 ]; do case "\$1" in -o) out="\$2"; shift;; -D) hdr="\$2"; shift;; --connect-to) to="\$2"; shift;; --) break;; esac; shift; done
case "\$to" in *:\$(cat $M/ts.good):*) ;; *) echo "curl: (28) timeout" >&2; exit 28;; esac
printf 'HTTP/1.0 200 OK\r\nX-Refresh-Seconds: 60\r\n\r\n' > "\$hdr"; { printf '\211PNG\r\n\032\n'; head -c 2000 /dev/zero; } > "\$out"
EOS
LINK=tailnet; TS_HOSTS="$TN.1 $TN.2"; TS_PORT=1055; TS_HOST_CUR=""; ETAG_CUR=""; echo $TN.1 > $M/ts.good; : > $M/curl.args
fetch_frame weather landscape
check "the fetch goes through the local SOCKS5 port to the first computer, URL and certificate name unchanged" \
  "$? $(grep -c -- '--socks5-hostname 127.0.0.1:1055 --connect-to 192.168.15.200:8443:'$TN'.1:8443 ' $M/curl.args) $(grep -c 'https://192.168.15.200:8443/frame.png?mode=weather' $M/curl.args) $TS_HOST_CUR" "0 1 1 $TN.1"
echo $TN.2 > $M/ts.good; : > $M/curl.args; fetch_frame weather landscape
check "first computer silent: the second is asked in the same cycle and remembered" "$? $(grep -c . $M/curl.args) $TS_HOST_CUR" "0 2 $TN.2"
: > $M/curl.args; fetch_frame weather landscape
check "next time the good one is asked first" "$(grep -c . $M/curl.args) $(grep -c "$TN.2:8443 " $M/curl.args)" "1 1"
echo $TN.2 > $M/ts.good; TS_PRIMARY_NEXT=0; NAV_FETCH=1; : > $M/curl.args; fetch_frame weather landscape
check "a fetch after a tap never waits on the primary recheck (up to 4 s when that computer is off)" "$(grep -c . $M/curl.args) $TS_HOST_CUR $(grep -c "$TN.2:8443 " $M/curl.args)" "1 $TN.2 1"
echo $TN.1 > $M/ts.good; NAV_FETCH=0; TS_PRIMARY_NEXT=0; : > $M/curl.args; fetch_frame weather landscape
check "the first configured host is retried periodically after a fallback, then becomes primary again" "$(grep -c . $M/curl.args) $TS_HOST_CUR" "1 $TN.1"
echo $TN.9 > $M/ts.good; fetch_frame weather landscape; check "nobody answers: the fetch fails" $? 1
# screen mirror over Tailscale: a computer that says it is the Mac is only the fallback
cat > $M/bin/curl <<EOS
#!/bin/sh
echo "\$*" >> $M/curl.args
out=""; hdr=""; to=""
while [ \$# -gt 0 ]; do case "\$1" in -o) out="\$2"; shift;; -D) hdr="\$2"; shift;; --connect-to) to="\$2"; shift;; --) break;; esac; shift; done
case "\$to" in *:$TN.1:*) [ -f $M/pc.up ] || { echo "curl: (28) timeout" >&2; exit 28; }; who=pc;; *:$TN.2:*) who=mac;; *) exit 7;; esac
printf 'HTTP/1.0 200 OK\r\nX-Refresh-Seconds: 10\r\nX-InkDock-Mode: screen\r\nX-InkDock-Host: %s\r\n\r\n' \$who > "\$hdr"; { printf '\211PNG\r\n\032\n'; echo \$who; head -c 2000 /dev/zero; } > "\$out"
EOS
TS_HOSTS="$TN.1 $TN.2"; TS_HOST_CUR=""; TS_MAC_HOST=""; TS_PRIMARY_NEXT=0; ETAG_CUR=""; SCREEN_ON=1; rm -f $M/pc.up; : > $M/curl.args
fetch_frame screen landscape
check "mirror, PC silent: the Mac's notice is shown, and the Mac is remembered" "$? $TS_HOST_CUR $TS_MAC_HOST $(sed -n 3p $CACHE/next.png | head -c 3) $SERVER_HOST" "0 $TN.2 $TN.2 mac mac"
touch $M/pc.up; : > $M/curl.args; NAV_FETCH=1; fetch_frame screen landscape
check "mirror: the next fetch asks the PC before the remembered Mac, and stays there" "$? $(head -1 $M/curl.args | grep -c "$TN.1:8443") $(grep -c . $M/curl.args) $TS_HOST_CUR $SERVER_HOST $(sed -n 3p $CACHE/next.png | head -c 2)" "0 1 1 $TN.1 pc pc"
TS_HOST_CUR="$TN.2"; TS_MAC_HOST=""; : > $M/curl.args; fetch_frame screen landscape
check "mirror: a Mac that answers first is passed over for the PC in the same cycle" "$? $(grep -c . $M/curl.args) $TS_HOST_CUR $TS_MAC_HOST $SERVER_HOST $(ls $CACHE/hdr.mac $CACHE/next.mac 2>/dev/null | wc -l | tr -d ' ')" "0 2 $TN.1 $TN.2 pc 0"
SCREEN_ON=0; TS_HOST_CUR="$TN.2"; : > $M/curl.args; fetch_frame weather landscape
check "no mirror: the Mac's pictures are taken as before" "$? $(grep -c . $M/curl.args) $TS_HOST_CUR" "0 1 $TN.2"
echo "== the computer chosen in the Control Center, over Tailscale"
touch $M/pc.up; PREFER_HOST=mac; TS_HOST_CUR="$TN.1"; TS_MAC_HOST=""; TS_PC_HOST=""; : > $M/curl.args; fetch_frame weather landscape
check "Mac chosen, the PC answers first: passed over for the Mac in the same cycle, both learnt" "$? $(grep -c . $M/curl.args) $TS_HOST_CUR $SERVER_HOST $TS_PC_HOST $TS_MAC_HOST" "0 2 $TN.2 mac $TN.1 $TN.2"
: > $M/curl.args; TS_PRIMARY_NEXT=0; fetch_frame weather landscape
check "... and next time the Mac is asked first and kept (no recheck of the PC: the Mac is the one to come back to)" "$? $(grep -c . $M/curl.args) $(head -1 $M/curl.args | grep -c "$TN.2:8443") $TS_HOST_CUR" "0 1 1 $TN.2"
PREFER_HOST=pc; : > $M/curl.args; fetch_frame weather landscape
check "PC chosen: the PC first" "$? $(head -1 $M/curl.args | grep -c "$TN.1:8443") $TS_HOST_CUR $SERVER_HOST" "0 1 $TN.1 pc"
rm -f $M/pc.up; : > $M/curl.args; fetch_frame weather landscape
check "PC chosen but silent: the Mac's picture is shown rather than nothing" "$? $TS_HOST_CUR $SERVER_HOST" "0 $TN.2 mac"
PREFER_HOST=""; NAV_FETCH=0; SERVER_HOST=""; TS_MAC_HOST=""; TS_PC_HOST=""; TS_HOST_CUR=""; rm -f $M/pc.up
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Host: mac\r\nX-InkDock-Computers: pc=1 mac=1\r\n\r\n' > "$CACHE/hdr"; parse_response_headers
check "X-InkDock-Computers is read" "$SERVER_COMPUTERS" "pc=1 mac=1"
printf 'HTTP/1.0 200 OK\r\nX-InkDock-Computers: pc=1; rm -rf /\r\n\r\n' > "$CACHE/hdr"; parse_response_headers
check "... and anything else in it is dropped" "[$SERVER_COMPUTERS]" "[]"

echo "== the Control Center's computer row"
s_ld="$LOCAL_DIR"; s_fn="$fail_n"; s_link="$LINK"; s_prof="$PROFILE"
LOCAL_DIR=""; fail_n=0; SERVER_HOST=mac; SERVER_COMPUTERS="pc=1 mac=1"
check "both answer, on the Mac: Mac showing, PC switch" "$(use_btn_state mac) $(use_btn_state pc)" "showing switch"
SERVER_COMPUTERS="pc=0 mac=1"; check "the PC does not answer: PC retry" "$(use_btn_state pc)" "retry"
SERVER_COMPUTERS=""; check "an older host that does not say: retry (tapping still tries)" "$(use_btn_state pc)" "retry"
fail_n=3; SERVER_COMPUTERS="pc=1 mac=1"; check "no pictures at the moment: both retry" "$(use_btn_state mac) $(use_btn_state pc)" "retry retry"
fail_n=0; LOCAL_DIR=inbox; check "the Mac's pushed pictures: Mac showing, PC retry" "$(use_btn_state mac) $(use_btn_state pc)" "showing retry"
LOCAL_DIR=""; orient=landscape; FSFX=""; MENU_XY=1; : > $M/calls.log; use_btn_paint
check "both states are painted as pieces at their places" "$(grep -c 'eips -g .*/menu/use-mac-showing.landscape.x[0-9]*.y[0-9]*.png -x [0-9]* -y [0-9]*' $M/calls.log) $(grep -c 'use-pc-switch.landscape.x' $M/calls.log)" "1 1"
MENU_XY=0; : > $M/calls.log; use_btn_paint; check "no eips -x/-y: nothing painted (the picture's 'tap to use' stays, and tapping still works)" "$(grep -c use- $M/calls.log)" 0
MENU_XY=""
# tapping: on the Mac's cable, the PC -> a hop to the wireless profile, the PC first; the choice is remembered
LINK=usb; PROFILE=wired; SERVER_HOST=mac; HOP_NOW=0; HANDOFF_TO=""; WIRELESS_PROFILE=tailnet; : > $M/base/tailnet.conf
use_computer pc; rc=$?
check "on the Mac's cable, PC: the loop ends with a hop to Tailscale, the PC first, remembered" "$rc $HOP_NOW $HANDOFF_TO $HOP_KIND $(cat $STATE/prefer.host)" "1 1 tailnet to-pc pc"
HOP_NOW=0; HANDOFF_TO=""; use_computer mac; check "the computer already on the cable: nothing to switch" "$? $HOP_NOW" "0 0"
LINK=tailnet; SERVER_HOST=pc; TS_HOST_CUR="$TN.1"; use_computer mac
check "over Tailscale: carry on, ask the Mac next (the current address is let go)" "$? $HOP_NOW [$TS_HOST_CUR] $PREFER_HOST" "0 0 [] mac"
LOCAL_DIR=inbox; LINK=usb; rm -f $STATE/reconnect.req; use_computer pc
check "pushed pictures, PC: the auto watcher looks for the PC (cable, then Tailscale)" "$? $(cat $STATE/reconnect.req)" "1 $PROFILE"
echo "" > $STATE/prefer.host; prefer_load; check "an empty or odd choice means none" "[$PREFER_HOST]" "[]"
echo pc > $STATE/prefer.host; prefer_load; check "the choice is read back at the start of a loop" "$PREFER_HOST" pc
rm -f $STATE/prefer.host $STATE/reconnect.req $M/base/tailnet.conf; PREFER_HOST=""; HOP_NOW=0; HANDOFF_TO=""; SERVER_HOST=""; SERVER_COMPUTERS=""; TS_HOST_CUR=""
LOCAL_DIR="$s_ld"; fail_n="$s_fn"; LINK="$s_link"; PROFILE="$s_prof"

case "$(uname -s 2>/dev/null)" in MINGW*|MSYS*|CYGWIN*) ts_unix=0 ;; *) ts_unix=1 ;; esac
if [ "$ts_unix" = 0 ]; then
  echo "== Tailscale client: SKIPPED on Windows (the fake daemon needs a Unix-domain socket; the Kindle is Linux, and the macOS run covers it)"
else
echo "== Tailscale client: start, one-time key, state kept in RAM and saved back, stop"
TS_DIR=$M/src/ts; TS_RUN=$M/base/ts; rm -rf $TS_DIR $TS_RUN; mkdir -p $TS_DIR
LINK=tailnet; ts_start; check "no binaries on the Kindle: a clear log line, no start" "$? $(grep -c 'inkdock/ts/tailscaled and tailscale are not on the Kindle' $LOG)" "1 1"
cat > $TS_DIR/tailscaled <<EOS
#!/bin/sh
echo "tailscaled \$*" >> $M/ts.calls
for a in "\$@"; do case "\$a" in --socket=*) sock="\${a#--socket=}";; --state=*) st="\${a#--state=}";; esac; done
[ -f $M/ts.crash ] && { echo "fatal error: kernel too old" >&2; exit 2; }
echo node-key-1 > "\$st"
exec "$PY" -c "import socket,sys,time,signal; s=socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); signal.signal(signal.SIGTERM, lambda *a: sys.exit(0)); time.sleep(60)" "\$sock"
EOS
cat > $TS_DIR/tailscale <<EOS
#!/bin/sh
echo "tailscale \$*" >> $M/ts.calls
[ -f $M/ts.needlogin ] && { echo "To authenticate, visit:"; echo "https://login.tailscale.com/a/abc123DEF"; exit 1; }
exit 0
EOS
chmod +x $TS_DIR/tailscaled $TS_DIR/tailscale
echo tskey-auth-EXAMPLE > $TS_DIR/authkey; : > $M/ts.calls; : > $M/calls.log
ts_start; rc=$?
check "the daemon runs in userspace mode with a loopback-only SOCKS5 port, state and socket in RAM, no log upload" \
  "$rc $(grep -c -- "tailscaled --tun=userspace-networking --socks5-server=127.0.0.1:1055 --state=$TS_RUN/tailscaled.state --socket=$TS_RUN/tailscaled.sock --no-logs-no-support" $M/ts.calls)" "0 1"
check "sign-in: shields up, no DNS or route changes, the key read from its file (never on the command line)" \
  "$(grep -c -- "up --hostname=inkdock --shields-up --accept-dns=false --accept-routes=false --timeout=30s --auth-key=file:$TS_DIR/authkey" $M/ts.calls) $(grep -c tskey-auth $M/ts.calls)" "1 0"
check "after signing in the one-time key is deleted and the identity is saved to the USB partition" "$([ -e $TS_DIR/authkey ] && echo kept || echo gone) $(cat $TS_DIR/tailscaled.state) $([ -f $STATE/ts.up ] && echo up)" "gone node-key-1 up"
ts_ready; check "ts_ready is free while it is up" "$? $(grep -c '^tailscale .* up ' $M/ts.calls)" "0 1"
d="$(cat $STATE/ts.pid)"; ts_stop
check "stop ends the daemon and clears the flags" "$(kill -0 $d 2>/dev/null && echo alive || echo gone)$([ -f $STATE/ts.pid ] && echo pid)$([ -f $STATE/ts.up ] && echo up)" "gone"
: > $M/ts.needlogin; : > $M/calls.log; ts_start; rc=$?
check "not signed in and no key: the sign-in address goes to the screen and the log, and the link is not up" \
  "$rc $(grep -c 'eips 2 6 https://login.tailscale.com/a/abc123DEF' $M/calls.log) $(grep -c 'sign this Kindle in at https://login.tailscale.com/a/abc123DEF' $LOG)$([ -f $STATE/ts.up ] && echo up)" "1 1 1"
ts_next=$(( $(date +%s) + 60 )); n=$(grep -c '^tailscale .* up ' $M/ts.calls); ts_ready
check "a failed sign-in is retried at most once a minute" "$? $(( $(grep -c '^tailscale .* up ' $M/ts.calls) - n ))" "1 0"
ts_stop; rm -f $M/ts.needlogin
: > $M/ts.crash; ts_start; rc=$?
check "a daemon that dies at start (e.g. the kernel is too old for this build) is reported with its last words" "$rc $(grep -c 'the daemon did not start: .*kernel too old' $LOG)$([ -f $STATE/ts.pid ] && echo pid)" "1 1"
rm -f $M/ts.crash
fi
echo 0 > $ST/wireless; rm -f $STATE/air.forced $STATE/air.prev; air_need_wifi
check "airplane mode is switched off for the wireless dashboard" "$(cat $ST/wireless)$([ -f $STATE/air.forced ] && echo marked)" "1marked"
air_restore; check "and put back on exit" "$(cat $ST/wireless)$([ -f $STATE/air.forced ] && echo marked)" "0"
echo 1 > $ST/wireless; LINK=usb

echo "== mirror gestures: pinch and drag (only in the mirror; a moving finger is never a hold)"
eval "$(sed -n '/^wait_gesture() {/,/^}/p' $P/kindle/inkdock/inkdock.sh)"   # the menu tests replaced it with a fake (fake_gestures)
OLDT=$TOUCH; TOUCH=$M/g.bin; orient=landscape; FLIP=0; TOUCH_HELD=0; exec 3<&-
"$PY" "$HERE/mkevents.py" $M/g.bin landscape pinch 500 500 200 400 6; SCREEN_ON=1; wait_gesture 3
case "$GQ" in p19[89]_*|p20[01]_*) gq_ok=1 ;; *) gq_ok=0 ;; esac
check "mirror: two fingers spreading to twice their distance are a pinch of ~200 % ($GQ)" "$GESTURE $gq_ok $g_fm" "pinch 1 2"
gq_c="${GQ#*_}"; gq_x=$(( ${gq_c%_*} - 500 )); gq_y=$(( ${gq_c#*_} - 500 ))
check "... centred where the fingers started (the middle, within 2 per-mille)" "$([ ${gq_x#-} -le 2 ] && [ ${gq_y#-} -le 2 ] && echo middle)" "middle"
"$PY" "$HERE/mkevents.py" $M/g.bin landscape pinch 300 400 400 200 4; wait_gesture 3
case "$GQ" in p49_*|p50_*|p51_*) gq_ok=1 ;; *) gq_ok=0 ;; esac
check "mirror: fingers closing to half are a pinch of ~50 % ($GQ)" "$GESTURE $gq_ok" "pinch 1"
SCREEN_ON=0; "$PY" "$HERE/mkevents.py" $M/g.bin landscape pinch 500 500 200 400 6; wait_gesture 3
check "outside the mirror the same spread is ignored as a long drag, as before (no pinch)" "$GESTURE [$GQ]" "none []"
SCREEN_ON=1; "$PY" "$HERE/mkevents.py" $M/g.bin landscape drag 300 500 600 450 5; wait_gesture 3
check "mirror: a one-finger drag is a pan by the finger's travel (per-mille)" "$GESTURE $GQ" "pan m300_-50"
"$PY" "$HERE/mkevents.py" $M/g.bin landscape drag 500 500 560 500 3; wait_gesture 3
check "mirror: even a short drag (60 per-mille, past MOVE_MIN) pans" "$GESTURE $GQ" "pan m60_0"
"$PY" "$HERE/mkevents.py" $M/g.bin landscape tap 500 500; wait_gesture 3
check "mirror: a tap is still a tap (zoom / edge taps)" "$GESTURE [$GQ]" "tap []"
"$PY" "$HERE/mkevents.py" $M/g.bin landscape drag 500 40 500 500 4; wait_gesture 3
check "mirror: the top-centre swipe down still opens the menu" "$GESTURE" "swipe"
SCREEN_ON=0; "$PY" "$HERE/mkevents.py" $M/g.bin landscape drag 500 500 560 500 3; wait_gesture 3
check "outside the mirror a short drag is a tap, as before" "$GESTURE [$GQ]" "tap []"
s_mode="$SERVER_MODE"; SERVER_MODE=claude
"$PY" "$HERE/mkevents.py" $M/g.bin landscape drag 500 800 510 500 4; wait_gesture 3
check "AI-agent view: a vertical drag up scrolls the section it started on (start point, travel)" "$GESTURE $GQ $(( SCROLL_X / 10 )),$(( SCROLL_Y / 10 ))" "scroll m0_-300 50,79"
"$PY" "$HERE/mkevents.py" $M/g.bin landscape drag 500 500 500 590 3; wait_gesture 3
check "... a drag down scrolls back" "$GESTURE $GQ" "scroll m0_90"
"$PY" "$HERE/mkevents.py" $M/g.bin landscape drag 500 500 500 530 3; wait_gesture 3
check "... a drift under SCROLL_MIN is still a tap" "$GESTURE [$GQ]" "tap []"
"$PY" "$HERE/mkevents.py" $M/g.bin landscape drag 300 500 700 540 4; wait_gesture 3
check "... a sideways drag is no scroll" "$GESTURE" "none"
"$PY" "$HERE/mkevents.py" $M/g.bin landscape drag 500 40 500 500 4; wait_gesture 3
check "... and the top-centre swipe down still opens the menu" "$GESTURE" "swipe"
SERVER_MODE=weather; "$PY" "$HERE/mkevents.py" $M/g.bin landscape drag 500 800 510 500 4; wait_gesture 3
check "other views: the same drag is ignored, as before" "$GESTURE [$GQ]" "none []"
check "the scroll goes to the host with its start point and travel" "$(grep -c 'TAP_QS="&tx=$SCROLL_X&ty=$SCROLL_Y&g=$GQ"' $P/kindle/inkdock/inkdock.sh)" 1
SERVER_MODE="$s_mode"
FIFO=$M/g.fifo; rm -f $FIFO; mkfifo $FIFO; TOUCH=$FIFO; SCREEN_ON=1
"$PY" "$HERE/mkevents.py" $M/gl.bin landscape land 400 500; "$PY" "$HERE/mkevents.py" $M/gm.bin landscape move 600 500; "$PY" "$HERE/mkevents.py" $M/gu.bin landscape lift
( cat $M/gl.bin; sleep 0.5; cat $M/gm.bin; sleep 3.5; cat $M/gu.bin ) > $FIFO & wait_gesture 8; wait
check "mirror: a slow drag held past 3 s is still a pan, not a rotate" "$GESTURE $GQ" "pan m200_0"
TOUCH=$M/g.bin; "$PY" "$HERE/mkevents.py" $M/g.bin landscape drag 500 500 530 500 3; wait_gesture 3
check "mirror: a 30 per-mille drift is a pan on the picture" "$GESTURE" "pan"
IN_MENU=1; wait_gesture 3
check "... but in the Control Center the same touch is a tap on a button (the menu looked frozen)" "$GESTURE [$GQ]" "tap []"
IN_MENU=0; check "menu_loop marks itself while it runs" "$(grep -c 'IN_MENU=1; menu_run; IN_MENU=0' $P/kindle/inkdock/inkdock.sh)" 1
SCREEN_ON=0; TOUCH=$OLDT
check "the main loop sends a pinch / pan to the host on the next fetch" "$(grep -c 'TAP_QS="&g=$GQ"; NAV_FETCH=1' $P/kindle/inkdock/inkdock.sh)" 1

echo "== the touchscreen for the dashboard alone (TOUCH_GRAB)"
cat > $M/bin/fake-luajit <<EOS
#!/bin/sh
echo "\$*" > $M/grab.args
[ -f $M/grab.fail ] && exit 3
cat "\$2" > "\$3"
exec sleep 30
EOS
chmod +x $M/bin/fake-luajit
"$PY" "$HERE/mkevents.py" $M/grabtap.bin landscape tap 800 500
OLDT=$TOUCH; TOUCH=$M/grabtap.bin; TOUCH_GRAB=auto; LUAJIT=$M/bin/fake-luajit; rm -f $BASE/luajit $M/grab.fail; : > $LOG; TOUCH_HELD=0
grab_start; r=$?
check "grab: KOReader's luajit is copied into RAM and holds the touchscreen" "$r $([ -x $BASE/luajit ] && echo ram) $(grep -c "the dashboard's alone" $LOG)" "0 ram 1"
check "grab: the helper is given the device and the FIFO" "$(cut -d' ' -f2- $M/grab.args)" "$TOUCH $BASE/touch.fifo"
check "grab: the Lua helper asks for EVIOCGRAB" "$(grep -c '0x40044590' $BASE/grab.lua)" 1
touch_hold; wait_gesture 3
check "grab: the dashboard reads its touches through the helper" "$GESTURE $SIDE $TOUCH_HELD" "tap next 1"
kill "$GRAB_PID" 2>/dev/null; wait "$GRAB_PID" 2>/dev/null; grab_check
check "grab: a helper that dies is noticed; the device is read directly again" "[$GRAB_PID] $(grep -c 'grab helper is gone' $LOG)" "[] 1"
exec 3<&-; TOUCH_HELD=0
: > $M/grab.fail; : > $LOG; grab_start; r=$?
check "grab refused (helper exits 3): logged, and touches are read shared" "$r [$GRAB_PID] $(grep -c 'rc=3' $LOG)" "1 [] 1"
rm -f $M/grab.fail $BASE/luajit; LUAJIT=$M/nothing; : > $LOG; grab_start; grab_start
check "no KOReader: said once, nothing started" "$? [$GRAB_PID] $(grep -c 'no .*nothing (KOReader)' $LOG)" "1 [] 1"
TOUCH_GRAB=no; grab_start; check "TOUCH_GRAB=no: never grabs" "$?" 1
check "run_loop grabs first and its EXIT trap lets go" "$(grep -c '^    grab_start   # first' $P/kindle/inkdock/inkdock.sh) $(grep -c "trap 'paint_wait; stream_stop; watch_stop; grab_stop;" $P/kindle/inkdock/inkdock.sh)" "1 1"
sleep 30 & orphan=$!; echo $orphan > $STATE/grab.pid; : > $LOG; grab_orphan
check "the auto watcher stops a helper no dashboard is using (it would keep every touch from the stock UI)" "$(kill -0 $orphan 2>/dev/null && echo alive || echo stopped) $([ -f $STATE/grab.pid ] && echo pid) $(grep -c 'no dashboard was using' $LOG)" "stopped  1"
check "the helper also lets go by itself once its dashboard is gone" "$(grep -c 'C.getppid() ~= parent then break' $P/kindle/inkdock/inkdock.sh)" 1
check "a refresh that execs the new script lets go first (exec skips the EXIT trap)" "$(grep -B1 'INKDOCK_RESTART=1 exec sh' $P/kindle/inkdock/inkdock.sh | grep -c grab_stop)" 1
TOUCH=$OLDT; TOUCH_GRAB=auto; grab_said=""

echo "== a hop keeps the screen: no home screen between the two dashboards"
: > $M/calls.log; : > $LOG; : > $STATE/ui.frozen; HANDOFF_TO=tailnet; HOP_KIND=pc; STOP_FRAMEWORK=yes; UI_FREEZE=yes; orient=landscape; FSFX=""; FLIP=0
mkdir -p $BASE/menu; : > $BASE/menu/hop-pc.landscape.png; release_screen
check "the stock UI stays frozen behind the hop picture" "$(grep -c 'killall -CONT\|booklet.home' $M/calls.log) $(grep -c 'eips .*hop-pc.landscape.png' $M/calls.log) $(grep -c "hand-over to 'tailnet'" $LOG)" "0 1 1"
check "... and the frontlight / screensaver are left as the dashboard set them" "$(grep -c 'flIntensity\|preventScreenSaver' $M/calls.log)" 0
HANDOFF_TO=""; rm -f $STATE/ui.frozen; : > $M/calls.log; release_screen
check "without a hop the screen is given back as before" "$(grep -c 'preventScreenSaver 0' $M/calls.log)" 1
: > $STATE/ui.frozen; echo 9 > $STATE/fl_saved; : > $M/calls.log; INKDOCK_HANDOFF=1; INKDOCK_RESTART=""; take_screen
check "the next loop takes the frozen screen over as it is (no second freeze, the user's own brightness kept)" "$(grep -c 'killall -STOP' $M/calls.log) $(cat $STATE/fl_saved)" "0 9"
unset INKDOCK_HANDOFF; INKDOCK_RESTART=""; rm -f $STATE/ui.frozen
check "the hop's new loop is told it is a hop; a failed one still gives the screen back" "$(grep -c 'INKDOCK_HANDOFF=1 setsid sh' $P/kindle/inkdock/inkdock.sh) $(grep -c 'INKDOCK_RESTART\$INKDOCK_HANDOFF" \] && trap' $P/kindle/inkdock/inkdock.sh)" "1 1"
check "the hop pictures exist (to the PC, back, and wireless)" "$(ls $M/base/menu/hop-pc.*.png $M/base/menu/hop-back.*.png $M/base/menu/hop-wireless.*.png 2>/dev/null | wc -l | tr -d ' ')" 12

echo "== the mirror's change watch brings the picture itself (one connection per update)"
cat > $M/bin/curl-inline <<EOS
#!/bin/sh
echo "\$*" >> $M/curl.args
out=""; hdr=""
while [ \$# -gt 0 ]; do case "\$1" in -o) out="\$2"; shift;; -D) hdr="\$2"; shift;; --) break;; esac; shift; done
code=\$(cat $M/inline.code)
printf 'HTTP/1.0 %s X\r\nX-InkDock-Mode: screen\r\nX-Refresh-Seconds: 10\r\n\r\n' "\$code" > "\$hdr"
[ "\$code" = 200 ] && { printf '\211PNG\r\n\032\n'; echo inline; head -c 2000 /dev/zero; } > "\$out"
exit 0
EOS
chmod +x $M/bin/curl-inline
OLDCURL="$CURL"; CURL=$M/bin/curl-inline; LINK=usb; LOCAL_DIR=""; URL="https://192.168.15.200:8443/frame.png"; HDR_FILE=$M/hdr; : > $HDR_FILE; CA_FILE=""
REGION_OK=0; ETAG_CUR=""; SERVER_WATCH=s0a1b2; WATCH_OFF_UNTIL=0; TAP_QS=""; echo 200 > $M/inline.code; : > $M/curl.args
watch_start screen landscape; wait "$WATCH_PID" 2>/dev/null
check "the mirror's watch asks for the picture inline" "$(grep -c '&w=[0-9]*&s=s0a1b2&i=1' $M/curl.args) $(grep -c -- '-o .*watch.png' $M/curl.args)" "1 1"
watch_poll; r=$?; check "a 200 is a change, with its picture" "$r $WATCH_INLINE" "0 1"
printf '#!/bin/sh\necho "SECOND FETCH" >> %s/curl.args; exit 7\n' "$M" > $M/bin/curl-fail; chmod +x $M/bin/curl-fail; CURL=$M/bin/curl-fail; REGION_QS=""
fetch_frame screen landscape; r=$?
check "the fetch that follows uses it: no second request" "$r $(grep -c 'SECOND FETCH' $M/curl.args) $(sed -n 3p $CACHE/next.png | head -c 6) $SERVER_MODE" "0 0 inline screen"
CURL=$M/bin/curl-inline; : > $M/curl.args; SERVER_WATCH=s0a1b2; watch_start weather landscape; wait "$WATCH_PID" 2>/dev/null
check "other views keep the plain watch (no picture)" "$(grep -c '&i=1' $M/curl.args) $(grep -c -- '-o /dev/null' $M/curl.args)" "0 1"
echo 204 > $M/inline.code; SERVER_WATCH=s0a1b2; watch_start screen landscape; wait "$WATCH_PID" 2>/dev/null; watch_poll; r=$?
check "an older host's 204: a change without a picture (the normal fetch follows)" "$r $WATCH_INLINE" "0 0"
echo 200 > $M/inline.code; SERVER_WATCH=s0a1b2; watch_start screen landscape; wait "$WATCH_PID" 2>/dev/null; watch_poll; TAP_QS="&g=m10_0"; CURL=$M/bin/curl-fail; : > $M/curl.args
fetch_frame screen landscape
check "a gesture in between: the inline picture is dropped and the gesture is fetched" "$(grep -c 'SECOND FETCH' $M/curl.args) $WATCH_INLINE" "1 0"
CURL="$OLDCURL"; WATCH_PID=""; SERVER_WATCH=""; TAP_QS=""

echo "== the watch over a link that drops held requests (Tailscale: curl rc=52 after ~30 s)"
printf '#!/bin/sh\necho "$*" >> %s/curl.args; exit 52\n' "$M" > $M/bin/curl52; chmod +x $M/bin/curl52
OLDCURL="$CURL"; CURL=$M/bin/curl52; LINK=usb; URL="https://192.168.15.200:8443/frame.png"; HDR_FILE=$M/hdr; : > $HDR_FILE; CA_FILE=""
: > $LOG; : > $M/curl.args; WATCH_HOLD=""; WATCH_OFF_UNTIL=0; watch_fail_n=0; SERVER_WATCH=abc; LOCAL_DIR=""; GRAB_PID=""
watch_start auto landscape; wait "$WATCH_PID" 2>/dev/null; WATCH_T0=$(( $(date +%s) - 30 ))
watch_poll; r=$?
check "dropped after 30 s: hold half as long and ask again at once (not off for a minute)" \
  "$r $WATCH_HOLD $([ -n "$WATCH_PID" ] && echo armed) $WATCH_OFF_UNTIL $(grep -c 'dropped after 30 s (curl rc=52); holding at most 12 s' $LOG)" "1 12 armed 0 1"
wait "$WATCH_PID" 2>/dev/null
check "... and the new request asks for 12 s" "$(tail -n 1 $M/curl.args | grep -c '&w=12&s=abc')" 1
WATCH_T0=$(( $(date +%s) - 30 )); watch_poll; wait "$WATCH_PID" 2>/dev/null; WATCH_T0=$(( $(date +%s) - 30 )); watch_poll
check "down to 6 s; dropped even then: off for a minute, as before" "$WATCH_HOLD $([ "$WATCH_OFF_UNTIL" -gt "$(date +%s)" ] && echo off)" "6 off"
WATCH_HOLD=""; WATCH_OFF_UNTIL=0; watch_start auto landscape; wait "$WATCH_PID" 2>/dev/null; WATCH_T0=$(date +%s); watch_poll
check "dropped at once (no host there): not a hold problem, off for a minute" "${WATCH_HOLD} $([ "$WATCH_OFF_UNTIL" -gt "$(date +%s)" ] && echo off)" "25 off"
# a finished watch wakes the gesture wait through the touch FIFO (16 bytes touch_scan ignores)
printf '#!/bin/sh\n[ "$1" = -w ] && printf "%%s" "$2"\nexit 0\n' > $M/bin/curlwake; chmod +x $M/bin/curlwake; CURL=$M/bin/curlwake
mkfifo $M/wake.fifo; exec 3<> $M/wake.fifo; GRAB_FIFO=$M/wake.fifo; GRAB_PID=$$; WATCH_OFF_UNTIL=0; SERVER_WATCH=abc
watch_start auto landscape; wait "$WATCH_PID" 2>/dev/null
touch_batch 1; g_l=0; g_px=-; g_py=-; TX=""; TY=""; LX=""; LY=""; touch_scan
check "the watch's 16 bytes arrive on the touch FIFO and are no touch" "$(head -c 16 $CACHE/gb.bin) $g_l" "WAKEWAKEWAKEWAKE 0"
exec 3<&-; rm -f $M/wake.fifo; GRAB_PID=""; GRAB_FIFO=""; WATCH_PID=""; CURL="$OLDCURL"; WATCH_HOLD=""; SERVER_WATCH=""

echo "== the mirror's paints without the stream: KOReader's fbink, DU then a 16-grey repaint"
cat > $M/bin/fbink <<EOS
#!/bin/sh
[ "\$1" = -e ] && { echo "viewWidth=1072;viewHeight=1448;deviceName='Kindle PaperWhite 3';deviceCodename='Muscat';devicePlatform='Wario';deviceId=0x201"; exit 0; }
echo "fbink \$*" >> $M/calls.log; exit 0
EOS
chmod +x $M/bin/fbink
FBINK=$M/bin/fbink; FBINK_OK=""; FBINK_LIB=""; rm -f $BASE/fbink; MIRROR_PAINT=auto; MIRROR_FAST=du; MIRROR_SETTLE=gl16; MIRROR_SETTLE_SECONDS=2
SCREEN_ON=1; IN_MENU=0; CUR_STALE=0; MIRROR_SETTLE_AT=0; MIRROR_SETTLE_REQ=0; printf 'frame-m' > $CACHE/current.png; : > $M/calls.log; : > $LOG
paint partial
check "in the mirror a picture goes up with DU through fbink (copied into RAM), and a repaint is due 2 s later" \
  "$(cat $M/calls.log) $([ -x $BASE/fbink ] && echo ram) $([ "$MIRROR_SETTLE_AT" -ge $(( $(date +%s) + 1 )) ] && echo armed)" "fbink -q -W DU -g file=$CACHE/current.png ram armed"
check "... and says which Kindle fbink found" "$(grep -c "mirror paints: fbink (du while it changes, gl16 once still); deviceName=Kindle PaperWhite 3 deviceCodename=Muscat devicePlatform=Wario deviceId=0x201" $LOG)" 1
: > $M/calls.log; mirror_settle_due "$MIRROR_SETTLE_AT"; r=$?
check "once still: the same picture again in 16 greys (GL16), nothing more pending" "$r $(cat $M/calls.log) $MIRROR_SETTLE_AT $MIRROR_SETTLE_REQ" "0 fbink -q -W GL16 -g file=$CACHE/current.png 0 0"
MIRROR_SETTLE_AT=5; CUR_STALE=1; REGION_FULL_NEXT=0; mirror_settle_due 9; r=$?
check "pieces on the screen: the whole picture is fetched first, then repainted in greys" "$r $REGION_FULL_NEXT $MIRROR_SETTLE_REQ" "2 1 1"
CUR_STALE=0; : > $M/calls.log; paint partial
check "... that next paint is the 16-grey one" "$(cat $M/calls.log) $MIRROR_SETTLE_REQ" "fbink -q -W GL16 -g file=$CACHE/current.png 0"
printf 'p1' > $CACHE/reg-1.png; REG_LIST="1:64:128"; : > $M/calls.log; regions_paint
check "changed pieces in the mirror: DU at their place" "$(cat $M/calls.log)" "fbink -q -W DU -g file=$CACHE/reg-1.png,x=64,y=128"
SCREEN_ON=0; : > $M/calls.log; paint partial
check "outside the mirror: eips as always" "$(cat $M/calls.log)" "eips -g $CACHE/current.png"
SCREEN_ON=1; MIRROR_PAINT=eips; FBINK_OK=""; : > $M/calls.log; paint partial
check "MIRROR_PAINT=eips: eips in the mirror too" "$(cat $M/calls.log)" "eips -g $CACHE/current.png"
MIRROR_PAINT=auto; FBINK_OK=""; SCREEN_ON=0; MIRROR_SETTLE_AT=0; MIRROR_SETTLE_REQ=0

echo "== the mirror's live stream: started after a mirror picture, stopped before anything else paints"
cat > $M/bin/luajit-stub <<EOS
#!/bin/sh
case "\$2" in
  probe) echo "fb mxc_epdc_fb 1072x1448 8 bpp, stride 1088, rotate 0; zlib yes"; exit 0 ;;
  run) echo "painter \$*" >> $M/calls.log; cat > $M/stream.got
       mode="\$(cat $M/painter.mode 2>/dev/null)"
       case "\$mode" in
         rc5) echo "updates=0 fast=0 settle=0 flash=0 kb=0 secs=0 paint_ms=0 link_kbps=0 end=framebuffer" >> "\$5"; exit 5 ;;
         none) echo "updates=0 fast=0 settle=0 flash=0 kb=0 secs=0 paint_ms=0 link_kbps=0 end=no stream" >> "\$5"; exit 0 ;;
         *) printf '"e0e0"' > "\$4"; echo "updates=3 fast=2 settle=1 flash=0 kb=12 secs=1 paint_ms=50 link_kbps=900 end=age" >> "\$5"; exit 0 ;;
       esac ;;
esac
EOS
cat > $M/bin/curlstream <<EOS
#!/bin/sh
echo "\$*" >> $M/curl.args
hdr=""; while [ \$# -gt 0 ]; do [ "\$1" = -D ] && hdr="\$2"; shift; done
code="\$(cat $M/stream.code 2>/dev/null || echo 200)"
printf 'HTTP/1.0 %s X\r\n\r\n' "\$code" > "\$hdr"
[ "\$code" = 200 ] && printf 'STREAMBODY'
[ -f $M/stream.hold ] && sleep 30
exit 0
EOS
chmod +x $M/bin/luajit-stub $M/bin/curlstream
OLDCURL="$CURL"; CURL=$M/bin/curlstream; LUAJIT=$M/bin/luajit-stub; rm -f $BASE/luajit; MIRROR_STREAM=auto; STREAM_OK=""; STREAM_OFF_UNTIL=0; STREAM_FAILS=0
SCREEN_ON=1; SERVER_MODE=screen; LOCAL_DIR=""; ETAG_CUR='"a1"'; CUR_STALE=0; FLIP=0; partials_since_full=0; : > $M/curl.args; : > $M/calls.log; : > $LOG; rm -f $M/painter.mode $M/stream.code $M/stream.hold
stream_start landscape; r=$?
check "a mirror picture on screen: the stream starts (painter probed once and logged)" "$r $([ -n "$PAINTER_PID" ] && echo running) $(grep -c 'mirror stream: available (fb mxc_epdc_fb 1072x1448 8 bpp, stride 1088, rotate 0; zlib yes)' $LOG)" "0 running 1"
while stream_alive; do sleep 1; done
check "one held request for /stream, saying which picture is on the screen" \
  "$(grep -c -- "-H If-None-Match: \"a1\"" $M/curl.args) $(grep -c '/stream?o=landscape&f=0&z=1' $M/curl.args) $(grep -c -- ' -N ' $M/curl.args)" "1 1 1"
stream_check; r=$?
check "it ended by itself (time for a new one): the screen shows its last picture, current.png is older" \
  "$r $ETAG_CUR $CUR_STALE $partials_since_full $(cat $M/stream.got) $STREAM_FAILS" "1 \"e0e0\" 1 1 STREAMBODY 0"
check "the painter was told who to stay alive for and what to write where" "$(grep -c "painter $BASE/painter.lua run $$ $CACHE/stream.etag $CACHE/stream.stats du gl16" $M/calls.log)" 1
SERVER_MODE=claude; stream_start landscape; check "the host shows another view (a Claude request): no stream" $? 1
SERVER_MODE=screen; SCREEN_ON=0; stream_start landscape; check "not in the mirror: no stream" $? 1
SCREEN_ON=1; echo 404 > $M/stream.code; echo none > $M/painter.mode; : > $LOG; ETAG_CUR='"a2"'
stream_start landscape; while stream_alive; do sleep 1; done; stream_check
check "an older host (404): ordinary pictures for 10 min, the screen untouched" \
  "$([ "$STREAM_OFF_UNTIL" -gt $(( $(date +%s) + 500 )) ] && echo off) $ETAG_CUR $(grep -c 'this host does not stream' $LOG)" "off \"a2\" 1"
stream_start landscape; check "... no stream meanwhile" $? 1
STREAM_OFF_UNTIL=0; rm -f $M/stream.code; echo rc5 > $M/painter.mode; : > $LOG
stream_start landscape; while stream_alive; do sleep 1; done; stream_check
check "a framebuffer the painter does not know: off for this run" "$STREAM_OK $(grep -c 'mirror stream: off for this run (painter rc=5: framebuffer)' $LOG)" "0 1"
STREAM_OK=1; rm -f $M/painter.mode; : > $M/stream.hold
stream_start landscape; sleep 1; pp="$PAINTER_PID"; cp_="$STREAM_CURL"
stream_stop
check "a tap, the menu or the end of the dashboard stop it at once (painter and curl)" \
  "[$PAINTER_PID] $(kill -0 "$pp" 2>/dev/null && echo painter-alive) $(kill -0 "$cp_" 2>/dev/null && echo curl-alive)" "[]  "
rm -f $M/stream.hold
check "the loop stops the stream before fetching, the menu and the EXIT trap first" \
  "$(grep -c '^        stream_stop   # (first' $P/kindle/inkdock/inkdock.sh) $(grep -c '^                        stream_stop   # the menu' $P/kindle/inkdock/inkdock.sh) $(grep -c "trap 'paint_wait; stream_stop;" $P/kindle/inkdock/inkdock.sh)" "1 1 1"
MIRROR_STREAM=no; STREAM_OK=""; stream_start landscape; check "MIRROR_STREAM=no: never" $? 1
CURL="$OLDCURL"; MIRROR_STREAM=auto; STREAM_OK=""; SCREEN_ON=0; SERVER_MODE=""; ETAG_CUR=""; CUR_STALE=0

echo; echo "RESULT: $pass passed, $fail failed"; [ "$fail" -eq 0 ]
