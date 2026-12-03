"""Synthetic water parent result for the local Gaussian checkpoint handoff."""

import gzip
import os
from pathlib import Path

if __package__:
    from .gaussian_text import frequency_block, moved, output, step
else:  # The fake submitter is also invoked as a script in the submission directory.
    from gaussian_text import frequency_block, moved, output, step

WATER = [("O", 8, 0.0, 0.0, 0.0), ("H", 1, 0.76, 0.59, 0.0), ("H", 1, -0.76, 0.59, 0.0)]


def water_fchk(job_id: str, atoms=WATER) -> bytes:
    """Gaussian formatted-checkpoint scalar and array records for the synthetic parent; D305:
    at `atoms`, where its optimization ended."""
    numbers = [atom[1] for atom in atoms]
    bohr = [v / 0.529177210903 for atom in atoms for v in atom[2:]]
    lines = [
        f"Synthetic water parent {job_id}",
        f"{'Freq':10s}{'RB3LYP':30s}{'STO-3G':30s}",
        f"{'Number of atoms':40s}   I     {len(atoms):12d}",
        f"{'Charge':40s}   I     {0:12d}",
        f"{'Multiplicity':40s}   I     {1:12d}",
        f"{'Atomic numbers':40s}   I   N={len(numbers):12d}",
        "".join(f"{number:12d}" for number in numbers),
        f"{'Current cartesian coordinates':40s}   R   N={len(bohr):12d}",
    ]
    for start in range(0, len(bohr), 5):
        lines.append("".join(f"{v:16.8E}" for v in bohr[start : start + 5]))
    return ("\n".join(lines) + "\n").encode("ascii")


def write_completed_preopt(
    directory: Path,
    stem: str,
    job_id: str,
    pair: list[int],
    *,
    relevant: bool = True,
    compound: bool = False,
    start=WATER,
    end=WATER,
) -> None:
    """Write the same frequencies for bond-directed and unrelated imaginary motion; with
    `compound`, as one `Opt Freq` step from coordinates whose frequency runs as Gaussian's
    internal second job step (D279d). D305: the five steps start at `start` and the
    constrained optimization ends at `end`."""
    i, j = (n - 1 for n in pair)
    delta = tuple(b - a for a, b in zip(WATER[i][2:], WATER[j][2:], strict=True))
    motion = delta if relevant else (0.0, 0.0, 0.75)
    block = frequency_block([-425.0, 1600.0, 3600.0], len(WATER))
    for n, atom in enumerate(WATER):
        sign = -1 if n == i else int(n == j)
        imaginary = [sign * 0.5 * component for component in motion]
        vectors = [*imaginary, 0, 0.25, 0.2, -0.25, 0, 0.1]
        block[n - len(WATER)] = f" {n + 1:5d} {atom[1]:3d}" + "".join(f" {v:6.2f}" for v in vectors)
    common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
    modredundant = [
        " The following ModRedundant input section has been read:",
        f" B {pair[0]} {pair[1]} F",
        "",
    ]
    if compound:
        text = output(
            step("#p HF/Gen Opt=(Tight,ModRedundant) Freq", [WATER], converged=True,
                 body=modredundant),
            step("#P Geom=AllCheck Guess=TCheck SCRTyp=Grad RHF/Gen Freq", [WATER], after=block,
                 internal=True),
        )  # fmt: skip
    else:
        text = output(*_five_steps(common, block, modredundant, start, end))
    _write_files(directory, stem, job_id, text, end)


def write_node_preopt(directory: Path, stem: str, job_id: str, lines, columns) -> None:
    """D302: a node parent's five steps at the water geometry whose optimization froze each of
    `lines` (ModRedundant lines, as the helper writes them), with three frequency `columns`,
    each (frequency, rows): one displacement row per atom, or None for a real mode."""
    block = frequency_block([f for f, _ in columns], len(WATER))
    for n, atom in enumerate(WATER):
        vectors = []
        for _, rows in columns:
            vectors += list(rows[n]) if rows else [0, 0.25, 0.2]
        block[n - len(WATER)] = f" {n + 1:5d} {atom[1]:3d}" + "".join(f" {v:6.2f}" for v in vectors)
    common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
    modredundant = [" The following ModRedundant input section has been read:"]
    modredundant += [" " + line for line in lines] + [""]
    _write_files(directory, stem, job_id, output(*_five_steps(common, block, modredundant)))


def along(pair, size=0.5):
    """Displacement rows that stretch the bond of `pair` of WATER and move nothing else."""
    i, j = (n - 1 for n in pair)
    delta = [b - a for a, b in zip(WATER[i][2:], WATER[j][2:], strict=True)]
    return [
        tuple((-1 if n == i else int(n == j)) * size * c for c in delta) for n in range(len(WATER))
    ]


def _five_steps(common, block, modredundant, start=WATER, end=WATER):
    """Jonas's five steps; D305: an optimization from `start` that ends at `end` (one water
    geometry when they are the same)."""
    path = [start] if end is start else [start, end]
    return (
        step("#p HF/Gen SP", [start]),
        step(common + " SP", [start]),
        step(common + " Stable=(Opt,RRHF)", [start]),
        step(common + " Opt=(Tight,ModRedundant)", path, converged=True, body=modredundant),
        step(common + " Freq", [end], after=block),
    )


def _write_files(directory: Path, stem: str, job_id: str, text: str, atoms=WATER) -> None:
    (directory / (stem + ".out")).write_text(text, encoding="ascii")
    checkpoint = stem + ".fchk.gz"
    (directory / checkpoint).write_bytes(gzip.compress(water_fchk(job_id, atoms), mtime=0))
    log = directory / (stem + ".log")
    log.write_text(
        f"Starting job {job_id} on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
        f"JobName: {stem}\n"
        f"Checking normal termination:\n -> {stem}.out\n normally terminated\n"
        f"Copying './{stem}.out' to submission folder...\n"
        f"Copying './{checkpoint}' to submission folder...\n"
        f"Job exited normally.\nJob {job_id} completed at noon\n",
        encoding="ascii",
    )
    # UTC 09:00, an hour after the recorded CET start, independent of the CI clock.
    for name in (stem + ".out", checkpoint, log.name):
        os.utime(directory / name, (1795510800, 1795510800))


def _modes_block(frequencies, pair, relevant=True, rows=None) -> list[str]:
    """A frequency table whose imaginary columns move `pair` along its bond (or not), or each
    atom by `rows`."""
    i, j = (n - 1 for n in pair)
    delta = tuple(b - a for a, b in zip(WATER[i][2:], WATER[j][2:], strict=True))
    motion = delta if relevant else (0.0, 0.0, 0.75)
    block = frequency_block(list(frequencies), len(WATER))
    for n, atom in enumerate(WATER):
        sign = -1 if n == i else int(n == j)
        vectors = []
        for f in frequencies:
            if f < 0 and rows is not None:
                vectors += list(rows[n])
            elif f < 0:
                vectors += [sign * 0.5 * component for component in motion]
            else:
                vectors += [0, 0.25, 0.2]
        block[n - len(WATER)] = f" {n + 1:5d} {atom[1]:3d}" + "".join(f" {v:6.2f}" for v in vectors)
    return block


def ts_child_text(pair, *, frequencies=(-425.0, 1600.0, 3600.0), relevant=True,
                  converged=True, constrained=False, rows=None, start=WATER) -> str:  # fmt: skip
    """D272d: a TS child's output (steps 4 and 5 of the project TS input) at the water
    geometry: an unconstrained TS optimization, then frequencies with their displacements.
    D305: the optimization starts at `start` (the parent's end) and ends at the water
    geometry."""
    common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
    body = [" The following ModRedundant input section has been read:",
            f" B {pair[0]} {pair[1]} F", ""] if constrained else []  # fmt: skip
    route = common + " Opt=(RecalcFC=30,MaxCycles=150,TS,NoEigenTest,Tight"
    route += ",ModRedundant)" if constrained else ")"
    path = [WATER] if start is WATER else [start, WATER]
    return output(
        step(route, path, converged=converged, body=body),
        step(common + " Freq", [WATER], after=_modes_block(frequencies, pair, relevant, rows)),
    )


def minimum_text(frequencies=(1600.0, 3600.0, 3700.0), start=WATER) -> str:
    """D272e: an unconstrained five-step project minimum at the water geometry. D305: its
    first three steps are at `start`, where its optimization starts and from which it moves
    to the water geometry."""
    common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
    path = [WATER] if start is WATER else [start, WATER]
    return output(
        step("#p HF/Gen SP", [start]),
        step(common + " SP", [start]),
        step(common + " Stable=(Opt,RRHF)", [start]),
        step(common + " Opt=(Tight)", path, converged=True),
        step(common + " Freq", [WATER], after=_modes_block(frequencies, [1, 2])),
    )


def write_finished(directory: Path, stem: str, job_id: str, text: str) -> None:
    """A finished job's copied-back output, checkpoint and wrapper log, as the wrapper leaves
    them, timed as `write_completed_preopt` does."""
    (directory / (stem + ".out")).write_text(text, encoding="ascii")
    checkpoint = stem + ".fchk.gz"
    (directory / checkpoint).write_bytes(gzip.compress(water_fchk(job_id), mtime=0))
    log = directory / (stem + ".log")
    log.write_text(
        f"Starting job {job_id} on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
        f"JobName: {stem}\n"
        f"Checking normal termination:\n -> {stem}.out\n normally terminated\n"
        f"Copying './{stem}.out' to submission folder...\n"
        f"Copying './{checkpoint}' to submission folder...\n"
        f"Job exited normally.\nJob {job_id} completed at noon\n",
        encoding="ascii",
    )
    for name in (stem + ".out", checkpoint, log.name):
        os.utime(directory / name, (1795510800, 1795510800))


def moving_ts_text(pair, *, shift=0.3, frequencies=(-425.0, 1600.0, 3600.0)) -> str:
    """D304: a five-step TS job whose steps 1-3 sit at the water geometry and whose
    optimization and frequencies end `shift` Å away from it."""
    common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
    end = moved(WATER, shift)
    return output(
        step("#p HF/Gen SP", [WATER]),
        step(common + " SP", [WATER]),
        step(common + " Stable=(Opt,RRHF)", [WATER]),
        step(
            common + " Opt=(RecalcFC=30,MaxCycles=150,TS,NoEigenTest,Tight)", [end], converged=True
        ),
        step(common + " Freq", [end], after=_modes_block(frequencies, pair)),
    )
