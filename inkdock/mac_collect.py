"""Mac telemetry snapshot (psutil + pmset/sysctl/ioreg; no sudo, no private APIs).

The Mac path is static (frames are pushed while the Kindle is a USB drive), so this takes ONE reading when asked
instead of keeping a history like the PC `Collector`. Anything macOS will not give without sudo (CPU/GPU temperature,
GPU load) is deliberately not attempted; thermal pressure stands in for temperature.
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
from dataclasses import dataclass, field

import psutil


@dataclass
class MacSample:
    t: float
    chip: str
    cpu_util: float
    cores: list[float]                 # per logical core, %
    ram_pct: float
    ram_used_gb: float
    ram_total_gb: float
    pressure: str                      # Normal | Warning | Critical (the same signal Activity Monitor graphs)
    swap_used_gb: float
    swap_total_gb: float
    batt_pct: float | None             # None on a desktop Mac
    batt_state: str                    # charging | discharging | charged | ac | ""
    batt_minutes: int | None
    batt_cycles: int | None
    batt_health: float | None          # % of design capacity
    disk_free_gb: float
    disk_total_gb: float
    uptime_s: float
    thermal: str                       # Nominal | Fair | Serious | Critical
    net_down_gb: float                 # since boot
    net_up_gb: float
    top: list[tuple[str, float]] = field(default_factory=list)   # (app, MB of memory), largest first
    gpu_util: float | None = None      # % (IOAccelerator)
    die_temp: float | None = None      # °C mean of the SoC die sensors
    die_temp_max: float | None = None
    fans: list[tuple[float, float, float]] = field(default_factory=list)   # (rpm, min, max) per fan
    charger_w: int | None = None       # rated wattage of the connected power adapter; None when unplugged
    power_in_w: float | None = None    # what the Mac is drawing from the adapter right now, when macOS reports it
    system_w: float | None = None      # what the whole Mac is using right now


def _run(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _app_name(name: str) -> str:
    """'Arc Helper (Renderer)' -> 'Arc': roll helper processes up into their app."""
    return re.sub(r"\s+Helper.*$", "", name).strip() or name


def _app_label(pid: int) -> str | None:
    """The app a process belongs to: the outermost .app in its path ('Arc Helper' -> 'Arc'), else its name."""
    try:
        proc = psutil.Process(pid)
        name = proc.name()
        try:
            m = re.search(r"/([^/]+)\.app(?:/|$)", proc.exe())
            if m:
                return m.group(1)
        except (psutil.Error, OSError):
            pass
    except (psutil.Error, OSError):
        return None
    if name.startswith("com.apple.Virtualization"):
        return "Virtual Machine"
    return _app_name(name)


_TOP_LINE = re.compile(r"^\s*(\d+)\s+(\d+(?:\.\d+)?)([KMGT])[+-]?\s*$")


def parse_top(text: str) -> list[tuple[int, float]]:
    """`top -stats pid,mem` rows -> [(pid, MB)]."""
    scale = {"K": 1 / 1024, "M": 1.0, "G": 1024.0, "T": 1024.0 * 1024}
    out = []
    for line in text.splitlines():
        m = _TOP_LINE.match(line)
        if m:
            out.append((int(m.group(1)), float(m.group(2)) * scale[m.group(3)]))
    return out


_cpu_t = 0.0


def _cpu_cores() -> list[float]:
    """Per-core load since the previous call (no 1 s blocking measurement). A call more than 5 s after the last one is primed with a
    short wait first, so the figure still describes 'now' rather than the average over a long gap."""
    global _cpu_t
    now = time.monotonic()
    if now - _cpu_t > 5.0:
        psutil.cpu_percent(percpu=True)
        time.sleep(0.3)
    _cpu_t = time.monotonic()
    return psutil.cpu_percent(percpu=True)


_top_cache: tuple[float, int, list] | None = None


def top_processes(n: int = 3) -> list[tuple[str, float]]:
    """Cached for 15 s: `top` + app lookups take ~0.5 s and the biggest memory users do not change faster than that."""
    global _top_cache
    now = time.monotonic()
    if _top_cache and _top_cache[1] == n and now - _top_cache[0] < 15.0:
        return _top_cache[2]
    res = _top_processes(n)
    _top_cache = (now, n, res)
    return res


def _top_processes(n: int = 3) -> list[tuple[str, float]]:
    """Top apps by memory (MB, the footprint `top` reports, as in Activity Monitor), helpers rolled up into their app."""
    usage: dict[str, float] = {}
    for pid, mb in parse_top(_run("/usr/bin/top", "-l", "1", "-o", "mem", "-n", "60", "-stats", "pid,mem")):
        label = _app_label(pid)
        if label and label != "kernel_task":
            usage[label] = usage.get(label, 0.0) + mb
    return sorted(usage.items(), key=lambda kv: -kv[1])[:n]


# Slow-changing readings are cached so a sample inside the window spawns nothing for them (each spawn is a wakeup and
# battery). CPU, GPU and the top-apps list keep their own, shorter cadence.
SLOW_TTL = 60.0
_cache: dict[str, tuple[float, object]] = {}


def _cached(key: str, ttl: float, fn):
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    value = fn()
    _cache[key] = (now, value)
    return value


BATTERY_EXPORT_EVERY = 900     # the calendar exporter's interval on battery (it runs every 300 s on the charger)


def _read_on_battery() -> bool:
    try:
        b = psutil.sensors_battery()          # no spawn
    except (OSError, psutil.Error, AttributeError):
        return False
    return b is not None and b.power_plugged is False


def on_battery() -> bool:
    """True when this is a Mac running on its battery (a desktop Mac, a charger, or any other OS: False). Cached 30 s; spawns nothing."""
    if sys.platform != "darwin":
        return False
    return bool(_cached("on_battery", 30.0, _read_on_battery))


def _chip() -> str:
    """The CPU brand string never changes while the process runs: one sysctl, ever."""
    return _cached("chip", float("inf"), lambda: _run("sysctl", "-n", "machdep.cpu.brand_string").strip() or "Mac")


def _swap() -> tuple[float, float]:
    try:
        sw = psutil.swap_memory()          # no spawn
    except (OSError, psutil.Error):
        return 0.0, 0.0
    return sw.used / 2**30, sw.total / 2**30


def _pressure() -> str:
    def read() -> str:
        lvl = _run("sysctl", "-n", "kern.memorystatus_vm_pressure_level").strip()
        return {"1": "Normal", "2": "Warning", "4": "Critical"}.get(lvl, "Normal")
    return _cached("pressure", SLOW_TTL, read)


def _thermal() -> str:
    return _cached("thermal", SLOW_TTL, _read_thermal)


def _read_thermal() -> str:
    out = _run("pmset", "-g", "therm").lower()
    if "no thermal warning" in out and "no performance warning" in out:
        return "Nominal"
    m = re.search(r"cpu_scheduler_limit\s*=\s*(\d+)", out)
    if m:
        lim = int(m.group(1))
        return "Fair" if lim >= 80 else "Serious" if lim >= 40 else "Critical"
    return "Fair"


def _battery_io() -> str:
    """ONE `ioreg` of the smart battery, shared by the battery and power readers."""
    return _cached("battery_io", SLOW_TTL, lambda: _run("ioreg", "-r", "-c", "AppleSmartBattery", "-w0"))


def _battery() -> tuple[float | None, str, int | None, int | None, float | None]:
    return _cached("battery", SLOW_TTL, _read_battery)


def _read_battery() -> tuple[float | None, str, int | None, int | None, float | None]:
    b = psutil.sensors_battery()
    if b is None:
        return None, "", None, None, None
    out = _run("pmset", "-g", "batt").lower()
    state = ("charging" if "; charging" in out else "charged" if "charged" in out else
             "ac" if "ac power" in out and "discharging" not in out else "discharging")
    mins = None if b.secsleft in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN) else int(b.secsleft // 60)
    io = _battery_io()
    cyc = re.search(r'"CycleCount" = (\d+)', io)
    full = re.search(r'"AppleRawMaxCapacity" = (\d+)', io) or re.search(r'"FullChargeCapacity"=(\d+)', io)
    design = re.search(r'"DesignCapacity" = (\d+)', io) or re.search(r'"DesignCapacity"=(\d+)', io)
    health = round(100 * int(full.group(1)) / int(design.group(1)), 0) if full and design and int(design.group(1)) else None
    return b.percent, state, mins, int(cyc.group(1)) if cyc else None, health


def parse_power(io: str, profiler: str = "") -> tuple[int | None, float | None, float | None]:
    """(adapter watts, watts from the wall, system watts) out of `ioreg -c AppleSmartBattery` text.
    Adapter watts is None unless an adapter is connected."""
    def mw(key: str) -> float | None:
        m = re.search(rf'"{key}"\s*=\s*(\d+)', io)
        return int(m.group(1)) / 1000 if m and int(m.group(1)) < 10**9 else None   # huge values are unsigned-negative noise
    connected = re.search(r'"ExternalConnected"\s*=\s*Yes', io) is not None
    watts = None
    if connected:
        block = re.search(r'"AdapterDetails"\s*=\s*\{([^}]*)\}', io)
        m = re.search(r'"Watts"\s*=\s*(\d+)', block.group(1)) if block else None
        m = m or re.search(r"Wattage \(W\):\s*(\d+)", profiler)
        watts = int(m.group(1)) if m else None
    return watts, (mw("SystemPowerIn") if connected else None), mw("SystemLoad")


def _power() -> tuple[int | None, float | None, float | None]:
    return _cached("power", SLOW_TTL, _read_power)


def _read_power() -> tuple[int | None, float | None, float | None]:
    io = _battery_io()
    prof = _run("system_profiler", "SPPowerDataType") if re.search(r'"ExternalConnected"\s*=\s*Yes', io) and "Watts" not in io else ""
    return parse_power(io, prof)


def sample(top_n: int = 3) -> MacSample:
    cores = _cpu_cores()
    top = top_processes(top_n)
    vm, du, net = psutil.virtual_memory(), psutil.disk_usage("/"), psutil.net_io_counters()
    swap_used, swap_total = _swap()
    pct, state, mins, cyc, health = _battery()
    charger_w, power_in_w, system_w = _power()
    from . import mac_sensors
    temps = mac_sensors.temperatures()
    return MacSample(
        gpu_util=mac_sensors.gpu_util(), die_temp=temps.get("die"), die_temp_max=temps.get("die_max"), fans=mac_sensors.fans(),
        t=time.time(), chip=_chip(),
        cpu_util=sum(cores) / len(cores) if cores else 0.0, cores=cores,
        ram_pct=vm.percent, ram_used_gb=(vm.total - vm.available) / 2**30, ram_total_gb=vm.total / 2**30,
        pressure=_pressure(), swap_used_gb=swap_used, swap_total_gb=swap_total,
        batt_pct=pct, batt_state=state, batt_minutes=mins, batt_cycles=cyc, batt_health=health,
        disk_free_gb=du.free / 1e9, disk_total_gb=du.total / 1e9, uptime_s=time.time() - psutil.boot_time(),
        thermal=_thermal(), net_down_gb=net.bytes_recv / 2**30, net_up_gb=net.bytes_sent / 2**30, top=top,
        charger_w=charger_w, power_in_w=power_in_w, system_w=system_w)
