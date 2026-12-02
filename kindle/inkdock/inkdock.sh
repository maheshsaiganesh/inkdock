#!/bin/sh
# inkdock: StandBy-style dashboard client. Pulls pre-rendered PNGs over pinned HTTPS (or shows
# frames pushed over USB) and paints them with eips.
# For jailbroken Kindles on firmware 5.x, BusyBox ash. Developed and tested on a Kindle Paperwhite 3 (7th gen, firmware 5.16.x);
# other models set PANEL_W/PANEL_H (written by `python -m inkdock bundle --kindle <model>`) and find their touchscreen
# by themselves (TOUCH_DEVICE=auto). See docs/KINDLE-MODELS.md.
#
# Usage: inkdock.sh start|stop|once|status|diag <profile>      (profile: [a-z0-9_-]+)
#        (loop and watch are internal; start launches them detached)
#
# Gestures while a dashboard is up (the stock UI is stopped, so the touchscreen is ours):
#   tap          previous / next mode           (left / right half)
#   swipe down   open the Control Center menu    (starts near top-center)
#   hold ~3 s    rotate landscape <-> portrait   (menu > Flip 180 turns the picture upside down)
#   hold ~7 s    exit to the Home screen (stays off until you unplug and dock again)
#
# Links (LINK=): usb = the cable as a private network; tailnet = Wi-Fi through your Tailscale network (the Tailscale client in
# inkdock/ts runs in userspace mode only while the dashboard is up; curl goes through its SOCKS5 port on 127.0.0.1); wifi = plain Wi-Fi.
#
# Docked / undocked (seamless travel):
#   * a dashboard runs while the Kindle is docked (charging) and hands the screen back to the
#     stock UI by itself once it has been unplugged for DOCK_GRACE seconds, so the Kindle is a
#     normal Kindle when you take it out.
#   * a tiny watcher (sleeps 20 s between checks; frozen while the Kindle is suspended) starts the
#     dashboard again when you dock it. It lives until reboot; after a reboot tap the scriptlet once.
#   * everything runs from /tmp (RAM), so USB drive mode (when a PC mounts the Kindle) cannot pull
#     the script or its files out from under the running loop. Nothing is installed on the root fs.
#
# Files in /mnt/us/inkdock (copied to /tmp/inkdock at start):
#   <profile>.conf   settings (whitelist-parsed KEY=value, never sourced as code)
#   <profile>.hdr    one line:  Authorization: Bearer <token>      (kept off the command line)
#   <profile>.pem    the server's self-signed certificate (the ONLY trusted certificate)
#   inbox/           offline mode: <mode>.<landscape|portrait>.png pushed over USB
#   inkdock.log, diag.log   event log / device facts, readable over USB
#
# Security model (this device lives on shared Wi-Fi (campus, cafe, ...)):
#   * outbound HTTPS only; this script opens NO listening socket and starts NO daemon
#   * http:// URLs are refused; redirects are refused; TLS >= 1.2; size capped
#   * if CA_FILE is set it must exist, and it is the only trust anchor (no fallback)
#   * the mode and orientation sent to the server come from fixed whitelists
#   * the response must start with the PNG signature or it is discarded unseen
#   * nothing is written outside /mnt/us/inkdock and /tmp; the root filesystem is never touched
#
# Safety: the loop gives the screen back (starts the stock framework) on the exit gesture, on
# MAX_HOURS, when undocked, on `stop`, and via an EXIT trap. If it is ever killed hard and the
# screen is stuck, hold the power button ~20 s to reboot; nothing persists across boot.

# Scriptlets do not inherit root's login PATH; `stop`/`start` (upstart) live in /sbin.
PATH="$PATH:/usr/sbin:/usr/bin:/sbin:/bin"; export PATH
SRC="${INKDOCK_SRC:-/mnt/us/inkdock}"      # persistent copy on the USB partition (absent in USB drive mode)
BASE="${INKDOCK_BASE:-/tmp/inkdock}"       # working copy in RAM
EIPS="${INKDOCK_EIPS:-/usr/sbin/eips}"
CURL="${INKDOCK_CURL:-/usr/bin/curl}"
TOUCH="${INKDOCK_TOUCH:-/dev/input/event1}"   # the tested Paperwhite's touchscreen; other models: found by touch_pick (TOUCH_DEVICE=auto)
DRY="${INKDOCK_DRY:-}"                         # off-device test mode: no lipc / framework / suspend
RTC="/sys/class/rtc/rtc0/wakealarm"

STATE="$BASE/state"; CACHE="$BASE/cache"; LOG="$BASE/inkdock.log"
umask 077

_append() {  # $1 file, $2 line, [$3 = 1: also check the length]; keeps files short
    printf '%s\n' "$2" >> "$1" 2>/dev/null || return 0
    [ "${3:-1}" = 1 ] || return 0
    if [ "$(wc -l < "$1" 2>/dev/null || echo 0)" -gt 300 ]; then
        tail -n 200 "$1" > "$1.tmp" 2>/dev/null && mv "$1.tmp" "$1"
    fi
}

LOG_N=0
log() {  # the length check (a wc per file, one of them on the slow USB partition) runs on a process's first line and every 10th after it
    l="$(date '+%Y-%m-%d %H:%M:%S') [${PROFILE:-?}] $*"
    LOG_N=$(( LOG_N + 1 )); lg_chk=0; [ $(( LOG_N % 10 )) -eq 1 ] && lg_chk=1
    _append "$LOG" "$l" "$lg_chk"
    [ "$SRC" != "$BASE" ] && [ -d "$SRC" ] && _append "$SRC/inkdock.log" "$l" "$lg_chk"   # best effort (absent in USB drive mode)
}

die() { log "FATAL: $*"; echo "inkdock: $*" >&2; exit 1; }

sync_from_src() {  # refresh the RAM copy from the USB partition when it is mounted
    mkdir -p "$BASE" "$STATE" "$CACHE" 2>/dev/null
    [ -d "$SRC" ] || return 0
    [ "$SRC" = "$BASE" ] && return 0
    for f in "$SRC"/*.conf "$SRC"/*.hdr "$SRC"/*.pem "$SRC"/menu.layout; do [ -f "$f" ] && cp -f "$f" "$BASE/" 2>/dev/null; done
    if [ -d "$SRC/menu" ]; then
        # ~150 pictures, ~4 MB: copied into RAM only when the host's checksum file (menu.sum, written by `bundle`) says they changed.
        # An older bundle has no menu.sum and is copied every time, as before.
        if [ -f "$SRC/menu.sum" ] && [ -d "$BASE/menu" ] && same_file "$SRC/menu.sum" "$BASE/menu.sum" 2>/dev/null; then :
        else
            mkdir -p "$BASE/menu" 2>/dev/null
            for f in "$SRC"/menu/*.png; do [ -f "$f" ] && cp -f "$f" "$BASE/menu/" 2>/dev/null; done
            rm -f "$BASE/menu.sum"; [ -f "$SRC/menu.sum" ] && cp -f "$SRC/menu.sum" "$BASE/menu.sum" 2>/dev/null
        fi
    fi
    for f in "$SRC"/state/*; do
        [ -f "$f" ] && [ ! -f "$STATE/$(basename "$f")" ] && cp "$f" "$STATE/" 2>/dev/null
    done
    return 0
}

set_flip() {  # $1 = 0|1, remembered per profile (like the orientation)
    FLIP="$1"; FSFX=""; [ "$FLIP" = 1 ] && FSFX="-f"
    echo "$FLIP" > "$STATE/$PROFILE.flip"
}

load_flip() {
    FLIP=0; FSFX=""
    [ "$(cat "$STATE/$PROFILE.flip" 2>/dev/null)" = 1 ] && { FLIP=1; FSFX="-f"; }
    return 0
}

persist_state() {  # remember mode/orientation across reboots (best effort)
    [ "$SRC" != "$BASE" ] && [ -d "$SRC" ] || return 0
    mkdir -p "$SRC/state" 2>/dev/null
    for f in "$STATE/$PROFILE.mode" "$STATE/$PROFILE.orient" "$STATE/$PROFILE.flip" "$STATE/fl_dash" "$STATE/tz_off"; do [ -f "$f" ] && cp -f "$f" "$SRC/state/" 2>/dev/null; done
    return 0
}

same_file() {  # 0 if identical; falls back through whatever this BusyBox build has, else "different"
    if command -v cmp >/dev/null 2>&1; then cmp -s "$1" "$2"
    elif command -v cksum >/dev/null 2>&1; then [ "$(cksum < "$1")" = "$(cksum < "$2")" ]
    elif command -v md5sum >/dev/null 2>&1; then [ "$(md5sum < "$1")" = "$(md5sum < "$2")" ]
    else return 1; fi
}

install_client_file() {  # atomically replace the RAM copy, so a running shell keeps its open old inode
    client_src="$1"
    sh -n "$client_src" 2>/dev/null || return 1
    client_tmp="$BASE/.inkdock.sh.new.$$"
    cp -f "$client_src" "$client_tmp" 2>/dev/null || { rm -f "$client_tmp"; return 1; }
    sh -n "$client_tmp" 2>/dev/null || { rm -f "$client_tmp"; return 1; }
    mv -f "$client_tmp" "$BASE/inkdock.sh" 2>/dev/null || { rm -f "$client_tmp"; return 1; }
    return 0
}

refresh_client_from_src() {  # an already-running watcher may hold an older RAM copy after a USB update
    [ "$SRC" != "$BASE" ] && [ -r "$SRC/inkdock.sh" ] || return 0
    [ -r "$BASE/inkdock.sh" ] && same_file "$SRC/inkdock.sh" "$BASE/inkdock.sh" && return 0
    install_client_file "$SRC/inkdock.sh" || { log "auto: updated inkdock.sh failed validation or copy; keeping the current RAM copy"; return 1; }
    log "auto: loaded updated inkdock.sh from the USB drive"
    return 0
}

is_docked() {  # 0 = docked/charging, 1 = on battery, 2 = cannot tell
    case "${INKDOCK_DOCKED:-}" in 1) return 0 ;; 0) return 1 ;; esac
    if [ -n "${INKDOCK_DOCKED_FILE:-}" ]; then   # test hook: flip the dock state while running
        case "$(cat "$INKDOCK_DOCKED_FILE" 2>/dev/null)" in 1) return 0 ;; 0) return 1 ;; esac
    fi
    c="$(lipc-get-prop com.lab126.powerd isCharging 2>/dev/null)"
    case "$c" in 1) return 0 ;; 0) return 1 ;; esac
    for f in /sys/class/power_supply/*/status; do
        [ -r "$f" ] || continue
        case "$(cat "$f" 2>/dev/null)" in Charging|Full) return 0 ;; Discharging) return 1 ;; esac
    done
    return 2
}

is_uint() { case "$1" in ''|*[!0-9]*) return 1 ;; *) return 0 ;; esac; }

# ---- config: whitelist parser ------------------------------------------------
URL=""; HDR_FILE=""; CA_FILE=""; LOCAL_DIR=""
MODES="performance weather agenda"; ORIENTATION=landscape
FLIP=0; FSFX=""             # menu > Flip 180: 1 = every picture is turned 180 degrees ; FSFX is the "-f" file suffix
REFRESH_SECONDS=60          # used when the server gives no X-Refresh-Seconds, and for offline mode
REFRESH_OVERRIDE=0          # >0: ignore the server's cadence and always use this
DOCKED_REFRESH=0            # offline (LOCAL_DIR) mode only: check the inbox this often while docked/charging (0 = off)
STALE_FRAME_MINUTES=0       # offline (LOCAL_DIR) mode only: a pushed frame older than this shows the "waiting to sync" screen instead (0 = never)
RESYNC_ON_REFRESH=1         # offline (LOCAL_DIR) mode only: menu > Refresh asks the computer for fresh frames (drive mode round trip)
MIN_REFRESH=5; MAX_REFRESH=3600
FULL_REFRESH_SECONDS=600    # full e-ink flash at most this often (anti-ghosting)
FULL_AFTER_PARTIALS=8       # ... and only after this many partial paints (a slow view repaints partially until then)
AUTO_CYCLE_SECONDS=0        # >0: change mode by itself (StandBy-style rotation)
AUTO_PAUSE_SECONDS=900      # after a manual tap in auto mode, resume automatic selection after this many seconds
ROTATE_HOLD=3; EXIT_HOLD=7  # whole seconds measured with a 1 s clock (actual: ~2 s and ~6 s)
MIRROR_HOLD=3                # two fingers held this long toggle the screen mirror (fires while still held)
MIRROR_PROFILE=tailnet       # on the Mac, the two-finger hold continues on this profile (the PC over Tailscale) with the mirror on
MAX_HOURS=24; SUSPEND=no; AWAKE_SECONDS=60; FRONTLIGHT=0
STOP_FRAMEWORK=yes; NET_CHECK=wifi
UI_FREEZE=yes               # yes: take the screen by SIGSTOPping the window manager (awesome), ~2 s to give back (what KOReader does);
                            # no: legacy `stop framework` / `start framework` (~30 s to give back, files a crash report each time)
TOUCH_GRAB=auto             # auto: take the touchscreen for the dashboard alone (KOReader's luajit does the EVIOCGRAB), so taps never also
                            # reach the frozen stock UI underneath (it kept searching / opening books there); no: read it shared, as before
LUAJIT=/mnt/us/koreader/luajit   # (copied into RAM before use, so nothing keeps a file open on the storage a computer may mount)
HIDE_STATUSBAR=yes          # stop the stock status bar (clock/battery) while a dashboard owns the screen
SWIPE_MIN=250; MENU_IDLE=60  # minimum viewer-axis travel for a swipe; Control Center closes after this many idle seconds
TAP_MAX_AGE=3               # a touch queued while the screen was busy is still acted on if it ended at most this many seconds ago
TAP_FLASH=yes               # yes: a tap repaints with a full flash (cleanest); no: a quicker non-flashing paint, cleaned up by the settle flash below
REGIONS=auto                # auto: ask the host for only the changed parts of a picture when this eips can paint at an offset; yes / no
TAP_CLEAN_SECONDS=20        # with TAP_FLASH=no: one full flash of the picture this long after the LAST tap, to clear the haze taps leave (0 = off)
TAP_TIMING=yes              # log one "tap timing" line per tap: when it was recognised, painted from the Kindle's copy, fetched and painted
VIEW_CACHE_SECONDS=900      # a tap first shows the Kindle's own copy of that view if it is at most this old, then updates it (0 = off)
LINK=wifi                   # usb: talk to the PC over the USB cable (firmware USB-network mode); tailnet: Wi-Fi through Tailscale; wifi: plain Wi-Fi
FULL_FLASH=yes              # yes: a full repaint is ONE true flashing update of every pixel (eips -f -g); no: the old clear-then-paint
AUTO_DIM=yes; DIM_LEVEL=4; DIM_HOURS="23 1 2 6 7"   # night dimming: from the 1st hour fade the menu's (day) level to DIM_LEVEL by the 2nd,
                            # to 0 by the 3rd, stay off until the 4th, back up to the day level by the 5th (local hours; the host sends its UTC offset)
DEEP_CLEAN=yes; DEEP_CLEAN_HOUR=4   # deep clean (black, white, picture: three flashes) at start, on menu > Refresh and once a night at this hour (0-23)
TS_HOSTS=""; TS_PORT=1055; TS_NAME=inkdock; TS_PRIMARY_RECHECK=300; CHARGING_REFRESH=0; INTERACTIVE_REFRESH=5   # LINK=tailnet: first host is preferred (normally the PC); docked wireless may poll faster, briefly faster again after a panel command
AIRPLANE=off                # on: with LINK=usb, switch Wi-Fi off (airplane mode) while the dashboard runs, restore it afterwards; off (default
                            # by default) = leave Wi-Fi alone. A restart in between no longer leaves it off (air_recover).
DOCK_ONLY=yes; DOCK_GRACE=15; WATCH=yes    # return to the stock UI soon after unplugging
SET_CLOCK=yes; CLOCK_TOLERANCE=120   # cable profile: set the Kindle clock from the host (X-InkDock-Time) when it is more than this many seconds off
LOST_SCREEN_SECONDS=120     # cable profile: no picture from the computer for this long -> show the no-signal screen (0 = never)
LINK_CHECK_SECONDS=600      # cable profile: look at the physical link this often; logged when it changes, and about every 6 h (0 = off)
# Left/right tap navigation needs the touchscreen's raw coordinate range; 0 = not calibrated yet,
# in which case every tap means "next". Each tap's raw X/Y is logged so these can be filled in.
TOUCH_X_MAX=0; TOUCH_Y_MAX=0; TOUCH_SWAP=no; TOUCH_FLIP_X=no; TOUCH_FLIP_Y=no; LANDSCAPE_ROTATION=90
PANEL_W=1072; PANEL_H=1448  # the panel in portrait pixels (the host scales its pictures to it; region pieces must fit inside it)
TOUCH_DEVICE=auto           # auto: the touchscreen's /dev/input/eventN from /proc/bus/input/devices; or name it, e.g. /dev/input/event1

touch_pick() {  # TOUCH_DEVICE -> TOUCH. Models differ in which event node is the touchscreen; INKDOCK_TOUCH (the test harness) always wins
    [ -n "${INKDOCK_TOUCH:-}" ] && return 0
    case "$TOUCH_DEVICE" in
        auto) ;;
        /dev/input/event[0-9]|/dev/input/event[0-9][0-9]) TOUCH="$TOUCH_DEVICE"; return 0 ;;
        *) log "config: TOUCH_DEVICE must be auto or /dev/input/eventN (got '$TOUCH_DEVICE'); looking for it"; ;;
    esac
    tp_src="${INKDOCK_INPUT_DEVICES:-/proc/bus/input/devices}"
    [ -r "$tp_src" ] || return 0
    # the first input device whose name says touch (and not the pen, buttons or sensors), as "eventN name"
    tp_found="$(awk '/^N: Name=/ { n = tolower($0); sub(/^n: name=/, "", n); gsub(/"/, "", n) }
        /^H: Handlers=/ { if (n ~ /(touch|cyttsp|zforce|elan|pt_mt|_mt|goodix|focaltech|fts|ft5|ektf|ilitek|novatek|synaptics)/ &&
                               n !~ /(wacom|pen|stylus|button|key|hall|accel|gyro|light)/ && match($0, /event[0-9]+/)) {
                              print substr($0, RSTART, RLENGTH), n; exit } }' "$tp_src" 2>/dev/null)"
    tp_dir="${INKDOCK_INPUT_DIR:-/dev/input}"
    if [ -n "$tp_found" ] && [ -e "$tp_dir/${tp_found%% *}" ]; then
        TOUCH="$tp_dir/${tp_found%% *}"
        [ "${tp_said:-}" = "$TOUCH" ] || log "touch: $TOUCH (${tp_found#* })"
        tp_said="$TOUCH"
    fi
    return 0
}

load_config() {
    cf="$BASE/$PROFILE.conf"
    [ -r "$cf" ] || die "missing $cf"
    HDR_FILE="$BASE/$PROFILE.hdr"
    while IFS='=' read -r k v; do
        case "$k" in ''|'#'*) continue ;; esac
        v="${v%%#*}"                                   # strip trailing comment
        v="$(printf '%s' "$v" | tr -d '\r' | sed 's/^[[:space:]"'"'"']*//; s/[[:space:]"'"'"']*$//')"
        case "$k" in
            URL) URL="$v" ;;
            CA_FILE) CA_FILE="$v" ;;
            LOCAL_DIR) LOCAL_DIR="$v" ;;     # offline mode: frames pushed over USB, no network at all
            MODES) MODES="$v" ;;
            ORIENTATION) ORIENTATION="$v" ;;
            REFRESH_SECONDS) REFRESH_SECONDS="$v" ;;
            REFRESH_OVERRIDE) REFRESH_OVERRIDE="$v" ;;
            DOCKED_REFRESH) DOCKED_REFRESH="$v" ;;
            RESYNC_ON_REFRESH) RESYNC_ON_REFRESH="$v" ;;
            STALE_FRAME_MINUTES) STALE_FRAME_MINUTES="$v" ;;
            MIN_REFRESH) MIN_REFRESH="$v" ;;
            MAX_REFRESH) MAX_REFRESH="$v" ;;
            FULL_REFRESH_SECONDS) FULL_REFRESH_SECONDS="$v" ;;
            FULL_AFTER_PARTIALS) FULL_AFTER_PARTIALS="$v" ;;
            AUTO_CYCLE_SECONDS) AUTO_CYCLE_SECONDS="$v" ;;
            AUTO_PAUSE_SECONDS) AUTO_PAUSE_SECONDS="$v" ;;
            ROTATE_HOLD) ROTATE_HOLD="$v" ;;
            EXIT_HOLD) EXIT_HOLD="$v" ;;
            MIRROR_HOLD) MIRROR_HOLD="$v" ;;
            MIRROR_PROFILE) MIRROR_PROFILE="$v" ;;
            MAX_HOURS) MAX_HOURS="$v" ;;
            SET_CLOCK) SET_CLOCK="$v" ;;
            CLOCK_TOLERANCE) CLOCK_TOLERANCE="$v" ;;
            LOST_SCREEN_SECONDS) LOST_SCREEN_SECONDS="$v" ;;
            LINK_CHECK_SECONDS) LINK_CHECK_SECONDS="$v" ;;
            SUSPEND) SUSPEND="$v" ;;
            AWAKE_SECONDS) AWAKE_SECONDS="$v" ;;
            FRONTLIGHT) FRONTLIGHT="$v" ;;
            STOP_FRAMEWORK) STOP_FRAMEWORK="$v" ;;
            UI_FREEZE) UI_FREEZE="$v" ;;
            NET_CHECK) NET_CHECK="$v" ;;
            LINK) LINK="$v" ;;
            FULL_FLASH) FULL_FLASH="$v" ;;
            DEEP_CLEAN) DEEP_CLEAN="$v" ;;
            DEEP_CLEAN_HOUR) DEEP_CLEAN_HOUR="$v" ;;
            AUTO_DIM) AUTO_DIM="$v" ;;
            DIM_LEVEL) DIM_LEVEL="$v" ;;
            DIM_HOURS) DIM_HOURS="$v" ;;
            TS_HOSTS) TS_HOSTS="$v" ;;
            TS_PORT) TS_PORT="$v" ;;
            TS_NAME) TS_NAME="$v" ;;
            TS_PRIMARY_RECHECK) TS_PRIMARY_RECHECK="$v" ;;
            CHARGING_REFRESH) CHARGING_REFRESH="$v" ;;
            INTERACTIVE_REFRESH) INTERACTIVE_REFRESH="$v" ;;
            AIRPLANE) AIRPLANE="$v" ;;
            SWIPE_MIN) SWIPE_MIN="$v" ;;
            TAP_MAX_AGE) TAP_MAX_AGE="$v" ;;
            TAP_FLASH) TAP_FLASH="$v" ;;
            TAP_CLEAN_SECONDS) TAP_CLEAN_SECONDS="$v" ;;
            REGIONS) REGIONS="$v" ;;
            TAP_TIMING) TAP_TIMING="$v" ;;
            VIEW_CACHE_SECONDS) VIEW_CACHE_SECONDS="$v" ;;
            HIDE_STATUSBAR) HIDE_STATUSBAR="$v" ;;
            TOUCH_GRAB) TOUCH_GRAB="$v" ;;
            LUAJIT) LUAJIT="$v" ;;
            MENU_IDLE) MENU_IDLE="$v" ;;
            DOCK_ONLY) DOCK_ONLY="$v" ;;
            DOCK_GRACE) DOCK_GRACE="$v" ;;
            WATCH) WATCH="$v" ;;
            TOUCH_X_MAX) TOUCH_X_MAX="$v" ;;
            TOUCH_Y_MAX) TOUCH_Y_MAX="$v" ;;
            TOUCH_SWAP) TOUCH_SWAP="$v" ;;
            TOUCH_FLIP_X) TOUCH_FLIP_X="$v" ;;
            TOUCH_FLIP_Y) TOUCH_FLIP_Y="$v" ;;
            LANDSCAPE_ROTATION) LANDSCAPE_ROTATION="$v" ;;
            PANEL_W) PANEL_W="$v" ;;
            PANEL_H) PANEL_H="$v" ;;
            TOUCH_DEVICE) TOUCH_DEVICE="$v" ;;
            *) log "config: ignoring unknown key '$k'" ;;
        esac
    done < "$cf"
    for n in REFRESH_SECONDS REFRESH_OVERRIDE DOCKED_REFRESH RESYNC_ON_REFRESH STALE_FRAME_MINUTES MIN_REFRESH MAX_REFRESH FULL_REFRESH_SECONDS FULL_AFTER_PARTIALS AUTO_CYCLE_SECONDS AUTO_PAUSE_SECONDS \
             ROTATE_HOLD EXIT_HOLD MIRROR_HOLD MAX_HOURS CLOCK_TOLERANCE LOST_SCREEN_SECONDS LINK_CHECK_SECONDS AWAKE_SECONDS FRONTLIGHT DOCK_GRACE TOUCH_X_MAX TOUCH_Y_MAX SWIPE_MIN MENU_IDLE \
             PANEL_W PANEL_H DEEP_CLEAN_HOUR DIM_LEVEL TS_PORT TS_PRIMARY_RECHECK CHARGING_REFRESH INTERACTIVE_REFRESH TAP_MAX_AGE VIEW_CACHE_SECONDS TAP_CLEAN_SECONDS; do
        eval "val=\$$n"; is_uint "$val" || die "config: $n must be a whole number (got '$val')"
    done
    [ "$MIN_REFRESH" -ge 2 ] || die "config: MIN_REFRESH must be >= 2"
    [ "$EXIT_HOLD" -gt "$ROTATE_HOLD" ] || die "config: EXIT_HOLD must be larger than ROTATE_HOLD"
    [ "$EXIT_HOLD" -gt "$MIRROR_HOLD" ] || die "config: EXIT_HOLD must be larger than MIRROR_HOLD"
    case "$ORIENTATION" in landscape|portrait) ;; *) ORIENTATION=landscape ;; esac
    case "$MIRROR_PROFILE" in ""|*[!a-z0-9_-]*) log "config: MIRROR_PROFILE must be a profile name; using tailnet"; MIRROR_PROFILE=tailnet ;; esac
    case "$SUSPEND" in yes|no) ;; *) SUSPEND=no ;; esac
    case "$STOP_FRAMEWORK" in yes|no) ;; *) STOP_FRAMEWORK=yes ;; esac
    case "$UI_FREEZE" in yes|no) ;; *) UI_FREEZE=yes ;; esac
    case "$NET_CHECK" in wifi|none) ;; *) NET_CHECK=wifi ;; esac
    case "$LINK" in wifi|usb|tailnet) ;; *) LINK=wifi ;; esac
    case "$FULL_FLASH" in yes|no) ;; *) FULL_FLASH=yes ;; esac
    case "$DEEP_CLEAN" in yes|no) ;; *) DEEP_CLEAN=yes ;; esac
    case "$AUTO_DIM" in yes|no) ;; *) AUTO_DIM=yes ;; esac
    [ "$DIM_LEVEL" -le 24 ] || DIM_LEVEL=24
    dim_hours_ok || { log "config: DIM_HOURS must be five hours 0-23 in order around the clock (got '$DIM_HOURS'); night dimming is off"; AUTO_DIM=no; }
    if [ "$LINK" = tailnet ]; then
        case "$TS_HOSTS" in ''|*[!0-9.\ ]*) die "config: TS_HOSTS must list the computers' Tailscale IPv4 addresses (got '$TS_HOSTS')" ;; esac
        case "$TS_NAME" in ''|*[!a-z0-9-]*) die "config: TS_NAME may only contain a-z, 0-9 and -" ;; esac
        [ "$TS_PORT" -ge 1024 ] && [ "$TS_PORT" -le 65535 ] || die "config: TS_PORT must be 1024..65535"
        [ "$TS_PRIMARY_RECHECK" -ge 60 ] || die "config: TS_PRIMARY_RECHECK must be at least 60 seconds"
        [ "$CHARGING_REFRESH" -eq 0 ] || [ "$CHARGING_REFRESH" -ge 5 ] || die "config: CHARGING_REFRESH must be 0 or at least 5 seconds"
        [ "$INTERACTIVE_REFRESH" -ge 2 ] || die "config: INTERACTIVE_REFRESH must be at least 2 seconds"
        NET_CHECK=wifi   # the tunnel needs Wi-Fi
    fi
    case "$AIRPLANE" in on|off) ;; *) AIRPLANE=off ;; esac
    case "$HIDE_STATUSBAR" in yes|no) ;; *) HIDE_STATUSBAR=yes ;; esac
    case "$TOUCH_GRAB" in auto|no) ;; *) TOUCH_GRAB=auto ;; esac
    case "$TAP_FLASH" in yes|no) ;; *) TAP_FLASH=yes ;; esac
    case "$TAP_TIMING" in yes|no) ;; *) TAP_TIMING=yes ;; esac
    case "$REGIONS" in auto|yes|no) ;; *) REGIONS=auto ;; esac
    [ "$LINK" = usb ] && NET_CHECK=none   # no Wi-Fi involved on the cable
    case "$DOCK_ONLY" in yes|no) ;; *) DOCK_ONLY=yes ;; esac
    case "$SET_CLOCK" in yes|no) ;; *) SET_CLOCK=yes ;; esac
    case "$WATCH" in yes|no) ;; *) WATCH=yes ;; esac
    case "$TOUCH_SWAP" in yes|no) ;; *) TOUCH_SWAP=no ;; esac
    case "$TOUCH_FLIP_X" in yes|no) ;; *) TOUCH_FLIP_X=no ;; esac
    case "$TOUCH_FLIP_Y" in yes|no) ;; *) TOUCH_FLIP_Y=no ;; esac
    case "$LANDSCAPE_ROTATION" in 90|270) ;; *) LANDSCAPE_ROTATION=90 ;; esac
    case "$MODES" in ''|*[!a-z0-9_\ ]*) die "config: MODES may only contain lowercase words (got '$MODES')" ;; esac
    [ "$PANEL_W" -ge 400 ] && [ "$PANEL_H" -ge 400 ] && [ "$PANEL_W" -le 4000 ] && [ "$PANEL_H" -le 4000 ] || die "config: PANEL_W/PANEL_H must be the panel size in pixels"
    SCREEN_W="$PANEL_W"; SCREEN_H="$PANEL_H"
    touch_pick
    if [ -n "$LOCAL_DIR" ]; then
        case "$LOCAL_DIR" in *..*) die "config: LOCAL_DIR may not contain '..'" ;; esac
        case "$LOCAL_DIR" in /*) ;; *) LOCAL_DIR="$SRC/$LOCAL_DIR" ;; esac
        case "$LOCAL_DIR" in "$SRC"/*) ;; *) die "config: LOCAL_DIR must live under $SRC" ;; esac
        return 0   # offline mode needs no URL, token or certificate
    fi
    case "$URL" in https://*) ;; *) die "config: URL must start with https:// (got '$URL')" ;; esac
    case "$URL" in *[[:space:]\'\"\`\$\;\|\&\<\>\\\?]*) die "config: URL contains forbidden characters (no query string)" ;; esac
    [ -r "$HDR_FILE" ] || die "missing $HDR_FILE (one line: Authorization: Bearer <token>)"
    if [ -n "$CA_FILE" ]; then
        case "$CA_FILE" in /*) ;; *) CA_FILE="$BASE/$CA_FILE" ;; esac
        [ -r "$CA_FILE" ] || die "CA_FILE '$CA_FILE' not readable; refusing to fall back to an unpinned connection"
    fi
}

# ---- modes -------------------------------------------------------------------
mode_count() { set -- $MODES; echo $#; }
nth_mode() { m_n="$1"; set -- $MODES; eval "echo \${$m_n}"; }   # 1-based
nth_mode_v() { m_n="$1"; set -- $MODES; eval "NTH=\${$m_n}"; }    # the same into $NTH, without a subshell (tap path)
mode_index() { m_want="$1"; m_i=1; for m in $MODES; do [ "$m" = "$m_want" ] && { echo "$m_i"; return 0; }; m_i=$((m_i + 1)); done; return 1; }
calendar_mode() { case "$1" in calendar|agenda|day|week) return 0 ;; *) return 1 ;; esac; }
frame_calendar_unavailable() {  # $1 requested mode; auto can resolve to a calendar mode on the host
    [ "$SERVER_CALENDAR_AVAILABLE" = 0 ] || return 1
    frame_mode="$SERVER_MODE"; [ -n "$frame_mode" ] || frame_mode="$1"
    calendar_mode "$frame_mode"
}
next_mode_index() {  # $1 = next|prev, $2 = current index, $3 = skip the auto slot to avoid repeating its visible mode
    cycle_dir="$1"; cycle_idx="$2"; cycle_skip_auto="${3:-0}"; cycle_try=0
    while [ "$cycle_try" -lt "$n_modes" ]; do
        if [ "$cycle_dir" = prev ]; then cycle_idx=$(( (cycle_idx + n_modes - 2) % n_modes + 1 ))
        else cycle_idx=$(( cycle_idx % n_modes + 1 )); fi
        nth_mode_v "$cycle_idx"; cycle_mode="$NTH"
        if [ "$cycle_skip_auto" = 1 ] && [ "$cycle_mode" = auto ]; then
            cycle_try=$((cycle_try + 1)); continue
        fi
        if [ "$SERVER_CALENDAR_AVAILABLE" != 0 ] || ! calendar_mode "$cycle_mode"; then echo "$cycle_idx"; return 0; fi
        cycle_try=$((cycle_try + 1))
    done
    return 1
}
auto_pause_start() { auto_pause_until=0; mode_index auto >/dev/null 2>&1 && auto_pause_until=$(( $1 + AUTO_PAUSE_SECONDS )); }
auto_pause_resume() {
    [ "$auto_pause_until" -gt 0 ] && [ "$1" -ge "$auto_pause_until" ] || return 1
    auto_idx="$(mode_index auto 2>/dev/null)"
    if is_uint "$auto_idx"; then idx="$auto_idx"; echo "$idx" > "$STATE/$PROFILE.mode"; fi
    auto_pause_until=0
    log "auto: manual pause ended"
    return 0
}

INKDOCK_VERSION="20261202.4"   # bump when this script changes: sent as the User-Agent (inkdock/<version>) so the host's panel can show which script the Kindle runs
# ---- fetch -------------------------------------------------------------------
PNG_MAGIC="89 50 4e 47 0d 0a 1a 0a"
SERVER_REFRESH=""
SERVER_MODE=""
SERVER_CALENDAR_AVAILABLE=""
SERVER_HOTSPOT=""   # "x0 y0 x1 y1", per-mille of the screen: where a tap picks a bus stop (bus view only)
TAP_QS=""           # one-shot "&tx=..&ty=.." appended to the next fetch: the tap that picked a bus stop
TAP_PENDING=0       # 1 while that fetch is out: its answer says whether the tap hit a stop or was an ordinary tap
TAP_SIDE=next       # which way that tap would have navigated
TAP_FROM=""         # the view a tap navigated away from, when it landed on the auto slot (to avoid showing the same view again)
SERVER_CAROUSEL=""     # the host's ordered list of enabled views (X-InkDock-Carousel), validated; empty = keep the configured MODES
SERVER_HOST=""         # pc | mac: which computer drew the last picture (X-InkDock-Host); kept across fetches, "" = an older host
SERVER_INTERACTIVE=""  # 1 only for a short panel-command window; a docked tailnet profile may poll faster
SERVER_CLIENT_UPDATE="" # SHA-256 of the one fixed, authenticated client file the host offers after a panel request
SERVER_TAP_RESULT=""   # hit | close | miss: what the host did with a tap on the bus map
ETAG_CUR=""            # the host's ETag of the picture in $CACHE/current.png: sent as If-None-Match so an unchanged picture is not downloaded again
ETAG_NEXT=""           # ... and of the picture just fetched into $CACHE/next.png

CR=""   # set on the first header parse (one fork, kept for the life of the loop): header lines end in CR LF
validate_png() {  # $1 file; 0 if it plausibly is a PNG we may hand to eips. (wc + head | od: was six processes with tr and sed)
    vp_f="$1"   # `set --` below replaces $1
    sz="$(wc -c < "$vp_f" 2>/dev/null || echo 0)"
    [ "$sz" -gt 1000 ] && [ "$sz" -lt 3000000 ] || { log "image rejected: size $sz"; return 1; }
    set -- $(head -c 8 "$vp_f" | od -An -tx1)
    sig="$*"
    [ "$sig" = "$PNG_MAGIC" ] || { log "image rejected: not a PNG"; return 1; }
}

parse_response_headers() {  # one pass over $CACHE/hdr with shell builtins only (was eight awk processes per fetch)
    # Header names are matched as the host sends them (X-InkDock-Mode) or all lower case; the values are checked below exactly as before.
    [ -n "$CR" ] || CR="$(printf '\r')"
    ph_reg=""; ph_refresh=""; ph_mode=""; ph_time=""; ph_ttext=""; ph_tap=""; ph_spot=""; ph_cal=""; ph_car=""; ph_inter=""; ph_update=""; ph_etag=""; ph_watch=""; ph_host=""; ph_tzo=""
    if [ -r "$CACHE/hdr" ]; then
        while IFS= read -r ph_line || [ -n "$ph_line" ]; do
            case "$ph_line" in [Xx]-*:*|[Ee][Tt]ag:*|ETAG:*) ;; *) continue ;; esac
            ph_v="${ph_line#*:}"; ph_v="${ph_v%"$CR"}"
            while [ "${ph_v# }" != "$ph_v" ]; do ph_v="${ph_v# }"; done
            case "${ph_line%%:*}" in   # the first header of a name wins, like the awk it replaced
                X-Refresh-Seconds|x-refresh-seconds)           [ -n "$ph_refresh" ] || ph_refresh="$ph_v" ;;
                X-InkDock-Mode|x-inkdock-mode)                     [ -n "$ph_mode" ] || ph_mode="$ph_v" ;;
                X-InkDock-Time|x-inkdock-time)                     [ -n "$ph_time" ] || ph_time="$ph_v" ;;
                X-InkDock-Time-Text|x-inkdock-time-text)           [ -n "$ph_ttext" ] || ph_ttext="$ph_v" ;;
                X-InkDock-Tap-Result|x-inkdock-tap-result)         [ -n "$ph_tap" ] || ph_tap="$ph_v" ;;
                X-InkDock-Hotspot|x-inkdock-hotspot)               [ -n "$ph_spot" ] || ph_spot="$ph_v" ;;
                X-InkDock-Calendar-Available|x-inkdock-calendar-available) [ -n "$ph_cal" ] || ph_cal="$ph_v" ;;
                X-InkDock-Carousel|x-inkdock-carousel)             [ -n "$ph_car" ] || ph_car="$ph_v" ;;
                X-InkDock-Interactive|x-inkdock-interactive)       [ -n "$ph_inter" ] || ph_inter="$ph_v" ;;
                X-InkDock-Client-Update|x-inkdock-client-update)   [ -n "$ph_update" ] || ph_update="$ph_v" ;;
                X-InkDock-Watch|x-inkdock-watch)                   [ -n "$ph_watch" ] || ph_watch="$ph_v" ;;
                X-InkDock-Host|x-inkdock-host)                     [ -n "$ph_host" ] || ph_host="$ph_v" ;;
                X-InkDock-Regions|x-inkdock-regions)               [ -n "$ph_reg" ] || ph_reg="$ph_v" ;;
                X-InkDock-Utc-Offset|x-inkdock-utc-offset)         [ -n "$ph_tzo" ] || ph_tzo="$ph_v" ;;
                ETag|etag|Etag|ETAG)                           [ -n "$ph_etag" ] || ph_etag="$ph_v" ;;
            esac
        done < "$CACHE/hdr"
    fi
    case "$ph_etag" in \"*\") ;; *) ph_etag="" ;; esac          # only the host's own form: a quoted run of hex digits
    case "$ph_etag" in *[!0-9a-f\"]*) ph_etag="" ;; esac
    [ "${#ph_etag}" -le 70 ] || ph_etag=""
    SERVER_ETAG="$ph_etag"
    r=""; ph_in="$ph_refresh"   # digits only, wherever they are in the value
    while [ -n "$ph_in" ]; do
        ph_c="${ph_in%"${ph_in#?}"}"; ph_in="${ph_in#?}"
        case "$ph_c" in [0-9]) r="$r$ph_c" ;; esac
    done
    is_uint "$r" && SERVER_REFRESH="$r"
    SERVER_MODE="$ph_mode"
    case "$SERVER_MODE" in performance|weather|bus|assignments|calendar|agenda|week|day|claude|screen) ;; *) SERVER_MODE="" ;; esac
    SERVER_TIME="$ph_time"
    is_uint "$SERVER_TIME" || SERVER_TIME=""
    tz_note "$ph_tzo"
    SERVER_TIME_TEXT=""   # the first two words of the value ("2026-11-04 20:52:41"); anything after them is dropped, then the shape is checked
    if [ -n "$ph_ttext" ]; then ph_r="${ph_ttext#* }"; SERVER_TIME_TEXT="${ph_ttext%% *} ${ph_r%% *}"; fi
    case "$SERVER_TIME_TEXT" in
        [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]\ [0-9][0-9]:[0-9][0-9]:[0-9][0-9]) ;;
        *) SERVER_TIME_TEXT="" ;;
    esac
    SERVER_TAP_RESULT="$ph_tap"
    case "$SERVER_TAP_RESULT" in hit|close|miss) ;; *) SERVER_TAP_RESULT="" ;; esac
    # the value is checked in sh: digits and commas only, 4 numbers
    SERVER_HOTSPOT="$ph_spot"
    case "$SERVER_HOTSPOT" in
        ""|*[!0-9,]*) SERVER_HOTSPOT="" ;;
        *) SERVER_HOTSPOT="$(echo "$SERVER_HOTSPOT" | tr ',' ' ')"; set -- $SERVER_HOTSPOT; [ "$#" -eq 4 ] || SERVER_HOTSPOT="" ;;
    esac
    SERVER_CALENDAR_AVAILABLE="$ph_cal"
    case "$SERVER_CALENDAR_AVAILABLE" in 0|1) ;; *) SERVER_CALENDAR_AVAILABLE="" ;; esac
    SERVER_CAROUSEL="$ph_car"
    case "$SERVER_CAROUSEL" in
        ""|*[!a-z,]*) SERVER_CAROUSEL="" ;;
        *)  SERVER_CAROUSEL="$(echo "$SERVER_CAROUSEL" | tr ',' ' ')"
            for cr_m in $SERVER_CAROUSEL; do
                case "$cr_m" in auto|performance|weather|bus|calendar|agenda|week|day|claude) ;; *) SERVER_CAROUSEL=""; break ;; esac
            done ;;
    esac
    SERVER_INTERACTIVE="$ph_inter"
    case "$SERVER_INTERACTIVE" in 1) ;; *) SERVER_INTERACTIVE="" ;; esac
    SERVER_CLIENT_UPDATE="$ph_update"
    [ "${#SERVER_CLIENT_UPDATE}" -eq 64 ] || SERVER_CLIENT_UPDATE=""
    case "$SERVER_CLIENT_UPDATE" in *[!0-9a-f]*) SERVER_CLIENT_UPDATE="" ;; esac
    SERVER_REGIONS="$ph_reg"   # "x,y,w,h,offset,length;..." digits only; checked piece by piece in regions_extract
    case "$SERVER_REGIONS" in *[!0-9,\;]*) SERVER_REGIONS="" ;; esac
    case "$ph_host" in pc|mac) SERVER_HOST="$ph_host" ;; esac   # (absent: keep what the last picture said)
    SERVER_WATCH="$ph_watch"   # the host's change code for this picture (Claude view): 1-16 lower-case letters/digits
    case "$SERVER_WATCH" in ""|*[!a-z0-9]*) SERVER_WATCH="" ;; esac
    [ "${#SERVER_WATCH}" -le 16 ] || SERVER_WATCH=""
}

# ---- change watch: while waiting between pictures, one held request tells us when Claude's state changed ----------------
# The host holds GET /frame.png?...&w=<s>&s=<code> until its change code differs from <code> (204: fetch the picture now) or
# <s> seconds pass (304: ask again). curl runs in the background, so taps keep working while it waits.
WATCH_SECONDS=25; WATCH_PID=""; WATCH_OFF_UNTIL=0; WATCH_MODE=""; WATCH_ORIENT=""
watch_start() {  # $1 mode, $2 orientation
    [ -n "$SERVER_WATCH" ] && [ -z "$LOCAL_DIR" ] || return 1
    [ "$WATCH_OFF_UNTIL" -le "$(date +%s)" ] || return 1
    WATCH_MODE="$1"; WATCH_ORIENT="$2"; WATCH_INLINE=0
    rm -f "$CACHE/watch.hdr" "$CACHE/watch.err" "$CACHE/watch.png"
    if [ "$1" = screen ]; then
        # The mirror changes often: the host answers a change with the picture itself (i=1), so each update costs one connection (one
        # TLS handshake, the slow part on the Kindle and over Tailscale) instead of a 204 and then a fetch. An older host answers 204.
        region_wanted "$(date +%s)"; WATCH_RQS="$REGION_QS"; WATCH_ETAG="$ETAG_CUR"
        set -- -sS -A "inkdock/$INKDOCK_VERSION" --proto '=https' --proto-redir '=https' --max-redirs 0 --tlsv1.2 --max-filesize 3000000 \
            -H "@$HDR_FILE" -D "$CACHE/watch.hdr" -o "$CACHE/watch.png" --connect-timeout 8 --max-time $(( WATCH_SECONDS + 25 )) \
            "--" "$URL?mode=$1&o=$2&f=$FLIP&w=$WATCH_SECONDS&s=$SERVER_WATCH&i=1$WATCH_RQS"
        if [ -n "$ETAG_CUR" ] && [ -s "$CACHE/current.png" ] && { [ "$CUR_STALE" != 1 ] || [ -n "$WATCH_RQS" ]; }; then
            set -- -H "If-None-Match: $ETAG_CUR" "$@"
        fi
    else
        set -- -sS -A "inkdock/$INKDOCK_VERSION" --proto '=https' --proto-redir '=https' --max-redirs 0 --tlsv1.2 --max-filesize 1000 \
            -H "@$HDR_FILE" -D "$CACHE/watch.hdr" -o /dev/null --connect-timeout 8 --max-time $(( WATCH_SECONDS + 10 )) \
            "--" "$URL?mode=$1&o=$2&f=$FLIP&w=$WATCH_SECONDS&s=$SERVER_WATCH"
    fi
    [ -n "$CA_FILE" ] && set -- --cacert "$CA_FILE" "$@"
    if [ "$LINK" = tailnet ]; then
        [ -n "$TS_HOST_CUR" ] || return 1
        w_hp="${URL#https:}"; w_hp="${w_hp#/}"; w_hp="${w_hp#/}"; w_hp="${w_hp%%/*}"; case "$w_hp" in *:*) ;; *) w_hp="$w_hp:443" ;; esac
        set -- --socks5-hostname "127.0.0.1:$TS_PORT" --connect-to "$w_hp:$TS_HOST_CUR:${w_hp##*:}" "$@"
    fi
    "$CURL" "$@" >/dev/null 2>"$CACHE/watch.err" &   # (curl's own error text is kept: it says why a watch failed)
    WATCH_PID=$!
    return 0
}
WATCH_INLINE=0; WATCH_RQS=""; WATCH_ETAG=""
watch_take() {  # $1 mode, $2 orientation: 0 = the inline watch's picture is the answer to this fetch (moved into hdr / next.png)
    [ "$WATCH_INLINE" = 1 ] || return 1
    WATCH_INLINE=0
    [ "$1" = "$WATCH_MODE" ] && [ "$2" = "$WATCH_ORIENT" ] && [ -z "$f_tq" ] && [ "$REGION_QS" = "$WATCH_RQS" ] && [ "$ETAG_CUR" = "$WATCH_ETAG" ] \
        && [ -s "$CACHE/watch.hdr" ] && [ -s "$CACHE/watch.png" ] || { rm -f "$CACHE/watch.png"; return 1; }
    mv -f "$CACHE/watch.hdr" "$CACHE/hdr" && mv -f "$CACHE/watch.png" "$CACHE/next.png"
}
watch_stop() {
    [ -n "$WATCH_PID" ] && kill "$WATCH_PID" 2>/dev/null
    WATCH_PID=""
}
watch_poll() {  # 0 = the host says the picture changed; 1 = nothing yet (still waiting, or re-armed after a quiet 304)
    [ -n "$WATCH_PID" ] || return 1
    w_code=""; [ -s "$CACHE/watch.hdr" ] && read -r w_p w_code w_r < "$CACHE/watch.hdr"
    case "$w_code" in
        200) kill -0 "$WATCH_PID" 2>/dev/null && return 1   # the picture is still arriving
             wait "$WATCH_PID" 2>/dev/null; w_rc=$?; WATCH_PID=""
             [ "$w_rc" -eq 0 ] && WATCH_INLINE=1   # (a broken download: the normal fetch follows instead)
             return 0 ;;
        204) WATCH_PID=""; return 0 ;;
        304) WATCH_PID=""; watch_start "$WATCH_MODE" "$WATCH_ORIENT"; return 1 ;;
        "")  kill -0 "$WATCH_PID" 2>/dev/null && return 1 ;;
    esac
    # anything else (no connection, an older host): stop watching for a minute; the normal refresh still runs
    w_dead="$WATCH_PID"; WATCH_PID=""; WATCH_OFF_UNTIL=$(( $(date +%s) + 60 ))
    watch_fail_n=$(( ${watch_fail_n:-0} + 1 ))
    if [ "$watch_fail_n" -le 3 ]; then   # the first three per run, with curl's exit code and message (was: one line, no reason)
        wait "$w_dead" 2>/dev/null; w_rc=$?
        w_err=""; [ -s "$CACHE/watch.err" ] && w_err="$(head -c 160 "$CACHE/watch.err" 2>/dev/null | tr '\n\r' '  ')"
        log "change watch unavailable (${w_code:-no answer}, curl rc=$w_rc${w_err:+: $w_err}); using the normal refresh"
    fi
    return 1
}

apply_carousel() {  # the host decides which views the tap cycle visits and in what order; keep showing the current one if it is still listed
    [ -n "$SERVER_CAROUSEL" ] && [ "$SERVER_CAROUSEL" != "$MODES" ] || return 0
    ac_cur="$(nth_mode "$idx")"
    MODES="$SERVER_CAROUSEL"; n_modes="$(mode_count)"
    ac_i="$(mode_index "$ac_cur" 2>/dev/null)"
    if is_uint "$ac_i"; then idx="$ac_i"; elif [ "$idx" -gt "$n_modes" ]; then idx=1; fi
    echo "$idx" > "$STATE/$PROFILE.mode"
    log "carousel set by the host: $MODES"
}

# ---- changed regions (REGIONS) -------------------------------------------------------------
# A live view changes little between refreshes (Performance ~5 % every 5 s, the weather clock ~2 % a minute). With `r=1` the host
# answers with only the changed rectangles: X-InkDock-Regions "x,y,w,h,offset,length;..." and those PNG pieces back to back. Each is
# painted in place with `eips -g piece -x X -y Y` (a few KB instead of 50-200 KB, and a small decode). The shell cannot merge pieces
# into current.png, so afterwards current.png is OLDER than the screen (CUR_STALE=1): anything that must repaint the whole picture
# (a flash, the menu closing, the settle flash) first fetches a whole frame instead. Any doubt -> a whole frame, as before.
SCREEN_W="${SCREEN_W:-1072}"; SCREEN_H="${SCREEN_H:-1448}"   # = PANEL_W / PANEL_H once the profile is read
REGION_OK=0; REGION_QS=""; SERVER_REGIONS=""; NEXT_REGIONS=0; REG_LIST=""; CUR_STALE=0; REGION_FULL_NEXT=0
regions_probe() {  # once per dashboard run: can this eips paint a picture at an offset?
    REGION_OK=0
    case "$REGIONS" in no) return 0 ;; yes) REGION_OK=1; log "region paints: on (REGIONS=yes)"; return 0 ;; esac
    [ -z "$LOCAL_DIR" ] || return 0
    if "$EIPS" 2>&1 | grep -q -e '-x' 2>/dev/null; then REGION_OK=1; log "region paints: on (eips takes -x/-y)"
    else log "region paints: off (eips lists no -x option; set REGIONS=yes to force)"; fi
    return 0
}
region_wanted() {  # $1 = now. Sets REGION_QS: ask for pieces only when the whole picture is not needed for this paint
    REGION_QS=""
    [ "$REGION_OK" = 1 ] && [ -z "$LOCAL_DIR" ] && [ "$force_full" -ne 1 ] && [ -n "$ETAG_CUR" ] || return 0
    if [ "$REGION_FULL_NEXT" = 1 ]; then REGION_FULL_NEXT=0; return 0; fi
    # a regular cleanup flash may be due on this picture: it needs the whole frame
    [ $(( $1 - last_full )) -ge "$FULL_REFRESH_SECONDS" ] && [ "$partials_since_full" -gt 0 ] && return 0
    REGION_QS="&r=1"
}
regions_extract() {  # $CACHE/next.png holds the pieces back to back -> $CACHE/reg-N.png, REG_LIST "N:x:y ..."; 1 if anything is off
    rx_size="$(wc -c < "$CACHE/next.png" 2>/dev/null || echo 0)"
    REG_LIST=""; rx_n=0; rx_ifs="$IFS"
    IFS=';'; set -- $SERVER_REGIONS; IFS="$rx_ifs"
    [ "$#" -ge 1 ] && [ "$#" -le 8 ] || return 1
    for rx_r in "$@"; do
        IFS=','; set -- $rx_r; IFS="$rx_ifs"
        [ "$#" -eq 6 ] || return 1
        for rx_v in "$@"; do is_uint "$rx_v" || return 1; done
        [ "$3" -gt 0 ] && [ "$4" -gt 0 ] && [ $(( $1 + $3 )) -le "$SCREEN_W" ] && [ $(( $2 + $4 )) -le "$SCREEN_H" ] || return 1
        [ "$6" -ge 60 ] && [ $(( $5 + $6 )) -le "$rx_size" ] || return 1
        rx_n=$(( rx_n + 1 )); rx_x="$1"; rx_y="$2"
        tail -c +$(( $5 + 1 )) "$CACHE/next.png" 2>/dev/null | head -c "$6" > "$CACHE/reg-$rx_n.png" 2>/dev/null
        set -- $(head -c 8 "$CACHE/reg-$rx_n.png" | od -An -tx1)
        [ "$*" = "$PNG_MAGIC" ] || return 1
        REG_LIST="$REG_LIST $rx_n:$rx_x:$rx_y"
    done
    return 0
}
regions_paint() {  # paint the pieces in place; 1 if eips refused one (the caller then asks for a whole frame)
    for rp_e in $REG_LIST; do
        rp_n="${rp_e%%:*}"; rp_r="${rp_e#*:}"
        "$EIPS" -g "$CACHE/reg-$rp_n.png" -x "${rp_r%%:*}" -y "${rp_r#*:}" >/dev/null 2>&1 || return 1
    done
    return 0
}

fetch_frame() {  # $1 mode, $2 orientation. 0 = new file in $CACHE/next.png; 1 = failure
    rm -f "$CACHE/next.png" "$CACHE/hdr" "$CACHE"/reg-*.png
    NEXT_REGIONS=0; SERVER_REGIONS=""; FETCH_304=0
    SERVER_REFRESH=""
    SERVER_MODE=""
    SERVER_CALENDAR_AVAILABLE=""
    SERVER_HOTSPOT=""
    SERVER_TAP_RESULT=""
    SERVER_CAROUSEL=""
    SERVER_INTERACTIVE=""
    SERVER_CLIENT_UPDATE=""
    SERVER_WATCH=""
    SERVER_TIME=""
    SERVER_TIME_TEXT=""
    ETAG_NEXT=""
    if [ -n "$LOCAL_DIR" ]; then   # offline mode
        f="$LOCAL_DIR/$1.$2$FSFX.png"; keep="$CACHE/offline-$1.$2$FSFX.png"
        w="$BASE/menu/waiting.$2$FSFX.png"
        if [ -r "$f" ] && [ "$STALE_FRAME_MINUTES" -gt 0 ] && [ -r "$w" ] \
           && [ -n "$(find "$f" -mmin "+$STALE_FRAME_MINUTES" 2>/dev/null)" ]; then
            cp "$w" "$CACHE/next.png" 2>/dev/null   # old pushed picture (wrong clock, old data): say so instead of showing it
        elif [ -r "$f" ]; then cp "$f" "$CACHE/next.png" 2>/dev/null && cp "$f" "$keep" 2>/dev/null
        elif [ -r "$keep" ]; then cp "$keep" "$CACHE/next.png" 2>/dev/null   # partition not mounted right now
        else log "offline: $f not found (push it over USB)"; return 1; fi
        validate_png "$CACHE/next.png" && return 0
        rm -f "$CACHE/next.png"; return 1
    fi
    f_mode="$1"; f_orient="$2"   # `set --` below replaces $1/$2
    connect_timeout=10; max_time=30
    if [ "$LINK" = usb ]; then connect_timeout=3; max_time=12; fi
    if [ "$LINK" = tailnet ]; then connect_timeout=8; max_time=25; fi
    set -- -sS -f -A "inkdock/$INKDOCK_VERSION" --proto '=https' --proto-redir '=https' --max-redirs 0 --tlsv1.2 \
        --max-filesize 3000000 -H "@$HDR_FILE" \
        -D "$CACHE/hdr" -o "$CACHE/next.png" "--" "$URL?mode=$f_mode&o=$f_orient&f=$FLIP$TAP_QS$REGION_QS"
    f_tq="$TAP_QS"; TAP_QS=""
    [ -n "$CA_FILE" ] && set -- --cacert "$CA_FILE" "$@"
    # The ETag is a hash of the picture's bytes, so "not modified" always means "what current.png holds", whatever view or tap this fetch is.
    # (when current.png is older than the screen (region pieces) and a whole picture is wanted, no ETag: a 304 would hand back the old one)
    if [ -n "$ETAG_CUR" ] && [ -s "$CACHE/current.png" ] && { [ "$CUR_STALE" != 1 ] || [ -n "$REGION_QS" ]; }; then
        set -- -H "If-None-Match: $ETAG_CUR" "$@"
    fi
    if watch_take "$f_mode" "$f_orient"; then rc=0; err=""   # the change watch already brought this picture (inline)
    elif [ "$LINK" = tailnet ]; then
        # Through Tailscale's SOCKS5 port on this Kindle. The URL keeps the address the pinned certificate was issued for; --connect-to
        # sends the connection to a computer's tailnet address instead. The computers are tried in order, the last good one first.
        # If the remembered host is a fallback, the first configured host (the PC bundle target) gets one 2-second retry every five minutes.
        f_hp="${URL#https:}"; f_hp="${f_hp#/}"; f_hp="${f_hp#/}"; f_hp="${f_hp%%/*}"; case "$f_hp" in *:*) ;; *) f_hp="$f_hp:443" ;; esac
        f_primary="${TS_HOSTS%% *}"; f_now="$(date +%s)"; f_probe=""
        if [ -n "$TS_HOST_CUR" ] && [ "$TS_HOST_CUR" != "$f_primary" ] && [ "$f_now" -ge "${TS_PRIMARY_NEXT:-0}" ] && [ "${NAV_FETCH:-0}" != 1 ]; then
            f_probe="$f_primary"; TS_PRIMARY_NEXT=$(( f_now + TS_PRIMARY_RECHECK ))
        fi
        f_done=""; rc=7; err="no TS_HOSTS"; f_list="$f_probe $TS_HOST_CUR $TS_HOSTS"; f_macpic=""
        if [ "$SCREEN_ON" = 1 ] && [ -n "$TS_MAC_HOST" ]; then   # the mirror needs the PC: the computer that said it is the Mac goes last
            f_l=""; for f_h in $f_list; do [ "$f_h" = "$TS_MAC_HOST" ] || f_l="$f_l $f_h"; done; f_list="$f_l $TS_MAC_HOST"
        fi
        for f_h in $f_list; do
            case " $f_done " in *" $f_h "*) continue ;; esac
            f_done="$f_done $f_h"
            f_ct="$connect_timeout"; f_mt="$max_time"
            [ "$f_h" = "$f_probe" ] && { f_ct=2; f_mt=4; }
            err="$("$CURL" --socks5-hostname "127.0.0.1:$TS_PORT" --connect-to "$f_hp:$f_h:${f_hp##*:}" --connect-timeout "$f_ct" --max-time "$f_mt" "$@" 2>&1)"; rc=$?
            if [ "$rc" -eq 0 ] && [ "$SCREEN_ON" = 1 ] && grep -qi '^x-inkdock-host: *mac' "$CACHE/hdr" 2>/dev/null; then
                # the Mac answered the mirror (it can only say the mirror shows the PC): keep its picture as the fallback, ask the next one
                [ "$TS_MAC_HOST" = "$f_h" ] || log "tailnet: $f_h is the Mac; the screen mirror asks the other computers first"
                TS_MAC_HOST="$f_h"; f_macpic="$f_h"
                mv -f "$CACHE/hdr" "$CACHE/hdr.mac" 2>/dev/null; mv -f "$CACHE/next.png" "$CACHE/next.mac" 2>/dev/null
                rc=7; err="the Mac answered the screen mirror"; continue
            fi
            if [ "$rc" -eq 0 ]; then
                [ "$TS_HOST_CUR" = "$f_h" ] || log "tailnet: pictures come from $f_h"
                TS_HOST_CUR="$f_h"
                [ "$f_h" = "$f_primary" ] || TS_PRIMARY_NEXT=$(( f_now + TS_PRIMARY_RECHECK ))
                break
            fi
        done
        if [ "$rc" -ne 0 ] && [ -n "$f_macpic" ]; then   # no PC: show what the Mac said (its notice), and try the PC again next time
            mv -f "$CACHE/hdr.mac" "$CACHE/hdr" 2>/dev/null && mv -f "$CACHE/next.mac" "$CACHE/next.png" 2>/dev/null && rc=0
            [ "$TS_HOST_CUR" = "$f_macpic" ] || log "tailnet: no other computer answered; showing the Mac's picture"
            TS_HOST_CUR="$f_macpic"
        fi
        rm -f "$CACHE/hdr.mac" "$CACHE/next.mac"
    else
        err="$("$CURL" --connect-timeout "$connect_timeout" --max-time "$max_time" "$@" 2>&1)"; rc=$?
    fi
    if [ "$rc" -ne 0 ]; then
        # one line per change of reason and then one per FETCH_LOG_EVERY seconds: a stopped server used to log every retry (flash writes, all night)
        ff_now="$(date +%s)"; ff_gap=$(( ff_now - ${fetch_fail_log:-0} ))
        if [ "$rc" != "${fetch_fail_rc:-}" ] || [ "$ff_gap" -ge "${FETCH_LOG_EVERY:-600}" ] || [ "$ff_gap" -lt 0 ]; then
            log "fetch $f_mode/$f_orient failed rc=$rc ${err%%
*}"; fetch_fail_rc="$rc"; fetch_fail_log="$ff_now"
        fi
        rm -f "$CACHE/next.png"; return 1
    fi
    f_code=""; [ -r "$CACHE/hdr" ] && read -r f_proto f_code f_rest < "$CACHE/hdr"
    if [ "$f_code" = 304 ] && [ -s "$CACHE/current.png" ]; then   # unchanged: nothing was downloaded; the picture we hold IS the answer
        FETCH_304=1
        cp -f "$CACHE/current.png" "$CACHE/next.png" 2>/dev/null || return 1
        parse_response_headers
        ETAG_NEXT="$ETAG_CUR"
        return 0
    fi
    parse_response_headers
    if [ -n "$SERVER_REGIONS" ]; then   # only the changed pieces of the picture
        if [ -n "$SERVER_ETAG" ] && regions_extract; then NEXT_REGIONS=1; ETAG_NEXT="$SERVER_ETAG"; return 0; fi
        log "region answer rejected (malformed); asking for whole pictures next"
        rm -f "$CACHE/next.png" "$CACHE"/reg-*.png; SERVER_REGIONS=""; REGION_FULL_NEXT=1; return 1
    fi
    validate_png "$CACHE/next.png" || { rm -f "$CACHE/next.png"; return 1; }
    ETAG_NEXT="$SERVER_ETAG"
    return 0
}

client_update() {  # $1 = the server's SHA-256 for its one allowed client payload; tailnet only, never a general file transfer
    cu_want="$1"
    [ "$LINK" = tailnet ] || return 1
    [ "${#cu_want}" -eq 64 ] || return 1
    case "$cu_want" in *[!0-9a-f]*) return 1 ;; esac
    command -v sha256sum >/dev/null 2>&1 || { log "client update skipped: sha256sum is unavailable"; return 1; }
    cu_have="$(sha256sum "$SRC/inkdock.sh" 2>/dev/null | awk '{print $1}')"
    [ "$cu_have" = "$cu_want" ] && return 2   # already current: do not create a restart loop while the host keeps the offer open
    cu_tmp="$CACHE/inkdock.sh.new"; rm -f "$cu_tmp"
    cu_url="${URL%/frame.png}/client/inkdock.sh"
    set -- -sS -f --proto '=https' --proto-redir '=https' --max-redirs 0 --tlsv1.2 --max-filesize 1000000 -H "@$HDR_FILE" -o "$cu_tmp" -- "$cu_url"
    [ -n "$CA_FILE" ] && set -- --cacert "$CA_FILE" "$@"
    cu_hp="${URL#https:}"; cu_hp="${cu_hp#/}"; cu_hp="${cu_hp#/}"; cu_hp="${cu_hp%%/*}"; case "$cu_hp" in *:*) ;; *) cu_hp="$cu_hp:443" ;; esac
    [ -n "$TS_HOST_CUR" ] || { rm -f "$cu_tmp"; return 1; }
    "$CURL" --socks5-hostname "127.0.0.1:$TS_PORT" --connect-to "$cu_hp:$TS_HOST_CUR:${cu_hp##*:}" --connect-timeout 8 --max-time 25 "$@" >/dev/null 2>&1 || { rm -f "$cu_tmp"; log "client update download failed"; return 1; }
    cu_got="$(sha256sum "$cu_tmp" 2>/dev/null | awk '{print $1}')"
    [ "$cu_got" = "$cu_want" ] || { rm -f "$cu_tmp"; log "client update rejected: hash mismatch"; return 1; }
    head -n 1 "$cu_tmp" | grep -qx '#!/bin/sh' && sh -n "$cu_tmp" 2>/dev/null || { rm -f "$cu_tmp"; log "client update rejected: invalid shell script"; return 1; }
    # Stage the runnable copy first.  That prevents an interrupted USB-storage write
    # from leaving the presently running client without either usable copy.
    cu_run="$BASE/.inkdock.sh.new"; rm -f "$cu_run"
    cp -f "$cu_tmp" "$cu_run" 2>/dev/null || { rm -f "$cu_tmp"; log "client update failed: stage"; return 1; }
    cp -f "$SRC/inkdock.sh" "$SRC/inkdock.sh.prev" 2>/dev/null || { rm -f "$cu_tmp" "$cu_run"; log "client update failed: backup"; return 1; }
    mv -f "$cu_tmp" "$SRC/inkdock.sh" 2>/dev/null || { rm -f "$cu_run"; log "client update failed: install"; return 1; }
    if ! mv -f "$cu_run" "$BASE/inkdock.sh" 2>/dev/null; then
        cp -f "$SRC/inkdock.sh.prev" "$SRC/inkdock.sh" 2>/dev/null
        rm -f "$cu_run"
        log "client update failed: install (restored previous copy)"
        return 1
    fi
    log "client update installed (verified SHA-256; previous copy is inkdock.sh.prev)"
    return 0
}

set_clock() {  # $1 = "YYYY-MM-DD hh:mm:ss" in UTC. INKDOCK_DATE_SET is the test hook that keeps the tests away from a real clock
    "${INKDOCK_DATE_SET:-date}" -u -s "$1" >/dev/null 2>&1
}
sync_clock() {  # after a good fetch on the cable: a Kindle clock that drifted (airplane mode has no network time) is set from the host
    [ "$SET_CLOCK" = yes ] && [ "$LINK" = usb ] && [ -z "$LOCAL_DIR" ] || return 0
    is_uint "$SERVER_TIME" && [ -n "$SERVER_TIME_TEXT" ] || return 0
    # Only a time inside the pinned certificate's life (valid from 2024-01-01; 2036 is the cap): a host clock of 2022 or 2090 would set a
    # Kindle clock at which every TLS handshake fails, and with airplane mode on only leaving to the stock UI recovers it.
    [ "$SERVER_TIME" -ge 1704067200 ] && [ "$SERVER_TIME" -lt 2082758400 ] || return 0
    sc_old="$(date +%s)"
    if [ "$sc_old" -ge "$SERVER_TIME" ]; then sc_d=$(( sc_old - SERVER_TIME )); else sc_d=$(( SERVER_TIME - sc_old )); fi
    [ "$sc_d" -gt "$CLOCK_TOLERANCE" ] || return 0
    [ "$clock_tries" -lt 3 ] || return 0            # a clock that refuses to be set is not retried for ever
    clock_tries=$(( clock_tries + 1 ))
    if set_clock "$SERVER_TIME_TEXT"; then
        sc_shift=$(( $(date +%s) - sc_old ))
        # every timestamp this loop keeps moves with the clock, or a backwards step would freeze the waits for as long as it was off
        [ "$last_full" -gt 0 ] && last_full=$(( last_full + sc_shift ))
        [ "$cycle_at" -gt 0 ] && cycle_at=$(( cycle_at + sc_shift ))
        [ "$auto_pause_until" -gt 0 ] && auto_pause_until=$(( auto_pause_until + sc_shift ))
        [ "$undocked_since" -gt 0 ] && undocked_since=$(( undocked_since + sc_shift ))
        [ "$fail_since" -gt 0 ] && fail_since=$(( fail_since + sc_shift ))
        [ "$TAP_CLEAN_AT" -gt 0 ] && TAP_CLEAN_AT=$(( TAP_CLEAN_AT + sc_shift ))
        start_ts=$(( start_ts + sc_shift )); last_ok=$(( last_ok + sc_shift )); link_check_at=$(( link_check_at + sc_shift ))
        log "clock: was ${sc_d}s off from the computer; set from it (moved ${sc_shift}s)"
        sc_after="$(date +%s)"
        if [ "$sc_after" -ge "$SERVER_TIME" ]; then sc_e=$(( sc_after - SERVER_TIME )); else sc_e=$(( SERVER_TIME - sc_after )); fi
        if [ "$sc_e" -gt 60 ]; then   # date said yes but the clock is somewhere else: keep counting tries so this cannot repeat for ever
            log "clock: WARNING after setting it the Kindle clock is still ${sc_e}s from the computer's time"
        else
            clock_tries=0   # a verified correction does not use up the tries kept for a clock that refuses to be set
        fi
    else
        log "clock: ${sc_d}s off from the computer, but setting it failed (try $clock_tries of 3)"
    fi
}
show_lost() {  # no picture from the computer for LOST_SCREEN_SECONDS: say so, instead of letting an old picture pass as current
    paint_wait
    l_img="$BASE/menu/lost.$orient$FSFX.png"
    if [ -r "$l_img" ]; then
        flash_img "$l_img"
        log "no picture from the computer for ${LOST_SCREEN_SECONDS}s: showing the no-signal screen"
    else
        log "no picture from the computer for ${LOST_SCREEN_SECONDS}s (menu/lost.$orient$FSFX.png is not on the Kindle: copy menu/*.png)"
    fi
}
lost_tick() {  # on every failed fetch: after LOST_SCREEN_SECONDS without a picture, show the no-signal screen once
    [ "$fail_since" -gt 0 ] || fail_since="$(date +%s)"
    [ "$lost_shown" -ne 1 ] && [ "$LOST_SCREEN_SECONDS" -gt 0 ] && [ "$LINK" != wifi ] && [ -z "$LOCAL_DIR" ] || return 0
    [ $(( $(date +%s) - fail_since )) -ge "$LOST_SCREEN_SECONDS" ] || return 0
    lost_shown=1; show_lost
}
signal_back() {  # on every good fetch [$1 = the time, when the caller just read it]
    fail_since=0; last_ok="${1:-$(date +%s)}"; fetch_fail_rc=""   # (the next failure is logged again)
    if [ "$lost_shown" -eq 1 ]; then   # an unchanged picture would not repaint over the no-signal screen, so force it
        lost_shown=0; force_full=1; log "the computer answers again: repainting"
    fi
}
link_check() {  # $1 = now. The physical link, looked at on a schedule: with MAX_HOURS off on the cable, this is the standing proof it is still there
    is_docked; lc_d=$?
    case "$lc_d" in 0) lc_dock=docked ;; 1) lc_dock=unplugged ;; *) lc_dock=unknown ;; esac
    if usb_has_ip; then lc_net=up; else lc_net=down; fi
    if [ "$fail_n" -eq 0 ]; then lc_pic=ok; else lc_pic=missing; fi
    link_beats=$(( link_beats + 1 ))
    if [ "$lc_dock/$lc_net/$lc_pic" != "$link_state" ] || [ "$link_beats" -ge 36 ]; then
        link_state="$lc_dock/$lc_net/$lc_pic"; link_beats=0
        log "link check: $lc_dock, USB network $lc_net, pictures $lc_pic (last one $(( $1 - last_ok )) s ago)"
    fi
}
# A plain `eips -g` only drives the pixels whose value changed. White background that is never re-driven slowly drifts dark, which is
# the "smeared, mostly dark" screen after a day (a spot the stock UI had repainted stayed clean). A real cleaning needs an update that
# drives EVERY pixel: `eips -f` (full, flashing). If this firmware's eips refuses -f, the old clear-then-paint is used instead.
flash_img() {  # $1 = picture: one true full-screen flash
    if [ "$FULL_FLASH" = yes ] && "$EIPS" -f -g "$1" >/dev/null 2>&1; then return 0; fi
    "$EIPS" -c >/dev/null 2>&1; "$EIPS" -g "$1" >/dev/null 2>&1
}
DEEP_REQ=0; last_deep=0
deep_clean() {  # drive every pixel to black, then to white: clears what single flashes leave behind. The caller paints the picture next.
    DEEP_REQ=0
    [ "$DEEP_CLEAN" = yes ] && [ "$FULL_FLASH" = yes ] || return 0
    [ -r "$BASE/menu/black.png" ] && [ -r "$BASE/menu/white.png" ] || { log "deep clean skipped: menu/black.png and white.png are not on the Kindle (copy menu/*.png)"; return 0; }
    "$EIPS" -f -g "$BASE/menu/black.png" >/dev/null 2>&1 || return 0
    sleep 1
    "$EIPS" -f -g "$BASE/menu/white.png" >/dev/null 2>&1
    sleep 1
    last_deep="$(date +%s)"
    log "deep clean: black, white, picture"
}
deep_due() {  # $1 = now. Once a night at DEEP_CLEAN_HOUR (the hour is only looked up when the last one is 20 h old), or after 30 h whatever the hour
    [ "$DEEP_CLEAN" = yes ] && [ $(( $1 - last_deep )) -ge 72000 ] || return 1
    [ $(( $1 - last_deep )) -ge 108000 ] && return 0
    dd_h="$(date +%H)"; dd_h="${dd_h#0}"
    [ "${dd_h:-0}" = "$DEEP_CLEAN_HOUR" ]
}
# The Kindle's own copy of a view is painted in the BACKGROUND (view_preview) while the host is asked: a full flash takes ~0.66 s, and the
# fetch used to wait behind it. Every later paint first waits for it (paint_wait), so pictures never land out of order and current.png
# is never replaced while eips still reads it.
PREVIEW_PID=""; PREVIEW_TIMED=0
paint_wait() {
    [ -n "$PREVIEW_PID" ] || return 0
    wait "$PREVIEW_PID" 2>/dev/null; PREVIEW_PID=""
    if [ "$PREVIEW_TIMED" = 1 ]; then PREVIEW_TIMED=0; cs_now; TAP_PRE_CS="$CS"; fi   # (tap timing: when the copy was really on screen)
    return 0
}
paint() {  # $1 = full | partial
    paint_wait
    [ -s "$CACHE/current.png" ] || return 1
    if [ "$1" = "full" ]; then
        [ "$DEEP_REQ" = 1 ] && deep_clean
        flash_img "$CACHE/current.png"
    else
        "$EIPS" -g "$CACHE/current.png" >/dev/null 2>&1
    fi
}

# ---- the Kindle's own copy of each view (VIEW_CACHE_SECONDS) ----------------------------------------------
# After each picture, the slot's copy is kept in RAM ($CACHE/view-<slot>.<orientation>[-f].png + .meta "time view etag"). A tap paints
# that copy straight away (the screen answers in a fraction of a second, without the network), then fetches as usual sending the
# copy's ETag: an unchanged view is a 304 and nothing more happens; a changed one is painted over it without another flash.
VIEW_PREVIEW=0; NAV_FETCH=0
view_save() {  # $1 slot: remember what current.png now shows for it (one cp only when the picture changed)
    [ "$VIEW_CACHE_SECONDS" -gt 0 ] && [ -z "$LOCAL_DIR" ] && [ -s "$CACHE/current.png" ] && [ "$CUR_STALE" != 1 ] || return 0   # (an older whole picture is not this view's copy)
    vs_k="$CACHE/view-$1.$orient$FSFX"; vs_t="$(date +%s)"; vs_m="${SERVER_MODE:-$1}"; vs_e="${ETAG_CUR:--}"
    vs_old=""; [ -r "$vs_k.meta" ] && read -r vs_ot vs_om vs_old < "$vs_k.meta"
    if [ "$vs_e" = - ] || [ "$vs_e" != "$vs_old" ] || [ ! -s "$vs_k.png" ]; then
        cp -f "$CACHE/current.png" "$vs_k.png" 2>/dev/null || { rm -f "$vs_k.png" "$vs_k.meta"; return 0; }
    fi
    echo "$vs_t $vs_m $vs_e" > "$vs_k.meta"
}
view_preview() {  # $1 slot: start painting the Kindle's copy of it (in the background). 0 = started
    paint_wait
    [ "$VIEW_CACHE_SECONDS" -gt 0 ] && [ -z "$LOCAL_DIR" ] && [ "$DEEP_REQ" != 1 ] || return 1   # a deep clean is done by the loop itself, never in the background
    vp_k="$CACHE/view-$1.$orient$FSFX"
    [ -s "$vp_k.png" ] && [ -r "$vp_k.meta" ] || return 1
    read -r vp_t vp_m vp_e < "$vp_k.meta" || return 1
    is_uint "$vp_t" || return 1
    vp_now="$(date +%s)"
    [ "$vp_now" -ge "$vp_t" ] && [ $(( vp_now - vp_t )) -le "$VIEW_CACHE_SECONDS" ] || return 1
    [ -n "$vp_m" ] && [ "$vp_m" = "${shown_mode:-}" ] && return 1   # it would show the view just left (auto resolving to it): the fetch decides
    cp -f "$vp_k.png" "$CACHE/current.png" 2>/dev/null || return 1
    ETAG_CUR="$vp_e"; [ "$ETAG_CUR" = - ] && ETAG_CUR=""; CUR_STALE=0
    if [ "$force_full" -eq 1 ]; then paint full & last_full="$vp_now"; partials_since_full=0
    else paint partial & partials_since_full=$(( partials_since_full + 1 )); fi
    PREVIEW_PID=$!
    force_full=0   # painted: an unchanged answer (304) must not flash it again
    return 0
}

partials_since_full=0
paint_next() {  # [$1 = the time, when the caller just read it] $CACHE/next.png is a fresh frame. Paint it with as few full e-ink flashes as possible; uses force_full, last_full, FULL_REFRESH_SECONDS
    paint_wait   # the copy painted in the background is finished before current.png changes
    now="${1:-$(date +%s)}"
    if [ "$NEXT_REGIONS" = 1 ]; then   # pieces: painted in place; current.png stays the older whole picture (CUR_STALE)
        NEXT_REGIONS=0
        if regions_paint; then
            ETAG_CUR="$ETAG_NEXT"; CUR_STALE=1; partials_since_full=$(( partials_since_full + 1 ))
        else
            log "region paint failed (eips refused a piece): whole pictures from now on"
            REGION_OK=0; force_full=1; ETAG_CUR=""   # the next fetch brings the whole picture and paints it cleanly
        fi
        rm -f "$CACHE/next.png" "$CACHE"/reg-*.png
        return 0
    fi
    ETAG_CUR="$ETAG_NEXT"   # every branch below ends with current.png holding these bytes
    if [ "$CUR_STALE" = 1 ] && [ "$FETCH_304" != 1 ]; then   # a whole picture after pieces (whatever current.png held, the screen is newer)
        CUR_STALE=0; mv "$CACHE/next.png" "$CACHE/current.png"   # a whole picture again: flash it if a flash is due, else a light paint
        if [ "$force_full" -eq 1 ] || { [ $(( now - last_full )) -ge "$FULL_REFRESH_SECONDS" ] && [ "$partials_since_full" -gt 0 ]; }; then
            paint full; last_full="$now"; partials_since_full=0
        else
            paint partial; partials_since_full=$(( partials_since_full + 1 ))
        fi
        return 0
    fi
    if [ "$force_full" -eq 1 ]; then
        mv "$CACHE/next.png" "$CACHE/current.png"; paint full; last_full="$now"; partials_since_full=0
    elif same_file "$CACHE/next.png" "$CACHE/current.png"; then
        rm -f "$CACHE/next.png"   # nothing changed: flash only to clear ghosting that partial paints actually left behind
        if [ "$CUR_STALE" = 1 ]; then :   # (current.png is older than the screen: the next fetch asks for the whole picture to flash it)
        elif [ "$partials_since_full" -gt 0 ] && [ $(( now - last_full )) -ge "$FULL_REFRESH_SECONDS" ]; then
            paint full; last_full="$now"; partials_since_full=0
        fi
    elif [ $(( now - last_full )) -ge "$FULL_REFRESH_SECONDS" ] && [ "$partials_since_full" -ge "$FULL_AFTER_PARTIALS" ]; then
        mv "$CACHE/next.png" "$CACHE/current.png"; paint full; last_full="$now"; partials_since_full=0   # interval over AND enough partials to clean
    else
        mv "$CACHE/next.png" "$CACHE/current.png"; paint partial; partials_since_full=$(( partials_since_full + 1 ))
    fi
}

wifi_up() { [ -n "$DRY" ] || [ -n "$LOCAL_DIR" ] || [ "$NET_CHECK" = none ] || [ "$(lipc-get-prop com.lab126.wifid cmState 2>/dev/null)" = "CONNECTED" ]; }

wait_wifi() {  # $1 seconds (used once at start-up; the loop itself never blocks on the network)
    i=0
    while [ "$i" -lt "$1" ]; do wifi_up && return 0; sleep 2; i=$((i + 2)); done
    log "wifi not connected after $1s"; return 1
}

# ---- USB network (LINK=usb) --------------------------------------------------
# The firmware's own switch: volumd swaps the USB port from drive mode (g_file_storage) to a network
# gadget (g_ether, Kindle = 192.168.15.244, PC = 192.168.15.200) and back. Only done while NOT in USB drive
# mode, so a computer that is using the Kindle as a disk is never cut off mid-transfer.
usb_has_ip() { ifconfig usb0 2>/dev/null | grep -q 'inet addr'; }

usb_net_on() {  # 0 = usb0 is up; 1 = not possible right now (e.g. a PC has the Kindle mounted as a drive)
    usb_has_ip && return 0
    [ "$(lipc-get-prop com.lab126.volumd driveModeState 2>/dev/null)" = "0" ] || return 1
    lipc-set-prop com.lab126.volumd useUsbForNetwork 1 >/dev/null 2>&1
    u_i=0
    while [ "$u_i" -lt 10 ]; do
        if usb_has_ip; then : > "$STATE/usbnet.on"; log "usb network up"; return 0; fi
        sleep 1; u_i=$((u_i + 1))
    done
    log "usb network did not come up; reverting"; usb_net_off; return 1
}

usb_net_off() {  # undo only what usb_net_on did; the Kindle becomes a USB drive again
    [ -f "$STATE/usbnet.on" ] || return 0
    rm -f "$STATE/usbnet.on"
    sync   # everything written so far must be on the flash before a computer mounts it
    lipc-set-prop com.lab126.volumd useUsbForNetwork 0 >/dev/null 2>&1
    sleep 3
    # fallback if volumd did not answer: the exact commands volumd itself uses to go back to drive mode
    if lsmod 2>/dev/null | grep -q '^g_ether'; then rmmod g_ether 2>/dev/null; modprobe g_file_storage "removable=y" 2>/dev/null; fi
    log "usb network off (drive mode)"
}

usb_drive_mode() {  # make the Kindle appear as a USB drive to whatever is on the cable
    if [ -f "$STATE/usbnet.on" ]; then usb_net_off; return 0; fi   # network -> drive
    usb_net_on && usb_net_off                                      # normal -> (briefly network) -> drive
}

# ---- Tailscale (LINK=tailnet) ---------------------------------------------------
# Tailscale's own static binaries (inkdock/ts/tailscaled + tailscale, put there by `python -m inkdock bundle tailnet`) run in userspace
# mode: no kernel module, no routes, and the only socket they open for others is the SOCKS5 port on 127.0.0.1 that curl uses. The
# daemon runs ONLY while this dashboard is up (the EXIT trap stops it), with --shields-up so nothing on the tailnet can connect in.
# Its state (this Kindle's identity on the tailnet) is used from RAM and copied back to inkdock/ts when it changed, so the daemon holds
# no file on the USB partition open. The binaries themselves are too big for RAM (/tmp is 64 MB) and run from the partition.
TS_DIR="${INKDOCK_TS_DIR:-$SRC/ts}"; TS_RUN="$BASE/ts"; TS_HOST_CUR=""; TS_MAC_HOST=""; ts_next=0
ts_cli() { "$TS_DIR/tailscale" --socket="$TS_RUN/tailscaled.sock" "$@"; }
ts_pid() { tp="$(cat "$STATE/ts.pid" 2>/dev/null)"; [ -n "$tp" ] && kill -0 "$tp" 2>/dev/null && printf '%s' "$tp"; }
ts_save_state() {  # RAM -> USB partition, only when it changed (first login, key rotation) and the partition is mounted
    [ -s "$TS_RUN/tailscaled.state" ] && [ -d "$TS_DIR" ] || return 0
    same_file "$TS_RUN/tailscaled.state" "$TS_DIR/tailscaled.state" 2>/dev/null && return 0
    cp -f "$TS_RUN/tailscaled.state" "$TS_DIR/.state.tmp" 2>/dev/null && mv -f "$TS_DIR/.state.tmp" "$TS_DIR/tailscaled.state" 2>/dev/null && sync
}
ts_trim_log() {  # the daemon's own log lives in RAM: keep it small
    [ "$(wc -c < "$TS_RUN/tailscaled.log" 2>/dev/null || echo 0)" -gt 262144 ] && : > "$TS_RUN/tailscaled.log"
    return 0
}
ts_start() {  # 0 = the tunnel is up
    [ -f "$TS_DIR/tailscaled" ] && [ -f "$TS_DIR/tailscale" ] || { log "tailscale: inkdock/ts/tailscaled and tailscale are not on the Kindle (python -m inkdock bundle tailnet, then copy inkdock/ts)"; return 1; }
    mkdir -p "$TS_RUN" 2>/dev/null
    if [ ! -f "$TS_RUN/tailscaled.state" ] && [ -f "$TS_DIR/tailscaled.state" ]; then cp -f "$TS_DIR/tailscaled.state" "$TS_RUN/" 2>/dev/null; fi
    if ! ts_pid >/dev/null; then
        rm -f "$TS_RUN/tailscaled.sock" "$STATE/ts.up"; : > "$TS_RUN/tailscaled.log"
        HOME="$TS_RUN" GOGC=50 "$TS_DIR/tailscaled" --tun=userspace-networking --socks5-server="127.0.0.1:$TS_PORT" \
            --state="$TS_RUN/tailscaled.state" --socket="$TS_RUN/tailscaled.sock" --no-logs-no-support </dev/null >> "$TS_RUN/tailscaled.log" 2>&1 &
        echo "$!" > "$STATE/ts.pid"
        ts_i=0
        while [ "$ts_i" -lt 20 ] && [ ! -S "$TS_RUN/tailscaled.sock" ] && ts_pid >/dev/null; do sleep 1; ts_i=$((ts_i + 1)); done
        if ! ts_pid >/dev/null || [ ! -S "$TS_RUN/tailscaled.sock" ]; then
            log "tailscale: the daemon did not start: $(tail -n 2 "$TS_RUN/tailscaled.log" 2>/dev/null | tr '\n' ' ' | cut -c1-300)"
            ts_stop; return 1
        fi
        log "tailscale: daemon started (userspace mode, SOCKS5 on 127.0.0.1:$TS_PORT)"
    fi
    set -- up --hostname="$TS_NAME" --shields-up --accept-dns=false --accept-routes=false --timeout=30s
    [ -s "$TS_DIR/authkey" ] && set -- "$@" --auth-key="file:$TS_DIR/authkey"
    ts_out="$(ts_cli "$@" 2>&1)"; ts_rc=$?
    if [ "$ts_rc" -ne 0 ]; then
        ts_url=""
        for ts_w in $ts_out; do case "$ts_w" in https://login.tailscale.com/*) ts_url="$ts_w" ;; esac; done
        case "$ts_url" in *[!A-Za-z0-9:/._-]*) ts_url="" ;; esac
        if [ -n "$ts_url" ]; then   # not signed in and no (valid) auth key: you open this address on a computer signed in to their tailnet
            log "tailscale: sign this Kindle in at $ts_url"
            "$EIPS" 2 4 "Tailscale: sign this Kindle in from your computer at" >/dev/null 2>&1
            "$EIPS" 2 6 "$ts_url" >/dev/null 2>&1
        else
            log "tailscale: could not connect (rc=$ts_rc): $(printf '%s' "$ts_out" | tr '\n' ' ' | cut -c1-200)"
        fi
        return 1
    fi
    : > "$STATE/ts.up"
    if [ -f "$TS_DIR/authkey" ]; then rm -f "$TS_DIR/authkey"; log "tailscale: signed in; the one-time auth key was deleted from the Kindle"; fi
    ts_save_state
    log "tailscale: connected as $TS_NAME"
    return 0
}
ts_ready() {  # called before every fetch: cheap when up, retried once a minute when not
    [ -f "$STATE/ts.up" ] && ts_pid >/dev/null && return 0
    tr_now="$(date +%s)"
    [ "$tr_now" -ge "$ts_next" ] || return 1
    ts_next=$(( tr_now + 60 ))
    ts_start
}
ts_stop() {  # safe to call when nothing runs
    tp="$(cat "$STATE/ts.pid" 2>/dev/null)"
    if [ -n "$tp" ] && kill -0 "$tp" 2>/dev/null; then
        kill -TERM "$tp" 2>/dev/null
        ts_i=0
        while [ "$ts_i" -lt 5 ] && kill -0 "$tp" 2>/dev/null; do sleep 1; ts_i=$((ts_i + 1)); done
        kill -KILL "$tp" 2>/dev/null
        log "tailscale: daemon stopped"
    fi
    rm -f "$STATE/ts.pid" "$STATE/ts.up"
    ts_save_state
}

link_ready() {  # on a wired profile, do not spend 10 s re-enabling USB networking after unplug
    if [ "$LINK" = tailnet ]; then wifi_up || return 1; ts_ready; return $?; fi   # no Wi-Fi: do not spend 30 s waiting on the tunnel
    [ "$LINK" = usb ] || return 0
    usb_has_ip && return 0
    is_docked
    [ "$?" -eq 0 ] || return 1
    usb_net_on
}

# The Kindle files a ~3 MB "crash report" in the library each time the stock reader is stopped (which is how a dashboard
# takes the screen). They are harmless but clutter the library, so they are deleted as they appear.
DOCS="${INKDOCK_DOCS:-/mnt/us/documents}"
purge_crash_reports() {
    [ -d "$DOCS" ] || return 0
    for pc_f in "$DOCS"/KPPMainApp*_crash_*; do [ -e "$pc_f" ] && rm -rf "$pc_f"; done
    return 0
}

# ---- frontlight and airplane mode (used by the menu) -----------------------------
fl_get() { fl_v="$(cat "$STATE/fl_dash" 2>/dev/null)"; is_uint "$fl_v" || fl_v="$FRONTLIGHT"; printf '%s' "$fl_v"; }
fl_apply() { echo "$1" > "$STATE/fl_dash"; lipc-set-prop com.lab126.powerd flIntensity "$1" >/dev/null 2>&1; }
# Frontlight menu steps: the panel has levels 0..24; single steps while dim (each is a big change to the eye), 2 above 8.
# One menu picture exists per entry (b0..b16) -- keep in sync with LEVELS in inkdock/menu.py.
FL_LEVELS="0 1 2 3 4 5 6 7 8 10 12 14 16 18 20 22 24"
fl_idx() {  # $1 = a level -> index of the largest listed level <= it (so an odd/foreign level still lands on a step)
    fi_i=0; fi_k=0
    for fi_l in $FL_LEVELS; do [ "$fi_l" -le "$1" ] && fi_i=$fi_k; fi_k=$(( fi_k + 1 )); done
    printf '%s' "$fi_i"
}
fl_nth() {  # $1 = index -> level
    fn_k=0
    for fn_l in $FL_LEVELS; do [ "$fn_k" = "$1" ] && { printf '%s' "$fn_l"; return 0; }; fn_k=$(( fn_k + 1 )); done
    printf 24
}
fl_step() {  # $1 = +1 / -1 menu step
    set -- "$1" $FL_LEVELS; fl_d="$1"; shift
    fl_last=$(( $# - 1 ))
    fl_t="$(date +%s)"; fl_want "$fl_t"
    fl_i=$(( $(fl_idx "$FL_WANT") + fl_d )); [ "$fl_i" -lt 0 ] && fl_i=0; [ "$fl_i" -gt "$fl_last" ] && fl_i=$fl_last
    fl_n="$(fl_nth "$fl_i")"
    if [ "$AUTO_DIM" = yes ] && [ "$DIM_PHASE" != day ]; then
        # at night a menu change holds until the day starts (then the day level is back); the day level itself is left alone
        echo "$fl_n $(( fl_t + DIM_TO_DAY ))" > "$STATE/fl_hold"
        lipc-set-prop com.lab126.powerd flIntensity "$fl_n" >/dev/null 2>&1
        log "menu: brightness -> $fl_n (night: held until the day level returns)"
    else
        rm -f "$STATE/fl_hold"; fl_apply "$fl_n"; log "menu: brightness -> $fl_n"
    fi
    FL_SET="$fl_n"
}
# ---- night dimming (AUTO_DIM) ----------------------------------------------------
# The Kindle clock is UTC; the host sends its zone's offset (X-InkDock-Utc-Offset), kept in state/tz_off so the offline profile has it too.
# Without one, the Kindle's own idea of local time (`date +%H:%M`) is used.
tz_note() {  # $1 = header value (seconds east of UTC, may be negative): remembered when it is plausible and new
    tn_a="${1#-}"
    is_uint "$tn_a" && [ "$tn_a" -le 64800 ] || return 0
    [ "$1" = "$(cat "$STATE/tz_off" 2>/dev/null)" ] && return 0
    echo "$1" > "$STATE/tz_off"; FL_AUTO_AT=0; log "local time: UTC offset ${1}s from the computer"
}
dim_minute() {  # $1 = epoch -> DIM_MIN = minutes since local midnight
    dm_o=""; [ -r "$STATE/tz_off" ] && read -r dm_o < "$STATE/tz_off"
    dm_a="${dm_o#-}"
    if is_uint "$dm_a" && [ "$dm_a" -le 64800 ]; then
        DIM_MIN=$(( ( ( ($1 + $dm_o) % 86400 + 86400 ) % 86400 ) / 60 ))
    else
        dm_h="$(date +%H:%M)"; dm_m="${dm_h#*:}"; dm_h="${dm_h%:*}"
        DIM_MIN=$(( ${dm_h#0} * 60 + ${dm_m#0} ))
    fi
}
dim_rel() { DR=$(( ( $1 * 60 - DIM_S + 1440 ) % 1440 )); }   # an hour -> minutes after the dimming starts
dim_hours_ok() {  # DIM_HOURS = five hours 0-23, in order around the clock from the first
    set -- $DIM_HOURS; [ "$#" -eq 5 ] || return 1
    for dh in "$@"; do is_uint "$dh" && [ "$dh" -le 23 ] || return 1; done
    DIM_S=$(( $1 * 60 )); dh_p=0; shift
    for dh in "$@"; do dim_rel "$dh"; [ "$DR" -ge "$dh_p" ] || return 1; dh_p="$DR"; done
    [ "$dh_p" -gt 0 ]
}
lerp() { LV=$1; [ "$4" -gt 0 ] && LV=$(( $1 + ( ($2 - $1) * $3 * 2 + ( $2 > $1 ? $4 : -$4 ) ) / ( 2 * $4 ) )); [ "$3" -ge "$4" ] && LV=$2; return 0; }   # $1 -> $2, step $3 of $4 (rounded)
fl_want() {  # $1 = epoch -> FL_WANT (the level for now), DIM_PHASE (day | dusk | night | dark | dawn), DIM_TO_DAY (seconds until day)
    fw_day="$(fl_get)"; DIM_PHASE=day; DIM_TO_DAY=0; FL_WANT="$fw_day"
    [ "$AUTO_DIM" = yes ] || return 0
    set -- "$1" $DIM_HOURS; DIM_S=$(( $2 * 60 ))
    dim_minute "$1"; fw_t=$(( (DIM_MIN - DIM_S + 1440) % 1440 ))
    dim_rel "$3"; fw_a=$DR; dim_rel "$4"; fw_b=$DR; dim_rel "$5"; fw_c=$DR; dim_rel "$6"; fw_e=$DR
    fw_low="$DIM_LEVEL"; [ "$fw_low" -gt "$fw_day" ] && fw_low="$fw_day"
    if [ "$fw_t" -ge "$fw_e" ]; then return 0
    elif [ "$fw_t" -lt "$fw_a" ]; then DIM_PHASE=dusk; lerp "$fw_day" "$fw_low" "$fw_t" "$fw_a"
    elif [ "$fw_t" -lt "$fw_b" ]; then DIM_PHASE=night; lerp "$fw_low" 0 $(( fw_t - fw_a )) $(( fw_b - fw_a ))
    elif [ "$fw_t" -lt "$fw_c" ]; then DIM_PHASE=dark; LV=0
    else DIM_PHASE=dawn; lerp 0 "$fw_day" $(( fw_t - fw_c )) $(( fw_e - fw_c )); fi
    FL_WANT="$LV"; DIM_TO_DAY=$(( (fw_e - fw_t) * 60 ))
    if [ -r "$STATE/fl_hold" ]; then   # a menu change made at night, until the day starts
        read -r fw_hl fw_hu < "$STATE/fl_hold"
        if is_uint "$fw_hl" && is_uint "$fw_hu" && [ "$1" -lt "$fw_hu" ]; then FL_WANT="$fw_hl"; else rm -f "$STATE/fl_hold"; fi
    fi
    return 0
}
fl_now() { fl_want "$(date +%s)"; printf '%s' "$FL_WANT"; }   # the level the frontlight should have right now
FL_SET=""; FL_AUTO_AT=0
fl_auto() {  # $1 = now: about once a minute, move the frontlight to the schedule's level when that changed
    [ "$AUTO_DIM" = yes ] || return 0
    [ "$1" -ge "$FL_AUTO_AT" ] || [ $(( FL_AUTO_AT - $1 )) -gt 60 ] || return 0   # (a clock set backwards does not stall it)
    FL_AUTO_AT=$(( $1 + 60 ))
    fl_want "$1"
    [ "$FL_WANT" = "$FL_SET" ] && return 0
    FL_SET="$FL_WANT"
    lipc-set-prop com.lab126.powerd flIntensity "$FL_WANT" >/dev/null 2>&1
    log "night dimming ($DIM_PHASE): brightness -> $FL_WANT"
}
air_get() {  # prints 1 when airplane mode is on
    ar_w="$(lipc-get-prop com.lab126.cmd wirelessEnable 2>/dev/null)"
    case "$ar_w" in 0) printf 1 ;; 1) printf 0 ;; *) printf '%s' "$(cat "$STATE/air" 2>/dev/null || echo 0)" ;; esac
}
air_toggle() {
    if [ "$(air_get)" = 1 ]; then ar_on=0; ar_v=1; else ar_on=1; ar_v=0; fi
    lipc-set-prop com.lab126.cmd wirelessEnable "$ar_v" >/dev/null 2>&1
    echo "$ar_on" > "$STATE/air"
    log "menu: airplane mode -> $ar_on (cmd wirelessEnable now '$(lipc-get-prop com.lab126.cmd wirelessEnable 2>&1)')"
}
# Security default: while a USB-cable dashboard runs there is no reason for the Kindle to be on Wi-Fi, so switch the radio off and put
# it back exactly as it was when the dashboard ends (EXIT trap). Wi-Fi profiles (LINK=wifi) are never touched.
air_default() {
    [ "$LINK" = usb ] && [ "$AIRPLANE" = on ] || return 0
    [ -f "$STATE/air.prev" ] || air_get > "$STATE/air.prev"
    if [ "$(air_get)" != 1 ]; then
        mkdir -p "$SRC/state" 2>/dev/null; : > "$SRC/state/air.ours" 2>/dev/null   # on the storage: survives a restart that skips the EXIT trap
        lipc-set-prop com.lab126.cmd wirelessEnable 0 >/dev/null 2>&1; echo 1 > "$STATE/air"
        log "airplane mode ON for the cable dashboard (Wi-Fi radio off; restored on exit)"
    fi
}
air_recover() {  # a dashboard switched Wi-Fi off and never put it back (a restart, a crash): put it back now
    [ -f "$SRC/state/air.ours" ] || return 0
    rm -f "$SRC/state/air.ours"
    [ -f "$STATE/air.prev" ] && return 0   # a running dashboard owns it and restores it itself
    lipc-set-prop com.lab126.cmd wirelessEnable 1 >/dev/null 2>&1; echo 0 > "$STATE/air"
    log "airplane mode: a dashboard had switched Wi-Fi off and did not restore it (restart?); Wi-Fi back on"
}
air_need_wifi() {  # LINK=tailnet needs the radio: if airplane mode is on, switch it off for the dashboard and put it back on exit
    [ "$LINK" = tailnet ] || return 0
    if [ "$(air_get)" = 1 ]; then
        lipc-set-prop com.lab126.cmd wirelessEnable 1 >/dev/null 2>&1; echo 0 > "$STATE/air"; : > "$STATE/air.forced"
        log "airplane mode OFF for the wireless dashboard (restored on exit)"
    fi
}
air_restore() {
    if [ -f "$STATE/air.forced" ]; then
        lipc-set-prop com.lab126.cmd wirelessEnable 0 >/dev/null 2>&1; echo 1 > "$STATE/air"; rm -f "$STATE/air.forced"
        log "airplane mode restored to on"
    fi
    [ -f "$STATE/air.prev" ] || return 0
    if [ "$(cat "$STATE/air.prev" 2>/dev/null)" = 0 ]; then
        lipc-set-prop com.lab126.cmd wirelessEnable 1 >/dev/null 2>&1; echo 0 > "$STATE/air"; log "airplane mode restored to off (Wi-Fi back on)"
    fi
    rm -f "$STATE/air.prev" "$SRC/state/air.ours" 2>/dev/null
}

# ---- screen ownership --------------------------------------------------------
# Freeze/thaw the stock UI the way KOReader does on FW >= 5.7.2: kill pillow (status bar, popups) and SIGSTOP the window manager.
# Nothing is restarted, so giving the screen back takes ~2 s instead of ~30 s and no crash report is filed. `$STATE/ui.frozen` records
# that WE froze it, so an orphaned freeze (loop killed hard) can be thawed by the watcher.
freeze_ui() {
    [ -f "$STATE/ui.frozen" ] || cat "${INKDOCK_FB:-/dev/fb0}" > $STATE/fb.dump 2>/dev/null   # so the stock UI is not left showing our last frame
    lipc-set-prop com.lab126.pillow disableEnablePillow disable >/dev/null 2>&1
    killall -STOP awesome >/dev/null 2>&1
    : > "$STATE/ui.frozen"
    log "stock UI frozen (awesome SIGSTOP, pillow disabled)"
}
thaw_ui() {
    [ -f "$STATE/ui.frozen" ] || return 0
    killall -CONT awesome >/dev/null 2>&1
    [ -s $STATE/fb.dump ] && cat $STATE/fb.dump > "${INKDOCK_FB:-/dev/fb0}" 2>/dev/null
    rm -f $STATE/fb.dump "$STATE/ui.frozen" "$STATE/ui.orphan"
    lipc-set-prop com.lab126.pillow disableEnablePillow enable >/dev/null 2>&1
    lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home >/dev/null 2>&1
    log "stock UI thawed, home requested"
}

take_screen() {
    [ -n "$DRY" ] && return 0
    # INKDOCK_RESTART: this is the menu's "refresh" re-running the script (INKDOCK_HANDOFF: the screen mirror's hop started this loop);
    # the screen is already ours and fl_saved is the user's own level
    [ -n "$INKDOCK_HANDOFF" ] && [ -f "$STATE/ui.frozen" ] && INKDOCK_RESTART=1
    [ -z "$INKDOCK_RESTART" ] && lipc-get-prop com.lab126.powerd flIntensity > "$STATE/fl_saved" 2>/dev/null
    lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1
    FL_SET="$(fl_now)"; lipc-set-prop com.lab126.powerd flIntensity "$FL_SET" >/dev/null 2>&1
    if [ "$STOP_FRAMEWORK" = yes ] && [ -z "$INKDOCK_RESTART" ]; then
        if [ "$UI_FREEZE" = yes ]; then freeze_ui; else stop framework >/dev/null 2>&1; log "framework stopped"; fi
    fi
    if [ "$HIDE_STATUSBAR" = yes ] && [ "$UI_FREEZE" != yes ] && [ -z "$INKDOCK_RESTART" ]; then
        # The clock/battery strip is its own process and keeps redrawing over the dashboard after the reader stops.
        stop statusbar >/dev/null 2>&1
        lipc-set-prop com.lab126.pillow disableEnablePillow disable >/dev/null 2>&1
        : > "$STATE/statusbar.off"
        log "status bar hidden: $(status statusbar 2>&1 | head -1) | still running: $(ps 2>/dev/null | grep -i -E 'StatusBar|Juno' | grep -v grep | wc -l)"
    fi
}

release_screen() {
    [ -n "$DRY" ] && return 0
    if [ -n "$HANDOFF_TO" ] && [ "$STOP_FRAMEWORK" = yes ] && [ "$UI_FREEZE" = yes ] && [ -f "$STATE/ui.frozen" ]; then
        # A hop to another profile: the stock UI stays frozen (no home screen to tap by mistake between the two). The next loop takes
        # it over as its own; if that loop never comes, the auto watcher thaws an orphaned freeze after 90 s (or at once if unplugged).
        h_img="$BASE/menu/hop-$HOP_KIND.$orient$FSFX.png"
        [ -r "$h_img" ] && flash_img "$h_img"
        log "hand-over to '$HANDOFF_TO': the screen stays the dashboard's"
        return 0
    fi
    purge_crash_reports   # before the reader restarts and would index them as books
    lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1
    saved="$(cat "$STATE/fl_saved" 2>/dev/null)"
    is_uint "$saved" && lipc-set-prop com.lab126.powerd flIntensity "$saved" >/dev/null 2>&1
    if [ "$STOP_FRAMEWORK" = yes ] && [ "$UI_FREEZE" = yes ] && [ "$SYNC_REQ" = 1 ] && auto_watch_pid >/dev/null; then
        # Refresh = a short USB-drive round trip. The stock library cannot read the unmounted storage and would show an empty
        # home with only a search bar, so keep the UI frozen behind a message; the auto watcher restarts the dashboard (or thaws
        # the UI if that does not happen). Without a running auto watcher nothing would thaw it, so the UI is thawed right away.
        "$EIPS" -c >/dev/null 2>&1
        "$EIPS" 4 20 "Syncing with your computer..." >/dev/null 2>&1
        "$EIPS" 4 22 "The dashboard returns by itself in about 30 seconds." >/dev/null 2>&1
        log "refresh: stock UI kept frozen during the sync"
    elif [ "$STOP_FRAMEWORK" = yes ] && [ "$UI_FREEZE" = yes ]; then
        thaw_ui
    elif [ "$STOP_FRAMEWORK" = yes ]; then
        "$EIPS" -c >/dev/null 2>&1
        # the stock UI needs ~30 s to come back on this hardware; say so rather than show a blank screen
        "$EIPS" 4 20 "Restoring the Kindle home screen..." >/dev/null 2>&1
        "$EIPS" 4 22 "This takes about 30 seconds." >/dev/null 2>&1
        if [ -f "$STATE/statusbar.off" ]; then
            lipc-set-prop com.lab126.pillow disableEnablePillow enable >/dev/null 2>&1
            start statusbar >/dev/null 2>&1; rm -f "$STATE/statusbar.off"
        fi
        start framework >/dev/null 2>&1
        log "framework started"
        # A freshly started framework can sit on an empty status bar; give it time, then ask for Home
        # explicitly (this is what the OTA-status scriptlet does too).
        sleep 5
        lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home >/dev/null 2>&1
        log "home requested"
    fi
}

# ---- touch gestures ----------------------------------------------------------
# Events are 16 bytes: seconds, microseconds, type | code << 16, value. The controller reports
# BTN_TOUCH (type 1, code 330) value 1 on landing and 0 on lift. A gesture is read through ONE
# descriptor (fd 3) held from landing to lift: reopening per read drops events in between.
# (Approach verified on a PW3 / 5.16.2.1.1 by the paperwhite-weather project.)

# One read() of the touchscreen returns EVERY queued event (whole 16-byte events), so a batch costs one dd + one od|awk however many
# events a touch produced. The old reader paid ~4 processes per event, read at most 14 events one by one and then waited a fixed
# second in `timeout 1 dd count=4096` for the lift, so nearly every real tap (a PW3 tap is dozens of events) cost ~1.5-2 s.
touch_batch() {  # $1 s: one read() of fd 3 into $CACHE/gb.bin; returns as soon as anything is queued. 0 = events arrived
    timeout "$1" dd bs=4096 count=1 of="$CACHE/gb.bin" <&3 2>/dev/null
    [ -s "$CACHE/gb.bin" ]
}

g_l=0; g_up=0; g_px=-; g_py=-; g_lsec=0; g_usec=0
# Fingers: the controller is multitouch (type B: each contact has a slot, ABS_MT_SLOT 47, and a tracking id, ABS_MT_TRACKING_ID 57,
# -1 = lifted). g_act = which of slots 0-9 hold a finger, g_fm = the most fingers down at once in this gesture. BTN_TOOL_DOUBLETAP
# (333) and type-A frames (one SYN_MT_REPORT per contact) count too, whichever this panel sends. g_slot persists: the kernel only
# reports a slot when it changes.
g_slot=0; g_act=..........; g_fm=0
# Pinch: each of slots 0 and 1 keeps its own position (g_x0..g_y1, "-" = not seen yet); g_d0 = the fingers' distance when both were
# first down (with their midpoint g_mx/g_my), g_d1 = their distance now (raw panel px, so the ratio is what counts).
g_x0=-; g_y0=-; g_x1=-; g_y1=-; g_d0=0; g_d1=0; g_mx=0; g_my=0
touch_scan() {  # the batch in $CACHE/gb.bin -> g_l (landed), g_up (lifted), TX/TY (where it landed), LX/LY (where it is now), g_lsec/g_usec (event times, s), g_fm (fingers)
    # Positions arrive BEFORE BTN_TOUCH=1, so the landing spot is the last position seen when BTN_TOUCH=1 comes. A lift with no landing
    # (the tail of a touch that began before we looked) is ignored. Whatever follows the lift is left unread: this gesture is over.
    # shellcheck disable=SC2046
    set -- $(od -An -v -tu4 -w16 "$CACHE/gb.bin" | awk -v l="$g_l" -v px="$g_px" -v py="$g_py" -v tx="${TX:--}" -v ty="${TY:--}" \
        -v lx="${LX:--}" -v ly="${LY:--}" -v s="$g_lsec" -v sl="$g_slot" -v act="$g_act" -v fm="$g_fm" \
        -v x0="$g_x0" -v y0="$g_y0" -v x1="$g_x1" -v y1="$g_y1" -v d0="$g_d0" -v d1="$g_d1" -v mx="$g_mx" -v my="$g_my" '
        { t = $3 % 65536; c = int($3 / 65536); v = $4
          if (t == 3 && c == 53) { if (sl == 0) x0 = v; else if (sl == 1) x1 = v }
          else if (t == 3 && c == 54) { if (sl == 0) y0 = v; else if (sl == 1) y1 = v }
          else if (t == 0 && c == 0 && substr(act, 1, 2) == "xx" && x0 != "-" && y0 != "-" && x1 != "-" && y1 != "-") {
              d = int(sqrt((x0 - x1) * (x0 - x1) + (y0 - y1) * (y0 - y1))); d1 = d
              if (d0 == 0 && d > 0) { d0 = d; mx = int((x0 + x1) / 2); my = int((y0 + y1) / 2) } }
          if (t == 3 && c == 47) { sl = v }
          else if (t == 3 && c == 57) {
              if (sl >= 0 && sl < 10) { act = substr(act, 1, sl) (v >= 0 ? "x" : ".") substr(act, sl + 2); a = act; n = gsub(/x/, "", a); if (n > fm) fm = n }
          }
          else if (t == 1 && c == 333 && v == 1) { if (fm < 2) fm = 2 }
          else if (t == 0 && c == 2) { mt++ }
          else if (t == 0 && c == 0) { if (mt > fm) fm = mt; mt = 0 }
          if (t == 3 && c == 53) { px = v; if (l) { lx = v; if (tx == "-") tx = v } }
          else if (t == 3 && c == 54) { py = v; if (l) { ly = v; if (ty == "-") ty = v } }
          else if (t == 1 && c == 330) {
              if (v == 1 && !l) { l = 1; s = $1; tx = px; ty = py; lx = px; ly = py }
              else if (v == 0 && l) { u = $1; exit }
          } }
        END { print l + 0, (u != "") ? 1 : 0, px, py, tx, ty, lx, ly, s + 0, u + 0, sl + 0, act, fm + 0, x0, y0, x1, y1, d0 + 0, d1 + 0, mx + 0, my + 0 }')
    [ "$#" -eq 21 ] || return 1
    g_l="$1"; g_up="$2"; g_px="$3"; g_py="$4"
    TX="$5"; TY="$6"; LX="$7"; LY="$8"; g_lsec="$9"; shift 9; g_usec="$1"; g_slot="$2"; g_act="$3"; g_fm="$4"
    g_x0="$5"; g_y0="$6"; g_x1="$7"; g_y1="$8"; g_d0="$9"; shift 9; g_d1="$1"; g_mx="$2"; g_my="$3"
    [ "$TX" = - ] && TX=""; [ "$TY" = - ] && TY=""; [ "$LX" = - ] && LX=""; [ "$LY" = - ] && LY=""
    return 0
}

# The touchscreen is opened ONCE for the life of a dashboard (touch_hold): while the loop fetches or paints, a touch waits in the
# kernel's queue instead of being lost (a closed descriptor dropped every tap made during a fetch). A queued touch that ended more
# than TAP_MAX_AGE seconds ago is dropped, so a burst of impatient taps does not replay itself later.
TOUCH_HELD=0
touch_hold() {
    [ -e "$TOUCH" ] || return 0
    if [ -n "$GRAB_PID" ] && kill -0 "$GRAB_PID" 2>/dev/null; then exec 3<> "$GRAB_FIFO" && TOUCH_HELD=1 && return 0; fi
    exec 3< "$TOUCH" && TOUCH_HELD=1
}
# ---- the touchscreen for the dashboard alone (TOUCH_GRAB) ----
# The frozen stock UI (awesome stopped, the reader still running) gets every touch too unless something holds an EVIOCGRAB on the
# device: a tap that changed the view also opened search, or a book (KOReader), wherever the hidden home screen had a button there.
# The shell cannot make that ioctl; KOReader's luajit can. Its helper holds the grab and copies the events into a FIFO the dashboard
# reads instead of the device (the same 16-byte events, so nothing else changes). Grab ends when the helper dies (the EXIT trap kills it).
GRAB_PID=""; GRAB_FIFO=""
grab_lua() {
    cat <<'EOL'
ffi = require("ffi")
ffi.cdef[[int open(const char *, int); int ioctl(int, unsigned long, intptr_t); long read(int, void *, unsigned long);
long write(int, const void *, unsigned long);]]
C = ffi.C
fd = C.open(arg[1], 0)
if fd < 0 then os.exit(2) end
if C.ioctl(fd, 0x40044590, 1) ~= 0 then os.exit(3) end   -- EVIOCGRAB
out = C.open(arg[2], 2)                                   -- O_RDWR: never blocks on the FIFO
if out < 0 then os.exit(4) end
b = ffi.new("uint8_t[4096]")
ffi.cdef[[int getppid(void);]]
parent = C.getppid()
while true do
  n = C.read(fd, b, 4096)
  if n <= 0 then break end
  if C.getppid() ~= parent then break end   -- the dashboard is gone: let go at once (this touch goes nowhere)
  if C.write(out, b, n) < 0 then break end
end
EOL
}
grab_start() {  # 0 = the touchscreen is ours alone
    [ "$TOUCH_GRAB" = auto ] && [ -e "$TOUCH" ] || return 1
    [ -n "$GRAB_PID" ] && kill -0 "$GRAB_PID" 2>/dev/null && return 0
    if [ ! -x "$BASE/luajit" ]; then
        [ -x "$LUAJIT" ] || { [ "${grab_said:-}" = 1 ] || log "touch: no $LUAJIT (KOReader), so taps also reach the frozen stock UI (TOUCH_GRAB)"; grab_said=1; return 1; }
        cp -f "$LUAJIT" "$BASE/luajit.tmp" 2>/dev/null && chmod +x "$BASE/luajit.tmp" && mv -f "$BASE/luajit.tmp" "$BASE/luajit" || { rm -f "$BASE/luajit.tmp"; return 1; }
    fi
    grab_lua > "$BASE/grab.lua"
    GRAB_FIFO="$BASE/touch.fifo"; rm -f "$GRAB_FIFO"
    mkfifo "$GRAB_FIFO" 2>/dev/null || { log "touch: mkfifo failed; reading the touchscreen shared"; return 1; }
    "$BASE/luajit" "$BASE/grab.lua" "$TOUCH" "$GRAB_FIFO" </dev/null >/dev/null 2>&1 &
    GRAB_PID=$!; echo "$GRAB_PID" > "$STATE/grab.pid"
    sleep 1   # a failed open or grab exits at once
    if kill -0 "$GRAB_PID" 2>/dev/null; then log "touch: the touchscreen is the dashboard's alone (grab helper $GRAB_PID)"; return 0; fi
    wait "$GRAB_PID" 2>/dev/null; gs_rc=$?; GRAB_PID=""; rm -f "$GRAB_FIFO"
    log "touch: the grab helper stopped (rc=$gs_rc: 2 no device, 3 grab refused, 4 FIFO); taps also reach the frozen stock UI"
    return 1
}
grab_stop() {
    [ -n "$GRAB_PID" ] && kill "$GRAB_PID" 2>/dev/null
    GRAB_PID=""; [ -n "$GRAB_FIFO" ] && rm -f "$GRAB_FIFO"
    rm -f "$STATE/grab.pid"
    return 0
}
grab_orphan() {  # the auto watcher, with no dashboard running: a helper left behind would keep every touch from the stock UI
    [ -f "$STATE/grab.pid" ] || return 0
    go_p="$(cat "$STATE/grab.pid" 2>/dev/null)"; rm -f "$STATE/grab.pid" "$BASE/touch.fifo"
    is_uint "$go_p" && kill "$go_p" 2>/dev/null && log "touch: stopped a grab helper no dashboard was using ($go_p)"
    return 0
}
grab_check() {  # a helper that died while the dashboard runs: read the device directly again (shared) rather than hear nothing
    [ -n "$GRAB_PID" ] || return 0
    kill -0 "$GRAB_PID" 2>/dev/null && return 0
    GRAB_PID=""; rm -f "$GRAB_FIFO"; log "touch: the grab helper is gone; reading the touchscreen shared again"
    [ "$TOUCH_HELD" = 1 ] && exec 3< "$TOUCH"
    return 0
}
touch_done() { [ "$TOUCH_HELD" = 1 ] || exec 3<&-; }   # end of one gesture: close only a descriptor this gesture opened

# Timestamps for the "tap timing" log line: /proc/uptime read by the shell itself (no process), in centiseconds; empty where missing.
UPTIME_FILE="${INKDOCK_UPTIME:-/proc/uptime}"
cs_now() {
    CS=""; read -r cs_u cs_rest < "$UPTIME_FILE" 2>/dev/null || return 0
    case "$cs_u" in *.[0-9][0-9]) cs_i="${cs_u%.*}"; cs_f="${cs_u#*.}"; cs_f="${cs_f#0}"; CS=$(( cs_i * 100 + cs_f )) ;; esac
    return 0
}
cs_fmt() {  # $1 centiseconds -> "1.05"
    cf_v="$1"; [ "$cf_v" -lt 0 ] && cf_v=0
    cf_f=$(( cf_v % 100 )); [ "$cf_f" -lt 10 ] && cf_f="0$cf_f"
    printf '%s.%s' $(( cf_v / 100 )) "$cf_f"
}

TX=""; TY=""; LX=""; LY=""
VX=500; VY=500
view_xy() {  # $1 raw X, $2 raw Y -> VX VY = that spot on the screen as the viewer holds it, 0..1000 from the top-left
    [ "$TOUCH_X_MAX" -gt 0 ] && [ "$TOUCH_Y_MAX" -gt 0 ] || { VX=500; VY=500; return 1; }
    ts_x="$1"; ts_y="$2"
    [ "$TOUCH_SWAP" = yes ] && { ts_x="$2"; ts_y="$1"; }
    ts_x=$(( ts_x * 1000 / TOUCH_X_MAX )); ts_y=$(( ts_y * 1000 / TOUCH_Y_MAX ))
    [ "$TOUCH_FLIP_X" = yes ] && ts_x=$(( 1000 - ts_x ))
    [ "$TOUCH_FLIP_Y" = yes ] && ts_y=$(( 1000 - ts_y ))
    # Landscape frames are rotated into the portrait framebuffer, so the viewer's axes are the panel's axes swapped.
    if [ "$orient" = portrait ]; then VX="$ts_x"; VY="$ts_y"
    elif [ "$LANDSCAPE_ROTATION" = 270 ]; then VX="$ts_y"; VY=$(( 1000 - ts_x ))
    else VX=$(( 1000 - ts_y )); VY="$ts_x"; fi
    # Flip 180: the picture is upside down relative to the panel, so every touch is too.
    if [ "$FLIP" = 1 ]; then VX=$(( 1000 - VX )); VY=$(( 1000 - VY )); fi
    return 0
}

bus_tap_hit() {  # 0 if the finger landed inside the view's tap zone: the bus map, the calendar's toggle, Claude's buttons, the mirror's zoom area (VX/VY = the tap, per-mille)
    case "$SERVER_MODE" in bus|calendar|claude|screen) ;; *) return 1 ;; esac
    [ -n "$SERVER_HOTSPOT" ] || return 1
    [ -n "$TX" ] && [ -n "$TY" ] && view_xy "$TX" "$TY" || return 1
    set -- $SERVER_HOTSPOT
    [ "$#" -eq 4 ] && [ "$VX" -ge "$1" ] && [ "$VX" -le "$3" ] && [ "$VY" -ge "$2" ] && [ "$VY" -le "$4" ]
}

tap_side() {  # sets SIDE=prev|next from the tap position; "next" until the touchscreen is calibrated
    SIDE=next
    [ -n "$TX" ] && [ -n "$TY" ] && view_xy "$TX" "$TY" || return 0
    [ "$VX" -lt 500 ] && SIDE=prev
    return 0
}

# ---- screen mirror: the PC's display, toggled by holding two fingers on the screen for MIRROR_HOLD seconds ----------------------
# Not a carousel entry: SCREEN_ON only replaces the mode that is fetched, so idx (the carousel position) is untouched and leaving
# returns to the view it was opened from. The host zooms on a tap in the middle (its X-InkDock-Hotspot); an edge tap also leaves.
SCREEN_ON=0
# On the Mac the mirror needs the PC: the two-finger hold hands over to MIRROR_PROFILE (the PC over Tailscale) with the mirror on,
# and the same hold there hands back. The hop keeps the USB network up (no drive mount for the Mac to act on) and the ending loop
# starts the next one itself, last thing in its EXIT trap; $STATE/handoff keeps the auto watcher out of the way meanwhile.
MIRROR_BACK=""; HANDOFF_TO=""; HOP_NOW=0; HOP_KIND=pc
mirror_hop() {  # 0 = handing over to MIRROR_PROFILE (the caller ends the loop); 1 = not possible here
    if [ "$PROFILE" = "$MIRROR_PROFILE" ] || [ ! -r "$BASE/$MIRROR_PROFILE.conf" ]; then
        log "two-finger hold: the screen mirror needs the PC, and there is no '$MIRROR_PROFILE' profile here to reach it over Tailscale"
        return 1
    fi
    echo "$PROFILE $(date +%s)" > "$STATE/mirror.on"
    HANDOFF_TO="$MIRROR_PROFILE"; HOP_NOW=1; HOP_KIND=pc; handoff_mark
    log "two-finger hold on the ${SERVER_HOST:-other computer}${LOCAL_DIR:+ (pushed pictures)}: continuing on '$MIRROR_PROFILE' (the PC over Tailscale) with the screen mirror on"
}
mirror_resume() {  # at the start of a loop: a hop asked for the mirror. Only a fresh request counts (a hop that failed is forgotten)
    [ -r "$STATE/mirror.on" ] || return 0
    read -r mr_back mr_t < "$STATE/mirror.on" 2>/dev/null; rm -f "$STATE/mirror.on"
    is_uint "$mr_t" && [ $(( $(date +%s) - mr_t )) -le 120 ] || return 0
    case "$mr_back" in ""|*[!a-z0-9_-]*) mr_back="" ;; esac
    [ "$mr_back" = "$PROFILE" ] && mr_back=""
    SCREEN_ON=1; MIRROR_BACK="$mr_back"
    log "screen mirror on (handed over${MIRROR_BACK:+ from '$MIRROR_BACK'; the two-finger hold goes back})"
}
# The marker goes down the moment a hop is decided, not only in the EXIT trap: the trap removes the pid file first, and an auto
# watcher looking in that gap saw no dashboard and no hop and started the cable profile itself (seen on the device, 2026-12-01).
handoff_mark() { date +%s > "$STATE/handoff"; }
handoff_spawn() {  # last thing in the EXIT trap: start the next loop (this one's pid file is already gone)
    [ -n "$HANDOFF_TO" ] || return 0
    date +%s > "$STATE/handoff"
    INKDOCK_HANDOFF=1 setsid sh "$BASE/inkdock.sh" loop "$HANDOFF_TO" </dev/null >/dev/null 2>&1 &
}
handoff_fresh() {  # 0 while a hop is under way (the auto watcher then starts nothing); a stale marker is removed
    [ -r "$STATE/handoff" ] || return 1
    read -r hf_t < "$STATE/handoff" 2>/dev/null
    if is_uint "$hf_t" && [ $(( $(date +%s) - hf_t )) -lt 60 ]; then return 0; fi
    rm -f "$STATE/handoff"; return 1
}
screen_leave() {
    if [ -n "$MIRROR_BACK" ]; then   # this mirror was a hop from the Mac: go back there
        HANDOFF_TO="$MIRROR_BACK"; HOP_NOW=1; HOP_KIND=back; SCREEN_ON=0; handoff_mark
        log "screen mirror off: back to '$MIRROR_BACK'"; return 0
    fi
    SCREEN_ON=0
    [ "$TAP_FLASH" = yes ] && force_full=1
    VIEW_PREVIEW=1; NAV_FETCH=1; TAP_FROM=""   # the Kindle's own copy of the carousel view goes up at once
    nth_mode_v "$idx"; log "screen mirror off (tap raw x=${TX:-?} y=${TY:-?} $orient) -> $NTH"
}

reconnect_link() {  # Menu > Reconnect PC on a live profile: bring the link back now instead of waiting for the next retry
    WATCH_OFF_UNTIL=0
    if [ "$fail_n" -eq 0 ]; then log "menu: reconnect: the PC is answering; fetching a fresh picture"; return 0; fi
    case "$LINK" in
        usb)     log "menu: reconnect: restarting the USB network"; usb_net_off; usb_net_on ;;
        tailnet) log "menu: reconnect: restarting Tailscale"; air_need_wifi; ts_stop; ts_next=0 ;;
        *)       log "menu: reconnect: trying again now" ;;
    esac
    fail_n=0
}

nav_tap() {  # step to the previous/next view per $SIDE (what an ordinary tap does); $1=stepon: no further step-on after this one
    if [ "$SCREEN_ON" = 1 ]; then screen_leave; return 0; fi   # in the mirror, a tap on either edge goes back to the dashboard
    nth_mode_v "$idx"; mode="$NTH"
    # The carousel moves through the LIST, so the auto slot is stepped out of like any other (previous = the entry before it).
    # (Stepping from the view auto happens to show made "previous" bounce between auto, weather, clock and performance forever.)
    if [ "$mode" != auto ] && [ "$SERVER_CALENDAR_AVAILABLE" = 0 ]; then   # a calendar view the host cannot show was replaced by another
        shown_idx="$(mode_index "${shown_mode:-weather}" 2>/dev/null)"
        is_uint "$shown_idx" && idx="$shown_idx"
    fi
    if [ "$SIDE" = prev ]; then
        next_idx="$(next_mode_index prev "$idx" 0 2>/dev/null)"
    else
        next_idx="$(next_mode_index next "$idx" 0 2>/dev/null)"
    fi
    is_uint "$next_idx" && idx="$next_idx"
    echo "$idx" > "$STATE/$PROFILE.mode"
    [ "$TAP_FLASH" = yes ] && force_full=1
    VIEW_PREVIEW=1; NAV_FETCH=1   # show the Kindle's own copy of the new view at once; the fetch that follows is someone waiting
    # If the new slot turns out to show the very view we just left (auto resolving to it, or auto's neighbour being it), the next
    # fetch steps on once more instead of repeating the picture (see run_loop).
    TAP_FROM=""
    if [ "$1" != stepon ]; then TAP_FROM="${shown_mode:-}"; TAP_SIDE="$SIDE"; fi
    nt_now="$(date +%s)"
    auto_pause_start "$nt_now"
    [ "$AUTO_CYCLE_SECONDS" -gt 0 ] && cycle_at=$(( nt_now + AUTO_CYCLE_SECONDS ))
    nth_mode_v "$idx"; log "tap $SIDE (raw x=${TX:-?} y=${TY:-?} $orient) -> $NTH"
}

GESTURE=none; TAP_CS=""; GQ=""
MOVE_MIN=40      # raw panel px a finger must travel (in the mirror) before it is a drag, not a tap or a hold
PINCH_MIN=12     # % the fingers' distance must change before two fingers are a pinch, not the two-finger hold
IN_MENU=0
g_moved() {  # 0 if, in the mirror, the fingers moved enough to be a drag or a pinch (and so never a hold)
    # (never in the Control Center: there a finger that drifted a little is still a tap on a button)
    [ "$SCREEN_ON" = 1 ] && [ "$IN_MENU" != 1 ] || return 1
    if [ "$g_fm" -ge 2 ]; then
        [ "$g_d0" -gt 0 ] || return 1
        gm_c=$(( (g_d1 - g_d0) * 100 )); [ "$gm_c" -lt 0 ] && gm_c=$(( -gm_c ))
        [ "$gm_c" -gt $(( PINCH_MIN * g_d0 )) ]; return
    fi
    [ -n "$TX" ] && [ -n "$TY" ] && [ -n "$LX" ] && [ -n "$LY" ] || return 1
    gm_x=$(( LX - TX )); gm_y=$(( LY - TY ))
    [ $(( gm_x * gm_x + gm_y * gm_y )) -gt $(( MOVE_MIN * MOVE_MIN )) ]
}
wait_gesture() {  # $1 seconds -> GESTURE = none|tap|swipe|rotate|mirror|exit|pinch|pan;  TX/TY = where the finger landed, LX/LY = where it was last
    # (pinch / pan only in the screen mirror; GQ then holds the host's query value: p<ratio %>_<x>_<y> or m<dx>_<dy>, per-mille)
    GESTURE=none; TX=""; TY=""; LX=""; LY=""; TAP_CS=""; g_act=..........; g_fm=0; g_two=0; GQ=""
    g_x0=-; g_y0=-; g_x1=-; g_y1=-; g_d0=0; g_d1=0; g_mx=0; g_my=0; g_mov=0
    if [ ! -e "$TOUCH" ]; then sleep "$1"; return 0; fi
    grab_check
    [ "$TOUCH_HELD" = 1 ] || exec 3< "$TOUCH"
    g_now="$(date +%s)"; g_deadline=$(( g_now + $1 ))
    g_l=0; g_up=0; g_px=-; g_py=-; g_lsec=0; g_usec=0
    while [ "$g_l" != 1 ]; do   # wait for a finger
        g_left=$(( g_deadline - $(date +%s) ))
        [ "$g_left" -gt 0 ] || { touch_done; return 0; }
        touch_batch "$g_left" || continue
        touch_scan || continue
    done
    cs_now; TAP_CS="$CS"
    g_now="$(date +%s)"
    # When the touch really began: the landing event's own time (it may have queued during a fetch), else now. 1704067200 = 2024-01-01:
    # an event time before that (or in the future) means a clock we cannot compare with, so "now" is used.
    g_land="$g_now"
    [ "$g_lsec" -ge 1704067200 ] && [ "$g_lsec" -le "$g_now" ] && g_land="$g_lsec"
    while [ "$g_up" != 1 ]; do   # until the lift; a resting finger sends nothing, so each empty second is counted towards a hold
        g_el=$(( $(date +%s) - g_land ))
        if g_moved; then   # a drag or a pinch in the mirror: no hold gestures; a finger left down this long is ended here
            g_mov=1; [ "$g_el" -ge 20 ] && break
        else
            [ "$g_el" -ge "$EXIT_HOLD" ] && break
            if [ "$g_fm" -ge 2 ] && [ "$g_el" -ge "$MIRROR_HOLD" ]; then g_two=1; break; fi   # fires while still held: no need to guess when to lift
        fi
        touch_batch 1 || continue
        touch_scan
    done
    g_moved && g_mov=1   # (a quick flick lands, moves and lifts within one read)
    [ "$g_up" = 1 ] || timeout 1 dd bs=4096 count=1 <&3 >/dev/null 2>&1   # an exit or two-finger hold: swallow what is still coming
    touch_done
    if [ "$g_two" = 1 ]; then GESTURE=mirror; return 0; fi   # (the lift that follows has no landing: the next look ignores it)
    g_now="$(date +%s)"
    if [ "$g_up" = 1 ] && [ "$g_usec" -ge 1704067200 ] && [ "$g_usec" -le "$g_now" ] && [ $(( g_now - g_usec )) -gt "$TAP_MAX_AGE" ]; then
        log "touch ignored: it ended $(( g_now - g_usec )) s ago (made while the screen was busy)"
        GESTURE=none; TAP_CS=""; return 0
    fi
    g_held=$(( g_now - g_land ))
    [ "$g_up" = 1 ] && [ "$g_usec" -ge "$g_land" ] && [ "$g_usec" -le "$g_now" ] && g_held=$(( g_usec - g_land ))   # a queued touch: its own length
    if [ "$g_mov" = 1 ] && [ "$g_fm" -ge 2 ]; then   # pinch: the distance ratio, around the fingers' starting midpoint
        GESTURE=pinch; g_r=$(( g_d1 * 100 / g_d0 )); [ "$g_r" -gt 999 ] && g_r=999; [ "$g_r" -lt 10 ] && g_r=10
        view_xy "$g_mx" "$g_my"; GQ="p${g_r}_${VX}_${VY}"
    elif [ "$g_mov" = 1 ] && view_xy "$TX" "$TY"; then   # one finger moved: the menu swipe (top-centre, downwards) or a drag
        g_sx="$VX"; g_sy="$VY"; view_xy "$LX" "$LY"
        g_dx=$(( VX - g_sx )); g_dy=$(( VY - g_sy )); g_ady=$g_dy; [ "$g_ady" -lt 0 ] && g_ady=$(( -g_ady )); g_adx=$g_dx; [ "$g_adx" -lt 0 ] && g_adx=$(( -g_adx ))
        if [ "$g_ady" -ge "$SWIPE_MIN" ] && [ "$g_ady" -ge $(( g_adx * 2 )) ] && [ "$g_sx" -ge 350 ] && [ "$g_sx" -le 650 ] && [ "$g_sy" -le 180 ] && [ "$g_dy" -gt 0 ]; then
            GESTURE=swipe
        else GESTURE=pan; GQ="m${g_dx}_${g_dy}"; fi
    elif [ "$g_held" -ge "$EXIT_HOLD" ]; then GESTURE=exit
    elif [ "$g_fm" -ge 2 ] && [ "$g_held" -ge "$MIRROR_HOLD" ]; then GESTURE=mirror   # (lifted within the same read)
    elif [ "$g_held" -ge "$ROTATE_HOLD" ]; then GESTURE=rotate
    else
        GESTURE=tap   # short touch: a tap, or a swipe if the finger travelled far sideways
        if [ -n "$TX" ] && [ -n "$TY" ] && view_xy "$TX" "$TY"; then
            g_sx="$VX"; g_sy="$VY"
            view_xy "${LX:-$TX}" "${LY:-$TY}"
            g_dx=$(( VX - g_sx )); [ "$g_dx" -lt 0 ] && g_dx=$(( -g_dx ))
            g_dy=$(( VY - g_sy )); [ "$g_dy" -lt 0 ] && g_dy=$(( -g_dy ))
            if [ "$g_dy" -ge "$SWIPE_MIN" ] && [ "$g_dy" -ge $(( g_dx * 2 )) ] \
               && [ "$g_sx" -ge 350 ] && [ "$g_sx" -le 650 ] && [ "$g_sy" -le 180 ] && [ "$VY" -gt "$g_sy" ]; then GESTURE=swipe
            elif [ "$g_dx" -ge "$SWIPE_MIN" ] || [ "$g_dy" -ge "$SWIPE_MIN" ]; then GESTURE=none   # other long drags are ignored
            fi
        fi
    fi
}

# ---- Control Center (opened by a top-center down swipe) --------------------------
# The Kindle cannot draw text, so every menu screen is pre-rendered on the PC (inkdock/menu.py) and shipped in /inkdock/menu;
# menu.layout lists each button's rectangle so taps can be matched to it.
FILES_REQ=0; SYNC_REQ=0; MENU_RESULT=close; MENU_ROTATED=0

menu_paint() {
    paint_wait
    m_step="$(fl_idx "$(fl_now)")"
    m_img="$BASE/menu/$orient$FSFX.b$m_step.a$(air_get).png"
    [ -f "$m_img" ] || { log "menu: missing $m_img (copy the menu folder to /inkdock)"; return 1; }
    "$EIPS" -g "$m_img" >/dev/null 2>&1
}

menu_hit() {  # name of the button under the tap
    [ -n "$TX" ] && [ -n "$TY" ] && view_xy "$TX" "$TY" || return 0
    awk -v o="$orient" -v x="$VX" -v y="$VY" '$1==o && x>=$3 && y>=$4 && x<=$5 && y<=$6 {print $2; exit}' "$BASE/menu.layout" 2>/dev/null
}

reload_now() {  # the menu's Refresh: pick up whatever was copied to the Kindle since the dashboard started
    log "menu: refresh requested"
    sync_from_src
    rm -f "$CACHE"/offline-*.png
    if [ "$SRC" != "$BASE" ] && [ -f "$SRC/inkdock.sh" ] && ! same_file "$SRC/inkdock.sh" "$BASE/inkdock.sh" && sh -n "$SRC/inkdock.sh" 2>/dev/null; then
        if install_client_file "$SRC/inkdock.sh"; then   # (a failed copy must not leave a half-written script behind)
            log "menu: a newer inkdock.sh was found; restarting the dashboard with it"
            grab_stop   # exec skips the EXIT trap: the new script grabs the touchscreen itself
            INKDOCK_RESTART=1 exec sh "$BASE/inkdock.sh" loop "$PROFILE"
        fi
    fi
    load_config
}

menu_loop() {  # sets MENU_RESULT = close | refresh | files | exit | reconnect
    MENU_RESULT=close; MENU_ROTATED=0
    IN_MENU=1; menu_run; IN_MENU=0
}
menu_run() {
    menu_paint || return 0
    m_deadline=$(( $(date +%s) + MENU_IDLE ))
    while :; do
        m_left=$(( m_deadline - $(date +%s) ))
        [ "$m_left" -gt 0 ] || { log "menu: idle, closing"; break; }
        [ "$m_left" -gt 10 ] && m_left=10
        wait_gesture "$m_left"
        case "$GESTURE" in
            tap)
                m_deadline=$(( $(date +%s) + MENU_IDLE ))
                m_hit="$(menu_hit)"
                log "menu: tap raw x=${TX:-?} y=${TY:-?} ($orient) -> ${m_hit:-nothing}"
                case "$m_hit" in
                    bright_minus) fl_step -1; menu_paint ;;
                    bright_plus)  fl_step 1; menu_paint ;;
                    airplane)     air_toggle; menu_paint ;;
                    rotate)       if [ "$orient" = landscape ]; then orient=portrait; else orient=landscape; fi
                                  echo "$orient" > "$STATE/$PROFILE.orient"; MENU_ROTATED=1; menu_paint ;;
                    flip)         if [ "$FLIP" = 1 ]; then set_flip 0; else set_flip 1; fi
                                  log "menu: flip 180 -> $FLIP"; MENU_ROTATED=1; menu_paint ;;
                    refresh)      MENU_RESULT=refresh; break ;;
                    files)        MENU_RESULT=files; break ;;
                    exit)         MENU_RESULT=exit; break ;;
                    reconnect)    MENU_RESULT=reconnect; break ;;
                    close)        break ;;
                esac ;;
            swipe) break ;;                       # swiping down from the top-center again closes it
            exit)  MENU_RESULT=exit; break ;;     # the long hold still exits
        esac
    done
}

suspend_until() {  # $1 epoch
    [ "$SUSPEND" = yes ] && [ -w "$RTC" ] && [ -w /sys/power/state ] || return 1
    t="$(date +%s)"; [ "$1" -gt $((t + 8)) ] || return 1
    echo 0 > "$RTC" 2>/dev/null; echo "$1" > "$RTC" 2>/dev/null || return 1
    log "suspend for $(( $1 - t ))s"; sync
    echo mem > /sys/power/state 2>/dev/null || return 1
    log "resumed"; return 0
}

# One line per tap (TAP_TIMING): seconds after the finger landed (as soon as the script saw it) at which the tap was recognised (the
# lift), the Kindle's own copy was painted, the host's answer arrived, and the final picture was painted. On the device this is the
# number to watch; nothing here can measure the e-ink waveform itself, which keeps running for a moment after eips returns.
TAP_T0=""; TAP_REC_CS=""; TAP_PRE_CS=""; TAP_FETCH_CS=""
# Settle flash: taps without a flash (TAP_FLASH=no) leave a faint haze. Each tap (re)arms one full flash TAP_CLEAN_SECONDS later, so a run
# of taps stays quick and the screen is cleaned once, right after the last one. The regular FULL_REFRESH_SECONDS rule is unchanged.
TAP_CLEAN_AT=0
tap_clean_arm() { [ "$TAP_FLASH" != yes ] && [ "$TAP_CLEAN_SECONDS" -gt 0 ] && TAP_CLEAN_AT=$(( $(date +%s) + TAP_CLEAN_SECONDS )); return 0; }
tap_clean_due() {  # $1 = now. Flashes the current picture when the settle time has come and something was painted without a flash since
    # 0 = flashed; 2 = the screen shows region pieces (current.png is older): the caller fetches the whole picture with a flash instead
    [ "$TAP_CLEAN_AT" -gt 0 ] && [ "$1" -ge "$TAP_CLEAN_AT" ] || return 1
    TAP_CLEAN_AT=0
    [ "$partials_since_full" -gt 0 ] || return 1
    if [ "$CUR_STALE" = 1 ]; then force_full=1; log "settle flash: fetching the whole picture first"; return 2; fi
    paint full; last_full="$1"; partials_since_full=0
    log "settle flash: the screen was cleaned ${TAP_CLEAN_SECONDS} s after the last tap"
    return 0
}
tap_timing() {
    [ -n "$TAP_T0" ] || return 0
    tt_0="$TAP_T0"; TAP_T0=""
    [ "$TAP_TIMING" = yes ] && is_uint "$tt_0" || return 0
    cs_now; is_uint "$CS" || return 0
    tt_l="tap timing ($shown_mode):"
    is_uint "$TAP_REC_CS" && tt_l="$tt_l recognised $(cs_fmt $(( TAP_REC_CS - tt_0 )))s,"
    if is_uint "$TAP_PRE_CS"; then tt_l="$tt_l own copy painted $(cs_fmt $(( TAP_PRE_CS - tt_0 )))s,"; else tt_l="$tt_l no own copy,"; fi
    is_uint "$TAP_FETCH_CS" && tt_l="$tt_l answer $(cs_fmt $(( TAP_FETCH_CS - tt_0 )))s,"
    log "$tt_l painted $(cs_fmt $(( CS - tt_0 )))s after the finger landed"
}

# ---- main loop ---------------------------------------------------------------
failure_wait() {  # seconds to wait after a failed cycle (fail_n in a row)
    fw=$(( 10 * fail_n )); [ "$fw" -gt 120 ] && fw=120
    if [ "$LINK" = usb ]; then fw=$(( 3 + fail_n )); [ "$fw" -gt 12 ] && fw=12; fi   # the cable is local: retry quickly ...
    [ "$LINK" = usb ] && [ "$lost_shown" -eq 1 ] && fw=30   # ... until the no-signal screen is up: then every 30 s is plenty (fewer forks, fewer log writes)
    echo "$fw"
}
refresh_for() {  # seconds until the next fetch for the mode just fetched
    r="$REFRESH_SECONDS"
    [ -n "$SERVER_REFRESH" ] && r="$SERVER_REFRESH"
    [ "$REFRESH_OVERRIDE" -gt 0 ] && r="$REFRESH_OVERRIDE"
    if [ -n "$LOCAL_DIR" ] && [ "$DOCKED_REFRESH" -gt 0 ] && [ "$DOCKED_REFRESH" -lt "$r" ]; then
        is_docked && r="$DOCKED_REFRESH"   # reading a local file is free; look sooner while on the cable
    fi
    # A wireless dashboard is normally conservative because every poll is a TLS handshake through Tailscale.
    # Docked is different: while on a charger, a 10 s cap makes ordinary changes feel livelier; a short host-side
    # interactive marker (after Show on Kindle) gets 5 s.  Undocked and every non-tailnet profile keep their old cadence.
    rf_min="$MIN_REFRESH"; rf_cap=0
    if [ "$LINK" = tailnet ] && [ -z "$LOCAL_DIR" ]; then
        is_docked && {
            if [ "$CHARGING_REFRESH" -gt 0 ]; then
                [ "$CHARGING_REFRESH" -lt "$rf_min" ] && rf_min="$CHARGING_REFRESH"
                rf_cap="$CHARGING_REFRESH"
            fi
            if [ "$SERVER_INTERACTIVE" = 1 ]; then
                [ "$INTERACTIVE_REFRESH" -lt "$rf_min" ] && rf_min="$INTERACTIVE_REFRESH"
                [ "$rf_cap" -eq 0 ] || [ "$INTERACTIVE_REFRESH" -lt "$rf_cap" ] && rf_cap="$INTERACTIVE_REFRESH"
            fi
        }
    fi
    # Recheck calendar availability within a minute so new snapshots/configuration restore skipped views promptly.
    [ "$r" -lt "$rf_min" ] && r="$rf_min"
    [ "$r" -gt "$MAX_REFRESH" ] && r="$MAX_REFRESH"
    [ "$rf_cap" -gt 0 ] && [ "$r" -gt "$rf_cap" ] && r="$rf_cap"
    if [ "$SERVER_CALENDAR_AVAILABLE" = 0 ] && [ "$r" -gt 60 ]; then r=60; fi
    echo "$r"
}

run_loop() {
    trap 'exit 0' INT TERM
    trap 'paint_wait; watch_stop; grab_stop; ts_stop; air_restore; release_screen; persist_state; if [ "$FILES_REQ" = 1 ]; then usb_drive_mode; elif [ -z "$HANDOFF_TO" ]; then usb_net_off; fi; purge_crash_reports; rm -f "$STATE/$PROFILE.pid"; handoff_spawn' EXIT
    n_modes="$(mode_count)"
    idx="$(cat "$STATE/$PROFILE.mode" 2>/dev/null)"; is_uint "$idx" && [ "$idx" -ge 1 ] && [ "$idx" -le "$n_modes" ] || idx=1
    orient="$(cat "$STATE/$PROFILE.orient" 2>/dev/null)"; case "$orient" in landscape|portrait) ;; *) orient="$ORIENTATION" ;; esac
    load_flip
    air_recover
    grab_start   # first: on a hop the screen is still frozen behind the hop picture, and taps must not reach the stock UI meanwhile
    [ "$LINK" = usb ] && usb_net_on
    air_need_wifi
    wait_wifi 30
    take_screen
    # Airplane mode only once the screen is ours: switched while the stock UI was awake, it put up a Wi-Fi prompt that the freeze then
    # caught on screen (a clear box over a dotted dim layer that even a full flash did not clear). Taking the screen hides pop-ups first.
    air_default
    touch_hold   # one descriptor for the whole dashboard: touches made during a fetch or paint are queued, not lost
    regions_probe
    # the first picture gets a deep clean (whatever the stock UI left on the panel goes), as does menu > Refresh across a restart
    DEEP_REQ=1; rm -f "$STATE/deep.req"
    [ -n "$INKDOCK_HANDOFF" ] && DEEP_REQ=0   # a hop: the panel was cleaned by the loop before; one ordinary flash is enough
    start_ts="$(date +%s)"; last_deep="$start_ts"; last_full=0; force_full=1; fail_n=0; undocked_since=0; partials_since_full=0
    fail_since=0; lost_shown=0; last_ok="$start_ts"; clock_tries=0; link_check_at=$(( start_ts + LINK_CHECK_SECONDS )); link_state=""; link_beats=0
    cycle_at=0; [ "$AUTO_CYCLE_SECONDS" -gt 0 ] && cycle_at=$(( start_ts + AUTO_CYCLE_SECONDS ))
    auto_pause_until=0; shown_mode=""
    mirror_resume
    while :; do
        [ "$HOP_NOW" = 1 ] && return 0   # the two-finger hold hands over to another profile (the EXIT trap starts it)
        nth_mode_v "$idx"; mode="$NTH"; slot="$mode"
        [ "$SCREEN_ON" = 1 ] && { mode=screen; slot=screen; }
        if [ "$VIEW_PREVIEW" = 1 ]; then
            VIEW_PREVIEW=0
            if [ "$TAP_PENDING" != 1 ] && view_preview "$slot"; then PREVIEW_TIMED=1; fi   # (TAP_PRE_CS is stamped when that paint ends)
        fi
        [ "$UI_FREEZE" = yes ] || purge_crash_reports   # a frozen (not stopped) reader files no crash reports; start-up and the EXIT trap still purge
        region_wanted "$(date +%s)"
        fl_auto "$(date +%s)"
        watch_stop
        if link_ready && wifi_up && fetch_frame "$mode" "$orient"; then
            if [ -n "$SERVER_CLIENT_UPDATE" ] && client_update "$SERVER_CLIENT_UPDATE"; then
                log "client update complete; restarting the dashboard through its normal watcher"
                return 0
            fi
            sync_clock
            apply_carousel
            if [ "$SERVER_MODE" = bus ] && [ -z "$SERVER_HOTSPOT" ] && [ "$no_zone_logged" != 1 ]; then
                no_zone_logged=1; log "bus view: the host sent no tap zone (stop taps are off until it does)"
            fi
            if [ "$TAP_PENDING" = 1 ]; then   # the fetch that carried a tap on the bus map
                TAP_PENDING=0
                if [ "$SERVER_TAP_RESULT" = miss ]; then   # no stop under the finger and none open: an ordinary tap after all
                    rm -f "$CACHE/next.png"; SIDE="$TAP_SIDE"; nav_tap; continue
                fi
            fi
            if [ -n "$TAP_FROM" ]; then   # a tap that would show the view it just left: step on once more instead
                tap_from="$TAP_FROM"; TAP_FROM=""
                if [ -n "$SERVER_MODE" ] && [ "$SERVER_MODE" = "$tap_from" ]; then
                    rm -f "$CACHE/next.png"; SIDE="$TAP_SIDE"; log "$mode shows $tap_from again: stepping on"; nav_tap stepon; continue
                fi
            fi
            if frame_calendar_unavailable "$mode"; then
                skipped_mode="$SERVER_MODE"; [ -n "$skipped_mode" ] || skipped_mode="$mode"
                if [ "$mode" = auto ]; then
                    mode=weather
                    fetch_frame "$mode" "$orient" || { fail_n=$(( fail_n + 1 )); continue; }
                    log "calendar unavailable on this host: auto selected $skipped_mode; using weather"
                else
                    next_idx="$(next_mode_index next "$idx" 2>/dev/null)"
                    if is_uint "$next_idx"; then
                        idx="$next_idx"; echo "$idx" > "$STATE/$PROFILE.mode"
                        force_full=1
                        log "calendar unavailable on this host: skipped $skipped_mode -> $(nth_mode "$idx")"
                        continue
                    fi
                    # A custom profile containing only calendar modes still gets a useful, calendar-free weather view.
                    mode=weather
                    fetch_frame "$mode" "$orient" || { fail_n=$(( fail_n + 1 )); continue; }
                    log "calendar unavailable on this host: using weather fallback"
                fi
            fi
            ok_t="$(date +%s)"   # after sync_clock, which may have moved the clock: one read for signal_back and paint_next
            fail_n=0; signal_back "$ok_t"
            [ -n "$SERVER_MODE" ] && shown_mode="$SERVER_MODE" || shown_mode="$mode"
            [ -n "$TAP_T0" ] && { cs_now; TAP_FETCH_CS="$CS"; }
            paint_next "$ok_t"
            force_full=0
            [ "$SCREEN_ON" = 1 ] || view_save "$slot"   # (a mirror picture is never worth showing again as a preview)
            tap_timing
            wait_s="$(refresh_for)"
        else
            fail_n=$(( fail_n + 1 )); TAP_PENDING=0; TAP_FROM=""
            [ "$fail_n" -eq 1 ] && log "no frame this cycle (network down or server unreachable); keeping the last one"
            lost_tick
            [ "$force_full" -eq 1 ] && [ "$lost_shown" -ne 1 ] && [ "$CUR_STALE" != 1 ] && { paint full; force_full=0; }   # show the cached frame if there is one (never over the no-signal screen)
            wait_s="$(failure_wait)"
            TAP_T0=""
        fi
        NAV_FETCH=0
        now="$(date +%s)"
        if [ "$wait_s" -ge 60 ]; then deadline=$(( (now / 60 + wait_s / 60) * 60 ))   # land on minute marks (clock mode)
        else deadline=$(( now + wait_s )); fi
        awake_until=$(( now + AWAKE_SECONDS ))
        [ "$fail_n" -eq 0 ] && watch_start "$mode" "$orient"
        while :; do
            now="$(date +%s)"
            [ "$now" -lt "$deadline" ] || break
            if [ "$MAX_HOURS" -gt 0 ] && [ $(( now - start_ts )) -ge $(( MAX_HOURS * 3600 )) ]; then
                log "MAX_HOURS reached, giving the screen back"; : > "$STATE/$PROFILE.nostart"; return 0
            fi
            if [ "$DOCK_ONLY" = yes ]; then   # unplugged for DOCK_GRACE s -> behave like a normal Kindle again
                is_docked; dk=$?
                if [ "$dk" -eq 1 ]; then
                    [ "$undocked_since" -eq 0 ] && undocked_since="$now"
                    if [ $(( now - undocked_since )) -ge "$DOCK_GRACE" ]; then log "undocked: giving the screen back"; return 0; fi
                else undocked_since=0; fi
            fi
            if [ "$LINK" = usb ] && [ "$LINK_CHECK_SECONDS" -gt 0 ] && [ "$now" -ge "$link_check_at" ]; then
                link_check_at=$(( now + LINK_CHECK_SECONDS )); link_check "$now"
            fi
            if [ "$LINK" = tailnet ] && [ "$now" -ge "$link_check_at" ]; then link_check_at=$(( now + 600 )); ts_trim_log; fi
            fl_auto "$now"
            if deep_due "$now"; then DEEP_REQ=1; force_full=1; last_deep="$now"; log "nightly deep clean"; break; fi
            tap_clean_due "$now"; case "$?" in 0) continue ;; 2) break ;; esac
            if [ "$cycle_at" -gt 0 ] && [ "$now" -ge "$cycle_at" ] && [ "$SCREEN_ON" != 1 ]; then
                next_idx="$(next_mode_index next "$idx" 2>/dev/null)"
                is_uint "$next_idx" && idx="$next_idx"
                echo "$idx" > "$STATE/$PROFILE.mode"
                cycle_at=$(( now + AUTO_CYCLE_SECONDS )); force_full=1; log "auto-cycle -> $(nth_mode "$idx")"; break
            fi
            [ "$SCREEN_ON" != 1 ] && auto_pause_resume "$now" && { force_full=1; break; }
            if [ "$SUSPEND" = yes ] && [ "$now" -ge "$awake_until" ]; then
                suspend_until "$deadline" && awake_until=$(( $(date +%s) + AWAKE_SECONDS )) || awake_until="$deadline"
                continue
            fi
            slice=$(( deadline - now )); [ "$slice" -gt 10 ] && slice=10
            [ "$LINK" = tailnet ] && [ "$slice" -gt 5 ] && slice=5   # notice an unplug quickly: Tailscale runs from the storage a computer may want
            if [ "$cycle_at" -gt 0 ]; then   # wake in time for the next automatic mode change
                cs=$(( cycle_at - now )); [ "$cs" -lt 1 ] && cs=1
                [ "$slice" -gt "$cs" ] && slice="$cs"
            fi
            if [ "$TAP_CLEAN_AT" -gt 0 ]; then   # ... and for the settle flash
                cs=$(( TAP_CLEAN_AT - now )); [ "$cs" -lt 1 ] && cs=1
                [ "$slice" -gt "$cs" ] && slice="$cs"
            fi
            [ -n "$WATCH_PID" ] && [ "$slice" -gt 1 ] && slice=1   # a change watch is open: look at it every second
            wait_gesture "$slice"
            if [ "$GESTURE" = none ] && watch_poll; then break; fi   # the host has a new picture (no log line: it can happen often)
            case "$GESTURE" in
                tap)    if bus_tap_hit; then   # a tap on the bus map goes to the host first: on a stop it picks it, on empty map it navigates
                            TAP_QS="&tx=$VX&ty=$VY"; TAP_PENDING=1
                            tap_side; TAP_SIDE="$SIDE"
                            if [ "$SCREEN_ON" != 1 ] && [ "$(nth_mode "$idx")" = auto ]; then   # stay on this view (bus stop up / calendar toggled) instead of drifting off
                                bus_idx="$(mode_index "$SERVER_MODE" 2>/dev/null)"
                                is_uint "$bus_idx" && { idx="$bus_idx"; echo "$idx" > "$STATE/$PROFILE.mode"; }
                                auto_pause_start "$(date +%s)"
                            fi
                            TAP_T0="$TAP_CS"; cs_now; TAP_REC_CS="$CS"; TAP_PRE_CS=""; TAP_FETCH_CS=""; NAV_FETCH=1; tap_clean_arm
                            log "tap on the $SERVER_MODE zone (raw x=${TX:-?} y=${TY:-?} $orient) -> $VX,$VY"; break
                        fi
                        tap_side
                        TAP_T0="$TAP_CS"; cs_now; TAP_REC_CS="$CS"; TAP_PRE_CS=""; TAP_FETCH_CS=""; tap_clean_arm
                        nav_tap; break ;;
                rotate) if [ "$orient" = landscape ]; then orient=portrait; else orient=landscape; fi
                        echo "$orient" > "$STATE/$PROFILE.orient"; force_full=1; log "rotate -> $orient"; break ;;
                pinch|pan)   # only the mirror makes these: the host zooms / moves, and the next picture shows it (no flash: quicker)
                        [ "$SCREEN_ON" = 1 ] && [ -n "$GQ" ] || continue
                        TAP_QS="&g=$GQ"; NAV_FETCH=1
                        TAP_T0="$TAP_CS"; cs_now; TAP_REC_CS="$CS"; TAP_PRE_CS=""; TAP_FETCH_CS=""
                        log "mirror: $GESTURE $GQ"; break ;;
                mirror) if [ "$SCREEN_ON" = 1 ]; then screen_leave
                        elif [ -n "$LOCAL_DIR" ] || { [ "$SERVER_HOST" = mac ] && [ "$LINK" != tailnet ]; }; then mirror_hop || continue   # the Mac cannot see the PC's screen
                        # (on Tailscale the fetch itself goes looking for the PC while the mirror is on)
                        else SCREEN_ON=1; force_full=1; TAP_FROM=""; log "two-finger hold -> screen mirror on"; fi
                        break ;;
                exit)   log "exit gesture"; : > "$STATE/$PROFILE.nostart"; return 0 ;;   # off until unplugged and re-docked
                swipe)  log "swipe down -> Control Center"
                        menu_loop
                        case "$MENU_RESULT" in
                            exit)    log "menu: exit"; : > "$STATE/$PROFILE.nostart"; return 0 ;;
                            reconnect) if [ -n "$LOCAL_DIR" ]; then   # pushed pictures: let the auto watcher look for the PC again
                                         log "menu: reconnect -> leaving the pushed pictures to look for the PC"
                                         echo "$PROFILE" > "$STATE/reconnect.req"; return 0
                                     fi
                                     reconnect_link; force_full=1; break ;;
                            files)   log "menu: USB drive requested"
                                     : > "$SRC/keep" 2>/dev/null   # tells the computer not to eject the drive this time
                                     FILES_REQ=1; return 0 ;;      # the EXIT trap hands the screen back, then the Kindle becomes a drive
                            refresh) if [ -n "$LOCAL_DIR" ] && [ "$RESYNC_ON_REFRESH" -eq 1 ]; then
                                         # Frames only travel while the Kindle is a USB drive, so Refresh = become a drive for a
                                         # moment: the computer's watcher pushes fresh frames, leaves its note and ejects, and the
                                         # auto watcher then restarts this profile. No `keep` file: the computer must eject.
                                         log "menu: refresh -> asking the computer for fresh frames (USB drive round trip)"
                                         rm -f "$SRC/keep" 2>/dev/null
                                         FILES_REQ=1; SYNC_REQ=1; return 0
                                     fi
                                     : > "$STATE/deep.req"   # (kept if reload_now restarts the script: run_loop starts with a deep clean anyway)
                                     reload_now; rm -f "$STATE/deep.req"; DEEP_REQ=1; force_full=1; break ;;
                            *)       if [ "$MENU_ROTATED" -eq 1 ] || [ "$CUR_STALE" = 1 ]; then force_full=1; break; fi
                                     paint full ;;
                        esac ;;
            esac
        done
    done
}

running_pid() {
    p="$(cat "$STATE/$PROFILE.pid" 2>/dev/null)"
    [ -n "$p" ] && kill -0 "$p" 2>/dev/null && printf '%s' "$p"
}

watch_pid() {
    p="$(cat "$STATE/$PROFILE.watch" 2>/dev/null)"
    [ -n "$p" ] && kill -0 "$p" 2>/dev/null && printf '%s' "$p"
}

spawn_loop() { setsid sh "$BASE/inkdock.sh" loop "$PROFILE" </dev/null >/dev/null 2>&1 & }

watch_loop() {  # started by `start`; sleeps between checks, so it costs ~nothing while idle
    trap 'rm -f "$STATE/$PROFILE.watch"; exit 0' INT TERM
    echo "$$" > "$STATE/$PROFILE.watch"
    while :; do
        is_docked; dk=$?
        if [ "$dk" -eq 0 ]; then
            if ! running_pid >/dev/null && [ ! -f "$STATE/$PROFILE.nostart" ]; then
                if [ "$LINK" != usb ] || usb_net_on; then sync_from_src; log "dock detected: starting the dashboard"; spawn_loop; fi
            fi
        elif [ "$dk" -eq 1 ]; then rm -f "$STATE/$PROFILE.nostart"; fi
        sleep "${INKDOCK_WATCH_SECONDS:-20}"
    done
}

# ---- auto: pick the dashboard from which computer the cable goes to -----------------------------
# One watcher for everything. When the Kindle is docked and not acting as a USB drive, it starts either the PC
# profile or the Mac profile:
#   1. a computer that handled the drive leaves a note (inkdock/host: "pc <epoch>" or "mac <epoch>") and ejects it;
#   2. no fresh note: switch USB to network mode and wait (AUTO_PC_WAIT s) for the PC to answer. If it does not, NOTHING is
#      started: the Kindle stays a normal Kindle and tries again (AUTO_MAX_TRIES times, AUTO_RETRY_SECONDS apart, until it
#      is unplugged). The offline Mac profile starts ONLY when the Mac itself left a fresh note: guessing "it must be the
#      Mac" put old static frames on the screen whenever Windows was slow to bring the cable's network up.
# It never touches the USB mode while a computer has the Kindle mounted as a drive.
AUTO_PC=wired; AUTO_MAC=away; AUTO_PC_IP=192.168.15.200; AUTO_HOST_MAX_AGE=300
AUTO_PC_WAIT=45; AUTO_RETRY_SECONDS=20; AUTO_MAX_TRIES=6
AUTO_WIFI=""     # profile to start on a charger with no computer on the cable (the Tailscale profile); empty = none
AUTO_SETTLE=12   # after docking, with no note yet: wait this long before switching USB to network (a computer may still be mounting the drive)

load_auto_config() {
    cf="$BASE/auto.conf"
    [ -r "$cf" ] || die "missing $cf (build it with: python -m inkdock bundle auto)"
    while IFS='=' read -r k v; do
        case "$k" in ''|'#'*) continue ;; esac
        v="${v%%#*}"
        v="$(printf '%s' "$v" | tr -d '\r' | sed 's/^[[:space:]"'"'"']*//; s/[[:space:]"'"'"']*$//')"
        case "$k" in
            AUTO_PC) AUTO_PC="$v" ;;
            AUTO_MAC) AUTO_MAC="$v" ;;
            AUTO_PC_IP) AUTO_PC_IP="$v" ;;
            AUTO_HOST_MAX_AGE) AUTO_HOST_MAX_AGE="$v" ;;
            AUTO_PC_WAIT) AUTO_PC_WAIT="$v" ;;
            AUTO_RETRY_SECONDS) AUTO_RETRY_SECONDS="$v" ;;
            AUTO_MAX_TRIES) AUTO_MAX_TRIES="$v" ;;
            AUTO_SETTLE) AUTO_SETTLE="$v" ;;
            AUTO_WIFI) AUTO_WIFI="$v" ;;
            *) log "auto.conf: ignoring unknown key '$k'" ;;
        esac
    done < "$cf"
    for n in AUTO_PC AUTO_MAC; do
        eval "val=\$$n"
        case "$val" in ''|*[!a-z0-9_-]*) die "auto.conf: $n must be a profile name (got '$val')" ;; esac
    done
    case "$AUTO_WIFI" in *[!a-z0-9_-]*) die "auto.conf: AUTO_WIFI must be a profile name (got '$AUTO_WIFI')" ;; esac
    case "$AUTO_PC_IP" in ''|*[!0-9.]*) die "auto.conf: AUTO_PC_IP must be an IPv4 address" ;; esac
    is_uint "$AUTO_HOST_MAX_AGE" || die "auto.conf: AUTO_HOST_MAX_AGE must be a whole number"
    for n in AUTO_PC_WAIT AUTO_RETRY_SECONDS AUTO_MAX_TRIES AUTO_SETTLE; do
        eval "val=\$$n"
        is_uint "$val" || die "auto.conf: $n must be a whole number"
    done
}

auto_host() {  # prints pc|mac if a computer left a fresh note on the drive, else nothing
    [ -r "$SRC/host" ] || return 0
    read -r h_name h_time _ < "$SRC/host" 2>/dev/null
    case "$h_name" in pc|mac) ;; *) return 0 ;; esac
    is_uint "$h_time" || return 0
    h_age=$(( $(date +%s) - h_time ))
    if [ "$h_age" -ge -120 ] && [ "$h_age" -le "$AUTO_HOST_MAX_AGE" ]; then printf '%s' "$h_name"; fi
    return 0
}

auto_note_ignored() {  # a note that exists but was not accepted: say why (a far-off clock on either side looks exactly like this)
    [ -r "$SRC/host" ] || return 0
    read -r n_name n_time _ < "$SRC/host" 2>/dev/null
    case "$n_name" in pc|mac) ;; *) n_name="unknown" ;; esac
    if is_uint "$n_time"; then log "auto: ignoring the $n_name note on the drive: $(( $(date +%s) - n_time )) s old (accepted: up to ${AUTO_HOST_MAX_AGE} s, or at most 120 s in the future)"
    else log "auto: ignoring an unreadable note on the drive"; fi
}

loop_alive() { lp="$(cat "$STATE/$1.pid" 2>/dev/null)"; [ -n "$lp" ] && kill -0 "$lp" 2>/dev/null; }

AUTO_TARGET=""; AUTO_CHARGER=0
USB_CARRIER="${INKDOCK_USB_CARRIER:-/sys/class/net/usb0/carrier}"
auto_pick() {  # sets AUTO_TARGET (a profile name); 1 if the USB mode cannot be changed right now
    AUTO_TARGET=""; AUTO_CHARGER=0
    case "$(auto_host)" in
        pc)  AUTO_TARGET="$AUTO_PC";  rm -f "$SRC/host" 2>/dev/null; log "auto: the PC left its note"; return 0 ;;
        mac) AUTO_TARGET="$AUTO_MAC"; rm -f "$SRC/host" 2>/dev/null; log "auto: the Mac left its note"; return 0 ;;
    esac
    auto_note_ignored
    usb_net_on || return 1
    a_i=0
    while [ "$a_i" -lt "$AUTO_PC_WAIT" ]; do
        if ping -c 1 -W 1 "$AUTO_PC_IP" >/dev/null 2>&1; then AUTO_TARGET="$AUTO_PC"; log "auto: the PC answers on the cable"; return 0; fi
        sleep 1; a_i=$((a_i + 1))
    done
    # No carrier on the USB network = nothing enumerated the Kindle as a USB device: it is on a charger, not a computer.
    [ "$(cat "$USB_CARRIER" 2>/dev/null)" = 0 ] && AUTO_CHARGER=1
    usb_net_off
    log "auto: nothing answered within ${AUTO_PC_WAIT}s and no computer left a note; not guessing (no stale screen)"
    return 0   # AUTO_TARGET stays empty: nothing starts
}

AUTO_RECONNECT_WAIT=15
auto_reconnect() {  # Menu > Reconnect PC on the pushed-pictures profile: the PC on the cable, else over Tailscale, else back where it was
    rc_prev="$(cat "$STATE/reconnect.req" 2>/dev/null)"; rm -f "$STATE/reconnect.req"
    case "$rc_prev" in ""|*[!a-z0-9_-]*) rc_prev="$AUTO_MAC" ;; esac
    log "auto: reconnect requested: looking for the PC"
    rm -f "$SRC/host" 2>/dev/null   # an old note must not decide again: ask the cable
    rc_wait="$AUTO_PC_WAIT"; [ "$AUTO_PC_WAIT" -gt "$AUTO_RECONNECT_WAIT" ] && AUTO_PC_WAIT="$AUTO_RECONNECT_WAIT"; auto_pick; AUTO_PC_WAIT="$rc_wait"
    if [ "$AUTO_TARGET" = "$AUTO_PC" ]; then rc_to="$AUTO_PC"
    elif [ -n "$AUTO_WIFI" ] && [ -r "$BASE/$AUTO_WIFI.conf" ]; then rc_to="$AUTO_WIFI"; log "auto: no PC on the cable; trying it over Tailscale ('$AUTO_WIFI')"
    else rc_to="$rc_prev"; log "auto: no PC found; back to '$rc_prev'"; fi
    sync_from_src
    refresh_client_from_src || :
    log "auto: starting '$rc_to'"
    setsid sh "$BASE/inkdock.sh" loop "$rc_to" </dev/null >/dev/null 2>&1 &
}

auto_watch_pid() { p="$(cat "$STATE/auto.watch" 2>/dev/null)"; [ -n "$p" ] && kill -0 "$p" 2>/dev/null && printf '%s' "$p"; }

auto_watch_loop() {  # costs ~nothing while idle: a few shell commands every few seconds
    trap 'rm -f "$STATE/auto.watch"; exit 0' INT TERM
    echo "$$" > "$STATE/auto.watch"
    load_auto_config
    log "auto watcher running (computer -> $AUTO_PC, Mac -> $AUTO_MAC)"
    auto_tries=0; auto_next=0; auto_docked_at=0; auto_charger=0; auto_wifi_next=0; auto_n=0
    while :; do
        # listing the FAT documents folder is not free: every 10th look is plenty (a frozen, not stopped, reader files no crash reports)
        [ $(( auto_n % 10 )) -eq 0 ] && purge_crash_reports
        auto_n=$(( auto_n + 1 ))
        # a dashboard that died without cleaning up would leave the stock UI frozen (and Tailscale running): clean up after it
        if [ -f "$STATE/ts.pid" ] && ! loop_alive "$AUTO_WIFI"; then ts_stop; fi
        if ! loop_alive "$AUTO_PC" && ! loop_alive "$AUTO_MAC" && ! loop_alive "$AUTO_WIFI" && ! handoff_fresh; then grab_orphan; air_recover; fi
        if [ -f "$STATE/ui.frozen" ] && ! loop_alive "$AUTO_PC" && ! loop_alive "$AUTO_MAC" && ! loop_alive "$AUTO_WIFI"; then
            # (a refresh leaves the UI frozen on purpose while the computer syncs; give the new dashboard 90 s to start)
            is_docked; ou=$?
            [ -f "$STATE/ui.orphan" ] || date +%s > "$STATE/ui.orphan"
            if [ "$ou" -eq 1 ] || [ $(( $(date +%s) - $(cat "$STATE/ui.orphan" 2>/dev/null || echo 0) )) -ge 90 ]; then air_restore; thaw_ui; fi
        else
            rm -f "$STATE/ui.orphan"
        fi
        if handoff_fresh; then sleep "${INKDOCK_WATCH_SECONDS:-6}"; continue; fi   # one dashboard is handing over to another: stay out of it
        is_docked; dk=$?
        if [ "$dk" -eq 0 ] && [ -f "$STATE/reconnect.req" ] && ! loop_alive "$AUTO_PC" && ! loop_alive "$AUTO_MAC" && ! loop_alive "$AUTO_WIFI" \
           && [ "$(lipc-get-prop com.lab126.volumd driveModeState 2>/dev/null)" = "0" ]; then
            auto_reconnect; auto_tries=0; sleep 8; continue
        fi
        if [ "$dk" -eq 0 ]; then
            [ "$auto_docked_at" -gt 0 ] || auto_docked_at="$(date +%s)"
            if ! loop_alive "$AUTO_PC" && ! loop_alive "$AUTO_MAC" && ! loop_alive "$AUTO_WIFI" \
               && [ ! -f "$STATE/$AUTO_PC.nostart" ] && [ ! -f "$STATE/$AUTO_MAC.nostart" ] && [ ! -f "$STATE/$AUTO_WIFI.nostart" ] \
               && [ "$(lipc-get-prop com.lab126.volumd driveModeState 2>/dev/null)" = "0" ]; then
                a_now="$(date +%s)"
                if [ -n "$AUTO_WIFI" ] && [ -r "$BASE/$AUTO_WIFI.conf" ] && [ -z "$(auto_host)" ] \
                   && { [ "$auto_charger" -eq 1 ] || [ "$auto_tries" -ge "$AUTO_MAX_TRIES" ]; }; then
                    # On a charger (or no computer ever answered on the cable): the wireless dashboard. A minute between starts.
                    if [ "$a_now" -ge "$auto_wifi_next" ]; then
                        auto_wifi_next=$(( a_now + 60 ))
                        sync_from_src
                        refresh_client_from_src || :
                        log "auto: no computer on the cable; starting '$AUTO_WIFI' (wireless)"
                        setsid sh "$BASE/inkdock.sh" loop "$AUTO_WIFI" </dev/null >/dev/null 2>&1 &
                        sleep 8
                    fi
                elif [ "$auto_tries" -ge "$AUTO_MAX_TRIES" ] || [ "$a_now" -lt "$auto_next" ]; then :   # gave up / resting between tries
                elif [ -z "$(auto_host)" ] && [ $(( a_now - auto_docked_at )) -lt "$AUTO_SETTLE" ]; then :   # no note yet: a computer may still be mounting the drive, so do not touch the USB mode (not a failed try)
                elif auto_pick && [ -n "$AUTO_TARGET" ]; then
                    auto_tries=0
                    rm -f "$SRC/keep"   # the USB-drive request (menu > USB drive) is over once the dashboard comes back
                    sync_from_src
                    refresh_client_from_src || :
                    log "auto: starting '$AUTO_TARGET'"
                    setsid sh "$BASE/inkdock.sh" loop "$AUTO_TARGET" </dev/null >/dev/null 2>&1 &
                    sleep 8   # give the new loop time to register its pid before the next look
                else
                    auto_tries=$(( auto_tries + 1 )); auto_next=$(( $(date +%s) + AUTO_RETRY_SECONDS ))
                    [ "$AUTO_CHARGER" -eq 1 ] && auto_charger=1
                    [ "$auto_tries" -ge "$AUTO_MAX_TRIES" ] && [ -z "$AUTO_WIFI" ] && log "auto: giving up until the cable is unplugged and plugged in again"
                fi
            fi
        elif [ "$dk" -eq 1 ]; then
            auto_tries=0; auto_next=0; auto_docked_at=0; auto_charger=0; auto_wifi_next=0
            rm -f "$STATE/$AUTO_PC.nostart" "$STATE/$AUTO_MAC.nostart" "$STATE/$AUTO_WIFI.nostart" "$SRC/keep" "$STATE/reconnect.req"   # unplugged: re-arm for the next dock
            [ -n "${INKDOCK_WATCH_SECONDS:-}" ] || { sleep 15; continue; }   # on battery there is nothing to react to quickly
        fi
        sleep "${INKDOCK_WATCH_SECONDS:-6}"
    done
}

diag() {  # facts about this Kindle, written where you can read them over USB
    D="$SRC/diag.log"; [ -d "$SRC" ] || D="$BASE/diag.log"
    {
        echo "=== inkdock diag $(date '+%Y-%m-%d %H:%M:%S %Z') (epoch $(date +%s)) ==="
        echo "firmware: $(tr -d '\n' < /etc/prettyversion.txt 2>/dev/null)"; uname -a 2>&1
        echo "uptime: $(cat /proc/uptime 2>/dev/null)"; grep -E 'MemTotal|MemFree' /proc/meminfo 2>/dev/null
        echo "shell: $(readlink /bin/sh 2>/dev/null) PATH=$PATH"
        echo "--- tools (path or MISSING)"
        for c in curl timeout od cmp cksum md5sum setsid awk sed tr head tail wc dd sort cut cp mv kill sleep date eips lipc-get-prop lipc-set-prop stop start openssl; do
            printf '%s=%s\n' "$c" "$(command -v $c 2>/dev/null || echo MISSING)"
        done
        echo "--- curl"; "$CURL" --version 2>&1 | head -3
        echo "--- dirs"; for d in /etc/ssl /etc/pki /usr/share/ca-certificates; do [ -e "$d" ] && echo "present: $d"; done
        echo "--- power"; for k in isCharging battLevel state; do echo "powerd $k=$(lipc-get-prop com.lab126.powerd $k 2>&1)"; done
        for f in /sys/class/power_supply/*/status; do [ -r "$f" ] && echo "$f=$(cat "$f")"; done
        is_docked; echo "is_docked rc=$? (0 docked, 1 battery, 2 unknown)"
        echo "--- network"; echo "wifi cmState=$(lipc-get-prop com.lab126.wifid cmState 2>&1)"
        ip -4 addr show wlan0 2>&1 | awk '/inet /{print "wlan0 " $2}'; ip route 2>&1 | head -3
        echo "--- status bar"; echo "  job: $(status statusbar 2>&1 | head -1)"; ps 2>/dev/null | grep -i -E 'StatusBar|Juno|pillow' | grep -v grep | sed 's/^/  /'
        echo "--- menu"; echo "  assets: $(ls "$BASE/menu" 2>/dev/null | wc -l) screens, layout: $([ -f "$BASE/menu.layout" ] && echo yes || echo MISSING)"; echo "  brightness level: $(fl_now) (day $(fl_get), night dimming $AUTO_DIM, UTC offset $(cat "$STATE/tz_off" 2>/dev/null || echo unknown))  airplane: $(air_get)  cmd wirelessEnable: $(lipc-get-prop com.lab126.cmd wirelessEnable 2>&1)"
        echo "--- auto"; [ -r "$BASE/auto.conf" ] && grep -vE '^[[:space:]]*#' "$BASE/auto.conf" | sed 's/^/  /'; echo "  host note: $(cat "$SRC/host" 2>&1)"; echo "  watcher: $(auto_watch_pid || echo off)"
        echo "--- usb"; echo "driveModeState=$(lipc-get-prop com.lab126.volumd driveModeState 2>&1) useUsbForNetwork=$(lipc-get-prop com.lab126.volumd useUsbForNetwork 2>&1)"
        lsmod 2>/dev/null | awk '/^g_/{printf "gadget: %s
", $1}'; ifconfig usb0 2>&1 | head -2
        echo "--- touch"; touch_pick; [ -e "$TOUCH" ] && echo "using $TOUCH (TOUCH_DEVICE=$TOUCH_DEVICE)" || echo "$TOUCH MISSING (set TOUCH_DEVICE=/dev/input/eventN)"
        echo "--- panel"; echo "  profile PANEL_W x PANEL_H = ${PANEL_W}x${PANEL_H}"
        echo "  framebuffer: $(cat /sys/class/graphics/fb0/virtual_size 2>/dev/null) (virtual; the visible part is what eips reports below)"; "$EIPS" -i 2>&1 | grep -i -E 'xres|yres' | head -4 | sed 's/^/  /'
        grep -E 'Name=' /proc/bus/input/devices 2>/dev/null
        echo "--- /tmp"; df -k /tmp 2>&1 | tail -1
        for c in "$BASE"/*.conf; do
            [ -f "$c" ] || continue
            pf="$(basename "$c" .conf)"
            echo "--- profile $pf"; grep -vE '^[[:space:]]*#' "$c" | sed 's/^/  /'
            pem="$BASE/$pf.pem"
            if [ -f "$pem" ] && command -v openssl >/dev/null 2>&1; then
                # the Kindle's own OpenSSL (the library curl uses) judging the pinned cert, no network involved
                OPENSSL_CONF=/dev/null openssl x509 -in "$pem" -noout -dates -subject 2>&1 | sed 's/^/  cert /'
                echo "  pin check: $(OPENSSL_CONF=/dev/null openssl verify -CAfile "$pem" -purpose sslserver "$pem" 2>&1 | tr '\n' ' ')"
            fi
        done
        echo "=== end ==="
    } >> "$D" 2>&1
}

cd / 2>/dev/null || true   # never sit inside /mnt/us: that would keep the volume busy when a computer wants the drive

# Tests source this file for its functions (INKDOCK_LIB=1); normal runs never set it.
if [ -n "${INKDOCK_LIB:-}" ]; then return 0 2>/dev/null || true; fi

ACTION="$1"; PROFILE="$2"
case "$ACTION" in autostart|autowatch|autostop) PROFILE=auto ;; esac
mkdir -p "$STATE" "$CACHE" 2>/dev/null
case "$PROFILE" in ''|*[!a-z0-9_-]*) echo "usage: $0 start|stop|once|status|diag <profile>  |  autostart|autostop" >&2; exit 2 ;; esac

case "$ACTION" in
    start)
        sync_from_src
        [ "$0" = "$BASE/inkdock.sh" ] || cp -f "$0" "$BASE/inkdock.sh" 2>/dev/null
        load_config
        rm -f "$STATE/$PROFILE.nostart"
        if [ "$DOCK_ONLY" = yes ] && [ "$WATCH" = yes ] && ! watch_pid >/dev/null; then
            setsid sh "$BASE/inkdock.sh" watch "$PROFILE" </dev/null >/dev/null 2>&1 &
            log "dock watcher started"
        fi
        if p="$(running_pid)"; then echo "already running ($p)"; exit 0; fi
        log "starting"
        spawn_loop
        ;;
    autostart)
        sync_from_src
        [ "$0" = "$BASE/inkdock.sh" ] || install_client_file "$0" || die "could not install the InkDock client in RAM"
        load_auto_config
        # Tapping InkDock is an explicit "start": it lifts an earlier exit's block (Menu > Exit / the exit hold leave <profile>.nostart,
        # which otherwise only an unplug clears), so the running watcher starts the dashboard at its next look.
        for an_p in "$AUTO_PC" "$AUTO_MAC" "$AUTO_WIFI"; do
            [ -n "$an_p" ] && [ -f "$STATE/$an_p.nostart" ] && { rm -f "$STATE/$an_p.nostart"; log "auto: InkDock tapped: the earlier exit no longer blocks '$an_p'"; }
        done
        if p="$(auto_watch_pid)"; then echo "auto watcher already running ($p)"; exit 0; fi
        setsid sh "$BASE/inkdock.sh" autowatch </dev/null >/dev/null 2>&1 &
        ;;
    autowatch)
        sync_from_src
        auto_watch_loop
        ;;
    autostop)
        if p="$(auto_watch_pid)"; then kill -TERM "$p" 2>/dev/null; rm -f "$STATE/auto.watch"; log "auto watcher stopped"; fi
        ;;
    loop)
        for pf in "$STATE"/*.pid; do   # one dashboard at a time: two loops would fight over the screen
            [ -f "$pf" ] && [ "$pf" != "$STATE/$PROFILE.pid" ] || continue
            op="$(cat "$pf" 2>/dev/null)"
            if [ -n "$op" ] && kill -0 "$op" 2>/dev/null; then
                log "another dashboard is already running ($(basename "$pf" .pid)); not starting '$PROFILE'"; exit 0
            fi
        done
        [ -n "$INKDOCK_RESTART$INKDOCK_HANDOFF" ] && trap 'grab_stop; ts_stop; air_restore; release_screen; usb_net_off' EXIT   # a failed restart must never leave the screen, Wi-Fi or USB mode taken (run_loop replaces this trap)
        sync_from_src
        load_config
        echo "$$" > "$STATE/$PROFILE.pid"
        rm -f "$STATE/handoff"   # (a hop is complete once the new loop is registered)
        run_loop
        ;;
    watch)
        load_config
        watch_loop
        ;;
    once)  # fetch + paint the first mode once without taking over the screen; for first-time testing
        sync_from_src; load_config
        if [ "$LINK" = usb ]; then
            trap usb_net_off EXIT
            usb_net_on || { log "once: usb network not available (is a computer using the Kindle as a drive?)"; exit 1; }
        fi
        wait_wifi 30
        set -- $MODES
        if fetch_frame "$1" "$ORIENTATION"; then
            mv "$CACHE/next.png" "$CACHE/current.png"; paint full; log "once: painted $1/$ORIENTATION"; exit 0
        fi
        log "once: fetch failed (see lines above)"; exit 1
        ;;
    diag)
        sync_from_src; diag
        ;;
    stop)  # deliberately independent of the config: this is the escape hatch
        w="$(watch_pid)"; [ -n "$w" ] && { kill -TERM "$w" 2>/dev/null; rm -f "$STATE/$PROFILE.watch"; }
        if p="$(running_pid)"; then kill -TERM -- "-$p" 2>/dev/null || kill -TERM "$p" 2>/dev/null; rm -f "$STATE/$PROFILE.pid"; fi
        ts_stop; air_restore; release_screen; usb_net_off; log "stopped"
        ;;
    status)
        if p="$(running_pid)"; then echo "running ($p)"; else echo "not running"; fi
        if w="$(watch_pid)"; then echo "dock watcher on ($w)"; else echo "dock watcher off"; fi
        tail -n 8 "$LOG" 2>/dev/null
        ;;
    *) echo "usage: $0 start|stop|once|status|diag <profile>  |  autostart|autostop" >&2; exit 2 ;;
esac
