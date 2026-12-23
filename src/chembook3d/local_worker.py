"""Chembook3D local calculation worker (D213).

This file runs in the private tools environment (``local_tools.py``), not in the app's own
Python: the app copies it into ``local-jobs/<id>/worker.py`` and starts it as a detached
process, ``<tools python> -I worker.py <job folder> --lock <lock file>``, so the job keeps
running when the app stops. It may import only the standard library and the tools
environment's packages (numpy, geomeTRIC, tblite, Psi4; in the MACE environment, D237, also
PyTorch, ASE, Sella and mace-torch), never ``chembook3d``.

Files in the job folder:
- ``job.json`` (written by the app): method, charge, multiplicity, cores, memory, elements and
  coordinates in Angstrom, optional constraints; D240: a ``single_point`` job computes the
  energy of those coordinates only (Psi4), its level in ``job["single_point"]``.
  D318: a ``conformer_search`` job runs CREST in the subfolder ``crest/`` (job["conformer_search"]
  holds the level, solvent and energy window), never optimizes anything itself, and keeps
  ``crest/crest_conformers.xyz``, ``crest.energies`` and ``crest.out``.
- ``progress.json`` (rewritten here): state (queued, running), pid, cycle, energy, largest
  gradient component, and a heartbeat time renewed every few seconds while the process lives.
- ``trajectory.xyz``: one frame per optimizer step, the comment holding the energy (and, D220,
  a scan's point: ``cycle 4 energy -5.07 point 2``).
- ``scan-points.jsonl``: D220, a scan's points as each one ends (as ``result.json`` lists them).
- ``follow-ends.jsonl``: D263c, a mode-follow's ends as each one ends (as ``result.json``'s
  ``follow_mode.ends`` holds them), for the Inspect window while the other end runs.
- ``criteria.jsonl``: D220, one line per optimizer step after the first, the convergence criteria
  geomeTRIC judged that step's structure by (``record_criteria``), for the Inspect window.
- ``result.json``: written once at the end, with the outcome and the final geometry.
- ``cancel``: created by the app to ask the job to stop.
- ``worker.log``: the optimizer's log and any error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback
from pathlib import Path

HARTREE_TO_KCAL = 627.509474
BOHR_TO_ANGSTROM = 0.529177210903
EV_TO_HARTREE = 1 / 27.211386245988
HEARTBEAT_S = 5.0
LOCK_POLL_S = 2.0
WORKER_VERSION = 1
RESULT_FORMAT = "chembook3d-local-result"  # what parsers/local_result.py recognises

ELEMENTS = (
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As "
    "Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd "
    "Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn"
).split()

# What each method is called in the level of theory of the imported calculation.
METHOD_LABELS = {
    "gfn2": ("tblite", "GFN2-xTB"),
    "gxtb": ("xTB", "g-xTB"),
    "b97-3c": ("Psi4", "B97-3c"),
    "r2scan-3c": ("Psi4", "r2SCAN-3c"),
    "oniom": ("Psi4", "ONIOM(r2SCAN-3c:GFN2-xTB)"),
    "stub": ("stub", "stub"),
    "oniom-stub": ("stub", "ONIOM(stub:stub-low)"),
    "stub-saddle": ("stub", "stub-saddle"),
    "mace-omol": ("MACE", "MACE-OMOL-0"),  # D237
    "mace-stub": ("stub", "mace-stub"),
    "psi4-sp": ("Psi4", "single point"),  # D240: the level is in the job
    "stub-sp": ("stub", "single point"),
    "crest": ("CREST", "CREST"),  # D318: a conformer search; the level is in the job
}


class Cancelled(Exception):
    pass


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def write_json(path: Path, data: dict) -> None:
    """Replace ``path`` atomically; Windows refuses while a reader holds it, so retry."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    for attempt in range(50):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    os.replace(tmp, path)


class Progress:
    """progress.json, shared by the optimizer and the heartbeat thread."""

    def __init__(self, folder: Path):
        self.path = folder / "progress.json"
        self.lock = threading.Lock()
        self.data = {
            "state": "queued",
            "pid": os.getpid(),
            "worker_version": WORKER_VERSION,
            "queued_at": now(),
            "started_at": None,
            "heartbeat_at": now(),
            "cycle": 0,
            "energy": None,
            "max_gradient": None,
            "energies": [],
        }
        self.stopped = threading.Event()

    def update(self, **values) -> None:
        with self.lock:
            self.data.update(values)
            self.data["heartbeat_at"] = now()
            write_json(self.path, self.data)

    def beat(self) -> None:
        while not self.stopped.wait(HEARTBEAT_S):
            try:
                self.update()
            except OSError:
                pass


class Queue:
    """One local job at a time on this computer: a lock file in the tools folder."""

    def __init__(self, path: Path | None):
        self.path = path
        self.handle = None

    def _try(self) -> bool:
        assert self.handle is not None
        try:
            if os.name == "nt":
                import msvcrt

                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def wait(self, cancelled) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+")  # noqa: SIM115 - held for the job's lifetime
        while not self._try():
            if cancelled():
                raise Cancelled()
            time.sleep(LOCK_POLL_S)


def read_constraints(job: dict, scanned: list[tuple[str, list, float]] | None = None) -> str | None:
    """geomeTRIC's constraint text from job.json's constraints (atoms counted from 0), with a
    scan's coordinates held at one point's values (D218)."""
    c = job.get("constraints") or {}
    freeze, held = [], []
    for kind, atoms, value in scanned or []:
        held.append(f"{kind} {' '.join(str(int(i) + 1) for i in atoms)} {float(value):.6f}")
    if c.get("frozen"):
        freeze.append("xyz " + ",".join(str(i + 1) for i in c["frozen"]))
    for kind in ("distance", "angle", "dihedral"):
        for item in c.get(kind + "s", []):
            atoms = " ".join(str(i + 1) for i in item["atoms"])
            if item.get("value") is None:
                freeze.append(f"{kind} {atoms}")
            else:
                held.append(f"{kind} {atoms} {float(item['value']):.6f}")
    if not freeze and not held:
        return None
    text = ""
    if freeze:
        text += "$freeze\n" + "\n".join(freeze) + "\n"
    if held:
        text += "$set\n" + "\n".join(held) + "\n"
    return text


def _stub(start, shrink: float, weight: float, delay: float):
    """Test engine: harmonic bonds towards the starting distances (Bohr) times `shrink`, so the
    optimizer has a few steps to take; it needs no tools environment."""
    import numpy as np

    n = len(start)
    pairs = [(i, j) for i in range(n) for j in range(i + 1, n)]
    target = {p: shrink * np.linalg.norm(start[p[0]] - start[p[1]]) for p in pairs}

    def stub(x):
        if delay:
            time.sleep(delay)
        e, g = 0.0, np.zeros_like(x)
        for i, j in pairs:
            d = x[i] - x[j]
            r = np.linalg.norm(d)
            w = weight / target[(i, j)] ** 2
            e += w * (r - target[(i, j)]) ** 2
            f = 2 * w * (r - target[(i, j)]) * d / r
            g[i] += f
            g[j] -= f
        return e, g

    return stub


def _saddle(start, delay: float, top_scale: float = 1.05, width: float = 0.3):
    """Test engine with a saddle point: harmonic bonds at the starting distances, except
    between atoms 1 and 2, which sit in a double well whose barrier top is 5 % longer than
    their starting distance (a TS search climbs to it; its imaginary mode is that bond).
    D263c: a mode-follow starts at a TS, so its top is the starting distance itself
    (`top_scale` 1) and its wells `FOLLOW_WIDTH` Bohr either side, a bond made and broken."""
    import numpy as np

    rest = _stub(start, 1.0, 0.1, 0.0)
    top, height = top_scale * float(np.linalg.norm(start[0] - start[1])), 0.5

    def saddle(x):
        if delay:
            time.sleep(delay)
        e, g = rest(x)
        d = x[0] - x[1]
        r = float(np.linalg.norm(d))
        # the harmonic term rest() put on this pair is taken off again
        r0 = top / top_scale
        w = 0.1 / r0**2
        e -= w * (r - r0) ** 2
        f = -2 * w * (r - r0) * d / r
        u = (r - top) ** 2 - width**2
        e += height * u**2
        f += height * 4 * u * (r - top) * d / r
        g = g.copy()
        g[0] += f
        g[1] -= f
        return e, g

    return saddle


def _gfn2(numbers, charge: int, unpaired: int):
    import numpy as np
    from tblite.interface import Calculator

    def gfn2(x):
        calc = Calculator("GFN2-xTB", numbers, x, charge=charge, uhf=unpaired)
        calc.set("verbosity", 0)
        res = calc.singlepoint()
        return float(res.get("energy")), np.array(res.get("gradient"))

    return gfn2


def read_xtb_gradient(text: str, atoms: int):
    """D216: the energy (Hartree) and gradient (Hartree/Bohr, atoms x 3) of xtb's Turbomole
    `gradient` file: after the last `cycle` line, one line of coordinates per atom, then one
    of gradient per atom (Fortran D exponents allowed)."""
    import numpy as np

    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if "cycle" in line and "energy" in line.lower()]
    if not starts:
        raise ValueError("no cycle in the gradient file")
    head = lines[starts[-1]]
    energy = float(head.lower().split("energy =")[1].split()[0].replace("D", "E"))
    rows = lines[starts[-1] + 1 + atoms : starts[-1] + 1 + 2 * atoms]
    grad = np.array([[float(v.replace("D", "E")) for v in row.split()[:3]] for row in rows])
    if grad.shape != (atoms, 3):
        raise ValueError("the gradient file is cut short")
    return energy, grad


def _gxtb(numbers, charge: int, unpaired: int, job: dict, folder: Path):
    """D216: g-xTB through its xtb program (`--gxtb --grad`), one run per step in
    `gxtb-run/`, whose restart file starts the next step's SCF."""
    import subprocess

    binary = Path(job["gxtb"])
    run_dir = folder / "gxtb-run"
    run_dir.mkdir(exist_ok=True)
    symbols = [ELEMENTS[z - 1] for z in numbers]
    env = dict(os.environ)
    env["PATH"] = str(binary.parent) + os.pathsep + env.get("PATH", "")  # its DLLs on Windows
    flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW

    def gxtb(x):
        ang = x * BOHR_TO_ANGSTROM
        (run_dir / "coord.xyz").write_text(xyz_frame(symbols, ang, "chembook3d"), encoding="utf-8")
        (run_dir / "gradient").unlink(missing_ok=True)
        argv = [str(binary), "coord.xyz", "--gxtb", "--grad", "--chrg", str(charge)]
        if unpaired:  # --uhf always makes it unrestricted, so only for open shells
            argv += ["--uhf", str(unpaired)]
        with (run_dir / "xtb.out").open("w", encoding="utf-8") as out:
            done = subprocess.run(  # noqa: S603 - the pinned g-xTB program
                argv,
                cwd=run_dir,
                env=env,
                stdout=out,
                stderr=subprocess.STDOUT,
                creationflags=flags,
                check=False,
            )
        gradient = run_dir / "gradient"
        if done.returncode != 0 or not gradient.is_file():
            tail = (run_dir / "xtb.out").read_text(encoding="utf-8", errors="replace")[-600:]
            raise RuntimeError(f"g-xTB failed (exit {done.returncode}): {tail}")
        return read_xtb_gradient(gradient.read_text(encoding="utf-8"), len(symbols))

    return gxtb


def _psi4(method: str, numbers, charge: int, unpaired: int, job: dict, folder: Path):
    import numpy as np

    scratch = folder / "scratch"  # PSI_SCRATCH: Psi4 wants it there when imported
    scratch.mkdir(exist_ok=True)
    import psi4

    psi4.core.set_output_file(str(folder / "psi4.out"), False)
    psi4.set_memory(int(job.get("memory_mb", 2000)) * 1_000_000)
    psi4.set_num_threads(max(1, int(job.get("cores", 1))))
    psi4.core.IOManager.shared_object().set_default_path(str(scratch))
    psi4.set_options(
        {
            "reference": "uks" if unpaired else "rks",
            "scf_type": "df",
            "maxiter": 200,
        }
    )
    symbols = [ELEMENTS[z - 1] for z in numbers]
    started = {"done": False}

    def dft(x):
        lines = [f"{charge} {unpaired + 1}"]
        lines += [
            f"{s} {a:.10f} {b:.10f} {c:.10f}" for s, (a, b, c) in zip(symbols, x, strict=True)
        ]
        lines += ["units bohr", "symmetry c1", "no_reorient", "no_com"]
        psi4.geometry("\n".join(lines))
        # From the second step on, the SCF starts from the last step's orbitals: a few
        # iterations instead of twenty. A start that fails falls back to a fresh guess.
        psi4.set_options({"guess": "read" if started["done"] else "sad"})
        try:
            grad, wfn = psi4.gradient(method, return_wfn=True)
        except psi4.SCFConvergenceError:
            if not started["done"]:
                raise
            psi4.set_options({"guess": "sad"})
            grad, wfn = psi4.gradient(method, return_wfn=True)
        started["done"] = True
        return float(wfn.energy()), np.array(grad)

    return dft


def _mace(numbers, start, charge: int, multiplicity: int, job: dict):
    """D237: MACE-OMOL-0 (mace-torch's MACECalculator, its "omol" head, double precision on
    the CPU). The model reads the total charge and the spin multiplicity, as OMol25 was
    computed. Its Hessians come from differences of gradients, as the other methods' do: the
    model's own second derivative needs more memory than a computer may have (over 13 GB for
    73 atoms)."""
    import numpy as np
    import torch
    from ase import Atoms
    from mace.calculators import MACECalculator

    torch.set_num_threads(max(1, int(job.get("cores", 1))))
    calculator = MACECalculator(
        model_paths=job["mace_model"], device="cpu", default_dtype="float64", head="omol"
    )
    atoms = Atoms(numbers=list(numbers), positions=np.asarray(start) * BOHR_TO_ANGSTROM)
    atoms.info["charge"] = charge
    atoms.info["spin"] = multiplicity
    atoms.calc = calculator

    def mace(x):
        atoms.positions = np.asarray(x, float).reshape(-1, 3) * BOHR_TO_ANGSTROM
        energy = float(atoms.get_potential_energy()) * EV_TO_HARTREE
        forces = np.asarray(atoms.get_forces(), float)
        return energy, -forces * EV_TO_HARTREE * BOHR_TO_ANGSTROM

    return mace


def _engine(method: str, numbers, start, job: dict, folder: Path, delay: bool = True):
    """One method on one system (atomic numbers, starting coordinates in Bohr); `delay` lets a
    test engine wait as the job asks (not while it computes a Hessian)."""
    import numpy as np

    wait = float(job.get("stub_delay_s", 0)) if delay else 0.0
    charge = int(job.get("charge", 0))
    unpaired = int(job.get("multiplicity", 1)) - 1
    if method in STUB_METHODS and job.get("recipe"):
        # D318: a scan path's stand-in pulls every distance toward the end's, so the end is its
        # minimum and a scan to the end's values reaches it
        return _stub(np.array(job["recipe"]["end"], float) / BOHR_TO_ANGSTROM, 1.0, 0.1, wait)
    if method == "stub":
        return _stub(start, 0.98, 0.1, wait)
    if method == "stub-saddle":
        if job.get("follow_mode"):
            return _saddle(start, wait, 1.0, FOLLOW_WIDTH)
        return _saddle(start, wait)
    if method == "stub-low":  # a second, different test engine for ONIOM's low level
        return _stub(start, 0.95, 0.05, 0.0)
    if method == "gfn2":
        return _gfn2(numbers, charge, unpaired)
    if method == "gxtb":
        return _gxtb(numbers, charge, unpaired, job, folder)
    if method in ("b97-3c", "r2scan-3c"):
        return _psi4(method, numbers, charge, unpaired, job, folder)
    if method == "mace-omol":
        return _mace(numbers, start, charge, unpaired + 1, job)
    if method == "mace-stub":  # D237: the tests' MACE, run in the MACE environment's place
        return _stub(start, 0.98, 0.1, wait)
    raise ValueError(f"unknown method {method!r}")


def model_coordinates(x, core, links):
    """The ONIOM model system: the core atoms, then one H per cut bond (inner, outer, g) at
    inner + g (outer - inner)."""
    import numpy as np

    caps = [x[a] + g * (x[b] - x[a]) for a, b, g in links]
    return np.vstack([x[core]] + ([np.array(caps)] if caps else []))


def oniom(real, high, low_model, core, links):
    """Two-layer subtractive ONIOM, E = E_low(real) + E_high(model) - E_low(model) (D214).
    `real` and `low_model` are the low level on the whole molecule and on the model, `high`
    the high level on the model. A link atom's gradient goes to the atoms of its cut bond:
    1 - g to the inner one, g to the outer one (the chain rule of its position)."""
    import numpy as np

    core = list(core)

    def calculate(x):
        e_real, g_real = real(x)
        m = model_coordinates(x, core, links)
        e_high, g_high = high(m)
        e_low, g_low = low_model(m)
        energy = e_real + e_high - e_low
        diff = np.asarray(g_high) - np.asarray(g_low)
        grad = np.array(g_real, float).reshape(-1, 3).copy()
        grad[core] += diff[: len(core)]
        for (a, b, g), d in zip(links, diff[len(core) :], strict=True):
            grad[a] += (1 - g) * d
            grad[b] += g * d
        return energy, grad

    return calculate


HESSIAN_STEP = 0.005  # Bohr, central differences of the gradient
MODE_SHARE = 0.5  # the reacting atoms carry at least this share of the mode: it stays on them


def numerical_hessian(calculate, x, progress=None, what="Hessian"):
    """Hartree/Bohr^2 from central differences of the gradient, symmetrised."""
    import numpy as np

    n = x.size
    hessian = np.zeros((n, n))
    flat = x.reshape(-1)
    for k in range(n):
        plus, minus = flat.copy(), flat.copy()
        plus[k] += HESSIAN_STEP
        minus[k] -= HESSIAN_STEP
        g_plus = np.asarray(calculate(plus.reshape(-1, 3))[1], float).reshape(-1)
        g_minus = np.asarray(calculate(minus.reshape(-1, 3))[1], float).reshape(-1)
        hessian[k] = (g_plus - g_minus) / (2 * HESSIAN_STEP)
        if progress is not None and (k % 6 == 5 or k == n - 1):
            progress.update(phase=f"{what} {k + 1}/{n}")
    return (hessian + hessian.T) / 2


def moving_atoms(mode, share: float = 0.3, limit: int = 8) -> list[int]:
    """The atoms (from 0) a normal mode moves most: at least `share` of the largest, at most
    `limit`, largest first."""
    import numpy as np

    size = np.linalg.norm(np.asarray(mode, float).reshape(-1, 3), axis=1)
    order = [int(i) for i in np.argsort(-size)]
    return [i for i in order[:limit] if size[i] >= share * size[order[0]]]


def harmonic(symbols, x, hessian):
    """The harmonic frequencies (cm-1, imaginary ones negative, lowest first) of a Hessian at
    `x` (Bohr) and its normal modes as normalised Cartesian displacements [mode][atom][xyz],
    translations and rotations projected out."""
    import numpy as np
    from geometric.normal_modes import frequency_analysis

    freqs, modes, _ = frequency_analysis(np.asarray(x).reshape(-1), hessian, elem=list(symbols))
    return np.asarray(freqs, float), np.asarray(modes, float).reshape(len(freqs), -1, 3)


def mode_check(symbols, x, hessian, reacting=None) -> dict:
    """D215: the harmonic frequencies of a Hessian (cm-1), its imaginary ones, the atoms the
    first imaginary mode moves (and that mode, D217, to animate), and its share on the
    reacting atoms."""
    import numpy as np

    freqs, modes = harmonic(symbols, x, hessian)
    imaginary = [round(float(f), 1) for f in freqs if f < 0]
    out: dict = {"imaginary": imaginary, "lowest": [round(float(f), 1) for f in freqs[:3]]}
    if imaginary:
        mode = np.asarray(modes[0], float).reshape(-1, 3)
        out["atoms"] = moving_atoms(mode)
        out["mode"] = mode.round(5).tolist()
        if reacting:
            weight = (mode**2).sum(axis=1)
            share = float(weight[list(reacting)].sum() / weight.sum())
            out["share_on_reacting"] = round(share, 3)
            out["on_reacting"] = share >= MODE_SHARE
    return out


def make_calculator(job: dict, numbers, folder: Path):
    """A function from coordinates (Bohr, n x 3) to (energy in Hartree, gradient Hartree/Bohr)."""
    import numpy as np

    method = job["method"]
    start = np.array(job["coordinates"], float) / BOHR_TO_ANGSTROM
    if method not in ("oniom", "oniom-stub"):
        return _engine(method, numbers, start, job, folder)
    layers = job["oniom"]
    core = [int(i) for i in layers["core"]]
    links = [(int(a), int(b), float(g)) for a, b, g in layers["links"]]
    model_numbers = np.concatenate([np.asarray(numbers)[core], np.ones(len(links), int)])
    model_start = model_coordinates(start, core, links)
    return oniom(
        _engine(layers["low"], numbers, start, job, folder),
        _engine(layers["high"], model_numbers, model_start, job, folder),
        _engine(layers["low"], model_numbers, model_start, job, folder),
        core,
        links,
    )


def versions(method: str) -> dict:
    from importlib import metadata

    found = {"python": sys.version.split()[0]}
    names = ["numpy", "geometric"]
    if method in ("gfn2", "oniom"):
        names.append("tblite")
    if method in ("b97-3c", "r2scan-3c", "oniom", "psi4-sp"):
        names += ["psi4", "dftd4", "dftd3"]
    if method == "mace-omol":
        names += ["torch", "mace-torch", "ase"]
    for name in names:
        try:
            found[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            try:
                found[name] = str(__import__(name).__version__)
            except Exception:  # noqa: BLE001 - a version is only informative
                pass
    return found


def scan_values(scan: dict) -> list[list[float]]:
    """D218: per point of a relaxed scan, the value of each of its coordinates (Å or degrees):
    every coordinate goes from its start to its end in the same number of steps (concerted).
    D219: a grid's points are every pair of its two coordinates' values, run row by row with
    every other row backwards, so each point starts from a neighbour."""
    import numpy as np

    if scan.get("grid"):
        return [[a, b] for a, b, _ in grid_cells(scan)]
    n = int(scan["points"])
    columns = [np.linspace(c["start"], c["end"], n) for c in scan["coordinates"]]
    return [[float(column[k]) for column in columns] for k in range(n)]


def grid_cells(scan: dict) -> list[tuple[float, float, list[int]]]:
    """D219: a grid's points in the order run: both values and the cell [i, j]."""
    import numpy as np

    first, second = scan["coordinates"]
    rows = np.linspace(first["start"], first["end"], int(first["points"]))
    columns = np.linspace(second["start"], second["end"], int(second["points"]))
    out = []
    for i, a in enumerate(rows):
        order = range(len(columns)) if i % 2 == 0 else range(len(columns) - 1, -1, -1)
        out += [(float(a), float(columns[j]), [i, j]) for j in order]
    return out


CRITERIA = "criteria.jsonl"
SCAN_POINTS = "scan-points.jsonl"
FOLLOW_ENDS = "follow-ends.jsonl"  # D263c


def record_criteria(store) -> None:
    """D220: hand `store` the five criteria geomeTRIC checks each new structure against, as it
    works them out in ``Optimizer.evaluateStep`` (the gradient with any held coordinates
    projected out, the displacement after aligning on the structure before), each as
    [name, value, threshold, unit]. Its log prints them only with colour codes."""
    import geometric.optimize
    from geometric.step import calc_drms_dmax

    optimizer = geometric.optimize.Optimizer
    original = getattr(optimizer.evaluateStep, "chembook3d_original", optimizer.evaluateStep)

    def evaluate_step(self):
        try:
            p = self.params
            grms, gmax = self.calcGradNorm()
            drms, dmax = calc_drms_dmax(self.X, self.Xprev)
            store(
                [
                    ["Energy change", float(self.E - self.Eprev), p.Convergence_energy, "Eh"],
                    ["RMS gradient", float(grms), p.Convergence_grms, "Eh/bohr"],
                    ["Maximum gradient", float(gmax), p.Convergence_gmax, "Eh/bohr"],
                    ["RMS displacement", float(drms), p.Convergence_drms, "Å"],
                    ["Maximum displacement", float(dmax), p.Convergence_dmax, "Å"],
                ]
            )
        except Exception:  # noqa: BLE001, S110 - a view only; never stop the optimization
            pass
        return original(self)

    evaluate_step.chembook3d_original = original
    optimizer.evaluateStep = evaluate_step


def xyz_frame(symbols, coords_ang, comment: str) -> str:
    lines = [str(len(symbols)), comment]
    lines += [
        f"{s:<2} {a:14.8f} {b:14.8f} {c:14.8f}"
        for s, (a, b, c) in zip(symbols, coords_ang, strict=True)
    ]
    return "\n".join(lines) + "\n"


# ---------- D238: a TS guess between two minima ----------

TS_IMAGES = 7  # IDPP images between the two ends
END_FMAX = 0.02  # eV/Å: the ends' minima (about Gaussian's default largest force)
SADDLE_FMAX = 0.01  # eV/Å: the saddle point
SADDLE_STEPS = 300
HUMP_KCAL = 1.0  # a second maximum of the band counts when it stands this far above its valleys
WAVENUMBER = 5140.4872  # cm-1 per sqrt(Hartree / (Bohr² amu))
# D244: a smaller imaginary wavenumber is noise of a partial Hessian, not a mode. It was 50; a
# Ru=C rotation TS (DFT -36 cm-1) has a real MACE mode of -16 cm-1, and five Ru saddles checked
# with no cut-off showed no spurious mode.
SPURIOUS_CM = 10.0
REGION_BONDS = 2  # D244: the mode check's region, in bonds out from the reacting atoms
BOND_SCALE = 1.25  # bonded: closer than this times the sum of covalent radii


def engine_calculator(calculate, cancelled):
    """An ASE calculator of a worker engine (Bohr and Hartree in, eV and Å out)."""
    import numpy as np
    from ase.calculators.calculator import Calculator, all_changes

    class EngineCalculator(Calculator):
        implemented_properties = ["energy", "forces"]

        def calculate(self, atoms=None, properties=("energy",), system_changes=all_changes):
            super().calculate(atoms, properties, system_changes)
            if cancelled():
                raise Cancelled()
            energy, grad = calculate(np.asarray(self.atoms.positions) / BOHR_TO_ANGSTROM)
            grad = np.asarray(grad, float).reshape(-1, 3)
            self.results = {
                "energy": float(energy) / EV_TO_HARTREE,
                "forces": -grad / EV_TO_HARTREE / BOHR_TO_ANGSTROM,
            }

    return EngineCalculator()


def aligned(moving, reference):
    """`moving` (n x 3) turned and shifted onto `reference` by least squares (Kabsch)."""
    import numpy as np

    a = np.asarray(moving, float)
    b = np.asarray(reference, float)
    ca, cb = a.mean(axis=0), b.mean(axis=0)
    u, _, vt = np.linalg.svd((a - ca).T @ (b - cb))
    d = np.sign(np.linalg.det(u @ vt))
    rotation = u @ np.diag([1.0, 1.0, d]) @ vt
    return (a - ca) @ rotation + cb


def bonded(symbols, coords) -> list[tuple[int, int]]:
    """Pairs closer than BOND_SCALE times their covalent radii (geomeTRIC's radii)."""
    import numpy as np
    from geometric.molecule import Elements, Radii  # covalent radii in Å from H on

    x = np.asarray(coords, float)
    radii = [Radii[Elements.index(s) - 1] for s in symbols]
    out = []
    for i in range(len(x)):
        for j in range(i + 1, len(x)):
            if np.linalg.norm(x[i] - x[j]) < BOND_SCALE * (radii[i] + radii[j]):
                out.append((i, j))
    return out


def changed_bonds(symbols, before, after) -> list[str]:
    """D244: the bonds (by `bonded`) that `after` has and `before` lacks (+) or the reverse (-),
    as "+C1–C2" with atoms counted from 1."""
    old, new = set(bonded(symbols, before)), set(bonded(symbols, after))
    return [
        f"{sign}{symbols[i]}{i + 1}–{symbols[j]}{j + 1}"
        for sign, pairs in (("+", new - old), ("-", old - new))
        for i, j in sorted(pairs)
    ]


def humps(energies, least: float = HUMP_KCAL) -> list[int]:
    """The images that are maxima of a band (energies in kcal/mol) by their prominence: each
    stands at least `least` above the higher of its two valleys, a valley being the lowest point
    between it and the nearest higher image (or the band's end) on that side."""
    found = []
    n = len(energies)
    for k in range(1, n - 1):
        if not (energies[k] >= energies[k - 1] and energies[k] > energies[k + 1]):
            continue
        left = k - 1
        while left > 0 and energies[left] <= energies[k]:
            left -= 1
        right = k + 1
        while right < n - 1 and energies[right] <= energies[k]:
            right += 1
        valleys = (min(energies[left:k]), min(energies[k + 1 : right + 1]))
        if energies[k] - max(valleys) >= least:
            found.append(k)
    return found


def stretch(x, mode, pair) -> float:
    """How much a (normalized) mode stretches the bond between a pair of atoms: the change of
    its length along the mode, first order."""
    import numpy as np

    x = np.asarray(x, float)
    m = np.asarray(mode, float)
    a, b = (int(i) for i in pair)
    unit = (x[a] - x[b]) / np.linalg.norm(x[a] - x[b])
    return abs(float(unit @ (m[a] - m[b])))


def partial_mode_check(symbols, x, calculate, region, reacting, progress=None) -> dict:
    """D238: the Hessian of the `region` atoms only (central differences of their gradient,
    the rest held), mass-weighted: its imaginary wavenumbers (cm-1, noise under SPURIOUS_CM
    left out), the first one's mode over the whole molecule (zero outside the region) and its
    share on the `reacting` atoms."""
    import numpy as np
    from geometric.molecule import PeriodicTable

    region = sorted(set(int(a) for a in region))
    columns = [3 * a + k for a in region for k in range(3)]
    flat = np.asarray(x, float).reshape(-1)
    size = len(columns)
    hessian = np.zeros((size, size))
    for row, c in enumerate(columns):
        plus, minus = flat.copy(), flat.copy()
        plus[c] += HESSIAN_STEP
        minus[c] -= HESSIAN_STEP
        g_plus = np.asarray(calculate(plus.reshape(-1, 3))[1], float).reshape(-1)[columns]
        g_minus = np.asarray(calculate(minus.reshape(-1, 3))[1], float).reshape(-1)[columns]
        hessian[row] = (g_plus - g_minus) / (2 * HESSIAN_STEP)
        if progress is not None and (row % 6 == 5 or row == size - 1):
            progress.update(phase=f"Mode check {row + 1}/{size}")
    hessian = (hessian + hessian.T) / 2
    if len(region) == len(symbols):
        # the whole molecule: translations and rotations projected out, as for a full Hessian
        return {**mode_check(symbols, x, hessian, reacting), "region": region, "partial": False}
    masses = np.repeat([PeriodicTable[symbols[a]] for a in region], 3)
    weighted = hessian / np.sqrt(np.outer(masses, masses))
    values, vectors = np.linalg.eigh(weighted)
    wavenumbers = np.sign(values) * np.sqrt(np.abs(values)) * WAVENUMBER
    imaginary = [round(float(w), 1) for w in wavenumbers if w < -SPURIOUS_CM]
    out: dict = {
        "imaginary": imaginary,
        "lowest": [round(float(w), 1) for w in wavenumbers[:3]],
        "region": region,
        "partial": True,
    }
    if imaginary:
        cartesian = vectors[:, 0] / np.sqrt(masses)
        mode = np.zeros((len(symbols), 3))
        mode[region] = (cartesian / np.linalg.norm(cartesian)).reshape(-1, 3)
        out["atoms"] = moving_atoms(mode)
        out["mode"] = mode.round(5).tolist()
        if reacting:
            weight = (mode**2).sum(axis=1)
            share = float(weight[list(reacting)].sum() / weight.sum())
            out["share_on_reacting"] = round(share, 3)
            out["on_reacting"] = share >= MODE_SHARE
    return out


def ts_guess(job, calculate, symbols, folder: Path, progress, cancelled, record) -> dict:
    """D238: a TS guess between the job's two ends (start in job.json's coordinates, the end in
    ts_guess.end, same atom order): each end optimized to a minimum (Sella), an IDPP band of
    TS_IMAGES images between them scored with the method, Sella's saddle search (order 1,
    internal coordinates) from the band's highest image, and a check of the saddle's Hessian on
    the reacting region. `record(coords_ang, energy)` keeps each step of the saddle search.
    Returns what result.json's `ts_guess` holds, with the saddle's coordinates (Å)."""
    import numpy as np
    from ase import Atoms
    from ase.mep import NEB
    from sella import Sella

    spec = job["ts_guess"]
    numbers = [ELEMENTS.index(s) + 1 for s in symbols]
    warnings: list[str] = []
    out: dict = {"warnings": warnings}

    def atoms_at(coords):
        found = Atoms(numbers=numbers, positions=np.asarray(coords, float))
        found.calc = engine_calculator(calculate, cancelled)
        return found

    def kcal(atoms) -> float:
        return float(atoms.get_potential_energy()) * EV_TO_HARTREE * HARTREE_TO_KCAL

    log = str(folder / "sella.log")
    ends = {}
    for which, coords in (("start", job["coordinates"]), ("end", spec["end"])):
        progress.update(phase=f"Optimizing the {which} (minimum)")
        atoms = atoms_at(coords)
        if spec.get("optimize_ends", True):
            optimizer = Sella(atoms, order=0, internal=True, logfile=log)
            done = bool(optimizer.run(fmax=END_FMAX, steps=SADDLE_STEPS))
        else:
            done = True
        moved = float(
            np.sqrt(
                ((aligned(atoms.positions, coords) - np.asarray(coords)) ** 2).sum(axis=1).mean()
            )
        )
        ends[which] = {
            "coordinates": np.asarray(atoms.positions).round(6).tolist(),
            "energy": float(atoms.get_potential_energy()) * EV_TO_HARTREE,
            "converged": done,
            "rmsd_from_node": round(moved, 3),
        }
        if not done:
            warnings.append(f"The {which} did not reach a minimum in {SADDLE_STEPS} steps.")
        changed = changed_bonds(symbols, coords, atoms.positions)
        if changed:
            # D244: the method does not keep this end as a minimum (a pi-complex closing to the
            # metallacycle): the band and saddle would join the wrong structures, so the
            # node's own structure stands for this end.
            warnings.append(
                f"The {which}'s {spec['method_label']} minimum changed its bonds "
                f"({', '.join(changed)}): the method does not keep this structure as a minimum, so "
                "the node's own structure is used for this end. Check the guess against it."
            )
            atoms.positions = np.asarray(coords, float)
            ends[which].update(
                coordinates=np.asarray(atoms.positions).round(6).tolist(),
                energy=float(atoms.get_potential_energy()) * EV_TO_HARTREE,
                rmsd_from_node=0.0,
                kept_node=True,
                changed_bonds=changed,
            )
        (folder / f"{which}-minimum.xyz").write_text(
            xyz_frame(symbols, atoms.positions, f"{which} minimum, {spec['method_label']}"),
            encoding="utf-8",
        )
    out["ends"] = ends
    first = np.asarray(ends["start"]["coordinates"])
    last = aligned(ends["end"]["coordinates"], first)

    progress.update(phase=f"IDPP band of {TS_IMAGES} images")
    images = [atoms_at(first)]
    images += [atoms_at(first) for _ in range(TS_IMAGES)]
    images.append(atoms_at(last))
    NEB(images, method="improvedtangent").interpolate(method="idpp")  # only interpolated
    band = []
    for k, image in enumerate(images):
        progress.update(phase=f"Scoring the band {k + 1}/{len(images)}")
        band.append(kcal(image))
    lowest = min(band[0], band[-1])
    relative = [round(e - lowest, 2) for e in band]
    tops = humps(relative)
    top = max(range(1, len(images) - 1), key=lambda k: band[k])
    out["band"] = {"kcal": relative, "top": top, "maxima": tops}
    with (folder / "band.xyz").open("w", encoding="utf-8") as fh:
        for k, image in enumerate(images):
            fh.write(xyz_frame(symbols, image.positions, f"image {k} {relative[k]:.2f} kcal/mol"))
    if len(tops) > 1:
        warnings.append(
            f"The straight path between the ends has {len(tops)} maxima (images "
            f"{', '.join(str(k) for k in tops)}): there may be an intermediate between them. The "
            "guess starts from the highest; consider a structure in between."
        )
    if top in (1, len(images) - 2) and band[top] - max(band[0], band[-1]) < HUMP_KCAL:
        warnings.append("The band has no clear maximum between the ends.")

    progress.update(phase="Saddle search (Sella)")
    saddle = atoms_at(images[top].positions)
    optimizer = Sella(saddle, order=1, internal=True, logfile=log)

    def keep():
        record(np.asarray(saddle.positions), float(saddle.get_potential_energy()) * EV_TO_HARTREE)

    optimizer.attach(keep, interval=1)
    converged = bool(optimizer.run(fmax=SADDLE_FMAX, steps=SADDLE_STEPS))
    out["converged"] = converged
    if not converged:
        warnings.append(f"The saddle search did not converge in {SADDLE_STEPS} steps.")
    x = np.asarray(saddle.positions)
    reacting = [int(a) for a in spec.get("reacting") or []]
    pairs = bonded(symbols, x)
    region = set(reacting)
    for _ in range(REGION_BONDS):  # D244: two bonds out (was one)
        region |= {k for i, j in pairs if i in region or j in region for k in (i, j)}
    out["mode_check"] = partial_mode_check(
        symbols, x / BOHR_TO_ANGSTROM, calculate, sorted(region), reacting, progress
    )
    check = out["mode_check"]
    changing = [list(b) for b in spec.get("formed", []) + spec.get("broken", [])]
    if changing and check.get("mode"):
        # The mode is on the bonds that change when it stretches one of them more than any
        # other bond of the region: the share of its amplitude is swayed by hydrogens, which
        # move most in Cartesian terms even when a C–C bond is what forms.
        inside = set(check["region"])
        others = [p for p in pairs if p[0] in inside and p[1] in inside]
        others = [p for p in others if sorted(p) not in [sorted(c) for c in changing]]
        mine = max(stretch(x, check["mode"], c) for c in changing)
        theirs = max((stretch(x, check["mode"], p) for p in others), default=0.0)
        check["stretch"] = {"changing": round(mine, 3), "other": round(theirs, 3)}
        check["on_reacting"] = mine >= theirs
    if len(check["imaginary"]) != 1:
        warnings.append(
            f"The saddle has {len(check['imaginary'])} imaginary modes on the reacting region, "
            "not one."
        )
    elif reacting and not check.get("on_reacting"):
        warnings.append("Its imaginary mode is not on the bonds that change.")
    out["bonds"] = [
        {
            "atoms": [int(a), int(b)],
            "start": round(float(np.linalg.norm(first[a] - first[b])), 3),
            "saddle": round(float(np.linalg.norm(x[a] - x[b])), 3),
            "end": round(float(np.linalg.norm(last[a] - last[b])), 3),
        }
        for a, b in changing
    ]
    out["saddle_kcal"] = round(kcal(saddle) - lowest, 2)
    out["coordinates"] = x.round(8).tolist()
    progress.update(phase=None)
    return out


# ---------- D239: an optional DFT correction of the TS guess ----------

CORRECT_STEP = 0.1  # Å between the frames along the forming bond
CORRECT_FRAMES = 6  # the saddle's own length and five more toward the longer end
CORRECT_FMAX = 0.03  # eV/Å: each frame's minimum with the bond held
CORRECT_STEPS = 200
FLAT_KCAL = 0.5  # single points spanning less than this are too flat to pick a maximum from
CLEAR_KCAL = 0.3  # D244: the picked frame must stand this far above both neighbours
CORRECT_LEVEL = "PBE-D3M(BJ)/def2-SVP"
STUB_PEAK = 0.2  # Å past the saddle: where the tests' stand-in single points peak


def correction_single_point(job: dict, numbers, folder: Path):
    """D239: the correction's single points, Hartree from coordinates in Å: PBE with
    D3(BJ) in its modified damping, def2-SVP (def2's ECPs for the heavy atoms) and density
    fitting, through Psi4; each frame's SCF starts from the last frame's orbitals."""
    return psi4_single_point(job, numbers, folder, "pbe-d3mbj", "def2-svp")


def psi4_single_point(
    job: dict, numbers, folder: Path, name: str, basis: str | None, scf_type: str = "df"
):
    """Psi4 single points, Hartree from coordinates in Å: the method `name` (e.g. `pbe-d3mbj`,
    `r2scan-3c`) with `basis` (None for a 3c method, which brings its own), RKS or UKS by the
    multiplicity, density fitting unless `scf_type` says otherwise (then without Psi4's
    density-fitted first guess); each SCF after the first starts from the last one's orbitals
    (D239, D240)."""
    import numpy as np

    scratch = folder / "scratch"
    scratch.mkdir(exist_ok=True)
    import psi4

    charge = int(job.get("charge", 0))
    unpaired = int(job.get("multiplicity", 1)) - 1
    psi4.core.set_output_file(str(folder / "psi4.out"), False)
    psi4.set_memory(int(job.get("memory_mb", 2000)) * 1_000_000)
    psi4.set_num_threads(max(1, int(job.get("cores", 1))))
    psi4.core.IOManager.shared_object().set_default_path(str(scratch))
    options = {"reference": "uks" if unpaired else "rks", "scf_type": scf_type, "maxiter": 200}
    if scf_type != "df":
        # Psi4 otherwise converges with density fitting first (DF_SCF_GUESS), which writes the
        # range-separated exchange integrals to disk all the same
        options["df_scf_guess"] = False
    if basis:
        options["basis"] = basis
    psi4.set_options(options)
    symbols = [ELEMENTS[z - 1] for z in numbers]
    started = {"done": False}

    def energy_of(x) -> float:
        lines = [f"{charge} {unpaired + 1}"]
        lines += [
            f"{s} {a:.10f} {b:.10f} {c:.10f}"
            for s, (a, b, c) in zip(symbols, np.asarray(x, float), strict=True)
        ]
        lines += ["units angstrom", "symmetry c1", "no_reorient", "no_com"]
        psi4.geometry("\n".join(lines))
        psi4.set_options({"guess": "read" if started["done"] else "sad"})
        try:
            energy = psi4.energy(name)
        except psi4.SCFConvergenceError:
            if not started["done"]:
                raise
            psi4.set_options({"guess": "sad"})
            energy = psi4.energy(name)
        started["done"] = True
        return float(energy)

    return energy_of


def single_point_energy(job: dict, numbers, folder: Path, x) -> float:
    """D240: the energy (Hartree) of the structure `x` (Å) at the job's single point level:
    Psi4, energy only; the tests' `stub-sp` gives the stub engine's energy instead."""
    import numpy as np

    spec = job["single_point"]
    if job["method"] == "stub-sp":
        start = np.asarray(x, float) / BOHR_TO_ANGSTROM
        energy, _ = _stub(start, 0.98, 0.1, float(job.get("stub_delay_s", 0)))(start)
        return float(energy) - 1.0
    return psi4_single_point(
        job, numbers, folder, spec["psi4"], spec.get("basis"), spec.get("scf_type") or "df"
    )(x)


def forming_bond(bonds: list[dict], x, mode) -> dict:
    """D239: of the bonds that change, the one the saddle's imaginary mode stretches most (the
    one that changes most between the ends when there is no mode)."""
    import numpy as np

    x = np.asarray(x, float)

    def along(bond: dict) -> float:
        a, b = bond["atoms"]
        if mode is None:
            return abs(bond["end"] - bond["start"])
        m = np.asarray(mode, float)
        unit = (x[a] - x[b]) / np.linalg.norm(x[a] - x[b])
        return abs(float(unit @ (m[a] - m[b])))

    return max(bonds, key=along)


def ts_correction(
    job, calculate, symbols, saddle, found, folder: Path, progress, cancelled, single_point
) -> dict:
    """D239: the TS guess corrected toward the DFT barrier: from the saddle (Å), the forming
    bond is held at its length and at CORRECT_FRAMES - 1 more lengths CORRECT_STEP apart toward
    the end where it is longer, each frame minimized with the method (BFGS, the bond held,
    each from the frame before), a single point of `single_point` on each, and the highest one
    picked. Returns what result.json's `ts_guess.correction` holds, with the picked frame's
    coordinates (Å) and the method's energy there (Hartree)."""
    import numpy as np
    from ase import Atoms
    from ase.constraints import FixBondLength
    from ase.optimize import BFGS

    warnings: list[str] = []
    out: dict = {"level": CORRECT_LEVEL, "warnings": warnings}
    bonds = found.get("bonds") or []
    if not bonds:
        warnings.append(
            "No bond forms or breaks between the ends, so there is no bond to correct along."
        )
        return out
    x = np.asarray(saddle, float)
    bond = forming_bond(bonds, x, (found.get("mode_check") or {}).get("mode"))
    a, b = (int(i) for i in bond["atoms"])
    here = float(np.linalg.norm(x[a] - x[b]))
    far = max(float(bond["start"]), float(bond["end"]))
    sign = 1.0 if far >= here else -1.0
    values = [here + sign * k * CORRECT_STEP for k in range(CORRECT_FRAMES)]
    values = [v for v in values if sign * (far - v) > -1e-9] or [here]
    out["bond"] = [a, b]
    numbers = [ELEMENTS.index(s) + 1 for s in symbols]
    log = str(folder / "correction.log")
    previous = x
    frames = []
    for k, value in enumerate(values):
        atoms = Atoms(numbers=numbers, positions=previous)
        atoms.set_distance(a, b, value, fix=0.5)
        atoms.set_constraint(FixBondLength(a, b))
        atoms.calc = engine_calculator(calculate, cancelled)
        progress.update(phase=f"Correction: frame {k + 1}/{len(values)} at {value:.2f} Å")
        converged = bool(BFGS(atoms, logfile=log).run(fmax=CORRECT_FMAX, steps=CORRECT_STEPS))
        energy = float(atoms.get_potential_energy()) * EV_TO_HARTREE
        previous = np.asarray(atoms.positions)
        if cancelled():
            raise Cancelled()
        progress.update(phase=f"Correction: {CORRECT_LEVEL} single point {k + 1}/{len(values)}")
        if job["ts_guess"].get("correct") == "stub":  # tests: a maximum STUB_PEAK past the saddle
            point = -((value - (here + sign * STUB_PEAK)) ** 2)
        else:
            point = single_point(previous)
        frames.append(
            {
                "value": round(value, 3),
                "converged": converged,
                "energy": energy,
                "single_point": point,
                "coordinates": previous.round(6).tolist(),
            }
        )
    picked = pick_frame(frames, warnings)
    out["picked"] = picked
    out["coordinates"] = frames[picked]["coordinates"]
    out["energy"] = frames[picked]["energy"]
    out["frames"] = [{k: v for k, v in f.items() if k != "coordinates"} for f in frames]
    progress.update(phase=None)
    return out


def pick_frame(frames: list[dict], warnings: list[str]) -> int:
    """D239: the frame with the highest single point (each frame given its `kcal` from the
    lowest), with a warning when it is no clear maximum: the single points too flat, the highest
    at either end, or (D244) standing less than CLEAR_KCAL above a neighbour; or its minimum did
    not converge."""
    lowest = min(f["single_point"] for f in frames)
    for f in frames:
        f["kcal"] = round((f["single_point"] - lowest) * HARTREE_TO_KCAL, 2)
    picked = max(range(len(frames)), key=lambda i: frames[i]["single_point"])
    span = max(f["kcal"] for f in frames)
    if span < FLAT_KCAL:
        warnings.append(
            f"The single points span only {span:.1f} kcal/mol along the bond: too flat to place "
            "the barrier; the highest is kept anyway."
        )
    elif picked == len(frames) - 1:
        warnings.append(
            f"The highest single point is the last frame ({frames[picked]['value']:.2f} Å): the "
            "barrier may lie further along the bond."
        )
    elif picked == 0:
        warnings.append(
            "The highest single point is at the saddle's own bond length: the correction does "
            "not move it, and the barrier may lie at a shorter bond."
        )
    else:
        # D244: a plateau spans more than FLAT_KCAL yet has no maximum to pick; on five Ru TSs
        # the picked frame stood 0.10-0.22 kcal/mol above its neighbours and moved the bond
        # away from DFT in three
        rise = min(
            frames[picked]["single_point"] - frames[k]["single_point"]
            for k in (picked - 1, picked + 1)
        )
        rise *= HARTREE_TO_KCAL
        if rise < CLEAR_KCAL:
            warnings.append(
                f"The highest single point stands only {rise:.2f} kcal/mol above a neighbouring "
                "frame: the maximum is not resolved along the bond, and the raw guess is the "
                "better start."
            )
    if not frames[picked]["converged"]:
        warnings.append(f"The picked frame's minimum did not converge in {CORRECT_STEPS} steps.")
    return picked


HARTREE_KCAL = 627.509474
FOLLOW_WIDTH = 0.95  # Bohr: the stub-saddle's wells either side of a mode-follow's TS (0.5 Å)


def follow_mode(follow: dict, start, optimize_from, progress, record=None) -> dict:
    """D263c, A184: the two ends of a mode-follow job. The TS (Å) is displaced along its
    imaginary mode so that the atom moving most moves `shift` Å, + then −; each end is relaxed
    by `optimize_from` (at most `steps` optimizer steps: one that stops there is expected and
    kept, as not converged). `record(name, end)` keeps each end as it finishes. The ends carry
    their frames, energies and criteria for the Inspect window."""
    import numpy as np

    mode = np.asarray(follow["mode"], float)
    largest = float(np.linalg.norm(mode, axis=1).max()) or 1.0
    shift = float(follow["shift"])
    ends: dict = {}
    for name, sign in (("+", 1), ("-", -1)):
        progress.update(phase=f"End {name}: {sign * shift:+g} Å along the mode, relaxing")
        x_start = np.asarray(start, float) + sign * shift * mode / largest
        state = optimize_from(x_start)
        frames, energies, criteria = state["lists"][:3]
        ends[name] = {
            "shift": round(sign * shift, 4),
            "converged": state["converged"],
            "cycles": len(frames),
            "energy": state["energy"],
            "coordinates": np.asarray(state["coords"], float).round(8).tolist(),
            "frames": frames,
            "energies": energies,
            "criteria": criteria,
        }
        if record is not None:
            record(name, ends[name])
    progress.update(phase=None)
    return {
        "wavenumber": follow.get("wavenumber"),
        "shift": shift,
        "steps": follow.get("steps"),
        "ends": ends,
    }


def fix_mode(fix: dict, start, optimize_from, frequencies_at, progress) -> dict:
    """D261: the tries of a "Fix imaginary mode" job. The structure (Å) is displaced along the
    imaginary mode so that the atom moving most moves `shifts[0]` Å, both ways; each is
    optimized (`optimize_from`, which returns the try's frames, end and state) and, once
    converged, its frequencies computed (`frequencies_at`, Bohr). When a shift leaves no try
    without an imaginary mode, the next one is tried. The lowest-energy try without an
    imaginary mode is kept, else the lowest converged one, else the last; its frames and
    frequencies go in the result (`kept_state`)."""
    import numpy as np

    mode = np.asarray(fix["mode"], float)
    largest = float(np.linalg.norm(mode, axis=1).max()) or 1.0
    tries: list[dict] = []
    states: list[dict] = []
    for shift in fix["shifts"]:
        for sign in (1, -1):
            progress.update(phase=f"Try {len(tries) + 1}: {sign * shift:+g} Å along the mode")
            x_start = np.asarray(start, float) + sign * shift * mode / largest
            state = optimize_from(x_start)
            done = state["converged"]
            found = frequencies_at(state["coords"] / BOHR_TO_ANGSTROM) if done else None
            imaginary = [w for w in found["wavenumbers"] if w < 0] if found is not None else None
            states.append({**state, "frequencies": found})
            tries.append(
                {
                    "shift": round(sign * shift, 4),
                    "converged": done,
                    "energy": state["energy"],
                    "cycles": len(state["lists"][0]),
                    "imaginary": imaginary,
                }
            )
        if any(t["converged"] and t["imaginary"] == [] for t in tries):
            break
    progress.update(phase=None)

    def pick(candidates: list[int]) -> int | None:
        known = [i for i in candidates if tries[i]["energy"] is not None]
        return min(known, key=lambda i: tries[i]["energy"]) if known else None

    clean = [i for i, t in enumerate(tries) if t["converged"] and t["imaginary"] == []]
    converged = [i for i, t in enumerate(tries) if t["converged"]]
    kept = pick(clean)
    if kept is None:
        kept = pick(converged)
    if kept is None:
        kept = len(tries) - 1
    start_energy = fix.get("start_energy")
    energy = tries[kept]["energy"]
    return {
        "wavenumber": fix.get("wavenumber"),
        "tries": tries,
        "kept": kept,
        "fixed": kept in clean,
        "start_energy": start_energy,
        "change_kcal": round((energy - start_energy) * HARTREE_KCAL, 3)
        if energy is not None and start_energy is not None
        else None,
        "kept_state": states[kept],
    }


# ---------- D318: a scan path between two structures by a fixed recipe ----------

# The recipe's strategies (D318b), in words for the progress, the notes and the job's list.
RECIPE_LABELS = {
    "downhill": "Downhill from the TS",
    "concerted": "Concerted scan",
    "staged": "Staged scan",
    "reversed": "Reversed concerted scan",
    "reversed-staged": "Reversed staged scan",
}
STUB_METHODS = ("stub", "mace-stub")  # the methods a test's `stub_spoil` is honoured for
SPOIL_SHIFT = 2.0  # Å: a spoiled try's middle structure has one atom moved this far (tests)
KIND_OF = {2: "distance", 3: "angle", 4: "dihedral"}


class OutOfTime(Exception):
    """D318, A233: the recipe's time budget ran out in the middle of a try."""


def load_pathtools(folder: Path):
    """The app's `pathtools.py` (standard library only), copied beside this worker: the gate
    of D114, D116 and D118 that the cloud's paths were judged by. The worker runs isolated
    (`-I`), so its folder is not on the path."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("chembook3d_pathtools", folder / "pathtools.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("pathtools.py is missing from the job's folder")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _rows(symbols, coords) -> list:
    return [[s, *(float(v) for v in c)] for s, c in zip(symbols, coords, strict=True)]


def _wrap(change: float) -> float:
    return (change + 180.0) % 360.0 - 180.0


def gate_summary(tools, report: dict, frames: list, reverse: bool) -> tuple[dict, list[str]]:
    """D318: a try's `pathtools.check` report, its structures numbered as the path is stored
    (start to end; a try run from the end was checked the other way round), and what it
    missed in plain words."""
    n = report["structures"]

    def stored(k: int) -> int:
        return n + 1 - k if reverse else k

    problems = []
    target = "start" if reverse else "end"
    reacting = report["judged_on"] == "the reacting atoms"
    on = "on the reacting atoms" if reacting else "over all atoms"
    if not report["reached_end"]:
        problems.append(f"{target} not reached by {report['active_end_rmsd']:.2f} Å (RMSD {on})")
    after = report["largest_jump_after"]
    if after is not None:
        after = n - after if reverse else after
    if report["largest_jump"] > tools.GOOD_JUMP and after is not None:
        problems.append(f"a jump of {report['largest_jump']:.2f} Å after structure {after}")
    stray, seen = [], set()
    for item in report["stray_bond_changes"]:
        a, b = item["atoms"]
        if (a, b) in seen:
            continue
        seen.add((a, b))
        formed = (a - 1, b - 1) in tools._bonds(frames[item["structure"] - 1][1])
        stray.append({"atoms": [a, b], "structure": stored(item["structure"]), "formed": formed})
    for item in stray[:3]:
        a, b = item["atoms"]
        what = "formed" if item["formed"] else "broken"
        problems.append(f"bond {a}–{b} {what} at structure {item['structure']}")
    let_go = [row for row in report.get("constrained", []) if not row["kept"]]
    for row in let_go:
        atoms = str(row["atoms"]).split("-")
        unit = "Å" if len(atoms) == 2 else "°"
        problems.append(
            f"constrained {KIND_OF.get(len(atoms), 'coordinate')} {'–'.join(atoms)} let go "
            f"(by {row['largest_change']:.2f} {unit})"
        )
    gate = {
        "passed": bool(report["good"]),
        "reached": bool(report["reached_end"]),
        "active_end_rmsd": round(float(report["active_end_rmsd"]), 3),
        "end_rmsd": round(float(report["end_rmsd"]), 3),
        "judged_on": report["judged_on"],
        "largest_jump": round(float(report["largest_jump"]), 3),
        "largest_jump_after": after,
        "stray": stray[:10],
        "let_go": let_go,
    }
    return gate, problems


def _downhill(strategy: dict, symbols, start, end, tools, ops, label: str):
    """D318b: the TS end pushed a little along its imaginary mode toward the other end and
    relaxed freely (the coordinates kept fixed still held). The path runs from the TS down."""
    import numpy as np

    ts, toward = (start, end) if strategy["ts"] == "start" else (end, start)
    mode = (float(strategy["wavenumber"]), strategy["mode"])
    pushed = tools.displace(
        _rows(symbols, ts), mode, _rows(symbols, toward), float(strategy.get("step", 0.1))
    )
    path = [{"coords": ts, "energy": ops.energy_at(ts), "converged": True, "criteria": []}]
    out = ops.relax(np.array([r[1:4] for r in pushed], float), [], label, 1)
    found = zip(out["frames"], out["energies"], out["criteria"], strict=True)
    for coords, energy, criteria in found:
        path.append({"coords": coords, "energy": energy, "converged": True, "criteria": criteria})
    return path, out["cut"]


def _stages(strategy: dict, symbols, start, end, points: int, tools, ops, label: str):
    """D318b: relaxed scans of the strategy's stages, one constrained optimization per point,
    each from the structure before. The first stage goes from its planned values; a later one
    from the values its first structure has (a dihedral the short way to its target), holding
    what the stages before reached. Stops at the budget (`ops.deadline`), between points too."""
    import numpy as np

    x = np.array(end if strategy.get("from") == "end" else start, float)
    stages = strategy["stages"]
    path: list = []
    carried: list = []
    for s, coordinates in enumerate(stages, start=1):
        if s == 1:
            columns = [np.linspace(c["start"], c["end"], points) for c in coordinates]
        else:
            rows = _rows(symbols, x)
            columns = []
            for c in coordinates:
                now_value = tools.measure(rows, [int(a) + 1 for a in c["atoms"]])
                goal = float(c["end"])
                if c["kind"] == "dihedral":
                    goal = now_value + _wrap(goal - now_value)
                columns.append(np.linspace(now_value, goal, points + 1)[1:])
        part = f", stage {s} of {len(stages)}" if len(stages) > 1 else ""
        for k in range(points):
            if time.time() >= ops.deadline:
                return path, True
            value = [float(column[k]) for column in columns]
            held = carried + [
                (c["kind"], c["atoms"], v) for c, v in zip(coordinates, value, strict=True)
            ]
            out = ops.relax(x, held, f"{label}{part}, point {k + 1} of {points}", len(path) + 1)
            if out["cut"] and not out["frames"]:
                return path, True
            x = np.asarray(out["coords"], float)
            path.append(
                {
                    "coords": x,
                    "energy": out["energy"],
                    "converged": out["converged"],
                    "criteria": out["criteria"][-1] if out["criteria"] else [],
                }
            )
            ops.note_point(len(path), path[-1])
            if out["cut"]:
                return path, True
        rows = _rows(symbols, x)
        carried += [
            (c["kind"], c["atoms"], tools.measure(rows, [int(a) + 1 for a in c["atoms"]]))
            for c in coordinates
        ]
    return path, False


def run_recipe(job: dict, symbols, tools, ops) -> dict:
    """D318b, A233: a scan path by the recipe job.json's `recipe` plans (the app chose its
    strategies and their order). Each try is checked by `pathtools.check` (D114, D116, D118:
    the end reached on the reacting atoms within 0.5 Å, no jump over 0.5 Å between
    neighbouring structures, no other bond formed or broken, the constrained coordinates
    kept); the first that passes is kept and the rest are not run. With none passing, the
    closest (lowest RMSD at its end, then fewest problems) is kept as missed. A try cut by the
    budget is judged as it stands. A try run from the end is checked from there and kept
    reversed, so every path reads from the start to the end."""
    import numpy as np

    plan = job["recipe"]
    start = np.array(job["coordinates"], float)
    end = np.array(plan["end"], float)
    points = int(plan["points"])
    spoil = set(plan.get("stub_spoil") or []) if job["method"] in STUB_METHODS else set()
    tries: list[dict] = []
    kept: list[list] = []
    out_of_time = False
    for number, strategy in enumerate(plan["strategies"], start=1):
        if time.time() >= ops.deadline:
            out_of_time = True
            break
        name = strategy["name"]
        label = RECIPE_LABELS.get(name, name)
        began = time.time()
        ops.begin_try(number)
        reverse = strategy.get("from") == "end" or strategy.get("ts") == "end"
        origin, target = (end, start) if reverse else (start, end)
        error = None
        try:
            if name == "downhill":
                path, cut = _downhill(strategy, symbols, start, end, tools, ops, label)
            else:
                path, cut = _stages(strategy, symbols, start, end, points, tools, ops, label)
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - a try that fails is recorded; the next runs
            path, cut, error = [], False, f"{type(exc).__name__}: {exc}"
            traceback.print_exc(file=ops.log)
        if name in spoil and len(path) >= 3:  # tests: a jump in the middle of the path
            middle = path[len(path) // 2]
            middle["coords"] = np.array(middle["coords"], float)
            middle["coords"][-1] = middle["coords"][-1] + [SPOIL_SHIFT, 0.0, 0.0]
        record: dict = {
            "strategy": name,
            "label": label,
            "seconds": round(time.time() - began, 1),
            "points": len(path),
            "cut": cut,
            "reversed": reverse,  # run from the end: checked from there, kept turned round
        }
        if error:
            record["error"] = error
        if path:
            frames = [
                (
                    f" energy: {p['energy']:.12f}" if p["energy"] is not None else "",
                    _rows(symbols, p["coords"]),
                )
                for p in path
            ]
            report = tools.check(
                frames,
                _rows(symbols, origin),
                _rows(symbols, target),
                active=plan.get("active") or None,
                constrain=plan.get("constrain") or None,
            )
            record["gate"], record["problems"] = gate_summary(tools, report, frames, reverse)
            record["passed"] = record["gate"]["passed"]
        else:
            record["passed"] = False
            record["problems"] = [error or "no structure"]
        tries.append(record)
        kept.append(path[::-1] if reverse else path)
        out_of_time = out_of_time or cut
        if record["passed"] or cut:
            break
    passed = [n for n, t in enumerate(tries) if t["passed"]]
    candidates = [n for n, path in enumerate(kept) if path]
    if not candidates:
        reasons = "; ".join(t.get("error") or "no structure" for t in tries) or "no time left"
        raise RuntimeError(f"no try of the recipe gave a path ({reasons})")
    picked = (
        passed[0]
        if passed
        else min(
            candidates,
            key=lambda n: (tries[n]["gate"]["active_end_rmsd"], len(tries[n]["problems"]), n),
        )
    )
    return {
        "tries": tries,
        "picked": picked,
        "passed": bool(passed),
        "out_of_time": out_of_time,
        "path": kept[picked],
    }


# D318: the headings CREST prints, in the order it passes them, and what the job says of each.
CREST_PHASES = (
    (re.compile(r"Initial Geometry Optimization"), "Optimizing the start structure"),
    (re.compile(r"Meta-Dynamics Iteration\s+(\d+)"), "Metadynamics, iteration {0}"),
    (re.compile(r"Multilevel Ensemble Optimization"), "Optimizing the ensemble"),
    (re.compile(r"Additional regular MDs"), "Regular molecular dynamics"),
    (re.compile(r"Structure Crossing"), "Genetic structure crossing"),
    (re.compile(r"Final Geometry Optimization"), "Final optimization"),
    (re.compile(r"Final Ensemble Information"), "Sorting the final ensemble"),
)
CREST_MTD_TOTAL = re.compile(r"\((\d+) MTDs\)")
CREST_MTD_DONE = re.compile(r"^\*MTD\s+\d+\s+(?:completed|terminated)", re.M)
CREST_KEEP = {
    "crest_conformers.xyz",
    "crest.energies",
    "crest.out",
    "crest_best.xyz",
    "start.xyz",
    "gxtb.toml",
}
CREST_TAIL = 400_000  # bytes of the log read for its phase


def crest_phase(text: str) -> str | None:
    """What CREST is doing, from its log: the last heading it has printed, and during the
    metadynamics how many of the iteration's runs have ended."""
    best: tuple[int, str] | None = None
    for pattern, label in CREST_PHASES:
        found = list(pattern.finditer(text))
        if found and (best is None or found[-1].start() > best[0]):
            groups = found[-1].groups()
            best = (found[-1].start(), label.format(*groups))
    if best is None:
        return None
    label = best[1]
    if label.startswith("Metadynamics"):
        total = CREST_MTD_TOTAL.search(text)
        if total:
            done = len(CREST_MTD_DONE.findall(text[best[0] :]))
            label += f" ({min(done, int(total.group(1)))} of {total.group(1)} runs)"
    return label


def crest_command(job: dict, workdir: Path) -> list[str]:
    """D318: the CREST command line of a conformer search: GFN2-xTB with `--alpb <solvent>`
    when the job has one, or g-xTB as a TOML level that runs the g-xTB build's xtb with
    `--gxtb`; charge, `--uhf` (multiplicity − 1), the energy window and the threads."""
    search = job["conformer_search"]
    argv = [str(job["crest"]), "start.xyz"]
    if search["level"] == "gxtb":
        (workdir / "gxtb.toml").write_text(
            "[calculation]\n[[calculation.level]]\n"
            'method = "xtb"\n'
            f"binary = {json.dumps(str(job['gxtb']))}\n"
            'flags = "--gxtb"\n',
            encoding="utf-8",
        )
        argv += ["--input", "gxtb.toml"]
    else:
        argv.append("--gfn2")
        if search.get("solvent"):
            argv += ["--alpb", search["solvent"]]
    argv += ["--chrg", str(int(job.get("charge", 0)))]
    argv += ["--uhf", str(int(job.get("multiplicity", 1)) - 1)]
    argv += ["--ewin", f"{float(search['window']):g}", "-T", str(int(job.get("cores", 1)))]
    return argv


def run_crest(job: dict, symbols, start, folder: Path, progress, cancel_file: Path) -> dict:
    """D318: run CREST in `folder/crest/`, report its phase, stop it when cancelled and keep
    only the ensemble, its energies and the log."""
    import subprocess

    workdir = folder / "crest"
    shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir()
    (workdir / "start.xyz").write_text(
        xyz_frame(symbols, start, "chembook3d conformer search start"), encoding="utf-8"
    )
    argv = crest_command(job, workdir)
    env = dict(os.environ)
    binary = Path(job["crest"])
    env["PATH"] = str(binary.parent) + os.pathsep + env.get("PATH", "")
    env["OPENBLAS_NUM_THREADS"] = "1"  # with more, conda's CREST crashes in OpenBLAS
    env["OMP_STACKSIZE"] = "1G"
    log_path = workdir / "crest.out"

    def unlimited_stack():  # xTB needs a large stack; best effort
        try:
            import resource

            resource.setrlimit(resource.RLIMIT_STACK, (resource.RLIM_INFINITY,) * 2)
        except (ImportError, ValueError, OSError):
            pass

    with log_path.open("w", encoding="utf-8") as out:
        # Not a session of its own: the app's cancel ends the worker's whole process group.
        process = subprocess.Popen(  # noqa: S603 - the tools environment's CREST
            argv,
            cwd=workdir,
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            preexec_fn=unlimited_stack if os.name != "nt" else None,  # noqa: PLW1509
        )
        waited = 0.0
        while process.poll() is None:
            if cancel_file.exists():
                process.terminate()
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    process.kill()
                raise Cancelled()
            time.sleep(0.2)
            waited += 0.2
            if waited >= 2.0:
                waited = 0.0
                try:
                    with log_path.open("rb") as fh:
                        fh.seek(max(0, log_path.stat().st_size - CREST_TAIL))
                        phase = crest_phase(fh.read().decode("utf-8", errors="replace"))
                except OSError:
                    phase = None
                if phase:
                    progress.update(phase=phase)
    tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-6:]
    ensemble = workdir / "crest_conformers.xyz"
    if process.returncode != 0 or not ensemble.is_file():
        raise RuntimeError(f"CREST failed (exit {process.returncode}): " + " | ".join(tail))
    lines = ensemble.read_text(encoding="utf-8").splitlines()
    count = len(symbols) + 2
    conformers = len(lines) // count if count else 0
    lowest = None
    try:
        lowest = float(lines[1].split()[0])
    except (IndexError, ValueError):
        pass
    for child in workdir.iterdir():  # the dynamics and optimization files are large
        if child.name not in CREST_KEEP:
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
    return {
        **job["conformer_search"],
        "command": " ".join(argv),
        "ensemble": "crest/crest_conformers.xyz",
        "energies": "crest/crest.energies" if (workdir / "crest.energies").is_file() else None,
        "log": "crest/crest.out",
        "conformers": conformers,
        "lowest_energy": lowest,
    }


# ---------- running a job ----------


class Recorder:
    """The structures a job has computed: kept for result.json, and written to trajectory.xyz
    and criteria.jsonl as they come, for the Inspect window of a running job."""

    def __init__(self, folder: Path, symbols: list[str], start, scanning: bool):
        self.symbols = symbols
        self.trajectory = folder / "trajectory.xyz"
        self.criteria_file = folder / CRITERIA

        # One entry per frame in each list: the structure (Å), its energy (Hartree), the criteria
        # geomeTRIC judged it by (D220) and the scan point it belongs to, counted from 1 (D218).
        self.frames: list[list[list[float]]] = []
        self.energies: list[float] = []
        self.criteria: list[list] = []
        self.frame_points: list[int] = []

        # Whether the job is a scan, and the point being computed; without a scan it stays 1.
        self.scanning = scanning
        self.point = 1

        # The structure (Å) and energy computed last. They are the job's result when it ends,
        # also when it fails or is cancelled midway.
        self.last_coords = start
        self.last_energy: float | None = None

    def _lists(self) -> tuple[list, ...]:
        return self.frames, self.energies, self.criteria, self.frame_points

    def clear(self) -> None:
        """Forget the frames and empty both files; the last structure and energy stay."""
        for values in self._lists():
            values.clear()
        self.trajectory.write_text("", encoding="utf-8")
        self.criteria_file.write_text("", encoding="utf-8")

    def is_last(self, coords) -> bool:
        """Whether `coords` (Å) are the last frame's again."""
        import numpy as np

        return bool(self.frames) and np.allclose(coords, self.last_coords, atol=1e-7)

    def keep_frame(self, coords, energy: float) -> None:
        """Add a structure (Å) to the lists only; `add_frame` also writes it to the trajectory."""
        import numpy as np

        self.energies.append(energy)
        self.frames.append(np.asarray(coords).round(6).tolist())
        self.frame_points.append(self.point)
        self.criteria.append([])

    def add_frame(self, coords, energy: float) -> None:
        self.keep_frame(coords, energy)
        comment = f"cycle {len(self.energies)} energy {energy:.10f}"
        if self.scanning:  # D220: its point, for the Inspect window
            comment += f" point {self.point}"
        with self.trajectory.open("a", encoding="utf-8") as fh:
            fh.write(xyz_frame(self.symbols, coords, comment))

    def keep_criteria(self, found: list) -> None:
        """The criteria the last frame was judged by, as `record_criteria` hands them over."""
        if not self.frames:
            return
        self.criteria[-1] = [
            [name, round(value, 10), threshold, unit] for name, value, threshold, unit in found
        ]
        line = {"frame": len(self.frames) - 1, "criteria": self.criteria[-1]}
        with self.criteria_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")

    def snapshot(self) -> dict:
        """Everything recorded since the last `clear`, for `restore` to bring back."""
        import numpy as np

        return {
            "lists": [list(values) for values in self._lists()],
            "coords": np.asarray(self.last_coords, float).copy(),
            "energy": self.last_energy,
            "files": [
                self.trajectory.read_text(encoding="utf-8"),
                self.criteria_file.read_text(encoding="utf-8"),
            ],
        }

    def restore(self, snapshot: dict) -> None:
        for values, kept in zip(self._lists(), snapshot["lists"], strict=True):
            values[:] = kept
        trajectory, criteria = snapshot["files"]
        self.trajectory.write_text(trajectory, encoding="utf-8")
        self.criteria_file.write_text(criteria, encoding="utf-8")
        self.last_coords, self.last_energy = snapshot["coords"], snapshot["energy"]


class JobRun:
    """One job while it runs: what job.json asks for, how far it is, and its result so far."""

    def __init__(self, folder: Path):
        """Read job.json and report the job as waiting. From here on progress.json has a
        heartbeat, so the app sees that the worker lives."""
        import numpy as np

        self.folder = folder
        self.job = json.loads((folder / "job.json").read_text(encoding="utf-8"))
        self.progress = Progress(folder)
        self.progress.update()
        threading.Thread(target=self.progress.beat, daemon=True).start()
        self.cancel_file = folder / "cancel"
        self.log = open(folder / "worker.log", "a", encoding="utf-8")  # noqa: SIM115

        self.method = self.job["method"]
        self.program, self.label = METHOD_LABELS.get(self.method, (self.method, self.method))
        self.symbols = list(self.job["elements"])
        self.numbers = np.array([ELEMENTS.index(s) + 1 for s in self.symbols])
        self.start = np.array(self.job["coordinates"], float)  # Å

        self.result = self._new_result()
        scanning = bool(self.job.get("scan"))
        self.recorder = Recorder(folder, self.symbols, self.start, scanning)
        # D318: the gradients every optimization of the job took, to calibrate time estimates.
        self.gradients = 0
        self.created_at = time.time()
        # D240: when the computing began, without the wait for other jobs; None while waiting.
        self.computing_since: float | None = None

    def _new_result(self) -> dict:
        """What result.json says of the job itself."""
        job = self.job
        result = {
            "format": RESULT_FORMAT,
            "worker_version": WORKER_VERSION,
            "method": self.method,
            "program": self.program,
            "level": job.get("level") or self.label,
            "charge": int(job.get("charge", 0)),
            "multiplicity": int(job.get("multiplicity", 1)),
            "constraints": job.get("constraints") or None,
            "transition": bool(job.get("transition", False)),
        }
        if job.get("oniom"):
            result["oniom"] = job["oniom"]
        return result

    def stop_if_cancelled(self) -> None:
        if self.cancel_file.exists():
            raise Cancelled()

    def begin(self) -> None:
        """The job's turn in the queue has come: report it as running and note the versions."""
        # A cancel sent before progress.json existed could only leave the file, and a free lock
        # never looks at it; a single point would then run to its end.
        self.stop_if_cancelled()
        self.progress.update(state="running", started_at=now())
        self.computing_since = time.time()
        found = versions(self.method)
        self.result["versions"] = found
        if self.job.get("kind") == "conformer_search":
            found.pop("geometric", None)
        if self.job.get("gxtb_version"):
            found["xtb"] = self.job["gxtb_version"]
        if self.method == "mace-omol":  # D237: the version a MACE level is read with
            found["mace"] = found.get("mace-torch")

    def finish(self) -> None:
        """Write result.json with all there is, also after a failure or a cancel, and clean up."""
        import numpy as np

        result, recorder = self.result, self.recorder
        result["cycles"] = len(recorder.energies)
        if self.gradients:
            result["gradients"] = self.gradients
        result["energies"] = recorder.energies
        result["frames"] = recorder.frames
        result["criteria"] = recorder.criteria
        if recorder.scanning:
            result["frame_points"] = recorder.frame_points
        result["energy"] = recorder.last_energy
        result["elements"] = self.symbols
        result["coordinates"] = np.asarray(recorder.last_coords).round(8).tolist()
        result["elapsed_s"] = round(time.time() - self.created_at, 1)
        if self.computing_since is not None:
            result["run_s"] = round(time.time() - self.computing_since, 1)
        result["finished_at"] = now()
        self.progress.stopped.set()
        shutil.rmtree(self.folder / "scratch", ignore_errors=True)  # Psi4's integrals and orbitals
        shutil.rmtree(self.folder / "gxtb-run", ignore_errors=True)  # g-xTB's last run
        write_json(self.folder / "result.json", result)
        self.progress.update(state="finished")
        self.log.close()


def run(folder: Path, lock: Path | None) -> int:
    """Run the job in `folder` when its turn comes; whatever happens to it goes into
    result.json. Returns the process's exit code."""
    work = JobRun(folder)
    try:
        # The queue's lock is held for as long as this variable lives: until result.json is
        # written, so the next job starts only then.
        queue = Queue(lock)
        queue.wait(work.cancel_file.exists)
        work.begin()
        compute(work)
    except Cancelled:
        work.result["state"] = "cancelled"
    except Exception as exc:  # noqa: BLE001 - every failure goes into result.json
        work.result["state"] = "failed"
        work.result["error"] = f"{type(exc).__name__}: {exc}"
        work.log.write(traceback.format_exc())
    work.finish()
    return 0 if work.result["state"] in ("converged", "not_converged") else 1


def compute(work: JobRun) -> None:
    """Do what the job is for: its `kind` says so, and every kind not named here optimizes."""
    kind = work.job.get("kind")
    if kind == "single_point":
        compute_single_point(work)
    elif kind == "conformer_search":
        compute_conformer_search(work)
    elif kind == "ts_guess":
        compute_ts_guess(work)
    else:
        compute_optimization(work)


# ---------- the kinds of job that are no optimization ----------


def compute_single_point(work: JobRun) -> None:
    """D240: the energy of the structure as it is; nothing moves."""
    result, recorder = work.result, work.recorder
    energy = single_point_energy(work.job, work.numbers, work.folder, work.start)
    recorder.keep_frame(work.start, energy)
    recorder.last_energy = energy
    work.progress.update(cycle=1, energy=energy, energies=recorder.energies)
    result["single_point"] = work.job["single_point"]
    result["state"] = "converged"
    psi4 = sys.modules.get("psi4")  # it has no package metadata for versions()
    if psi4 is not None and not result["versions"].get("psi4"):
        result["versions"]["psi4"] = str(getattr(psi4, "__version__", ""))


def compute_conformer_search(work: JobRun) -> None:
    """D318: CREST's conformers of the structure; its ensemble stays in the job's folder."""
    found = run_crest(
        work.job, work.symbols, work.start, work.folder, work.progress, work.cancel_file
    )
    work.result["conformer_search"] = found
    work.result["versions"]["crest"] = found.get("crest_version")
    work.recorder.last_energy = found["lowest_energy"]
    work.result["state"] = "converged"


def compute_ts_guess(work: JobRun) -> None:
    """D238: a TS guess between two minima instead of one optimization, and D239: its optional
    correction, kept beside the raw guess."""
    import numpy as np

    job, result, recorder, progress = work.job, work.result, work.recorder, work.progress
    cancelled = work.cancel_file.exists
    calculate = make_calculator(job, work.numbers, work.folder)
    recorder.trajectory.write_text("", encoding="utf-8")

    def record(coords, energy):
        recorder.add_frame(coords, energy)
        recorder.last_coords, recorder.last_energy = np.asarray(coords), energy
        progress.update(
            cycle=len(recorder.energies), energy=energy, energies=recorder.energies[-200:]
        )

    found = ts_guess(job, calculate, work.symbols, work.folder, progress, cancelled, record)
    recorder.last_coords = np.asarray(found.pop("coordinates"))
    result["ts_guess"] = found
    result["ts_check"] = {"end": found["mode_check"], "level": f"{work.label}, reacting region"}
    result["state"] = "converged" if found["converged"] else "not_converged"

    correct = job["ts_guess"].get("correct")
    if correct:
        single_point = None  # `stub`, the tests' correction, needs none
        if correct != "stub":
            single_point = correction_single_point(job, work.numbers, work.folder)
        found["correction"] = ts_correction(
            job,
            calculate,
            work.symbols,
            recorder.last_coords,
            found,
            work.folder,
            progress,
            cancelled,
            single_point,
        )


# ---------- optimizations with geomeTRIC ----------


def _redirect_geometric_log(log) -> None:
    """Send geomeTRIC's log to worker.log instead of the (absent) console."""
    import logging

    handler = logging.StreamHandler(log)
    handler.setFormatter(logging.Formatter("%(message)s"))
    for name in ("geometric", "geometric.nifty"):
        logger = logging.getLogger(name)
        logger.handlers = [handler]
        logger.setLevel(logging.INFO)
        logger.propagate = False


def _close_geometric_logs() -> None:
    """D218: close the log files geomeTRIC's run opened, so the next point's run can back its
    log up (Windows cannot rename a file that is still open)."""
    import logging

    for name in ("", "geometric", "geometric.nifty"):
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            if isinstance(handler, logging.FileHandler):
                handler.close()
                logger.removeHandler(handler)


def geometric_engine(molecule, energy_and_gradient):
    """A geomeTRIC engine that asks `energy_and_gradient` about coordinates in Bohr (n x 3).
    Its class is made here since only some tools environments have geomeTRIC to import."""
    import geometric.engine
    import numpy as np

    class Engine(geometric.engine.Engine):
        def calc_new(self, coords, dirname):
            energy, gradient = energy_and_gradient(np.asarray(coords, float).reshape(-1, 3))
            return {"energy": energy, "gradient": gradient.ravel()}

    return Engine(molecule)


class GeometricOptimizer:
    """geomeTRIC's optimizations of one job: all with the same method and options, each step
    kept by the job's recorder."""

    def __init__(self, work: JobRun, calculate):
        """`calculate` is the job's method (`make_calculator`)."""
        import geometric.molecule
        import geometric.optimize
        import numpy as np

        # geomeTRIC draws from numpy's global random state when its trust-radius search
        # oscillates (step.trust_step) or an SVD fails; unseeded, the same job took a
        # different path on each run, so a hard constrained point (a scan's) sometimes
        # stalled until maxiter. Seeded, a job's result is reproducible.
        np.random.seed(0)
        self.work = work
        self.calculate = calculate
        # D318: when a scan path's time budget runs out; None for a job without one.
        self.deadline: float | None = None

        work.recorder.clear()
        record_criteria(work.recorder.keep_criteria)

        job = work.job
        self.molecule = geometric.molecule.Molecule()
        self.molecule.elem = work.symbols
        self.molecule.xyzs = [work.start.copy()]
        # What geomeTRIC's run_optimizer is called with.
        self.options = {
            "customengine": geometric_engine(self.molecule, self._step),
            "input": str(work.folder / "geometric"),
            "maxiter": int(job.get("maxiter", 300)),
            "convergence_set": job.get("convergence", "GAU"),
            "transition": bool(job.get("transition", False)),
        }
        constraints = read_constraints(job)
        if constraints:
            self.set_constraints(constraints)
        if job.get("hessian"):
            self.options["hessian"] = job["hessian"]

    def set_constraints(self, text: str) -> None:
        path = self.work.folder / "constraints.txt"
        path.write_text(text, encoding="utf-8")
        self.options["constraints"] = str(path)

    def _step(self, x):
        """What geomeTRIC asks at each step: the energy and gradient at `x` (Bohr, n x 3). The
        structure is kept as a frame, and a cancel or the end of the budget stops the run."""
        import numpy as np

        self.work.stop_if_cancelled()
        if self.deadline is not None and time.time() > self.deadline:
            raise OutOfTime()
        self.work.gradients += 1
        energy, gradient = self.calculate(x)
        gradient = np.asarray(gradient, float).reshape(-1, 3)

        recorder = self.work.recorder
        coords = x * BOHR_TO_ANGSTROM
        # D218: a scan point starts on the last one's structure; it is kept once.
        if not recorder.is_last(coords):
            recorder.add_frame(coords, energy)
        recorder.last_coords, recorder.last_energy = coords, energy
        self.work.progress.update(
            cycle=len(recorder.energies),
            energy=energy,
            max_gradient=float(np.abs(gradient).max()),
            energies=recorder.energies[-200:],
        )
        return energy, gradient

    def run(self) -> bool:
        """Optimize the job's structure; False when the steps ran out before it converged.
        geomeTRIC's log file stays open: only a next run needs it closed (`run_from`)."""
        import geometric.errors
        import geometric.optimize

        try:
            geometric.optimize.run_optimizer(**self.options)
        except geometric.errors.GeomOptNotConvergedError:
            return False
        return True

    def run_from(self, x_start) -> bool:
        """`run` from another structure (Å), for the jobs that optimize more than once; the
        frames add to those there are."""
        import numpy as np

        self.molecule.xyzs = [np.asarray(x_start, float).copy()]
        self.options["customengine"] = geometric_engine(self.molecule, self._step)
        try:
            return self.run()
        finally:
            _close_geometric_logs()

    def separate_run_from(self, x_start) -> dict:
        """`run_from` with frames and files of its own, returned with how it ended: a try of a
        fix-mode job (D261) or an end of a mode-follow (D263c)."""
        recorder = self.work.recorder
        recorder.clear()  # the Inspect window shows this run only
        recorder.last_coords, recorder.last_energy = x_start, None
        converged = self.run_from(x_start)
        return {"converged": converged, **recorder.snapshot()}


def compute_optimization(work: JobRun) -> None:
    """Every job that optimizes with geomeTRIC: a minimum, a TS, a scan, a scan path, or both
    ways along an imaginary mode; then the frequencies or the TS check at the end."""
    job = work.job
    optimizer = GeometricOptimizer(work, make_calculator(job, work.numbers, work.folder))
    frequency_gradient = None
    if job.get("frequencies"):
        # D217: frequencies at the job's own level once it has converged (cheap methods
        # only: GFN2-xTB, g-xTB), imported as a frequency calculation on the result.
        frequency_gradient = gradient_for_hessian(work, work.method)
    ts_gradient = None
    if job.get("transition"):
        # D215: geomeTRIC starts the TS search from a Hessian; a cheap one (GFN2-xTB on the
        # whole molecule, by finite differences) instead of one at the job's own level.
        ts_gradient = gradient_for_hessian(work, job.get("ts_hessian", "gfn2"))
        start_from_hessian(work, optimizer, ts_gradient)
    _redirect_geometric_log(work.log)

    if job.get("scan") and job.get("recipe"):
        converged = compute_scan_path(work, optimizer)
    elif job.get("scan"):
        converged = compute_relaxed_scan(work, optimizer)
    elif job.get("fix_mode") and frequency_gradient is not None:
        converged = compute_fix_mode(work, optimizer, frequency_gradient)
        frequency_gradient = None  # the kept try's frequencies are in already
    elif job.get("follow_mode"):
        converged = compute_follow_mode(work, optimizer)
    else:
        converged = optimizer.run()

    work.result["state"] = "converged" if converged else "not_converged"
    if work.recorder.frames:
        check_final_structure(work, converged, frequency_gradient, ts_gradient)
    work.progress.update(phase=None)


# ---------- Hessians before and after an optimization ----------


def gradient_for_hessian(work: JobRun, method: str):
    """`method` on the job's molecule, for `numerical_hessian`: its structures are no frames of
    the job, but a cancel still stops it."""
    start = work.start / BOHR_TO_ANGSTROM
    calculate = _engine(method, work.numbers, start, work.job, work.folder, delay=False)

    def energy_and_gradient(x):
        work.stop_if_cancelled()
        return calculate(x)

    return energy_and_gradient


def start_from_hessian(work: JobRun, optimizer: GeometricOptimizer, ts_gradient) -> None:
    """D215: give the TS search the Hessian of its starting structure, and note that
    structure's imaginary modes in the result."""
    import numpy as np

    job, result = work.job, work.result
    x = work.start / BOHR_TO_ANGSTROM
    hessian = numerical_hessian(ts_gradient, x, work.progress, "Starting Hessian")
    path = work.folder / "hessian.txt"
    np.savetxt(path, hessian)
    optimizer.options["hessian"] = "file:" + str(path)
    result["ts_hessian"] = job.get("ts_hessian_label")  # D318a: named in the result
    result["ts_check"] = {"start": mode_check(work.symbols, x, hessian, job.get("reacting"))}
    result["ts_check"]["start"].pop("mode", None)  # only the final mode is shown
    work.progress.update(phase=None)


def frequencies_from(work: JobRun, x, hessian) -> dict:
    """result.json's `frequencies` of the structure computed last, `x` (Bohr)."""
    wavenumbers, modes = harmonic(work.symbols, x, hessian)
    return {
        "level": work.result["level"],
        "energy": work.recorder.last_energy,
        "wavenumbers": wavenumbers.round(2).tolist(),
        "modes": modes.round(5).tolist(),
    }


def check_final_structure(work: JobRun, converged: bool, frequency_gradient, ts_gradient) -> None:
    """The frequencies of the converged structure when the job asks for them, and a TS search's
    check of its imaginary mode; each gradient function is None when it is not wanted."""
    import numpy as np

    job, result = work.job, work.result
    x = np.asarray(work.recorder.last_coords) / BOHR_TO_ANGSTROM
    if frequency_gradient is not None and converged:
        hessian = numerical_hessian(frequency_gradient, x, work.progress, "Frequencies")
        result["frequencies"] = frequencies_from(work, x, hessian)
        if ts_gradient is not None:  # the TS check is read from the same Hessian
            result["ts_check"]["end"] = mode_check(work.symbols, x, hessian, job.get("reacting"))
            result["ts_check"]["level"] = work.label
    elif ts_gradient is not None:
        hessian = numerical_hessian(ts_gradient, x, work.progress, "Final Hessian")
        result["ts_check"]["end"] = mode_check(work.symbols, x, hessian, job.get("reacting"))
        method = job.get("ts_hessian", "gfn2")
        _, label = METHOD_LABELS.get(method, (method, method))
        result["ts_check"]["level"] = job.get("ts_hessian_label") or label


# ---------- jobs made of several optimizations ----------
# Each returns whether the job counts as converged.


def compute_relaxed_scan(work: JobRun, optimizer: GeometricOptimizer) -> bool:
    """D218: a relaxed scan, one constrained optimization per point, each started from the one
    before; a point that does not converge is kept and the scan goes on."""
    scan, recorder = work.job["scan"], work.recorder
    values = scan_values(scan)
    cells = [cell for _, _, cell in grid_cells(scan)] if scan.get("grid") else None
    points = []
    for k, value in enumerate(values):
        recorder.point = k + 1
        work.progress.update(phase=f"Point {k + 1} of {len(values)}")
        held = [
            (coordinate["kind"], coordinate["atoms"], v)
            for coordinate, v in zip(scan["coordinates"], value, strict=True)
        ]
        # Written for every point, even when empty: the last point's must not stay.
        optimizer.set_constraints(read_constraints(work.job, held) or "")
        converged = optimizer.run_from(recorder.last_coords)
        point = {
            "values": [round(v, 6) for v in value],
            "frame": len(recorder.frames) - 1,
            "energy": recorder.last_energy,
            "converged": converged,
        }
        if cells is not None:
            point["cell"] = cells[k]
        points.append(point)
        with (work.folder / SCAN_POINTS).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(point) + "\n")  # D220: for the Inspect window
    work.result["scan"] = {**scan, "points": points}
    work.progress.update(phase=None)
    return all(point["converged"] for point in points)


def compute_fix_mode(work: JobRun, optimizer: GeometricOptimizer, frequency_gradient) -> bool:
    """D261: displaced both ways along the imaginary mode, each optimized and its frequencies
    computed; the lower result without an imaginary mode is kept."""

    def frequencies_at(x):
        hessian = numerical_hessian(frequency_gradient, x, work.progress, "Frequencies")
        return frequencies_from(work, x, hessian)

    found = fix_mode(
        work.job["fix_mode"],
        work.start,
        optimizer.separate_run_from,
        frequencies_at,
        work.progress,
    )
    kept = found.pop("kept_state")
    work.recorder.restore(kept)
    if kept["frequencies"] is not None:
        work.result["frequencies"] = kept["frequencies"]
    work.result["fix_mode"] = found
    return kept["converged"]


def compute_follow_mode(work: JobRun, optimizer: GeometricOptimizer) -> bool:
    """D263c, A184: displaced both ways along the TS's imaginary mode, each end relaxed for a
    few steps; the app matches the ends, nothing is imported."""
    follow, recorder = work.job["follow_mode"], work.recorder
    optimizer.options["maxiter"] = int(follow.get("steps", 40))
    ends_file = work.folder / FOLLOW_ENDS
    ends_file.write_text("", encoding="utf-8")

    def keep_end(name, end):
        with ends_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"end": name, **end}) + "\n")

    found = follow_mode(follow, work.start, optimizer.separate_run_from, work.progress, keep_end)
    recorder.clear()  # the ends keep their own frames
    recorder.last_coords, recorder.last_energy = work.start, None
    work.result["follow_mode"] = found
    return all(end["converged"] for end in found["ends"].values())


class RecipeSteps:
    """What `run_recipe` asks for while it tries its strategies: optimizations, energies and
    points noted. Each try has its own frames and files, so a running job's Inspect shows the
    one running."""

    def __init__(self, work: JobRun, optimizer: GeometricOptimizer, tools):
        self.work = work
        self.recorder = work.recorder
        self.optimizer = optimizer
        self.tools = tools  # the app's pathtools
        self.log = work.log
        self.points_file = work.folder / SCAN_POINTS
        # The budget counts from when the job began to compute; it also cuts an optimization.
        self.deadline = work.computing_since + float(work.job["recipe"]["budget_s"])
        optimizer.deadline = self.deadline

    def begin_try(self, _number: int) -> None:
        self.recorder.clear()
        self.points_file.write_text("", encoding="utf-8")
        self.recorder.last_energy = None

    def relax(self, x_start, held, phase: str, number: int) -> dict:
        """One optimization from `x_start` (Å), `held` [(kind, atoms from 0, value)] set beside
        the job's constraints; cut when the budget runs out."""
        import numpy as np

        recorder, optimizer = self.recorder, self.optimizer
        recorder.point = number
        self.work.progress.update(phase=phase)
        constraints = read_constraints(self.work.job, held)
        if constraints:
            optimizer.set_constraints(constraints)
        else:
            optimizer.options.pop("constraints", None)
        first = len(recorder.frames)
        recorder.last_coords = np.asarray(x_start, float)
        converged = cut = False
        try:
            converged = optimizer.run_from(x_start)
        except OutOfTime:
            cut = True
        return {
            "coords": np.asarray(recorder.last_coords, float).copy(),
            "energy": recorder.last_energy,
            "converged": converged,
            "cut": cut,
            "frames": [np.asarray(frame, float) for frame in recorder.frames[first:]],
            "energies": recorder.energies[first:],
            "criteria": recorder.criteria[first:],
        }

    def energy_at(self, coords) -> float:
        """The energy of a structure (Å) as it is; it is no frame."""
        import numpy as np

        self.work.stop_if_cancelled()
        self.work.gradients += 1
        energy, _ = self.optimizer.calculate(np.asarray(coords, float) / BOHR_TO_ANGSTROM)
        return float(energy)

    def note_point(self, _number: int, found: dict) -> None:
        """D220: a point as it ends, for the Inspect window."""
        line = self.scan_point(len(self.recorder.frames) - 1, found)
        with self.points_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")

    def scan_point(self, frame: int, found: dict) -> dict:
        """A structure of the path as a point of a scan, with the values its driven coordinates
        have there."""
        rows = _rows(self.work.symbols, found["coords"])
        values = [
            round(float(self.tools.measure(rows, [int(a) + 1 for a in coordinate["atoms"]])), 6)
            for coordinate in self.work.job["scan"]["coordinates"]
        ]
        return {
            "values": values,
            "frame": frame,
            "energy": found["energy"],
            "converged": found["converged"],
        }


def compute_scan_path(work: JobRun, optimizer: GeometricOptimizer) -> bool:
    """D318b: a scan path between two structures by the recipe in job.json. The path it settles
    on becomes the job's frames, one per point, in the form of a scan."""
    import numpy as np

    job, result, recorder = work.job, work.result, work.recorder
    tools = load_pathtools(work.folder)
    steps = RecipeSteps(work, optimizer, tools)
    found = run_recipe(job, work.symbols, tools, steps)

    path = found["path"]
    recorder.frames = [np.asarray(point["coords"], float).round(6).tolist() for point in path]
    recorder.energies = [point["energy"] for point in path]
    recorder.criteria = [point["criteria"] for point in path]
    recorder.frame_points = list(range(1, len(path) + 1))
    points = [steps.scan_point(k, point) for k, point in enumerate(path)]
    result["scan"] = {**job["scan"], "points": points}
    recorder.last_coords = np.asarray(path[-1]["coords"])
    recorder.last_energy = path[-1]["energy"]

    picked = found["tries"][found["picked"]]
    result["recipe"] = {
        "tries": found["tries"],
        "picked": found["picked"],
        "strategy": picked["strategy"],
        "gate": "passed" if found["passed"] else "missed",
        "budget_s": job["recipe"]["budget_s"],
        "out_of_time": found["out_of_time"],
    }
    # the cloud path's `path` record (D116), which the edge's chip reads
    gate = picked.get("gate") or {}
    result["path"] = {
        "gate": result["recipe"]["gate"],
        "strategy": picked["strategy"],
        "reached_end": gate.get("reached"),
        "active_end_rmsd": gate.get("active_end_rmsd"),
        "end_rmsd": gate.get("end_rmsd"),
        "judged_on": gate.get("judged_on"),
        "barrier_kcal": path_barrier(recorder.energies),
    }
    work.progress.update(phase=None)
    return found["passed"]


def path_barrier(energies: list[float | None]) -> float | None:
    """The highest energy of a path above its first (kcal/mol); None when the first is missing."""
    if not energies or energies[0] is None:
        return None
    highest = max(energy for energy in energies if energy is not None)
    return round((highest - energies[0]) * HARTREE_TO_KCAL, 2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--lock", type=Path, default=None)
    args = parser.parse_args(argv)
    folder = args.folder.resolve()
    return run(folder, args.lock)


if __name__ == "__main__":
    sys.exit(main())
