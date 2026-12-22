"""Diagnostic only: twice a second, times a flushed write and a file create+delete on C: and D:,
a fixed piece of CPU work, and notes the busiest processes, while the UI tests run."""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

import psutil

out = Path(sys.argv[1])
dirs = {"C": Path(tempfile.gettempdir()), "D": Path(os.environ["RUNNER_TEMP"])}
names: dict[int, tuple[str, float]] = {}


def flushed_write(folder: Path) -> float:
    start = time.perf_counter()
    path = folder / "chembook3d-probe.tmp"
    with path.open("wb") as f:
        f.write(b"x" * 4096)
        f.flush()
        os.fsync(f.fileno())
    path.unlink()
    return time.perf_counter() - start


def cpu() -> float:
    start = time.perf_counter()
    sum(range(300_000))
    return time.perf_counter() - start


def busiest(elapsed: float) -> list:
    used = []
    for p in psutil.process_iter(["pid", "name", "cpu_times"]):
        t = p.info["cpu_times"]
        if not t or not p.info["pid"]:
            continue
        total = t.user + t.system
        before = names.get(p.info["pid"])
        names[p.info["pid"]] = (p.info["name"], total)
        if before and before[0] == p.info["name"]:
            used.append((round(100 * (total - before[1]) / elapsed), p.info["name"]))
    return [f"{n}:{c}" for c, n in sorted(used, reverse=True)[:4] if c > 4]


last = time.time()
busiest(1)
io = psutil.disk_io_counters(perdisk=True)
with out.open("w") as log:
    while not (Path(os.environ["RUNNER_TEMP"]) / "probe.stop").exists():
        time.sleep(0.5)
        row = {"t": round(time.time(), 2)}
        for name, folder in dirs.items():
            row[name] = round(flushed_write(folder), 3)
        row["cpu"] = round(cpu(), 4)
        now = time.time()
        row["load"] = psutil.cpu_percent()
        row["top"] = busiest(now - last)
        row["free_mb"] = psutil.virtual_memory().available >> 20
        new = psutil.disk_io_counters(perdisk=True)
        row["io"] = {
            k: [
                v.write_count - io[k].write_count,
                (v.write_bytes - io[k].write_bytes) >> 10,
                v.read_count - io[k].read_count,
                (v.read_bytes - io[k].read_bytes) >> 10,
            ]
            for k, v in new.items()
            if k in io
        }
        io, last = new, now
        log.write(json.dumps(row) + "\n")
        log.flush()
