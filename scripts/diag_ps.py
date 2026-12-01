"""Temporary CI diagnostic (never merged): time the shortcut test's own PowerShell calls, alone
and while the backend test suite runs, to find why the test takes 12-27 s and sometimes 60+ s."""

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from chembook3d import launcher, shortcut

PS = shutil.which("powershell")
TMP = Path(tempfile.mkdtemp())
TARGET = str(shortcut.base_python(windowless=True))
ARGS = f'-I "{Path(launcher.__file__)}"'
ICON = str(shortcut.ASSETS / "chembook3d.ico")


def timed(label, fn):
    start = time.perf_counter()
    try:
        fn()
        code = "ok"
    except Exception as e:  # noqa: BLE001
        code = type(e).__name__
    took = time.perf_counter() - start
    print(f"{time.strftime('%H:%M:%S')} {label:<22} {took:7.2f} s  {code}", flush=True)


def ps(script, stdin=subprocess.DEVNULL):
    subprocess.run([PS, "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                   stdin=stdin, timeout=120, check=True)


def one_round(tag, i):
    link = TMP / f"{tag}{i}.lnk"
    plain = TMP / f"{tag}{i}-plain.lnk"
    timed(f"{tag} ps 1", lambda: ps("1"))
    timed(f"{tag} lnk notepad", lambda: ps(
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{plain}'); "
        "$s.TargetPath = 'C:\\Windows\\notepad.exe'; $s.Save()"))
    timed(f"{tag} write_lnk", lambda: shortcut.write_lnk(PS, str(link), TARGET, ARGS, str(launcher.REPO), ICON))
    timed(f"{tag} lnk no icon", lambda: ps(
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{TMP / f'{tag}{i}-noicon.lnk'}'); "
        f"$s.TargetPath = '{TARGET}'; $s.WorkingDirectory = '{launcher.REPO}'; $s.Save()"))
    timed(f"{tag} read back", lambda: ps(
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{link}'); $s.TargetPath"))
    timed(f"{tag} folders", lambda: shortcut.windows_folders(PS))


if __name__ == "__main__":
    mode = sys.argv[1]
    print("target", TARGET, "icon", ICON, "repo", launcher.REPO)
    if mode == "idle":
        for i in range(5):
            one_round("idle", i)
    elif mode == "suite":
        suite = subprocess.Popen(
            ["uv", "run", "pytest", "-W", "error", "-n", "auto", "-q", "-p", "no:cacheprovider",
             "--durations=10"],
            stdout=open("suite.log", "w"), stderr=subprocess.STDOUT,
        )
        i = 0
        while suite.poll() is None:
            one_round("suite", i)
            i += 1
            time.sleep(3)
        print("suite exit", suite.returncode)
        print(Path("suite.log").read_text(errors="replace")[-2500:])
