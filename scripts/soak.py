"""Read-only soak sampler: watches a running `inkdock serve` process from the outside and appends one CSV line per sample.

    .venv/Scripts/python.exe scripts/soak.py --seconds 86400 --out logs/soak-pc.csv
    .venv/bin/python scripts/soak.py --seconds 172800 --out logs/soak-mac.csv

It finds the server by command line (or --pid), never touches it, and prints the leak thresholds on exit. The first --warmup seconds
(default 2 h) are left out of the verdict.
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

import psutil

# Treat as a leak or a problem when exceeded (see the second review, section f).
MAX_RSS_GROWTH_MB_PER_DAY = 5.0
MAX_HANDLE_GROWTH_PER_DAY = 50.0
MAX_THREADS = 30
MAX_IDLE_CPU_PCT = {"win32": 2.0, "darwin": 1.0}

FIELDS = ["time", "pid", "cpu_pct", "rss_mb", "threads", "handles"]


def find_server() -> psutil.Process | None:
    for p in psutil.process_iter(["cmdline"]):
        cmd = " ".join(p.info.get("cmdline") or [])
        if "inkdock" in cmd and "serve" in cmd and "--wired" in cmd and "soak" not in cmd:
            # the venv launcher and its child both match; the child (no children of its own) is the real server
            try:
                if not any("inkdock" in " ".join(c.cmdline()) for c in p.children()):
                    return p
            except psutil.Error:
                continue
    return None


def sample_row(p: psutil.Process) -> dict:
    handles = p.num_handles() if hasattr(p, "num_handles") else p.num_fds()
    return {"time": int(time.time()), "pid": p.pid, "cpu_pct": round(p.cpu_percent(None), 2),
            "rss_mb": round(p.memory_info().rss / 2**20, 1), "threads": p.num_threads(), "handles": handles}


def verdict(rows: list[dict], warmup_s: float, platform: str = sys.platform) -> list[str]:
    """Problems found in the rows after the warm-up; empty means the soak is clean. Pure, so it is testable."""
    if not rows:
        return ["no samples"]
    t0 = rows[0]["time"]
    kept = [r for r in rows if r["time"] - t0 >= warmup_s]
    if len(kept) < 2:
        return ["not enough samples after the warm-up to judge"]
    days = max((kept[-1]["time"] - kept[0]["time"]) / 86400.0, 1e-9)
    problems = []
    rss = (kept[-1]["rss_mb"] - kept[0]["rss_mb"]) / days
    if rss > MAX_RSS_GROWTH_MB_PER_DAY:
        problems.append(f"RSS grows {rss:.1f} MB/day (limit {MAX_RSS_GROWTH_MB_PER_DAY})")
    handles = (kept[-1]["handles"] - kept[0]["handles"]) / days
    if platform == "win32" and handles > MAX_HANDLE_GROWTH_PER_DAY:
        problems.append(f"handles grow {handles:.0f}/day (limit {MAX_HANDLE_GROWTH_PER_DAY:.0f})")
    if max(r["threads"] for r in kept) > MAX_THREADS:
        problems.append(f"threads peaked at {max(r['threads'] for r in kept)} (limit {MAX_THREADS})")
    limit = MAX_IDLE_CPU_PCT.get(platform, 2.0)
    median = sorted(r["cpu_pct"] for r in kept)[len(kept) // 2]
    if median > limit:
        problems.append(f"median CPU {median}% of a core (limit {limit}%; only meaningful if the Kindle was idle)")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=86400)
    ap.add_argument("--every", type=float, default=60)
    ap.add_argument("--warmup", type=float, default=7200)
    ap.add_argument("--pid", type=int)
    ap.add_argument("--out", default="logs/soak.csv")
    a = ap.parse_args(argv)
    p = psutil.Process(a.pid) if a.pid else find_server()
    if p is None:
        print("no `inkdock serve --wired` process found (start the server, or pass --pid)", file=sys.stderr)
        return 2
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    new = not out.exists()
    rows: list[dict] = []
    p.cpu_percent(None)
    end = time.time() + a.seconds
    with out.open("a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, FIELDS)
        if new:
            w.writeheader()
        try:
            while time.time() < end:
                time.sleep(a.every)
                try:
                    row = sample_row(p)
                except psutil.Error:
                    print("the server process went away; stopping", file=sys.stderr)
                    break
                rows.append(row)
                w.writerow(row)
                fh.flush()
        except KeyboardInterrupt:
            pass
    problems = verdict(rows, a.warmup)
    print("soak clean" if not problems else "soak problems:\n  " + "\n  ".join(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
