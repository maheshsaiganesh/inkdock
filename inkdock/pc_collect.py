"""Hardware telemetry for the PC modes (any desktop CPU + discrete GPU).

Sources
  * psutil: CPU load per thread, clocks, RAM, disks, network, uptime (any OS).
  * LibreHardwareMonitor (LHM) "Remote Web Server" -> http://127.0.0.1:8085/data.json
    for temperatures, power, GPU load/VRAM/fan. Enable it in LHM:
    Options > Remote Web Server > Run (bind to localhost only).
If LHM isn't running, those fields are None and the panel says so.
"""
from __future__ import annotations

import ctypes
import json
import math
import mmap
import re
import socket
import struct
import time
import urllib.request
from collections import deque
from dataclasses import dataclass, field

import psutil

NUM = re.compile(r"-?\d+(?:[.,]\d+)?")
HIST = 120  # samples kept per series (10 min at 5 s)


def parse_value(text: str | None) -> float | None:
    """'52.0 °C', '52,0 °C', '2,845 MHz' -> float."""
    if not text:
        return None
    m = NUM.search(text)
    if not m:
        return None
    s = m.group(0)
    if "," in s and "." not in s:
        head, tail = s.split(",", 1)
        s = f"{head}.{tail}" if len(tail) != 3 else f"{head}{tail}"  # 2,845 = thousands, 52,0 = decimal
    return float(s)


def flatten_lhm(node: dict, path: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], str, str]]:
    """Walk LHM's JSON tree -> [(path_of_parent_texts, sensor_name, raw_value)]."""
    out = []
    text = node.get("Text", "")
    kids = node.get("Children") or []
    if not kids and "Value" in node and node.get("Value") not in (None, ""):
        out.append((path, text, node["Value"]))
    for k in kids:
        out.extend(flatten_lhm(k, path + (text,)))
    return out


def pick(sensors, hw: tuple[str, ...], group: str, names: tuple[str, ...]) -> float | None:
    """First sensor whose hardware matches hw, in `group` (e.g. 'Temperatures'),
    with a name matching the earliest entry of `names` (case-insensitive substring)."""
    hw_l = [h.lower() for h in hw]
    cands = [(p, n, v) for p, n, v in sensors
             if any(h in " ".join(p).lower() for h in hw_l) and group.lower() in [x.lower() for x in p]]
    for want in names:
        for _p, n, v in cands:
            if want.lower() in n.lower():
                val = parse_value(v)
                if val is not None:
                    return val
    return None


def hw_name(sensors, hw: tuple[str, ...]) -> str | None:
    for p, _n, _v in sensors:
        for part in p:
            if any(h.lower() in part.lower() for h in hw):
                return part
    return None


class Afterburner:
    """MSI Afterburner's shared memory ("MAHMSharedMemory"): the same sensors that drive your overlay.

    Layout (MAHM v2): header [sig 'MAHM', ver, headerSize, numEntries, entrySize, time, numGpu, gpuEntrySize],
    then numEntries x entry (5 x 260-byte strings, float data, float min, float max, dwFlags, dwGpu, dwSrcId),
    then GPU descriptors. Only sensors ticked in Afterburner > Settings > Monitoring are published.
    Read-only, no driver, no extra process; opened per sample so an Afterburner restart is picked up.
    """
    NAME = "MAHMSharedMemory"
    NO_GPU = 0xFFFFFFFF
    _DEAD = 0xDEAD

    def read(self) -> tuple[list[tuple[str, float | None, int]], list[str]]:
        """-> ([(source name, value or None, gpu index)], [gpu names]). Raises OSError if Afterburner isn't publishing."""
        h = mmap.mmap(-1, 32, tagname=self.NAME, access=mmap.ACCESS_READ)
        try:
            sig, _ver, hs, n, es, _t, ng, gs = struct.unpack_from("<8I", h, 0)
        finally:
            h.close()
        if sig == self._DEAD or sig != 0x4D41484D or hs < 32 or es < 1312 or n > 512:
            raise OSError("Afterburner shared memory is not valid (is Afterburner running?)")
        total = hs + n * es + ng * gs
        m = mmap.mmap(-1, total, tagname=self.NAME, access=mmap.ACCESS_READ)
        try:
            raw = m[:total]
        finally:
            m.close()

        def cstr(off: int, ln: int = 260) -> str:
            return raw[off:off + ln].split(b"\0", 1)[0].decode("latin-1")

        entries = []
        for i in range(n):
            o = hs + i * es
            val, _mn, _mx, _fl, gpu, _sid = struct.unpack_from("<fffIII", raw, o + 1300)
            ok = math.isfinite(val) and abs(val) < 1e30  # FLT_MAX is Afterburner's "no data" (e.g. no game running)
            entries.append((cstr(o).strip(), val if ok else None, gpu))
        gpus = [cstr(hs + n * es + g * gs + 520) or cstr(hs + n * es + g * gs) for g in range(ng)]
        return entries, gpus


def ab_pick(entries, gpu: int | None, *keys: str, avoid: tuple[str, ...] = ()) -> float | None:
    """Value of the first entry (for system sensors gpu=None, else that GPU index) whose name has all of `keys`."""
    want = Afterburner.NO_GPU if gpu is None else gpu
    for name, val, g in entries:
        low = name.lower()
        if val is None or g != want and not (gpu is not None and f"gpu{gpu + 1}" in low):
            continue
        if all(k in low for k in keys) and not any(a in low for a in avoid):
            return val
    return None


class _CounterVal(ctypes.Structure):
    _fields_ = [("CStatus", ctypes.c_uint32), ("v", ctypes.c_double)]


class _CounterItem(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("val", _CounterVal)]


# Defined once at module level: ctypes.POINTER() caches every class it is given, so a class created per read leaked ~9 KB/read.
_PITEM = ctypes.POINTER(_CounterItem)


class GpuEngineLoad:
    """GPU utilisation from Windows' own performance counters (GPU Engine(*) Utilization Percentage), the same source
    Task Manager uses. Works for any vendor with no extra software; used when Afterburner/LHM publish no GPU load."""
    PDH_MORE_DATA = 0x800007D2
    FMT = 0x00000200 | 0x00008000  # PDH_FMT_DOUBLE | PDH_FMT_NOCAP100
    _NAME = re.compile(r"luid_(0x[0-9a-fA-F]+_0x[0-9a-fA-F]+)_phys_\d+_eng_\d+_engtype_(\w+)")

    def __init__(self) -> None:
        self._q = self._c = None
        self._total: dict[str, float] = {}  # luid -> cumulative load, to settle on the busy (discrete) GPU
        self._ok = hasattr(ctypes, "windll")

    def _open(self) -> bool:
        from ctypes import wintypes
        pdh = ctypes.windll.pdh
        q, c = wintypes.HANDLE(), wintypes.HANDLE()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(q)) != 0:
            return False
        if pdh.PdhAddEnglishCounterW(q, "\\GPU Engine(*)\\Utilization Percentage", 0, ctypes.byref(c)) != 0:
            pdh.PdhCloseQuery(q)
            return False
        pdh.PdhCollectQueryData(q)
        self._q, self._c = q, c
        return True

    @classmethod
    def _parse_counters(cls, buf, count: int) -> dict[str, dict[str, float]]:
        """luid -> {engine type: summed load} from a PDH_FMT_COUNTERVALUE_ITEM array."""
        items = ctypes.cast(buf, _PITEM)
        per: dict[str, dict[str, float]] = {}
        for i in range(count):
            m = cls._NAME.search(items[i].name or "")
            if m:
                d = per.setdefault(m.group(1), {})
                d[m.group(2)] = d.get(m.group(2), 0.0) + items[i].val.v
        return per

    def read(self) -> float | None:
        if not self._ok:
            return None
        try:
            from ctypes import wintypes
            if self._q is None and not self._open():
                self._ok = False
                return None
            pdh = ctypes.windll.pdh
            pdh.PdhCollectQueryData(self._q)
            size, count = wintypes.DWORD(0), wintypes.DWORD(0)
            r = pdh.PdhGetFormattedCounterArrayW(self._c, self.FMT, ctypes.byref(size), ctypes.byref(count), None)
            if (r & 0xFFFFFFFF) != self.PDH_MORE_DATA:
                return None
            buf = ctypes.create_string_buffer(size.value)
            if pdh.PdhGetFormattedCounterArrayW(self._c, self.FMT, ctypes.byref(size), ctypes.byref(count), buf) != 0:
                return None

            per = self._parse_counters(buf, count.value)
            if not per:
                return None
            for luid, d in per.items():
                self._total[luid] = self._total.get(luid, 0.0) + max(d.values(), default=0.0)
            best = max(self._total, key=self._total.get)
            return min(100.0, max(per.get(best, {"-": 0.0}).values(), default=0.0))
        except Exception:
            self._ok = False
            return None


CPU_HW = ("ryzen", "intel core", "cpu")
GPU_HW = ("radeon", "geforce", "arc ", "gpu")
HISTORY = 150  # samples kept per series (5 min at the default 2 s)


@dataclass
class Sample:
    t: float
    host: str
    sensors_ok: bool         # a temperature/GPU sensor source (Afterburner or LibreHardwareMonitor) answered
    cpu_name: str
    cpu_util: float          # % across all threads
    cpu_temp: float | None   # rolling average, degrees C
    cpu_temp_now: float | None
    gpu_name: str
    gpu_util: float | None
    gpu_temp: float | None   # rolling average (GPU core), degrees C
    gpu_temp_now: float | None
    gpu_hotspot: float | None
    ram_pct: float
    ram_used_gb: float
    ram_total_gb: float
    net_down_kbs: float
    net_up_kbs: float


def _avg(values) -> float | None:
    v = [x for x in values if x is not None]
    return sum(v) / len(v) if v else None


@dataclass
class Collector:
    lhm_url: str = "http://127.0.0.1:8085/data.json"
    sensors: str = "auto"  # auto: Afterburner, else LibreHardwareMonitor | afterburner | lhm
    gpu_index: int = 0     # Afterburner's GPU1 = 0 (the discrete card; GPU2 would be an integrated GPU)
    sample_seconds: float = 2.0
    avg_samples: int = 15  # temperature averaging window; set from sample_seconds (always ~30 s)
    history: dict = field(default_factory=lambda: {
        k: deque(maxlen=HISTORY) for k in ("cpu_util", "gpu_util", "cpu_temp", "gpu_temp", "ram", "down", "up")})
    _net: tuple | None = None
    last_lhm_error: str = ""
    source: str = ""
    _raw_ct: deque = field(default_factory=lambda: deque(maxlen=15))
    _raw_gt: deque = field(default_factory=lambda: deque(maxlen=15))
    _ab: Afterburner = field(default_factory=Afterburner)
    _gpu: GpuEngineLoad = field(default_factory=GpuEngineLoad)
    net_exclude: tuple = ()   # interface names that never count (the Kindle's USB link is excluded automatically)
    _net_hist: deque = field(default_factory=lambda: deque(maxlen=5))

    def __post_init__(self) -> None:
        psutil.cpu_percent()
        self.avg_samples = max(1, round(30 / self.sample_seconds))
        self._raw_ct = deque(maxlen=self.avg_samples)
        self._raw_gt = deque(maxlen=self.avg_samples)
        self._net_hist = deque(maxlen=max(1, round(4 / self.sample_seconds)))  # the number on screen: ~4 s mean
        n = max(30, int(300 / self.sample_seconds))  # graphs always cover ~5 minutes
        self.history = {k: deque(maxlen=n) for k in self.history}

    def _lhm(self):
        if not self.lhm_url.startswith(("http://127.0.0.1", "http://localhost")):
            raise ValueError("LHM url must be localhost; the web server has no auth")
        with urllib.request.urlopen(self.lhm_url, timeout=3) as r:  # noqa: S310 (localhost only)
            return flatten_lhm(json.load(r))

    def _read_sensors(self) -> dict:
        """-> {cpu_name, cpu_util, cpu_temp, gpu_name, gpu_util, gpu_temp, gpu_hotspot}; empty dict if nothing answers."""
        errs = []
        if self.sensors in ("auto", "afterburner"):
            try:
                e, gpus = self._ab.read()
                g = self.gpu_index
                self.source, self.last_lhm_error = "afterburner", ""
                return dict(
                    cpu_name="CPU", cpu_util=ab_pick(e, None, "cpu", "usage"),
                    cpu_temp=ab_pick(e, None, "cpu", "temperature"),
                    gpu_name=gpus[g] if g < len(gpus) else "GPU", gpu_util=ab_pick(e, g, "gpu", "usage", avoid=("memory", "vram", "fan")),
                    gpu_temp=ab_pick(e, g, "gpu", "temperature", avoid=("hot", "junction", "memory", "vrm", "hbm")),
                    gpu_hotspot=ab_pick(e, g, "gpu", "hot") or ab_pick(e, g, "gpu", "junction"))
            except (OSError, ValueError, struct.error) as ex:
                errs.append(f"Afterburner: {ex}")
        if self.sensors in ("auto", "lhm"):
            try:
                s = self._lhm()
                ccd = [parse_value(v) for p, n, v in s if "ccd" in n.lower() and "temperatures" in [x.lower() for x in p]
                       and any(h in " ".join(p).lower() for h in CPU_HW)]
                self.source, self.last_lhm_error = "lhm", ""
                return dict(
                    cpu_name=hw_name(s, ("ryzen", "intel core")) or "CPU", cpu_util=None,
                    cpu_temp=_avg(ccd) if any(x is not None for x in ccd) else pick(
                        s, CPU_HW, "Temperatures", ("Core (Tctl/Tdie)", "CPU Package", "Tctl", "Core Max", "Package")),
                    gpu_name=hw_name(s, ("radeon", "geforce")) or "GPU",
                    gpu_util=pick(s, GPU_HW, "Load", ("GPU Core", "D3D 3D", "GPU")),
                    gpu_temp=pick(s, GPU_HW, "Temperatures", ("GPU Core", "GPU Temperature")),
                    gpu_hotspot=pick(s, GPU_HW, "Temperatures", ("GPU Hot Spot", "Hot Spot", "Junction")))
            except Exception as ex:  # LHM not running / not enabled
                errs.append(f"LibreHardwareMonitor: {ex}")
        self.source, self.last_lhm_error = "", "; ".join(errs)
        return {}

    def _skip_nics(self) -> set[str]:
        """NICs left out of the network totals. The address scan costs ~14 ms, so it is redone at most once a minute."""
        cached = getattr(self, "_skip_cache", None)
        if cached and time.monotonic() - cached[0] < 60:
            return cached[1]
        skip = self._scan_skip_nics()
        self._skip_cache = (time.monotonic(), skip)
        return skip

    def _scan_skip_nics(self) -> set[str]:
        skip = set(self.net_exclude)
        try:
            for nic, addrs in psutil.net_if_addrs().items():
                if any(a.address.startswith("192.168.15.") for a in addrs if a.family == socket.AF_INET):
                    skip.add(nic)  # the Kindle's USB-network adapter: its own frame traffic is not "your" network use
        except Exception:
            pass
        return skip

    def sample(self) -> Sample:
        sv = self._read_sensors()
        ok = bool(sv)

        now = time.time()
        vm = psutil.virtual_memory()
        rx = tx = 0
        skip = self._skip_nics()
        for nic, io in psutil.net_io_counters(pernic=True).items():
            if nic not in skip:
                rx, tx = rx + io.bytes_recv, tx + io.bytes_sent
        down = up = 0.0
        if self._net:
            dt = max(0.001, now - self._net[0])
            down, up = max(0.0, rx - self._net[1]) / dt / 1024, max(0.0, tx - self._net[2]) / dt / 1024
        self._net = (now, rx, tx)
        self._net_hist.append((down, up))  # the number on screen is the mean of the last few samples (~ one repaint)
        down_avg = sum(d for d, _ in self._net_hist) / len(self._net_hist)
        up_avg = sum(u for _, u in self._net_hist) / len(self._net_hist)

        if sv.get("gpu_util") is None:
            sv["gpu_util"] = self._gpu.read()  # Windows counters: no Afterburner "GPU usage" needed
        cpu_now, gpu_now = sv.get("cpu_temp"), sv.get("gpu_temp")
        self._raw_ct.append(cpu_now)
        self._raw_gt.append(gpu_now)
        cpu_util = sv.get("cpu_util")
        if cpu_util is None:
            cpu_util = psutil.cpu_percent()
        else:
            psutil.cpu_percent()  # keep psutil's interval baseline fresh for fallback samples

        smp = Sample(
            t=now, host=socket.gethostname(), sensors_ok=ok,
            cpu_name=sv.get("cpu_name", "CPU"), cpu_util=cpu_util,
            cpu_temp=_avg(self._raw_ct), cpu_temp_now=cpu_now,
            gpu_name=sv.get("gpu_name", "GPU"),
            gpu_util=sv.get("gpu_util"),
            gpu_temp=_avg(self._raw_gt), gpu_temp_now=gpu_now,
            gpu_hotspot=sv.get("gpu_hotspot"),
            ram_pct=vm.percent, ram_used_gb=(vm.total - vm.available) / 2**30, ram_total_gb=vm.total / 2**30,
            net_down_kbs=down_avg, net_up_kbs=up_avg)
        h = self.history
        h["cpu_util"].append(smp.cpu_util); h["gpu_util"].append(smp.gpu_util)
        h["cpu_temp"].append(smp.cpu_temp); h["gpu_temp"].append(smp.gpu_temp)
        h["ram"].append(smp.ram_pct); h["down"].append(down); h["up"].append(up)
        return smp
