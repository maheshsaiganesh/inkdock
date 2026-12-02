"""Root-free Mac sensors: GPU load, SoC temperatures (Apple Silicon HID thermal service) and fan speeds (SMC).

The approach follows the open-source Stats app (exelban/Stats, MIT): AppleSMC for fans, the IOHID "PMU tdie*" thermal sensors for
the die, IOAccelerator's PerformanceStatistics for the GPU. Every reader returns None/[] on any failure, so an unsupported Mac
(Intel, VM, future macOS) just shows fewer panels. ~1 ms per read except the GPU one (a ~20 ms ioreg call)."""
from __future__ import annotations

import ctypes as C
import ctypes.util as U
import re
import struct
import subprocess
import sys

_lib: dict = {}


def gpu_util() -> float | None:
    """GPU 'Device Utilization %' (0-100) from IOAccelerator; no root."""
    try:
        out = subprocess.run(["ioreg", "-r", "-d", "1", "-c", "IOAccelerator"], capture_output=True, text=True, timeout=5).stdout
        m = re.findall(r'"Device Utilization %"=(\d+)', out)
        return float(max(int(x) for x in m)) if m else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


# ---- IOHID thermal sensors (Apple Silicon) ----------------------------------------------------------------------------------

def _hid():
    if "hid" in _lib:
        return _lib["hid"]
    cf, io = C.CDLL(U.find_library("CoreFoundation")), C.CDLL(U.find_library("IOKit"))
    P, L, I = C.c_void_p, C.c_long, C.c_int
    for f, r, a in [(cf.CFStringCreateWithCString, P, [P, C.c_char_p, C.c_uint32]), (cf.CFNumberCreate, P, [P, I, P]),
                    (cf.CFDictionaryCreate, P, [P, P, P, L, P, P]), (cf.CFArrayGetCount, L, [P]), (cf.CFArrayGetValueAtIndex, P, [P, L]),
                    (cf.CFStringGetCString, C.c_bool, [P, C.c_char_p, L, C.c_uint32]), (cf.CFRelease, None, [P]),
                    (io.IOHIDEventSystemClientCreate, P, [P]), (io.IOHIDEventSystemClientSetMatching, None, [P, P]),
                    (io.IOHIDEventSystemClientCopyServices, P, [P]), (io.IOHIDServiceClientCopyProperty, P, [P, P]),
                    (io.IOHIDServiceClientCopyEvent, P, [P, C.c_int64, C.c_int32, C.c_int64]),
                    (io.IOHIDEventGetFloatValue, C.c_double, [P, C.c_int32])]:
        f.restype, f.argtypes = r, a
    S = lambda s: cf.CFStringCreateWithCString(None, s.encode(), 0x08000100)
    num = lambda v: cf.CFNumberCreate(None, 9, C.byref(C.c_int(v)))
    keys, vals = (P * 2)(S("PrimaryUsagePage"), S("PrimaryUsage")), (P * 2)(num(0xFF00), num(5))
    client = io.IOHIDEventSystemClientCreate(None)
    io.IOHIDEventSystemClientSetMatching(client, cf.CFDictionaryCreate(None, keys, vals, 2, None, None))
    _lib["hid"] = (cf, io, client, S("Product"))
    return _lib["hid"]


def temperatures() -> dict[str, float]:
    """{'die': mean °C of PMU tdie*, 'die_max': hottest tdie, 'nand': ..., 'battery': ...}; {} when unavailable."""
    if sys.platform != "darwin":
        return {}
    try:
        cf, io, client, prod = _hid()
        svcs = io.IOHIDEventSystemClientCopyServices(client)
        die, other = [], {}
        buf = C.create_string_buffer(96)
        for i in range(cf.CFArrayGetCount(svcs)):
            s = cf.CFArrayGetValueAtIndex(svcs, i)
            name = io.IOHIDServiceClientCopyProperty(s, prod)
            if not name or not cf.CFStringGetCString(name, buf, 96, 0x08000100):
                continue
            ev = io.IOHIDServiceClientCopyEvent(s, 15, 0, 0)    # kIOHIDEventTypeTemperature
            if not ev:
                continue
            v, nm = io.IOHIDEventGetFloatValue(ev, 15 << 16), buf.value.decode()
            cf.CFRelease(ev)
            if 0 < v < 150:
                (die if nm.startswith("PMU tdie") else other.setdefault(nm, [])).append(v)
        cf.CFRelease(svcs)
        out = {"die": sum(die) / len(die), "die_max": max(die)} if die else {}
        for k, key in (("NAND CH0 temp", "nand"), ("gas gauge battery", "battery")):
            if k in other:
                out[key] = sum(other[k]) / len(other[k])
        return out
    except Exception:
        return {}


# ---- SMC fans -------------------------------------------------------------------------------------------------------------------

class _V(C.Structure): _fields_ = [("a", C.c_uint8), ("b", C.c_uint8), ("c", C.c_uint8), ("d", C.c_uint8), ("rel", C.c_uint16)]
class _P(C.Structure): _fields_ = [("v", C.c_uint16), ("l", C.c_uint16), ("c", C.c_uint32), ("g", C.c_uint32), ("m", C.c_uint32)]
class _K(C.Structure): _fields_ = [("size", C.c_uint32), ("type", C.c_uint32), ("attr", C.c_uint8)]
class _D(C.Structure):
    _fields_ = [("key", C.c_uint32), ("vers", _V), ("p", _P), ("info", _K), ("result", C.c_uint8), ("status", C.c_uint8),
                ("data8", C.c_uint8), ("data32", C.c_uint32), ("bytes", C.c_uint8 * 32)]


def _smc():
    if "smc" not in _lib:
        io, libc = C.CDLL(U.find_library("IOKit")), C.CDLL(None)
        io.IOServiceMatching.restype, io.IOServiceMatching.argtypes = C.c_void_p, [C.c_char_p]
        io.IOServiceGetMatchingService.restype, io.IOServiceGetMatchingService.argtypes = C.c_uint32, [C.c_uint32, C.c_void_p]
        io.IOServiceOpen.argtypes = [C.c_uint32, C.c_uint32, C.c_uint32, C.POINTER(C.c_uint32)]
        io.IOConnectCallStructMethod.argtypes = [C.c_uint32, C.c_uint32, C.c_void_p, C.c_size_t, C.c_void_p, C.POINTER(C.c_size_t)]
        con = C.c_uint32()
        svc = io.IOServiceGetMatchingService(0, io.IOServiceMatching(b"AppleSMC"))
        if not svc or io.IOServiceOpen(svc, C.c_uint32.in_dll(libc, "mach_task_self_").value, 0, C.byref(con)):
            raise OSError("no SMC")
        _lib["smc"] = (io, con)
    return _lib["smc"]


def _smc_read(key: str):
    io, con = _smc()

    def call(inp):
        out, n = _D(), C.c_size_t(C.sizeof(_D))
        r = io.IOConnectCallStructMethod(con, 2, C.byref(inp), C.sizeof(_D), C.byref(out), C.byref(n))
        return out if not r and not out.result else None
    i = _D()
    i.key, i.data8 = struct.unpack(">I", key.encode())[0], 9
    info = call(i)
    if info is None:
        return None
    i.info.size, i.data8 = info.info.size, 5
    o = call(i)
    if o is None:
        return None
    typ, raw = struct.pack(">I", info.info.type).decode().strip(), bytes(o.bytes)[:info.info.size]
    return struct.unpack("<f", raw)[0] if typ == "flt" and len(raw) == 4 else (raw[0] if typ == "ui8" else None)


def fans() -> list[tuple[float, float, float]]:
    """[(rpm, min_rpm, max_rpm)] per fan; [] on a fanless Mac or when the SMC is unreadable."""
    if sys.platform != "darwin":
        return []
    try:
        n = int(_smc_read("FNum") or 0)
        return [(float(_smc_read(f"F{i}Ac") or 0), float(_smc_read(f"F{i}Mn") or 0), float(_smc_read(f"F{i}Mx") or 0)) for i in range(n)]
    except Exception:
        return []
