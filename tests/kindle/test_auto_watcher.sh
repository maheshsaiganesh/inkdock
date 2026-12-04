#!/bin/bash
# Exercises inkdock.sh `autowatch` (which computer is on the cable -> which dashboard) with stubbed Kindle commands. No device.
HERE="$(cd "$(dirname "$0")" && pwd)"; P="$(cd "$HERE/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
ST=$T/st; mkdir -p "$ST" "$T/bin" "$T/src" "$T/base"

cat > $T/bin/lipc-get-prop <<EOF
#!/bin/sh
case "\$1 \$2" in
 "com.lab126.volumd driveModeState") cat $ST/drive 2>/dev/null || echo 0;;
 "com.lab126.volumd useUsbForNetwork") cat $ST/net 2>/dev/null || echo 0;;
 "com.lab126.powerd isCharging") cat $ST/charging 2>/dev/null || echo 1;;
 *) echo 0;;
esac
EOF
cat > $T/bin/ping <<EOF
#!/bin/sh
[ -f $ST/pcup ] && [ "\$(cat $ST/net 2>/dev/null)" = 1 ]
EOF
cat > $T/bin/setsid <<EOF
#!/bin/sh
grep -q '# UPDATED_FOR_TEST' $T/base/inkdock.sh && echo "client-refreshed" >> $T/spawn.log
echo "spawn: \$*" >> $T/spawn.log
EOF
# the USB-network switch the watcher may flip while probing the cable
cat > $T/bin/lipc-set-prop <<EOF
#!/bin/sh
echo "\$*" >> $T/lipc.log
[ "\$2" = useUsbForNetwork ] && echo "\$3" > $ST/net
exit 0
EOF
cat > $T/bin/ifconfig <<EOF
#!/bin/sh
[ "\$(cat $ST/net 2>/dev/null)" = 1 ] && { echo "usb0 Link"; echo "  inet addr:192.168.15.244"; exit 0; }
exit 1
EOF
for c in eips lsmod rmmod modprobe stop start status; do printf '#!/bin/sh\nexit 0\n' > $T/bin/$c; done
chmod +x $T/bin/*
cp "$P/kindle/inkdock/inkdock.sh" "$T/src/inkdock.sh"
cp "$T/src/inkdock.sh" "$T/base/inkdock.sh"
printf 'AUTO_PC=wired\nAUTO_MAC=away\nAUTO_PC_IP=192.168.15.200\nAUTO_HOST_MAX_AGE=300\nAUTO_PC_WAIT=3\nAUTO_RETRY_SECONDS=2\nAUTO_MAX_TRIES=2\nAUTO_SETTLE=0\n' > "$T/src/auto.conf"
export PATH="$T/bin:$PATH" INKDOCK_SRC=$T/src INKDOCK_BASE=$T/base INKDOCK_EIPS=$T/bin/eips INKDOCK_CURL=$(which curl) INKDOCK_TOUCH=/nonexistent INKDOCK_WATCH_SECONDS=1
unset INKDOCK_DOCKED; export INKDOCK_DOCKED_FILE=$ST/dockfile

pass=0; fail=0
check() { if [ "$2" = "$3" ]; then echo "  PASS  $1"; pass=$((pass+1)); else echo "  FAIL  $1 (got '$2', want '$3')"; fail=$((fail+1)); fi; }
reset() { rm -rf "$T/base/state" "$T/spawn.log" "$T/lipc.log" "$T/src/host" "$ST/pcup"; mkdir -p "$T/base/state" "$T/base/cache"; echo 0 > $ST/drive; echo 0 > $ST/net; echo 1 > $ST/dockfile; echo 1 > $ST/charging; : > $T/spawn.log; : > $T/base/inkdock.log; }
run_watch() { bash --posix "$T/base/inkdock.sh" autowatch > /dev/null 2>&1 & W=$!; sleep "${1:-4}"; kill -TERM $W 2>/dev/null; wait $W 2>/dev/null; }
spawned() { grep -c "inkdock.sh loop $1" "$T/spawn.log"; }
# GROUP=A..E runs one independent group of scenarios (tests/run_all.sh runs the five side by side, each in its own temp folder);
# no GROUP runs them all, one after another, as before.
g() { [ -z "${GROUP:-}" ] || [ "$GROUP" = "$1" ]; }
WIFI_CONF='AUTO_PC=wired\nAUTO_MAC=away\nAUTO_PC_IP=192.168.15.200\nAUTO_HOST_MAX_AGE=300\nAUTO_PC_WAIT=2\nAUTO_RETRY_SECONDS=2\nAUTO_MAX_TRIES=2\nAUTO_SETTLE=0\nAUTO_WIFI=tailnet\n'
now=$(date +%s)

if g A; then
echo "S1  PC left a fresh note -> wired, no USB switching by the watcher"
reset; echo "pc $now" > $T/src/host; run_watch
check "spawned wired" "$(spawned wired)" 1; check "away not spawned" "$(spawned away)" 0; check "note consumed" "$([ -e $T/src/host ] && echo kept || echo gone)" gone; check "net untouched" "$(cat $ST/net)" 0

echo "S2  Mac left a fresh note -> away"
reset; echo "mac $now" > $T/src/host; run_watch
check "spawned away" "$(spawned away)" 1; check "wired not spawned" "$(spawned wired)" 0; check "net untouched" "$(cat $ST/net)" 0

echo "S3  no note, PC answers on the cable -> wired, USB network stays on"
reset; touch $ST/pcup; run_watch 7
check "spawned wired" "$(spawned wired)" 1; check "net on" "$(cat $ST/net)" 1

echo "S4  no note, nobody answers -> NOTHING starts (never guess 'Mac'), USB network off, bounded retries"
reset; run_watch 32
check "nothing spawned (no stale Mac frames)" "$(( $(spawned wired) + $(spawned away) ))" 0; check "net off again" "$(cat $ST/net)" 0
check "did not guess" "$(grep -c 'not guessing' $T/base/inkdock.log | awk '{print ($1>=1)}')" 1
check "gave up after AUTO_MAX_TRIES" "$(grep -c 'giving up until the cable' $T/base/inkdock.log)" 1
check "tried exactly AUTO_MAX_TRIES times" "$(grep -c 'not guessing' $T/base/inkdock.log)" 2

echo "S4b the PC comes up late (after the old 10 s window) -> still wired"
reset; ( sleep 2; touch $ST/pcup ) & run_watch 9
check "spawned wired" "$(spawned wired)" 1; check "away never spawned" "$(spawned away)" 0

fi
if g B; then
echo "S5  a computer has the drive mounted (driveModeState=1) -> do nothing"
reset; echo 1 > $ST/drive; echo "pc $now" > $T/src/host; run_watch
check "nothing spawned" "$(( $(spawned wired) + $(spawned away) ))" 0; check "net untouched" "$(cat $ST/net)" 0; check "note kept for later" "$([ -e $T/src/host ] && echo kept || echo gone)" kept

echo "S6  stale note (20 min old) is ignored -> falls back to the cable test"
reset; echo "mac $((now - 1200))" > $T/src/host; touch $ST/pcup; run_watch 7
check "spawned wired via probe" "$(spawned wired)" 1
check "the ignored note is logged with its age" "$(grep -c "ignoring the mac note on the drive: 1[0-9][0-9][0-9] s old" $T/base/inkdock.log | awk '{print ($1>=1)}')" 1

echo "S7  exit gesture (nostart) blocks restart until unplugged, then re-arms"
reset; echo "mac $now" > $T/src/host; : > $T/base/state/away.nostart; run_watch 3
check "blocked" "$(spawned away)" 0
echo 0 > $ST/dockfile; echo 0 > $ST/charging; rm -f $T/src/host; echo "mac $now" > $T/src/host
bash --posix "$T/base/inkdock.sh" autowatch > /dev/null 2>&1 & W=$!; sleep 3; echo 1 > $ST/dockfile; echo 1 > $ST/charging; sleep 4; kill -TERM $W 2>/dev/null; wait $W 2>/dev/null
check "re-armed after undock and spawned" "$(spawned away)" 1

echo "S7b tapping InkDock after Menu > Exit lifts the block (the owner tapped it and nothing happened)"
reset; echo "pc $now" > $T/src/host; : > $T/base/state/wired.nostart; : > $T/base/state/away.nostart
bash --posix "$T/base/inkdock.sh" autowatch > /dev/null 2>&1 & W=$!; sleep 3
check "still blocked while nobody asks" "$(spawned wired)" 0
bash --posix "$T/src/inkdock.sh" autostart > $T/autostart.out 2>&1
check "the tap finds the watcher running and lifts the exit block" "$(grep -c 'already running' $T/autostart.out) $(ls $T/base/state/*.nostart 2>/dev/null | wc -l | tr -d ' ') $(grep -c 'earlier exit no longer blocks' $T/base/inkdock.log)" "1 0 2"
echo "pc $(date +%s)" > $T/src/host; sleep 4; kill -TERM $W 2>/dev/null; wait $W 2>/dev/null
check "... so the running watcher starts the dashboard" "$(spawned wired)" 1

echo "S8  a dashboard is already running -> watcher leaves it alone"
reset; sleep 60 & LIVE=$!; echo $LIVE > $T/base/state/wired.pid; echo "mac $now" > $T/src/host; run_watch 3; kill $LIVE 2>/dev/null
check "nothing spawned" "$(( $(spawned wired) + $(spawned away) ))" 0

echo "S9  'loop' refuses to start while another profile's loop is alive"
reset; sleep 60 & LIVE=$!; echo $LIVE > $T/base/state/wired.pid
printf 'MODES="weather"\nLOCAL_DIR=inbox\n' > $T/src/away.conf; cp $T/src/away.conf $T/base/away.conf
bash --posix "$T/src/inkdock.sh" loop away > /dev/null 2>&1; rc=$?; kill $LIVE 2>/dev/null
check "exit 0 without running" "$rc" 0; check "logged why" "$(grep -c 'another dashboard is already running' $T/base/inkdock.log)" 1
check "no pid file for away" "$([ -e $T/base/state/away.pid ] && echo yes || echo no)" no

echo "S10 not docked (on battery) -> nothing"
reset; echo 0 > $ST/dockfile; echo 0 > $ST/charging; echo "pc $now" > $T/src/host; run_watch 3
check "nothing spawned" "$(( $(spawned wired) + $(spawned away) ))" 0

echo "S11  refresh a newer USB client before auto-starting it"
reset; printf '\n# UPDATED_FOR_TEST\n' >> "$T/src/inkdock.sh"; echo "pc $now" > $T/src/host; run_watch 4
check "RAM client updated from the mounted source" "$(grep -c '# UPDATED_FOR_TEST' "$T/base/inkdock.sh")" 1
check "new client was present when the loop spawned" "$(grep -c client-refreshed "$T/spawn.log")" 1

fi
if g C; then
echo "S12 no note yet: wait AUTO_SETTLE before flipping the USB network (a computer may still be mounting the drive)"
reset; printf 'AUTO_PC=wired\nAUTO_MAC=away\nAUTO_PC_IP=192.168.15.200\nAUTO_HOST_MAX_AGE=300\nAUTO_PC_WAIT=3\nAUTO_RETRY_SECONDS=2\nAUTO_MAX_TRIES=2\nAUTO_SETTLE=4\n' > "$T/src/auto.conf"; touch $ST/pcup
bash --posix "$T/base/inkdock.sh" autowatch > /dev/null 2>&1 & W=$!; sleep 2
check "no USB switching while settling" "$(cat $ST/net)" 0; check "nothing started yet" "$(spawned wired)" 0
sleep 7; kill -TERM $W 2>/dev/null; wait $W 2>/dev/null
check "after the settle time the cable is tried and wired starts" "$(spawned wired) net=$(cat $ST/net)" "1 net=1"
check "settling was not counted as a failed try" "$(grep -c 'not guessing' $T/base/inkdock.log)" 0
reset; echo "pc $now" > $T/src/host; run_watch 5
check "a fresh note still acts at once, settle or not" "$(spawned wired)" 1
printf 'AUTO_PC=wired\nAUTO_MAC=away\nAUTO_PC_IP=192.168.15.200\nAUTO_HOST_MAX_AGE=300\nAUTO_PC_WAIT=3\nAUTO_RETRY_SECONDS=2\nAUTO_MAX_TRIES=2\nAUTO_SETTLE=soon\n' > "$T/src/auto.conf"
reset; run_watch 3
check "a bad AUTO_SETTLE is refused like the other numbers" "$(grep -c 'AUTO_SETTLE must be a whole number' $T/base/inkdock.log)" 1
printf 'AUTO_PC=wired\nAUTO_MAC=away\nAUTO_PC_IP=192.168.15.200\nAUTO_HOST_MAX_AGE=300\nAUTO_PC_WAIT=3\nAUTO_RETRY_SECONDS=2\nAUTO_MAX_TRIES=2\n' > "$T/src/auto.conf"
reset; echo "pc $now" > $T/src/host; run_watch 5
check "an older auto.conf without AUTO_SETTLE keeps working (default applies)" "$(spawned wired)" 1

echo "S13 a hard-killed dashboard left the UI frozen AND Wi-Fi off, and the Kindle is unplugged -> both are restored"
printf 'AUTO_PC=wired\nAUTO_MAC=away\nAUTO_PC_IP=192.168.15.200\nAUTO_HOST_MAX_AGE=300\nAUTO_PC_WAIT=3\nAUTO_RETRY_SECONDS=2\nAUTO_MAX_TRIES=2\nAUTO_SETTLE=0\n' > "$T/src/auto.conf"
reset; echo 0 > $ST/dockfile; echo 0 > $ST/charging; : > $T/base/state/ui.frozen; echo 0 > $T/base/state/air.prev; run_watch 3
check "stock UI thawed" "$([ -f $T/base/state/ui.frozen ] && echo still-frozen || echo thawed)" thawed
check "Wi-Fi switched back on" "$(grep -c 'wirelessEnable 1' $T/lipc.log)" 1

fi
if g D; then
echo "S14 wireless: on a charger (no USB carrier), nobody on the cable -> the Tailscale profile starts after the first try"
printf "$WIFI_CONF" > "$T/src/auto.conf"; : > "$T/src/tailnet.conf"; export INKDOCK_USB_CARRIER=$ST/carrier
reset; echo 0 > $ST/carrier; run_watch 11   # one try on the cable is ~5 s here (2 s wait + the 3 s USB switch back)
check "tailnet spawned once" "$(spawned tailnet)" 1; check "wired not spawned" "$(spawned wired)" 0
check "USB network handed back" "$(cat $ST/net)" 0; check "said why" "$(grep -c "no computer on the cable; starting 'tailnet'" $T/base/inkdock.log)" 1

echo "S15 wireless: a computer enumerated the Kindle (carrier up) but is silent -> keep trying the cable; wireless only after the tries run out"
reset; echo 1 > $ST/carrier; run_watch 8
check "not yet (a slow PC must not get the wireless view)" "$(spawned tailnet)" 0
reset; echo 1 > $ST/carrier; run_watch 22
check "after AUTO_MAX_TRIES the wireless profile starts" "$(spawned tailnet)" 1

echo "S16 wireless: a computer's note still wins"
reset; echo 0 > $ST/carrier; echo "pc $now" > $T/src/host; run_watch 4
check "wired spawned" "$(spawned wired)" 1; check "tailnet not spawned" "$(spawned tailnet)" 0

echo "S17 wireless: the exit gesture (nostart) also holds the wireless profile back; no profile file -> never"
reset; echo 0 > $ST/carrier; : > $T/base/state/tailnet.nostart; run_watch 11
check "blocked by nostart" "$(spawned tailnet)" 0
reset; echo 0 > $ST/carrier; rm -f "$T/src/tailnet.conf" "$T/base/tailnet.conf"; run_watch 11
check "AUTO_WIFI without its profile on the Kindle starts nothing" "$(spawned tailnet)" 0
printf 'AUTO_PC=wired\nAUTO_MAC=away\nAUTO_WIFI=bad name\n' > "$T/src/auto.conf"; reset; run_watch 2
check "a bad AUTO_WIFI is refused" "$(grep -c 'AUTO_WIFI must be a profile name' $T/base/inkdock.log)" 1
fi
if g E; then
export INKDOCK_USB_CARRIER=$ST/carrier; echo 0 > $ST/carrier
echo "S18 Menu > Reconnect PC on the pushed-pictures profile: the cable first, then Tailscale, else back where it was"
printf 'AUTO_PC=wired
AUTO_MAC=away
AUTO_PC_IP=192.168.15.200
AUTO_HOST_MAX_AGE=300
AUTO_PC_WAIT=3
AUTO_RETRY_SECONDS=2
AUTO_MAX_TRIES=2
AUTO_SETTLE=0
' > "$T/src/auto.conf"
reset; echo away > $T/base/state/reconnect.req; touch $ST/pcup; echo "mac $now" > $T/src/host; run_watch 7
check "the PC answers on the cable -> wired (the old Mac note does not decide again)" "$(spawned wired) $(spawned away) $([ -e $T/base/state/reconnect.req ] && echo kept || echo gone)" "1 0 gone"
reset; echo away > $T/base/state/reconnect.req; run_watch 9
check "no PC and no wireless profile -> back to the pushed pictures (never stranded)" "$(spawned away) $(spawned wired) $(grep -c "no PC found; back to 'away'" $T/base/inkdock.log) $(cat $ST/net)" "1 0 1 0"
printf "$WIFI_CONF" > "$T/src/auto.conf"; : > "$T/src/tailnet.conf"; : > "$T/base/tailnet.conf"
reset; echo away > $T/base/state/reconnect.req; echo 1 > $ST/carrier; run_watch 15   # one cable try first (~5 s here, slower on a Windows runner)
check "no PC on the cable but a wireless profile -> the PC over Tailscale" "$(spawned tailnet) $(spawned away) $(grep -c 'trying it over Tailscale' $T/base/inkdock.log)" "1 0 1"
reset; echo 1 > $ST/drive; echo away > $T/base/state/reconnect.req; run_watch 3
check "a computer has the drive mounted: the request waits, nothing is switched" "$(( $(spawned wired) + $(spawned away) + $(spawned tailnet) )) $(cat $ST/net) $([ -e $T/base/state/reconnect.req ] && echo kept)" "0 0 kept"
reset; date +%s > $T/base/state/handoff; touch $ST/pcup; run_watch 5
check "S19 a dashboard handing over to another (the mirror hop): the watcher starts nothing meanwhile" "$(( $(spawned wired) + $(spawned away) + $(spawned tailnet) )) $(cat $ST/net)" "0 0"
unset INKDOCK_USB_CARRIER
fi

echo; echo "RESULT: $pass passed, $fail failed"
rm -f "$T/src/away.conf"
[ "$fail" -eq 0 ]
