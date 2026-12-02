"""Builds fake touchscreen event files (real 16-byte Linux input events) for the gesture tests.

usage: mkevents.py OUT ORIENT KIND [args]   ORIENT: landscape|portrait (viewer orientation, rotation 90)
  tap VX VY               a quick press at viewer position (per-mille)
  swipe VX0 VY0 VX1 VY1 N a drag with N intermediate position reports
  drag VX0 VY0 VX1 VY1 N  same as swipe (alias, for vertical tests)
  realtap VX VY N         a tap the way the PW3 reports one: N reports of ~9 events each (tracking id, X, Y, pressure, touch size,
                          single-touch copies, sync), so a short tap is dozens of events
  land VX VY / lift       only the landing report / only the lift (a hold: write one, wait, write the other)
  land2 VX VY / lift2     the same with two fingers (slots 0 and 1); tap2 VX VY = a quick two-finger tap
  pinch VX VY S0 S1 N     two fingers (slots 0 and 1) side by side around (VX, VY), S0 per-mille apart, moving to S1 apart in N reports
Event times start at MKEV_T0 seconds (default 1000, which the client treats as "no usable clock").
Viewer per-mille -> raw panel coordinates: portrait X=vx*1071/1000, Y=vy*1447/1000; landscape (rotation 90) Y=(1000-vx)*1447/1000, X=vy*1071/1000.
"""
import struct
import sys

out, orient, kind, *a = sys.argv[1:]
XM, YM = 1071, 1447


def raw(vx, vy):
    if orient == "portrait":
        return int(vx * XM / 1000), int(vy * YM / 1000)
    return int(vy * XM / 1000), int((1000 - vx) * YM / 1000)


ev = []
import os
t = [int(os.environ.get("MKEV_T0", "1000")), 0]


def add(typ, code, val):
    ev.append(struct.pack("<IIHHi", t[0], t[1], typ, code, val))


def syn():
    add(0, 0, 0)
    t[1] += 10000


def pos(vx, vy):
    x, y = raw(vx, vy)
    add(3, 53, x)
    add(3, 54, y)


if kind == "tap":
    vx, vy = int(a[0]), int(a[1])
    add(3, 57, 7); pos(vx, vy); add(1, 330, 1); syn()
    pos(vx + 2, vy + 1); syn()
    add(3, 57, -1); add(1, 330, 0); syn()
elif kind in ("swipe", "drag"):
    x0, y0, x1, y1, n = (int(v) for v in a)
    add(3, 57, 7); pos(x0, y0); add(1, 330, 1); syn()
    for i in range(1, n + 1):
        pos(x0 + (x1 - x0) * i // n, y0 + (y1 - y0) * i // n); syn()
    add(3, 57, -1); add(1, 330, 0); syn()
elif kind == "realtap":
    vx, vy, n = (int(v) for v in a)
    for i in range(n):
        x, y = raw(vx + i % 3, vy + i % 2)
        if i == 0:
            add(3, 57, 7)
        add(3, 53, x); add(3, 54, y); add(3, 58, 40 + i); add(3, 48, 9)
        if i == 0:
            add(1, 330, 1)
        add(3, 0, x); add(3, 1, y); add(3, 24, 40 + i); syn()
    add(3, 57, -1); add(1, 330, 0); add(3, 24, 0); syn()
elif kind == "land":
    vx, vy = int(a[0]), int(a[1])
    add(3, 57, 7); pos(vx, vy); add(1, 330, 1); syn()
elif kind in ("land2", "tap2"):   # two fingers, multitouch type B: slot 0 then slot 1, one BTN_TOUCH for both
    vx, vy = int(a[0]), int(a[1])
    add(3, 47, 0); add(3, 57, 7); pos(vx, vy); add(1, 330, 1); syn()
    add(3, 47, 1); add(3, 57, 8); pos(vx + 150, vy); syn()
    if kind == "tap2":
        add(3, 47, 1); add(3, 57, -1); add(3, 47, 0); add(3, 57, -1); add(1, 330, 0); syn()
elif kind == "pinch":
    vx, vy, s0, s1, n = (int(v) for v in a)
    add(3, 47, 0); add(3, 57, 7); pos(vx - s0 // 2, vy); add(1, 330, 1); syn()
    add(3, 47, 1); add(3, 57, 8); pos(vx + s0 // 2, vy); syn()
    for i in range(1, n + 1):
        sp = s0 + (s1 - s0) * i // n
        add(3, 47, 0); pos(vx - sp // 2, vy); add(3, 47, 1); pos(vx + sp // 2, vy); syn()
    add(3, 47, 1); add(3, 57, -1); add(3, 47, 0); add(3, 57, -1); add(1, 330, 0); syn()
elif kind == "move":   # one position report of the finger already down
    pos(int(a[0]), int(a[1])); syn()
elif kind == "lift2":
    add(3, 47, 1); add(3, 57, -1); add(3, 47, 0); add(3, 57, -1); add(1, 330, 0); syn()
elif kind == "lift":
    add(3, 57, -1); add(1, 330, 0); syn()
open(out, "wb").write(b"".join(ev))
