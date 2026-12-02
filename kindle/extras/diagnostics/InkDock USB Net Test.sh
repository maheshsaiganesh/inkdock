#!/bin/sh
# Name: InkDock USB Net Test
# Author: inkdock
# DontUseFBInk
# 7-minute test of the wired link. Uses the firmware's own switch (volumd useUsbForNetwork) and always switches back.
#   1. Start this scriptlet while the cable is UNPLUGGED (battery or wall charger).
#   2. When the screen says "plug in now", plug the cable into the PC.
# Writes /mnt/us/inkdock/usbnet-test.log. If anything looks stuck afterwards, rebooting restores everything.
PATH="$PATH:/usr/sbin:/usr/bin:/sbin:/bin"
L=/mnt/us/inkdock/usbnet-test.log
PC=192.168.15.200
mkdir -p /mnt/us/inkdock 2>/dev/null
log() { echo "$(date '+%H:%M:%S') $*" >> "$L"; }
gadget() { lsmod 2>/dev/null | awk '/^g_/{printf "%s ", $1}'; }

DM="$(lipc-get-prop com.lab126.volumd driveModeState 2>/dev/null)"
echo "=== usbnet-test $(date '+%Y-%m-%d %H:%M:%S') ===" >> "$L"
log "before: driveModeState=$DM useUsbForNetwork=$(lipc-get-prop com.lab126.volumd useUsbForNetwork 2>&1) gadget=$(gadget) charging=$(lipc-get-prop com.lab126.powerd isCharging 2>&1)"
if [ "$DM" != "0" ]; then
    log "ABORT: the Kindle is in USB drive mode right now; run this with the cable unplugged"
    exit 0
fi

restore() {
    trap - EXIT INT TERM
    lipc-set-prop com.lab126.volumd useUsbForNetwork 0 >/dev/null 2>&1
    sleep 4
    # fallback if volumd did not answer: the exact commands volumd itself runs to go back to drive mode
    if lsmod 2>/dev/null | grep -q '^g_ether'; then rmmod g_ether 2>/dev/null; modprobe g_file_storage "removable=y" 2>/dev/null; fi
    log "restored: useUsbForNetwork=$(lipc-get-prop com.lab126.volumd useUsbForNetwork 2>&1) gadget=$(gadget) driveModeState=$(lipc-get-prop com.lab126.volumd driveModeState 2>&1)"
    /usr/sbin/eips -c >/dev/null 2>&1
    lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home >/dev/null 2>&1
    exit 0
}
trap restore EXIT INT TERM

lipc-set-prop com.lab126.volumd useUsbForNetwork 1 >/dev/null 2>&1
sleep 6
log "switched: useUsbForNetwork=$(lipc-get-prop com.lab126.volumd useUsbForNetwork 2>&1) gadget=$(gadget)"
log "usb0: $(ifconfig usb0 2>&1 | tr '\n' ' ' | head -c 220)"
/usr/sbin/eips 2 30 "USB NET TEST: plug the cable into the PC now" >/dev/null 2>&1
/usr/sbin/eips 2 32 "(7 minutes, the Kindle switches back by itself)" >/dev/null 2>&1

i=0
while [ "$i" -lt 420 ]; do
    sleep 3; i=$((i + 3))
    conn="$(cat /sys/devices/platform/fsl-usb2-udc/gadget/connected 2>/dev/null)"
    p="$(timeout 3 ping -c 1 -W 1 "$PC" >/dev/null 2>&1 && echo up || echo no)"
    h="-"
    if [ "$p" = up ]; then h="$(timeout 8 curl -sk -m 6 -o /dev/null -w '%{http_code}' "https://$PC:18443/" 2>&1)"; fi
    log "t=${i}s connected=${conn:-?} ping_pc=$p https_probe=$h"
    [ "$h" != "-" ] && [ "$h" != "000" ] && break
done
log "rx/tx: $(ifconfig usb0 2>&1 | grep -E 'RX packets|TX packets' | tr -s ' ' | tr '\n' ' ')"
