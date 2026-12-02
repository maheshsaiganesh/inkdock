#!/bin/sh
# Name: InkDock USB Probe
# Author: inkdock
# DontUseFBInk
# READ-ONLY (round 3). Reads the firmware's own USB-networking configuration; changes nothing.
# Writes /mnt/us/inkdock/usbprobe3.log. Run it while the Kindle is NOT mounted as a drive by a computer.
PATH="$PATH:/usr/sbin:/usr/bin:/sbin:/bin"
L=/mnt/us/inkdock/usbprobe3.log
mkdir -p /mnt/us/inkdock 2>/dev/null
show() { echo "##### $1"; if [ -f "$1" ]; then head -c 3000 "$1" 2>&1; echo; else echo "(missing)"; fi; }
{
    echo "=== usbprobe3 $(date '+%Y-%m-%d %H:%M:%S') ==="
    echo "--- volumd / usbnetd settings"
    for f in /etc/kdb.src/platform/system/daemon/volumd/* /etc/kdb.src/platform/system/daemon/usbnetd/*; do
        [ -f "$f" ] && printf '%s = %s\n' "$f" "$(head -c 400 "$f" 2>&1)"
    done
    echo "--- live lipc values"
    for p in useUsbForNetwork driveModeState disableMounting; do echo "volumd $p=$(lipc-get-prop com.lab126.volumd $p 2>&1)"; done
    echo "--- upstart jobs"
    show /etc/upstart/usbnetd.conf
    show /etc/upstart/usbnet-autostart.conf
    show /etc/upstart/volumd.conf
    echo "--- /usr/sbin/usbnetwork"
    if [ -f /usr/sbin/usbnetwork ]; then
        echo "type: $(head -c 2 /usr/sbin/usbnetwork)"
        case "$(head -c 2 /usr/sbin/usbnetwork)" in '#!') head -c 6000 /usr/sbin/usbnetwork ;; *) echo "(binary, $(wc -c < /usr/sbin/usbnetwork) bytes)" ;; esac
    else echo "(missing)"; fi
    echo "--- modprobe.d"
    grep -h -i -E 'g_ether|g_file|usb|gadget' /etc/modprobe.d/*.conf 2>&1
    echo "--- job status"
    for j in usbnetd usbnet-autostart volumd; do status $j 2>&1; done
    echo "--- listening / remote-login daemons now"
    (netstat -ltn 2>/dev/null || cat /proc/net/tcp 2>/dev/null | head -5) | head -12
    echo "=== end ==="
} > "$L" 2>&1
