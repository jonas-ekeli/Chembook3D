"""What Gaussian would print for an input submitted to the simulated Saga: reads the linked
input the helper staged and writes its output from the structures of `tests/saga_library.py`.

Nothing here knows a node, an attempt or the app: everything comes from the input (its atoms,
charge, frozen or scanned coordinates and linked steps), the staged checkpoint when the first
step reads one, and the `Ending` the cluster's fault plan gave the job.
"""

from __future__ import annotations

import gzip
import re
from dataclasses import dataclass

import numpy as np

from chembook3d.remote import saga_prepare
from tests import saga_library
from tests.gaussian_text import (
    DASHES,
    basis_block,
    ecp_block,
    frequency_block,
    orientation,
)
from tests.preopt_fixture import water_fchk
from tests.saga_library import Structure, rows

DISPERSION = "EmpiricalDispersion=GD3BJ IOp(3/174=1000000,3/175=358940,3/177=12092,3/178=5938951)"
LINKED = f"PBEPBE/ChkBasis Geom=Check Guess=Read {DISPERSION}"
# The exponent factor `gaussian_text.basis_block` tells a small and a large basis set apart by
SCALES = {"DZ": 1.0, "QZ": 1.7}
HARTREE_PER_A2 = 0.08  # how fast the energy rises away from a structure (made up)


@dataclass(frozen=True)
class Ending:
    """How a job's chemistry goes wrong, if it does (the cluster's faults that Gaussian sees)."""

    kind: str = "normal"  # normal, unconverged, scf_failure or crash
    mode: str = "right"  # right, wrong, two, none (no imaginary mode), one (for a minimum)
    slips: bool = False  # a minimum ends as the structure it falls to


@dataclass(frozen=True)
class Step:
    route: str  # its keywords on one line, as the input gives them
    kind: str  # sp, opt, optfreq or freq (saga_prepare.step_kind)
    title: str


@dataclass(frozen=True)
class Job:
    """An input as the cluster reads it."""

    steps: list[Step]
    elements: tuple[str, ...]
    start: np.ndarray
    charge: int
    multiplicity: int
    level: str  # DZ or QZ, by the basis set written into the first step; "" when it has none
    frozen: list[list[int]]
    scan: dict | None  # {atoms, steps, step}

    @property
    def kind(self) -> str:
        """The kind of node job, as the app names it."""
        optimization = next((s for s in self.steps if s.kind in ("opt", "optfreq")), None)
        if optimization is None:
            return "sp"
        if self.scan:
            return "scan"
        return "child" if re.search(r"Opt=\([^)]*\bTS\b", optimization.route) else "parent"


# ---------- reading an input ----------


def read_checkpoint(data: bytes) -> tuple[tuple[str, ...], np.ndarray]:
    """The atoms of a staged formatted checkpoint."""
    atoms = saga_prepare.checkpoint_atoms(data)
    return tuple(a[0] for a in atoms), np.array([a[1] for a in atoms])


def _step(text: str) -> tuple[Step, list[str]]:
    sections = re.split(r"\n(?:[ \t]*\n)+", text.strip())
    lines = sections[0].splitlines()
    at = next(n for n, line in enumerate(lines) if line.lstrip().startswith("#"))
    words = " ".join(line.strip().lstrip("#").strip() for line in lines[at + 1 :])
    route = f"{lines[at].strip()} {words}".strip()
    kind = saga_prepare.step_kind(saga_prepare.route_keys(text))
    return Step(route, kind, sections[1].strip()), sections[2:]


def _level(basis: str) -> str:
    """Which basis set the inline definition is, by its first exponent."""
    lines = basis.splitlines()
    number = saga_library.NUMBERS[lines[0].split()[0]]
    scale = float(lines[2].split()[0].replace("D", "E")) / (40.0 * number)
    return min(SCALES, key=lambda name: abs(SCALES[name] - scale))


def _constraints(section: str) -> tuple[list[list[int]], dict | None]:
    frozen, scan = [], None
    for line in section.splitlines():
        words = line.split()
        if words and words[-1] == "F":
            frozen.append([int(w) for w in words[1:-1]])
        elif words and "S" in words:
            at = words.index("S")
            scan = {
                "atoms": [int(w) for w in words[1:at]],
                "steps": int(words[at + 1]),
                "step": float(words[at + 2]),
            }
    return frozen, scan


def read_input(text: str, checkpoint: bytes | None = None) -> Job:
    """The submitted input, with the staged checkpoint its first step reads, if it does."""
    steps, first, frozen, scan = [], [], [], None
    for number, chunk in enumerate(saga_prepare.linked_steps(text)):
        step, sections = _step(chunk)
        steps.append(step)
        if number == 0:
            first = sections
        if step.kind in ("opt", "optfreq") and "ModRedundant" in step.route:
            frozen, scan = _constraints(sections[1])
    molecule = first[0].splitlines()
    charge, multiplicity = saga_prepare.charge_spin(molecule[0])
    if len(molecule) > 1:
        fields = [line.split() for line in molecule[1:]]
        elements = tuple(f[0] for f in fields)
        start = np.array([[float(v) for v in f[1:4]] for f in fields])
    elif checkpoint is not None:
        elements, start = read_checkpoint(checkpoint)
    else:
        raise ValueError("The input reads a checkpoint that was not staged.")
    has_basis = "/GenECP" in steps[0].route and len(first) > 1
    return Job(
        steps,
        elements,
        start,
        charge,
        multiplicity,
        _level(first[1]) if has_basis else "",
        frozen,
        scan,
    )


# ---------- the chemistry ----------


@dataclass
class Outcome:
    """Where a job's geometry goes and what it is."""

    structure: Structure
    path: list[np.ndarray]  # the optimization's structures, the last one converged
    imaginary: list[tuple[float, np.ndarray]]  # each imaginary mode in the job's frame


def _target(library: dict[str, Structure], job: Job, ending: Ending) -> Structure:
    """What the job relaxes to: a TS search to the nearest TS; a constrained optimization that
    holds a bond the nearest TS forms or breaks to that TS; a minimum to the nearest minimum,
    or where the nearest structure falls to."""
    if job.kind == "sp":  # moves nothing
        found = saga_library.nearest(library, job.elements, job.start)
        if found is not None:
            return found
    ts = saga_library.nearest(library, job.elements, job.start, ts=True)
    if job.kind == "child" and ts is not None:
        return ts
    held = [set(atoms) for atoms in job.frozen] + ([set(job.scan["atoms"])] if job.scan else [])
    if ts is not None and any({a, b} in held for a, b, _ in ts.reacting):
        return ts
    found = saga_library.nearest(library, job.elements, job.start)
    if found is None:
        raise ValueError("The simulated cluster has no structure with these atoms.")
    if (found.is_ts or ending.slips) and found.falls_to:
        return library[found.falls_to]
    return found


def _other_mode(positions: np.ndarray) -> np.ndarray:
    """A motion that has nothing to do with any step: the PH3 (or the first atoms) turning."""
    mode = np.zeros_like(positions)
    mode[-1] = (0.55, 0.0, 0.1)
    mode[4 % len(mode)] = (0.0, 0.0, 0.5)
    return mode


def _imaginary(structure: Structure, turned, end, ending: Ending, constrained: bool):
    """The imaginary modes at the end of the job, each a frequency and its displacements."""
    if ending.mode == "one" and not structure.is_ts:
        return [(-31.2, _other_mode(end))]
    if not structure.is_ts or ending.mode == "none":
        return []
    first = structure.frequencies[0] * (0.93 if constrained else 1.0)
    if ending.mode == "wrong":
        return [(round(first, 4), _other_mode(end))]
    found = [(round(first, 4), turned)]
    if ending.mode == "two":
        found.append((-44.7, _other_mode(end)))
    return found


def run(library: dict[str, Structure], job: Job, ending: Ending) -> Outcome:
    """The path of the job's optimization and the modes at its end (a single point stays where
    it is). A scan's points are made in `_scan_step`."""
    structure = _target(library, job, ending)
    end, turn = saga_library.placed_on(structure.positions, job.start)
    if job.kind == "sp":
        return Outcome(structure, [job.start], [])
    if job.frozen:
        kept = [(atoms, saga_library.coordinate(job.start, atoms)) for atoms in job.frozen]
        end = saga_library.held(end, kept)
    if job.kind == "child" and ending.mode in ("wrong", "two"):
        end = saga_library.distorted(end, 0.15)  # another saddle point, somewhere near
    mode = structure.mode @ turn if structure.mode is not None else None
    middle = (job.start + end) / 2
    if job.frozen:
        middle = saga_library.held(middle, kept)
    imaginary = _imaginary(structure, mode, end, ending, bool(job.frozen))
    return Outcome(structure, [job.start, middle, end], imaginary)


def energy(outcome: Outcome, level: str, positions: np.ndarray) -> float:
    """The energy at a structure: the library's at the library's own, higher away from it."""
    true = outcome.structure.energies[level]
    off = saga_library.distances(positions) - saga_library.distances(outcome.structure.positions)
    return true + HARTREE_PER_A2 * float(np.mean(off**2))


# ---------- writing the output ----------

HEADER = " Entering Gaussian System, Link 0=g16\n Gaussian 16:  ES64L-G16RevC.01  3-Jul-2019\n"
STAMP = " at Fri Dec 25 12:00:00 2026."
CONVERGED = [" Optimization completed.", "    -- Stationary point found."]
NOT_CONVERGED = [
    " Optimization stopped.",
    "    -- Number of steps exceeded,  NStep= 150",
    " Error termination request processed by link 9999.",
    " Error termination via Lnk1e in /cluster/software/Gaussian/g16_C.01/l9999.exe" + STAMP,
]
NO_SCF = [
    " Convergence failure -- run terminated.",
    " Error termination via Lnk1e in /cluster/software/Gaussian/g16_C.01/l502.exe" + STAMP,
]
CRASH = [
    " galloc:  could not allocate memory.",
    " Error termination via Lnk1e in /cluster/software/Gaussian/g16_C.01/l703.exe" + STAMP,
]
NORMAL = [" Normal termination of Gaussian 16" + STAMP]


def _start(job: Job, step: Step) -> list[str]:
    return [
        " Entering Link 1 = /cluster/software/Gaussian/g16_C.01/l1.exe PID=     4711.",
        DASHES,
        f" {step.route}",
        DASHES,
        " " + "-" * len(step.title),
        f" {step.title}",
        " " + "-" * len(step.title),
        " Symbolic Z-matrix:",
        f" Charge = {job.charge:2d} Multiplicity = {job.multiplicity}",
    ]


def _point(job: Job, positions: np.ndarray, value: float, method: str) -> list[str]:
    return [
        *orientation(rows(job.elements, positions)),
        f" SCF Done:  E({method}) =  {value:.10f}     A.U. after   11 cycles",
    ]


def _basis(job: Job) -> list[str]:
    atoms = rows(job.elements, job.start)
    return basis_block(atoms, SCALES[job.level]) + ecp_block(atoms)


def _mod_redundant(job: Job) -> list[str]:
    if not (job.frozen or job.scan):
        return []
    letters = {2: "B", 3: "A", 4: "D"}
    lines = [f" {letters[len(a)]} {' '.join(map(str, a))} F" for a in job.frozen]
    if job.scan:
        atoms = job.scan["atoms"]
        lines.append(
            f" {letters[len(atoms)]} {' '.join(map(str, atoms))} "
            f"S {job.scan['steps']} {job.scan['step']:.4f}"
        )
    return [" The following ModRedundant input section has been read:", *lines, ""]


FAILURES = {"unconverged": NOT_CONVERGED, "scf_failure": NO_SCF, "crash": CRASH}


def _optimization(job: Job, outcome: Outcome, ending: Ending) -> tuple[list[str], np.ndarray]:
    """The optimization's structures and how it ends, with its last structure."""
    path = outcome.path if ending.kind == "normal" else outcome.path[:-1]
    lines = _mod_redundant(job)
    for number, positions in enumerate(path, start=1):
        value = energy(outcome, "DZ", positions)
        if ending.kind == "scf_failure" and number == len(path):
            lines += orientation(rows(job.elements, positions)) + NO_SCF
            return lines, positions
        lines += _point(job, positions, value, "RPBE-PBE")
        lines.append(f" Step number {number:3d} out of a maximum of  150")
    return lines + FAILURES.get(ending.kind, CONVERGED), path[-1]


def scan_curve(library: dict[str, Structure], job: Job) -> list[tuple[np.ndarray, float]]:
    """A relaxed scan's points: the coordinate goes its steps while everything else follows,
    and the energy has its top where the nearest TS has that coordinate."""
    outcome = run(library, job, Ending())
    atoms, step = job.scan["atoms"], job.scan["step"]
    first = saga_library.coordinate(job.start, atoms)
    held = [(a, saga_library.coordinate(job.start, a)) for a in job.frozen]
    top = saga_library.coordinate(outcome.structure.positions, atoms)
    base, _ = saga_library.placed_on(outcome.structure.positions, job.start)
    points = []
    for number in range(job.scan["steps"] + 1):
        value = first + number * step
        positions = saga_library.held(base, [*held, (atoms, value)])
        points.append((positions, outcome.structure.energies["DZ"] - 0.12 * (value - top) ** 2))
    return points


def _scan(library, job: Job) -> tuple[list[str], np.ndarray]:
    lines, points = _mod_redundant(job), scan_curve(library, job)
    for number, (positions, value) in enumerate(points, start=1):
        lines += _point(job, positions, value, "RPBE-PBE")
        lines.append(
            f" Step number   1 out of a maximum of  150 on scan point {number:5d} "
            f"out of {len(points):5d}"
        )
        lines += CONVERGED
    return lines, points[-1][0]


def frequencies_of(outcome: Outcome) -> list[float]:
    """The job's 3N-6 frequencies: its imaginary ones, then the structure's real ones."""
    found = [value for value, _ in outcome.imaginary]
    real = [f for f in outcome.structure.frequencies if f > 0]
    count = 3 * len(outcome.structure.elements) - 6 - len(found)
    # one real mode too few when a TS's imaginary mode is missing: a soft one takes its place
    real = [round(real[0] * 0.9, 4)] * max(0, count - len(real)) + real
    return found + real[len(real) - count :]


def _modes(job: Job, outcome: Outcome) -> list[str]:
    """The frequency tables: the imaginary modes with their motion, made-up real ones."""
    frequencies, count = frequencies_of(outcome), len(job.elements)
    modes = [mode for _, mode in outcome.imaginary]
    angles = np.arange(count)[:, None] + np.arange(3)[None, :]
    modes += [
        0.4 * np.cos(angles * (1 + 0.37 * n) + n) for n in range(len(frequencies) - len(modes))
    ]
    lines = frequency_block(frequencies, count)
    at = 0
    for start in range(0, len(frequencies), 3):
        chunk = modes[start : start + 3]
        at += 7  # the lines above each table of displacements
        for atom, element in enumerate(job.elements):
            moves = "".join(
                " " + "".join(f"{round(float(v), 2) + 0.0:7.2f}" for v in mode[atom])
                for mode in chunk
            )
            lines[at + atom] = f" {atom + 1:5d} {saga_library.NUMBERS[element]:3d}{moves}"
        at += count
    return lines


def thermochemistry(elements, positions, frequencies, value: float) -> list[str]:
    """Gaussian's thermochemistry block, consistent with the frequencies and the geometry."""
    found = saga_library.corrections(elements, positions, frequencies)
    turns = saga_library.rotational_temperatures(elements, positions)
    return [
        " Temperature   298.150 Kelvin.  Pressure   1.00000 Atm.",
        f" Molecular mass: {saga_library.mass(elements):11.5f} amu.",
        " Rotational symmetry number  1.",
        " Rotational temperatures (Kelvin) " + "".join(f"{t:11.5f}" for t in turns),
        f" Zero-point correction={found['zpe']:35.6f} (Hartree/Particle)",
        f" Thermal correction to Energy={found['e']:28.6f}",
        f" Thermal correction to Enthalpy={found['h']:26.6f}",
        f" Thermal correction to Gibbs Free Energy={found['g']:17.6f}",
        f" Sum of electronic and zero-point Energies={value + found['zpe']:21.6f}",
        f" Sum of electronic and thermal Energies={value + found['e']:24.6f}",
        f" Sum of electronic and thermal Enthalpies={value + found['h']:22.6f}",
        f" Sum of electronic and thermal Free Energies={value + found['g']:19.6f}",
    ]


def _frequency(job: Job, outcome: Outcome, positions: np.ndarray) -> list[str]:
    value = energy(outcome, "DZ", positions)
    lines = [" Full point group                 C1      NOp   1"]
    lines += _point(job, positions, value, "RPBE-PBE") + _modes(job, outcome)
    return lines + thermochemistry(job.elements, positions, frequencies_of(outcome), value)


def _single_point(job: Job, step: Step, outcome: Outcome, first: bool) -> list[str]:
    """An SCF guess, a single point or a stability check at the geometry the job started at."""
    if "HF/" in step.route:
        level, method = "HF", "RHF"
    else:
        level, method = ("QZ" if job.level == "QZ" else "DZ"), "RPBE-PBE"
    lines = _basis(job) if first and job.level else []
    lines += _point(job, job.start, energy(outcome, level, job.start), method)
    if "Stable" in step.route:
        lines.append(" The wavefunction is stable under the perturbations considered.")
    return lines


def write_output(library: dict[str, Structure], job: Job, ending: Ending) -> tuple[str, np.ndarray]:
    """The whole output of the job and its last structure (what its checkpoint holds)."""
    outcome = run(library, job, ending)
    lines: list[str] = []
    last = job.start
    for number, step in enumerate(job.steps):
        lines += _start(job, step)
        if job.kind == "sp" and ending.kind != "normal":
            lines += orientation(rows(job.elements, last)) + FAILURES[ending.kind]
            break
        if step.kind == "sp":
            lines += _single_point(job, step, outcome, number == 0)
        elif step.kind == "freq":
            lines += _frequency(job, outcome, last)
        else:
            found, last = _scan(library, job) if job.scan else _optimization(job, outcome, ending)
            lines += found
            if ending.kind != "normal":
                break
        lines += NORMAL
    return HEADER + "\n".join(lines) + "\n", last


def write_checkpoint(job_id: str, job: Job, positions: np.ndarray) -> bytes:
    """The gzipped formatted checkpoint of a job's last structure."""
    return gzip.compress(water_fchk(job_id, rows(job.elements, positions)), mtime=0)
