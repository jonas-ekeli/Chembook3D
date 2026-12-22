"""The tools for local calculations on this computer (D213, FR-LOC-01).

On the user's request the app downloads micromamba (pinned by SHA-256, like the cloud xtb
binaries of `cloud_templates.py`) and creates a private environment from conda-forge with
exactly the packages listed in `assets/local-tools/<platform>.txt` (Psi4, tblite, geomeTRIC,
dftd4, s-dftd3, gCP; made by `scripts/make_local_tools_lock.py`). Nothing needs an account and
nothing is added to the investigation or to the Chembook3D repository.

The folder is `<data dir>/tools` (``%LOCALAPPDATA%\\chembook3d\\tools`` on Windows,
``~/.local/share/chembook3d/tools`` on Linux), or `<config dir>/tools` when
CHEMBOOK3D_CONFIG_DIR is set (tests), or CHEMBOOK3D_TOOLS_DIR. It holds:
- ``micromamba[.exe]`` and ``install.log``;
- ``env/``: the environment; ``env/chembook3d-tools.json`` says which package list made it;
- ``local.json``: cores and memory a job may use on this computer;
- ``local-jobs.lock``: held by the running job, so jobs run one after another.

An update builds ``env-new/`` beside the old environment and swaps it in only when it works.

D237: MACE-OMOL-0, optional, is a third install in ``mace/``: an environment of its own (the same
tools plus PyTorch on the CPU, ASE, Sella and mace-torch, from `assets/local-tools/mace-*`) and
the model file, which the user downloads from the MACE authors' GitHub release after accepting
its licence (the Academic Software License, non-commercial). The model is never part of
Chembook3D (GPL-3.0) and needs no account. Jobs with the method `mace-omol` run in that
environment's Python.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from platformdirs import user_data_dir

from chembook3d import settings as app_settings
from chembook3d.services.records import RecordError

MICROMAMBA_VERSION = "2.10.0-0"
MICROMAMBA_URL = (
    "https://github.com/mamba-org/micromamba-releases/releases/download/"
    f"{MICROMAMBA_VERSION}/micromamba-{{platform}}"
)
# The binaries are conda-forge's micromamba 2.10.0 build 0. For Linux, upstream replaced the file of
# this release on 2026-12-18: the same binary with the build machine's path in it, where OpenSSL
# looks for its configuration, changed to /opt/micromamba-unrelocated-prefix, which only root can
# create (micromamba-releases commit 46a25b9). Doing that replacement on the conda-forge package's
# binary (SHA-256 701f39c0..., pinned here before) gives exactly the hash below.
MICROMAMBA_SHA256 = {
    "win-64": "f8b4284bd4eb1134122eaf93b3ea6c7be567e596de5829e1a6f478e34e41974a",
    "linux-64": "443d1d661dae658b6759b11202ab3f914678e4a0fff571d27c0d574182d1b520",
}
LOCKS = Path(__file__).parent / "assets" / "local-tools"

# D216: g-xTB, optional, from the Grimme group's binaries (an xtb 6.7.1 build with `--gxtb`;
# GPL-3.0), pinned to one commit of github.com/grimme-lab/g-xtb and checked by SHA-256. It is
# not on conda-forge, so it has its own install beside the environment.
GXTB_VERSION = "6.7.1-gxtb-140526"
GXTB_COMMIT = "23f81c2db64fa4272c25b86f8776ce862aeb59e2"
GXTB_URL = "https://raw.githubusercontent.com/grimme-lab/g-xtb/{commit}/binaries/{file}"
GXTB = {
    "linux-64": (
        "xtb-6.7.1-gxtb-140526-linux-x86_64.tar.xz",
        "cdfb81164f8d3300fc451dbbf2414528b533e71f7a30ec824b564cd30d6d9e5c",
        "xtb-6.7.1/bin/xtb",
    ),
    "win-64": (
        "xtb-6.7.1-gxtb-140526-windows-x86_64.zip",
        "fa6d6491b38d895196e2312c6ce34b74e60cd974f9c01da6c3ee567b3ca41830",
        "xtb-bleed-windows/bin/xtb.exe",
    ),
}
GXTB_MARKER = "chembook3d-gxtb.json"
# D318, A233: CREST 3.0.2 from conda-forge, in the Linux tools environment only (the lock file
# `linux-64.txt`). An environment installed before it was added has no `crest` until the tools
# are updated (`up_to_date` is false, the list's hash differing).
CREST_VERSION = "3.0.2"
CREST_PLATFORMS = ("linux-64",)
# A233-4: set to the reason when a CREST release crashes with g-xTB, which then shows greyed.
# Trial 2026-12-17: conda-forge 3.0.2 and the GitHub release 3.0.2 both ran g-xTB through the
# first ANCopt stages on butanol (the 2026-12-15 crash did not show), so it is offered.
CREST_GXTB_BLOCKED: str | None = None
CREST_NO_WINDOWS = (
    "CREST does not run on native Windows. Run Chembook inside WSL (Windows Subsystem for "
    "Linux), where it runs on this computer, or use the Claude Code cloud session (Q168)."
)
# D237: MACE-OMOL-0 (mace-torch's `mace_omol`), its model file pinned by SHA-256.
MACE_VERSION = "mace-omol-0-1"  # bumped when the lists or the model change
MACE_MODEL_FILE = "MACE-omol-0-extra-large-1024.model"
MACE_MODEL_URL = (
    "https://github.com/ACEsuit/mace-foundations/releases/download/mace_omol_0/" + MACE_MODEL_FILE
)
MACE_MODEL_SHA256 = "9b64b4fd5153ca578c694abc57806d8111050de6ff652e695c9b525bc4d36469"
MACE_MODEL_MB = 422
MACE_LICENCE = {
    "name": "Academic Software License (ASL)",
    "url": "https://github.com/gabor1/ASL",
    "summary": "free for academic and other non-commercial use; not part of Chembook3D",
}
MACE_MARKER = "chembook3d-mace.json"
MACE_WHEELS = LOCKS / "mace-wheels.txt"
MACE_CHECK = (
    "import json, sys\n"
    "from importlib import metadata\n"
    "import torch, ase, sella, psi4, geometric\n"
    "from mace.calculators import MACECalculator\n"
    "found = {'python': sys.version.split()[0], 'torch': torch.__version__}\n"
    "found['psi4'] = psi4.__version__\n"
    "for name in ('mace-torch', 'ase', 'sella', 'geometric', 'numpy'):\n"
    "    found[name] = metadata.version(name)\n"
    "print(json.dumps(found))\n"
)
MARKER = "chembook3d-tools.json"
SETTINGS = "local.json"
LOCK_FILE = "local-jobs.lock"
# What the environment is checked for after an install, and whose versions the section shows.
PACKAGES = ("psi4", "tblite", "geometric", "dftd4", "dftd3", "numpy")
CHECK = (
    "import json, sys\n"
    "from importlib import metadata\n"
    "import psi4, tblite.interface, geometric, dftd4.interface, dftd3.interface\n"
    "found = {'python': sys.version.split()[0], 'psi4': psi4.__version__}\n"
    "for name in ('tblite', 'geometric', 'dftd4', 'dftd3', 'numpy'):\n"
    "    found[name] = metadata.version(name)\n"
    "print(json.dumps(found))\n"
)
DOWNLOAD_TIMEOUT = 120


class ToolsError(RecordError):
    pass


def conda_platform() -> str | None:
    """The conda platform of this computer, when the tools are offered for it (Windows and
    Linux on x86-64; macOS is untested, NFR-PORT)."""
    machine = platform.machine().lower()
    if machine not in ("amd64", "x86_64"):
        return None
    if sys.platform == "win32":
        return "win-64"
    if sys.platform.startswith("linux"):
        return "linux-64"
    return None


def tools_dir() -> Path:
    override = os.environ.get("CHEMBOOK3D_TOOLS_DIR")
    if override:
        return Path(override)
    if os.environ.get("CHEMBOOK3D_CONFIG_DIR"):
        return app_settings.config_dir() / "tools"
    return Path(user_data_dir("chembook3d", appauthor=False)) / "tools"


def env_dir() -> Path:
    return tools_dir() / "env"


def lock_path() -> Path:
    return tools_dir() / LOCK_FILE


def package_list(conda: str | None = None) -> Path | None:
    conda = conda or conda_platform()
    if conda is None:
        return None
    path = LOCKS / f"{conda}.txt"
    return path if path.is_file() else None


def list_id(path: Path) -> str:
    """Names the package list an environment was made from (its hash)."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def env_python(env: Path | None = None) -> Path:
    env = env or env_dir()
    return env / "python.exe" if sys.platform == "win32" else env / "bin" / "python"


def env_path_dirs(env: Path | None = None) -> list[Path]:
    """The environment's program folders, first on PATH for a job (Psi4 runs mctc-gcp)."""
    env = env or env_dir()
    if sys.platform == "win32":
        return [
            env,
            env / "Library" / "mingw-w64" / "bin",
            env / "Library" / "usr" / "bin",
            env / "Library" / "bin",
            env / "Scripts",
            env / "bin",
        ]
    return [env / "bin"]


def worker_python(method: str | None = None) -> Path | None:
    """The Python a job runs with: the environment's, or CHEMBOOK3D_LOCAL_PYTHON (tests); a
    MACE method's (D237) is the MACE environment's."""
    if method in MACE_METHODS:
        return mace_python()
    override = os.environ.get("CHEMBOOK3D_LOCAL_PYTHON")
    if override:
        return Path(override)
    python = env_python()
    return python if python.is_file() and (env_dir() / MARKER).is_file() else None


# D237: the methods that run in the MACE environment (`mace-stub` is the tests' stand-in).
MACE_METHODS = {"mace-omol", "mace-stub"}


def mace_dir() -> Path:
    return tools_dir() / "mace"


def mace_python() -> Path | None:
    """The MACE environment's Python, once it and the model are installed (D237);
    CHEMBOOK3D_MACE_PYTHON in tests."""
    override = os.environ.get("CHEMBOOK3D_MACE_PYTHON")
    if override:
        return Path(override)
    python = env_python(mace_dir() / "env")
    return python if python.is_file() and mace_model() is not None else None


def mace_model() -> Path | None:
    """The installed MACE-OMOL-0 model file, or None (CHEMBOOK3D_MACE_MODEL in tests)."""
    if os.environ.get("CHEMBOOK3D_MACE_MODEL"):
        return Path(os.environ["CHEMBOOK3D_MACE_MODEL"])
    if not (mace_dir() / MACE_MARKER).is_file():
        return None
    path = mace_dir() / MACE_MODEL_FILE
    return path if path.is_file() else None


def mace_status() -> dict[str, Any]:
    try:
        marker = json.loads((mace_dir() / MACE_MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        marker = {}
    conda = conda_platform()
    return {
        "supported": conda is not None and (LOCKS / f"mace-{conda}.txt").is_file(),
        "installed": mace_python() is not None,
        "version": marker.get("version"),
        "up_to_date": marker.get("version") == MACE_VERSION,
        "versions": marker.get("versions") or {},
        "licence": MACE_LICENCE,
        "accepted_at": marker.get("licence_accepted"),
        "download_mb": MACE_MODEL_MB,
    }


# ---------- cores and memory ----------


def physical_cores() -> int:
    """Physical cores where the system says, else logical cores halved (hyper-threading)."""
    logical = os.cpu_count() or 1
    try:
        if sys.platform.startswith("linux"):
            seen = set()
            core = package = None
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("physical id"):
                    package = line.split(":")[1].strip()
                elif line.startswith("core id"):
                    core = line.split(":")[1].strip()
                    seen.add((package, core))
            if seen:
                return len(seen)
    except OSError:
        pass
    return max(1, logical // 2) if logical >= 4 else logical


def total_memory_mb() -> int | None:
    try:
        if sys.platform == "win32":
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [
                    ("length", ctypes.c_ulong),
                    ("load", ctypes.c_ulong),
                    ("total", ctypes.c_ulonglong),
                    ("free", ctypes.c_ulonglong),
                    ("page_total", ctypes.c_ulonglong),
                    ("page_free", ctypes.c_ulonglong),
                    ("virtual_total", ctypes.c_ulonglong),
                    ("virtual_free", ctypes.c_ulonglong),
                    ("extended", ctypes.c_ulonglong),
                ]

            status = Status()
            status.length = ctypes.sizeof(Status)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))  # type: ignore[attr-defined]
            return int(status.total // 1_000_000)
        pages = os.sysconf("SC_PHYS_PAGES")
        return int(pages * os.sysconf("SC_PAGE_SIZE") // 1_000_000)
    except (AttributeError, OSError, ValueError):
        return None


def default_cores() -> int:
    """A143: physical cores minus one, so the computer stays usable."""
    return max(1, physical_cores() - 1)


def default_memory_mb() -> int:
    """Half the memory, at most 16 GB, at least 1 GB."""
    total = total_memory_mb() or 4000
    return max(1000, min(16000, total // 2))


@dataclass
class Resources:
    cores: int
    memory_mb: int


def resources() -> Resources:
    data = _local_settings()
    cores, memory = data.get("cores"), data.get("memory_mb")
    return Resources(
        cores=cores if isinstance(cores, int) and cores >= 1 else default_cores(),
        memory_mb=memory if isinstance(memory, int) and memory >= 500 else default_memory_mb(),
    )


def _local_settings() -> dict[str, Any]:
    try:
        data = json.loads((tools_dir() / SETTINGS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_local_settings(data: dict[str, Any]) -> None:
    tools_dir().mkdir(parents=True, exist_ok=True)
    (tools_dir() / SETTINGS).write_text(json.dumps(data), encoding="utf-8")


def save_resources(cores: int | None, memory_mb: int | None) -> Resources:
    """None puts the default back."""
    data = {k: v for k, v in _local_settings().items() if k not in ("cores", "memory_mb")}
    if cores is not None:
        data["cores"] = max(1, min(int(cores), os.cpu_count() or 1))
    if memory_mb is not None:
        data["memory_mb"] = max(500, int(memory_mb))
    _save_local_settings(data)
    return resources()


def calibration() -> dict[str, float]:
    """Seconds per step this computer took, by method, scaled to 70 atoms on 4 cores."""
    found = _local_settings().get("calibration")
    if not isinstance(found, dict):
        return {}
    return {k: float(v) for k, v in found.items() if isinstance(v, int | float) and v > 0}


def save_calibration(method: str, seconds: float) -> None:
    data = _local_settings()
    found = data.get("calibration") if isinstance(data.get("calibration"), dict) else {}
    found[method] = round(seconds, 3)
    data["calibration"] = found
    _save_local_settings(data)


# ---------- installing ----------


@dataclass
class Install:
    """The install or update running in this app, if any (only one at a time)."""

    state: str = "idle"  # idle, running, done, failed
    step: str = ""
    started: float | None = None
    finished: float | None = None
    error: str | None = None
    log: list[str] = field(default_factory=list)


class Installer:
    """Runs the install in a thread of the app; its state is kept in memory. `what` is
    "tools" (the environment) or "gxtb" (D216)."""

    def __init__(self, what: str = "tools") -> None:
        self.what = what
        self.lock = threading.Lock()
        self.current = Install()
        self.thread: threading.Thread | None = None

    def start(self, busy: bool = False, accept: bool = False) -> Install:
        """`busy`: a local job is running, so the environment must not be replaced. `accept`:
        the user accepted MACE-OMOL-0's licence (D237), which its install needs."""
        conda = conda_platform()
        packages = package_list(conda)
        if conda is None or packages is None:
            raise ToolsError("Local calculations are offered on Windows and Linux (x86-64) only")
        if self.what == "gxtb" and conda not in GXTB:
            raise ToolsError("g-xTB is offered on Windows and Linux (x86-64) only")
        if self.what == "mace" and not accept:
            raise ToolsError(
                f"MACE-OMOL-0 is under the {MACE_LICENCE['name']}; accept it to download the model"
            )
        if busy:
            raise ToolsError("Wait for the running local job to finish, or cancel it, first")
        with self.lock:
            if self.current.state == "running":
                return self.current
            self.current = Install(state="running", step="Starting", started=time.time())
            self.thread = threading.Thread(
                target=self._run, args=(conda, packages), name=f"local-{self.what}", daemon=True
            )
            self.thread.start()
            return self.current

    def _say(self, step: str) -> None:
        with self.lock:
            self.current.step = step
            self.current.log.append(step)

    def _run(self, conda: str, packages: Path) -> None:
        try:
            if self.what == "gxtb":
                install_gxtb(conda, self._say)
            elif self.what == "mace":
                install_mace(conda, self._say)
            else:
                install(conda, packages, self._say)
        except Exception as exc:  # noqa: BLE001 - shown in the settings section
            with self.lock:
                self.current.state = "failed"
                self.current.error = str(exc) or type(exc).__name__
                self.current.finished = time.time()
            return
        with self.lock:
            self.current.state = "done"
            self.current.step = "Installed"
            self.current.finished = time.time()

    def wait(self, timeout: float | None = None) -> None:
        thread = self.thread
        if thread is not None:
            thread.join(timeout)


def _download(url: str, target: Path, sha256: str) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "chembook3d"})
    digest = hashlib.sha256()
    part = target.with_name(target.name + ".part")
    with (
        urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response,
        part.open("wb") as fh,
    ):  # noqa: S310 - pinned https address
        while chunk := response.read(1 << 20):
            digest.update(chunk)
            fh.write(chunk)
    if digest.hexdigest() != sha256:
        part.unlink(missing_ok=True)
        raise ToolsError(f"The download of {url} does not match its pinned SHA-256")
    os.replace(part, target)


def gxtb_dir() -> Path:
    return tools_dir() / "gxtb"


def gxtb_binary() -> Path | None:
    """The installed g-xTB program (`CHEMBOOK3D_GXTB` in tests), or None."""
    if os.environ.get("CHEMBOOK3D_GXTB"):
        return Path(os.environ["CHEMBOOK3D_GXTB"])
    try:
        marker = json.loads((gxtb_dir() / GXTB_MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    path = gxtb_dir() / marker.get("binary", "")
    return path if path.is_file() else None


def on_windows() -> bool:
    """Native Windows (not WSL, which is Linux); the tests patch this."""
    return sys.platform == "win32"


def crest_binary() -> Path | None:
    """The CREST program of the tools environment (`CHEMBOOK3D_CREST` in tests), or None."""
    if os.environ.get("CHEMBOOK3D_CREST"):
        return Path(os.environ["CHEMBOOK3D_CREST"])
    if conda_platform() not in CREST_PLATFORMS or not (env_dir() / MARKER).is_file():
        return None
    path = env_dir() / "bin" / "crest"
    return path if path.is_file() else None


def crest_status() -> dict[str, Any]:
    """D318, FR-LOC-26: whether CREST runs on this computer, and per level why not. `levels`
    lists GFN2-xTB and g-xTB with `available` and, when not, the `reason`."""
    windows = on_windows()
    linux = conda_platform() in CREST_PLATFORMS or bool(os.environ.get("CHEMBOOK3D_CREST"))
    gxtb = gxtb_binary() is not None
    found = crest_binary()
    installed = worker_python() is not None
    reason: str | None = None
    if windows:
        reason = CREST_NO_WINDOWS
    elif not linux:
        reason = "CREST on this computer is offered on Linux (x86-64) only."
    elif not installed:
        reason = "The tools for local calculations are not installed: install them in Settings."
    elif found is None:
        reason = (
            "Your installed tools do not include CREST, which came with a later version of "
            "Chembook3D: update the tools in Settings › Local calculations."
        )
    gxtb_reason = reason
    if gxtb_reason is None and CREST_GXTB_BLOCKED:
        gxtb_reason = CREST_GXTB_BLOCKED
    elif gxtb_reason is None and not gxtb:
        gxtb_reason = "g-xTB is not installed: install it in Settings › Local calculations."
    return {
        "supported": not windows and linux,
        "available": reason is None,
        "reason": reason,
        "version": CREST_VERSION,
        "levels": [
            {"value": "gfn2", "label": "GFN2-xTB", "available": reason is None, "reason": reason},
            {
                "value": "gxtb",
                "label": "g-xTB",
                "available": gxtb_reason is None,
                "reason": gxtb_reason,
            },
        ],
    }


def gxtb_status() -> dict[str, Any]:
    try:
        marker = json.loads((gxtb_dir() / GXTB_MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        marker = {}
    return {
        "supported": conda_platform() in GXTB,
        "installed": gxtb_binary() is not None,
        "version": marker.get("version"),
        "up_to_date": marker.get("version") == GXTB_VERSION,
    }


def _unpack(archive: Path, target: Path) -> None:
    """A tar.xz or zip archive, refusing members that would land outside `target`."""
    import tarfile
    import zipfile

    root = target.resolve()
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for name in z.namelist():
                if not (target / name).resolve().is_relative_to(root):
                    raise ToolsError(f"Unsafe path in {archive.name}: {name}")
            z.extractall(target)
        return
    with tarfile.open(archive) as t:
        t.extractall(target, filter="data")


def install_gxtb(conda: str, say: Callable[[str], None]) -> dict[str, Any]:
    """D216: download the pinned g-xTB archive, unpack it beside the old one, check that the
    program is there, and swap it in."""
    name, sha256, binary = GXTB[conda]
    folder = gxtb_dir()
    new = folder.with_name("gxtb-new")
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir(parents=True)
    archive = new / name
    say("Downloading g-xTB")
    _download(GXTB_URL.format(commit=GXTB_COMMIT, file=name), archive, sha256)
    say("Unpacking g-xTB")
    _unpack(archive, new)
    archive.unlink()
    program = new / binary
    if not program.is_file():
        raise ToolsError(f"g-xTB's program {binary} is not in the archive")
    if sys.platform != "win32":
        program.chmod(0o755)
    marker = {
        "version": GXTB_VERSION,
        "commit": GXTB_COMMIT,
        "binary": binary,
        "installed": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (new / GXTB_MARKER).write_text(json.dumps(marker, indent=1), encoding="utf-8")
    shutil.rmtree(folder, ignore_errors=True)
    os.replace(new, folder)
    say("Installed")
    return marker


def micromamba_path() -> Path:
    return tools_dir() / ("micromamba.exe" if sys.platform == "win32" else "micromamba")


def micromamba(conda: str) -> list[str]:
    """The command that runs micromamba, downloaded first when the pinned one is not there."""
    path = micromamba_path()
    pinned = MICROMAMBA_SHA256[conda]
    if not (path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == pinned):
        _download(MICROMAMBA_URL.format(platform=conda), path, pinned)
        if sys.platform != "win32":
            path.chmod(0o755)
    return [str(path)]


def _hidden() -> dict[str, Any]:
    """No console window for a program started from the app on Windows."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}  # type: ignore[attr-defined]
    return {}


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    env["PYTHONNOUSERSITE"] = "1"
    return env


def check(env: Path, script: str = CHECK) -> dict[str, str]:
    """The versions of the tools in `env`, by importing them there."""
    run_env = _clean_env()
    run_env["PATH"] = os.pathsep.join(
        [str(p) for p in env_path_dirs(env)] + [run_env.get("PATH", "")]
    )
    result = subprocess.run(
        [str(env_python(env)), "-I", "-c", script],
        cwd=env,  # Psi4 leaves a timer.dat where it runs
        capture_output=True,
        text=True,
        env=run_env,
        timeout=600,
        **_hidden(),
    )
    if result.returncode != 0:
        tail = (result.stderr or result.stdout).strip().splitlines()[-3:]
        raise ToolsError("The tools do not start: " + " ".join(tail))
    return json.loads(result.stdout.strip().splitlines()[-1])


def install(conda: str, packages: Path, say=lambda step: None) -> dict[str, Any]:
    """Download micromamba, build the environment in env-new/ and swap it in."""
    folder = tools_dir()
    folder.mkdir(parents=True, exist_ok=True)
    say("Downloading micromamba")
    command = micromamba(conda)
    new = folder / "env-new"
    root = folder / "mamba-root"
    shutil.rmtree(new, ignore_errors=True)
    say("Downloading and installing Psi4, tblite and geomeTRIC from conda-forge (5–10 min)")
    env = _clean_env()
    env["MAMBA_ROOT_PREFIX"] = str(root)
    with (folder / "install.log").open("w", encoding="utf-8") as log:
        result = subprocess.run(
            [*command, "create", "-y", "-q", "-r", str(root), "-p", str(new)]
            + ["--file", str(packages)],
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
            **_hidden(),
        )
    if result.returncode != 0:
        lines = (folder / "install.log").read_text(encoding="utf-8", errors="replace").splitlines()
        shutil.rmtree(new, ignore_errors=True)
        raise ToolsError("micromamba failed: " + " ".join(lines[-3:]))
    say("Checking the tools")
    found = check(new)
    marker = {
        "list": list_id(packages),
        "platform": conda,
        "installed": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "versions": found,
    }
    (new / MARKER).write_text(json.dumps(marker, indent=1), encoding="utf-8")
    say("Replacing the old tools")
    old = folder / "env"
    if old.exists():
        trash = folder / "env-old"
        shutil.rmtree(trash, ignore_errors=True)
        os.replace(old, trash)
        shutil.rmtree(trash, ignore_errors=True)
    os.replace(new, old)
    shutil.rmtree(root / "pkgs", ignore_errors=True)  # the download cache: about 1 GB
    return marker


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def install_mace(conda: str, say: Callable[[str], None]) -> dict[str, Any]:
    """D237: build the MACE environment in ``mace-new/`` (micromamba from the pinned list, then
    pip's pinned wheels), download the model (or keep the one already there when its SHA-256
    matches), check that MACE loads, and swap it in."""
    packages = LOCKS / f"mace-{conda}.txt"
    if not packages.is_file():
        raise ToolsError("MACE-OMOL-0 is offered on Windows and Linux (x86-64) only")
    folder = tools_dir()
    folder.mkdir(parents=True, exist_ok=True)
    say("Downloading micromamba")
    command = micromamba(conda)
    new = folder / "mace-new"
    root = folder / "mamba-root"
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir(parents=True)
    env = _clean_env()
    env["MAMBA_ROOT_PREFIX"] = str(root)
    log_path = folder / "install-mace.log"
    say("Downloading and installing PyTorch, ASE and the tools from conda-forge (10–20 min)")
    with log_path.open("w", encoding="utf-8") as log:
        result = subprocess.run(
            [*command, "create", "-y", "-q", "-r", str(root), "-p", str(new / "env")]
            + ["--file", str(packages)],
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
            **_hidden(),
        )
        if result.returncode == 0:
            say("Installing MACE and Sella from PyPI")
            env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
            result = subprocess.run(
                [str(env_python(new / "env")), "-I", "-m", "pip", "install", "--no-deps"]
                + ["--require-hashes", "--only-binary", ":all:", "--no-cache-dir"]
                + ["-r", str(MACE_WHEELS)],
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
                **_hidden(),
            )
    if result.returncode != 0:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        shutil.rmtree(new, ignore_errors=True)
        raise ToolsError("The MACE environment failed: " + " ".join(lines[-3:]))
    shutil.rmtree(root / "pkgs", ignore_errors=True)
    model = new / MACE_MODEL_FILE
    kept = mace_dir() / MACE_MODEL_FILE
    if kept.is_file() and _sha256(kept) == MACE_MODEL_SHA256:
        say("Keeping the downloaded model")
        shutil.copyfile(kept, model)
    else:
        say(f"Downloading the MACE-OMOL-0 model ({MACE_MODEL_MB} MB)")
        _download(MACE_MODEL_URL, model, MACE_MODEL_SHA256)
    say("Checking MACE")
    found = check(new / "env", MACE_CHECK)
    marker = {
        "version": MACE_VERSION,
        "platform": conda,
        "model": MACE_MODEL_FILE,
        "model_sha256": MACE_MODEL_SHA256,
        "licence": MACE_LICENCE["name"],
        "licence_accepted": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "installed": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "versions": found,
    }
    (new / MACE_MARKER).write_text(json.dumps(marker, indent=1), encoding="utf-8")
    say("Replacing the old MACE install")
    old = mace_dir()
    if old.exists():
        trash = folder / "mace-old"
        shutil.rmtree(trash, ignore_errors=True)
        os.replace(old, trash)
        shutil.rmtree(trash, ignore_errors=True)
    os.replace(new, old)
    say("Installed")
    return marker


def status(installer: Installer | None = None) -> dict[str, Any]:
    """What the settings section shows."""
    conda = conda_platform()
    packages = package_list(conda)
    marker: dict[str, Any] | None = None
    try:
        marker = json.loads((env_dir() / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        marker = None
    current = installer.current if installer else Install()
    res = resources()
    return {
        "supported": conda is not None and packages is not None,
        "platform": conda,
        "folder": str(tools_dir()),
        # CHEMBOOK3D_LOCAL_PYTHON (tests) counts as installed tools
        "installed": marker is not None or worker_python() is not None,
        "up_to_date": bool(marker and packages and marker.get("list") == list_id(packages)),
        "versions": (marker or {}).get("versions") or {},
        "installed_at": (marker or {}).get("installed"),
        "install": {
            "state": current.state,
            "step": current.step,
            "error": current.error,
            "seconds": round((current.finished or time.time()) - current.started)
            if current.started
            else None,
        },
        "cores": res.cores,
        "memory_mb": res.memory_mb,
        "default_cores": default_cores(),
        "default_memory_mb": default_memory_mb(),
        "logical_cores": os.cpu_count() or 1,
        "total_memory_mb": total_memory_mb(),
        "gxtb": gxtb_status(),
        "mace": mace_status(),
        "crest": crest_status(),
    }


def main(argv: list[str] | None = None) -> int:
    """`python -m chembook3d.local_tools install`: install the tools without the app (CI);
    `install-mace --accept-licence` the MACE environment and model (D237)."""
    args = sys.argv[1:] if argv is None else argv
    if args not in (["install"], ["install-gxtb"], ["install-mace", "--accept-licence"]):
        print(
            "usage: python -m chembook3d.local_tools install | install-gxtb | "
            "install-mace --accept-licence"
        )
        return 2
    conda = conda_platform()
    packages = package_list(conda)
    if conda is None or packages is None:
        print("Local calculations are offered on Windows and Linux (x86-64) only")
        return 1
    say = lambda step: print(step, flush=True)  # noqa: E731
    if args == ["install-gxtb"]:
        marker = install_gxtb(conda, say)
    elif args[0] == "install-mace":
        marker = install_mace(conda, say)
    else:
        marker = install(conda, packages, say)
    print(json.dumps(marker, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
