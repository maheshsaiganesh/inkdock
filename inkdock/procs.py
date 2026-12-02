"""The busiest apps right now, for the stats view when no game is running (PC Performance, idle layout).

Apps are grouped by executable name (a browser is dozens of processes) and ranked by CPU, then by memory. CPU is the share of the
whole machine, like Task Manager. psutil keeps its Process objects between calls, so the first sample after a pause has no CPU
baseline (it ranks by memory) and every later one is real.
"""
from __future__ import annotations

import psutil

SKIP = {"system idle process", "system", "registry", "memory compression", "secure system"}


def top(n: int = 6) -> list[tuple[str, float, int]]:
    """[(app name, cpu % of the machine, resident bytes)] busiest first, at most `n`."""
    ncpu = psutil.cpu_count() or 1
    apps: dict[str, list] = {}
    for p in psutil.process_iter(["name"]):
        name = (p.info.get("name") or "").strip()
        if not name or name.lower() in SKIP:
            continue
        try:
            cpu = p.cpu_percent(None) / ncpu
            rss = p.memory_info().rss
        except psutil.Error:
            continue
        key = name.lower()
        row = apps.setdefault(key, [name[:-4] if key.endswith(".exe") else name, 0.0, 0])
        row[1] += cpu
        row[2] += rss
    ranked = sorted(apps.values(), key=lambda r: (round(r[1], 1), r[2]), reverse=True)
    return [(name, cpu, rss) for name, cpu, rss in ranked[:n]]
