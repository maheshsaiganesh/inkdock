#!/bin/sh
# Name: System Monitor
# Author: Standalone rewrite (original KPM launcher by Akshay)
# DontUseFBInk
#
# Self-contained system monitor for a jailbroken Kindle Paperwhite 3 (7th gen),
# firmware 5.16.2.1.1, BusyBox ash. Why a rewrite: the old Sysmon.sh only called
# `kpm install sysmon`, and the sysmon package is published for the `kindlehf`
# platform only; this device is `kindlepw2`, so KPM found no artifact and the
# launcher had nothing to launch.
#
# This version needs no package manager, no network and no web app. It only
# READS /proc, /sys, df and lipc, and draws text with the stock `eips`.
# It never writes outside /tmp, never touches the root filesystem, and it
# starts no server. Tap the screen to exit; it also exits by itself after
# MAX_SECONDS so it can never run forever.
#
# Security panel: lists TCP ports that are listening on a non-loopback
# address and any known remote-access daemons that are running, so you can
# see at a glance whether the Kindle is exposing anything on a shared
# network (campus, cafe, ...).

# ---- settings ---------------------------------------------------------------
INTERVAL=8            # seconds between refreshes
MAX_SECONDS=600       # hard stop (10 min)
FULL_CLEAR_EVERY=15   # full e-ink flash every N refreshes (anti-ghosting)
WIDTH=60              # eips text columns used; lines are padded to erase old text

# Paths are overridable only so the script can be tested off-device.
PROC="${SYSMON_PROC:-/proc}"
SYS="${SYSMON_SYS:-/sys}"
DRY="${SYSMON_DRY:-}"
LOCK="${SYSMON_LOCK:-/tmp/sysmon.pid}"

EIPS=/usr/sbin/eips
[ -x "$EIPS" ] || EIPS="$(command -v eips 2>/dev/null)"

# ---- helpers ----------------------------------------------------------------
rd() { [ -r "$1" ] && cat "$1" 2>/dev/null; }

num_or_na() { if [ -n "$1" ]; then printf '%s' "$1"; else printf 'n/a'; fi; }

out() { # $1 row, $2 text
    if [ -n "$DRY" ]; then
        printf '%02d|%s\n' "$1" "$2"
    else
        "$EIPS" 0 "$1" "$(printf "%-${WIDTH}.${WIDTH}s" "$2")" >/dev/null 2>&1
    fi
}

touch_device() {
    dev=""
    [ -r /etc/xorg.conf ] && dev="$(awk '
        $1=="Section" && $2=="\"InputDevice\"" {inp=1}
        inp && $1=="Option" && $2=="\"Device\"" {gsub(/"/,"",$3); d=$3}
        inp && $1=="Identifier" {id=$2}
        $1=="EndSection" {inp=0}
        END {print d}' /etc/xorg.conf 2>/dev/null)"
    [ -n "$dev" ] && [ -e "$dev" ] || dev=/dev/input/event1   # PW3 touch controller
    printf '%s' "$dev"
}

wait_tap() { # $1 seconds; true if the screen was touched
    [ -n "$DRY" ] && { sleep "$1"; return 1; }
    [ -e "$TOUCH" ] || { sleep "$1"; return 1; }
    n=$(timeout "$1" dd if="$TOUCH" bs=16 count=1 2>/dev/null | wc -c)
    [ "${n:-0}" -gt 0 ]
}

# Hex to decimal without strtonum (BusyBox awk has none).
LISTEN_AWK='
function hex(s,  i,n,c) { n=0; for(i=1;i<=length(s);i++){ c=index("0123456789ABCDEF",toupper(substr(s,i,1)))-1; n=n*16+c } return n }
NR>1 && $4=="0A" {
    split($2,a,":"); ip=a[1]; port=hex(a[2]);
    if (ip=="0100007F" || ip=="00000000000000000000000001000000") next;  # loopback only
    seen[port]=1
}
END { for (p in seen) printf "%d ", p }'

listening_ports() {
    { rd "$PROC/net/tcp"; rd "$PROC/net/tcp6"; } 2>/dev/null | awk "$LISTEN_AWK" | tr ' ' '\n' | sort -n | tr '\n' ' '
}

remote_daemons() {
    ps 2>/dev/null | grep -E 'dropbear|sshd|telnetd|ftpd|tftpd|sftp-server|netcat|[^a-z]nc -l|httpd' \
        | grep -v grep | awk '{for(i=1;i<=NF;i++) if ($i ~ /dropbear|sshd|telnetd|ftpd|sftp-server|httpd/) {n=$i; sub(/.*\//,"",n); print n; break}}' \
        | sort -u | tr '\n' ' '
}

battery_dir() {
    for d in "$SYS"/class/power_supply/*; do
        [ -d "$d" ] && [ "$(rd "$d/type")" = "Battery" ] && { printf '%s' "$d"; return 0; }
    done
    return 1
}

clear_screen() { [ -n "$DRY" ] || "$EIPS" -c >/dev/null 2>&1; }

go_home() {
    clear_screen
    [ -n "$DRY" ] || lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home >/dev/null 2>&1
}

cleanup() { rm -f "$LOCK" 2>/dev/null; }

# ---- single instance --------------------------------------------------------
if [ -f "$LOCK" ] && kill -0 "$(cat "$LOCK" 2>/dev/null)" 2>/dev/null; then
    exit 0
fi
echo $$ > "$LOCK"
trap 'cleanup' EXIT
trap 'cleanup; exit 0' INT TERM

TOUCH="$(touch_device)"
START="$(date +%s)"
ITER=0
PREV_TOTAL=0
PREV_IDLE=0

clear_screen

# ---- main loop --------------------------------------------------------------
while :; do
    if [ $((ITER % FULL_CLEAR_EVERY)) -eq 0 ] && [ "$ITER" -gt 0 ]; then clear_screen; fi

    # battery
    BATT="$(lipc-get-prop com.lab126.powerd battLevel 2>/dev/null)"
    CHG="$(lipc-get-prop com.lab126.powerd isCharging 2>/dev/null)"
    case "$CHG" in 1) CHG="charging" ;; 0) CHG="on battery" ;; *) CHG="" ;; esac
    BD="$(battery_dir)"
    BV=""; BC=""; BT=""; BCYC=""; BRET=""
    if [ -n "$BD" ]; then
        v="$(rd "$BD/voltage_now")"; [ -n "$v" ] && BV="$((v / 1000))mV"
        c="$(rd "$BD/current_now")"; [ -n "$c" ] && BC="$((c / 1000))mA"
        t="$(rd "$BD/temp")"
        if [ -n "$t" ]; then   # whole degrees on some PMICs, tenths on others
            BT="$(awk -v t="$t" 'BEGIN{ if (t>150) printf "%.1fC", t/10; else printf "%.1fC", t }')"
        fi
        BCYC="$(rd "$BD/cycle_count")"
        f="$(rd "$BD/charge_full")"; d="$(rd "$BD/charge_full_design")"
        [ -n "$f" ] && [ -n "$d" ] && BRET="$(awk -v f="$f" -v d="$d" 'BEGIN{ if (d>0) printf "%.0f%%", f/d*100 }')"
    fi

    # memory (MemAvailable is missing on the PW3's 3.0 kernel; derive it)
    MT="$(awk '/^MemTotal:/{print $2}' "$PROC/meminfo" 2>/dev/null)"
    MF="$(awk '/^MemFree:/{print $2}' "$PROC/meminfo" 2>/dev/null)"
    MB="$(awk '/^Buffers:/{print $2}' "$PROC/meminfo" 2>/dev/null)"
    MC="$(awk '/^Cached:/{print $2}' "$PROC/meminfo" 2>/dev/null)"
    MA="$(awk '/^MemAvailable:/{print $2}' "$PROC/meminfo" 2>/dev/null)"
    [ -z "$MA" ] && [ -n "$MF" ] && MA=$(( MF + ${MB:-0} + ${MC:-0} ))
    if [ -n "$MT" ] && [ "$MT" -gt 0 ] && [ -n "$MA" ]; then
        MEM="$(( (MT - MA) / 1024 ))/$(( MT / 1024 )) MB used ($(( (MT - MA) * 100 / MT ))%)"
    else
        MEM="n/a"
    fi

    # cpu: usage over the last interval, load average, frequency, temperature
    set -- $(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8, $5}' "$PROC/stat" 2>/dev/null)
    TOTAL="${1:-0}"; IDLE="${2:-0}"
    DT=$(( TOTAL - PREV_TOTAL )); DI=$(( IDLE - PREV_IDLE ))
    if [ "$PREV_TOTAL" -gt 0 ] && [ "$DT" -gt 0 ]; then CPU="$(( (DT - DI) * 100 / DT ))%"; else CPU="..."; fi
    PREV_TOTAL="$TOTAL"; PREV_IDLE="$IDLE"
    LOAD="$(awk '{print $1" "$2" "$3}' "$PROC/loadavg" 2>/dev/null)"
    FREQ="$(rd "$SYS/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")"
    [ -n "$FREQ" ] && FREQ="$((FREQ / 1000))MHz"
    SOC=""
    for z in "$SYS"/class/thermal/thermal_zone*; do
        [ -r "$z/temp" ] || continue
        SOC="$SOC$(rd "$z/type"):$(awk -v t="$(rd "$z/temp")" 'BEGIN{printf "%.0fC", t/1000}') "
    done

    # storage: busybox df may wrap long names, so index from the end of the last line
    DFL="$(df -k /mnt/us 2>/dev/null | tail -n 1)"
    STORE="$(echo "$DFL" | awk 'NF>=5{printf "%.0f/%.0f MB used (%s)", $(NF-3)/1024, $(NF-4)/1024, $(NF-1)}')"

    UP="$(awk '{s=int($1); printf "%dd %dh %dm", s/86400, (s%86400)/3600, (s%3600)/60}' "$PROC/uptime" 2>/dev/null)"
    FW="$(rd /etc/prettyversion.txt | tr -d '\n' | sed 's/ *(~~otaVersion~~)//')"
    KRN="$(uname -r 2>/dev/null)"

    # network and exposure
    WIFI="$(lipc-get-prop com.lab126.wifid cmState 2>/dev/null)"
    IPA="$(ip -4 addr show wlan0 2>/dev/null | awk '/inet /{print $2; exit}')"
    PORTS="$(listening_ports)"
    DAEM="$(remote_daemons)"
    if [ -f /usr/bin/otaupd.bck ] || [ -d /mnt/us/update.bin.tmp.partial ]; then OTA="blocked"; else OTA="NOT blocked"; fi

    NOW="$(date '+%Y-%m-%d %H:%M:%S')"

    out 0  "SYSTEM MONITOR            $NOW"
    out 1  "------------------------------------------------------------"
    out 2  "BATTERY  $(num_or_na "$BATT")%  $CHG"
    out 3  "  volt $(num_or_na "$BV")  curr $(num_or_na "$BC")  temp $(num_or_na "$BT")"
    out 4  "  cycles $(num_or_na "$BCYC")  capacity retained $(num_or_na "$BRET")"
    out 6  "CPU      $CPU busy   load $(num_or_na "$LOAD")"
    out 7  "  freq $(num_or_na "$FREQ")   temp $(num_or_na "$SOC")"
    out 9  "MEMORY   $MEM"
    out 11 "STORAGE  $(num_or_na "$STORE")"
    out 13 "UPTIME   $(num_or_na "$UP")"
    out 14 "FIRMWARE $(num_or_na "$FW")  kernel $(num_or_na "$KRN")"
    out 16 "NETWORK  wifi $(num_or_na "$WIFI")  $(num_or_na "$IPA")"
    if [ -z "$PORTS" ]; then
        out 17 "  listening ports (non-loopback): none"
    else
        out 17 "  LISTENING PORTS: $PORTS"
    fi
    if [ -z "$DAEM" ]; then
        out 18 "  remote-access daemons: none running"
    else
        out 18 "  WARNING daemons running: $DAEM"
    fi
    out 19 "  OTA updates: $OTA"
    out 21 "Tap the screen to exit  (auto-exit in $(( (MAX_SECONDS - ($(date +%s) - START)) / 60 )) min)"

    ITER=$((ITER + 1))
    [ $(( $(date +%s) - START )) -ge "$MAX_SECONDS" ] && break
    [ -n "$SYSMON_ONCE" ] && break
    wait_tap "$INTERVAL" && break
done

go_home
exit 0
