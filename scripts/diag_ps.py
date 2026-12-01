"""Temporary CI diagnostic (never merged): how long Windows PowerShell 5.1 takes to start and to
write a .lnk, idle, under synthetic CPU load, and while the backend test suite runs."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PS = shutil.which("powershell")
PWSH = shutil.which("pwsh")
TMP = Path(tempfile.mkdtemp())
LNK = (
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{0}'); "
    "$s.TargetPath = 'C:\\Windows\\notepad.exe'; $s.Save()"
)


def timed(label, argv, timeout=120):
    start = time.perf_counter()
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        code = r.returncode
    except subprocess.TimeoutExpired:
        code = "TIMEOUT"
    took = time.perf_counter() - start
    print(f"{time.strftime('%H:%M:%S')} {label:<14} {took:7.2f} s  rc={code}", flush=True)
    return took


def one_round(tag, i):
    timed(f"{tag} cmd", ["cmd", "/c", "exit"])
    timed(f"{tag} ps 1", [PS, "-NoProfile", "-NonInteractive", "-Command", "1"])
    timed(f"{tag} ps lnk", [PS, "-NoProfile", "-NonInteractive", "-Command", LNK.format(TMP / f"{tag}{i}.lnk")])
    if PWSH:
        timed(f"{tag} pwsh 1", [PWSH, "-NoProfile", "-NonInteractive", "-Command", "1"])


def burn():
    while True:
        pass


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "idle":
        print("cpus", os.cpu_count())
        for i in range(6):
            one_round("idle", i)
    elif mode == "burn":
        procs = [subprocess.Popen([sys.executable, __file__, "spin"]) for _ in range(os.cpu_count() or 4)]
        try:
            for i in range(6):
                one_round("burn", i)
        finally:
            for p in procs:
                p.kill()
    elif mode == "spin":
        burn()
    elif mode == "suite":
        suite = subprocess.Popen(
            ["uv", "run", "pytest", "-W", "error", "-n", "auto", "-q", "-p", "no:cacheprovider"],
            stdout=open("suite.log", "w"), stderr=subprocess.STDOUT,
        )
        i = 0
        while suite.poll() is None:
            one_round("suite", i)
            i += 1
            time.sleep(5)
        print("suite exit", suite.returncode)
        print(Path("suite.log").read_text(errors="replace")[-3000:])
