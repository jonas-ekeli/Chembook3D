"""Evidence for choosing a mode from a submitted pre-optimization: the local pilot's and the
D266 test jobs' one frozen pair (`inspect_preoptimization`), or a Saga node parent's one to four
frozen bonds, angles and dihedrals (`inspect_node_parent`, D302c)."""

import hashlib
import math
import re
from pathlib import Path

import numpy as np

from chembook3d import xyz
from chembook3d.parsers import gaussian, saga_job
from chembook3d.remote import saga_prepare
from chembook3d.remote.checkpoint_ts import (
    LINK,
    node_parent_geometry,
    parent_geometry,
    read_snapshot,
)
from chembook3d.services.geometry import matches
from chembook3d.thermochem import LINEAR_POINT_GROUPS

_NORMAL_END = re.compile(r"^ Normal termination of Gaussian [^\r\n]+", re.M)
_MODE_LINE = re.compile(r"^ Frequencies\s+--\s+(.+)$")
# D269: floor for a mode the agent may pick as a TS guess. The pair's relative motion lies
# within 60° of the bond, and the stretch is at least a quarter of the largest atom's motion.
MIN_ALIGNMENT = 0.5
MIN_BOND_SHARE = 0.25
# A202: half the last printed place of a normal mode's displacement (two decimals)
ROUNDING = 0.005


def _frequency_frame(lines: list[str], elements: list[str]) -> list[list[float]]:
    # Gaussian prints normal displacements in its standard axes when it uses symmetry.
    # Under NoSymm, only the input (or Z-matrix) orientation may be present.
    frames = {}
    for n, line in enumerate(lines):
        if _MODE_LINE.match(line):
            break
        if line.strip() in {"Standard orientation:", "Input orientation:", "Z-Matrix orientation:"}:
            frames[line.strip()] = n
    for name in ("Standard orientation:", "Input orientation:", "Z-Matrix orientation:"):
        if name in frames:
            first = frames[name] + 5
            break
    else:
        raise ValueError("The frequency step did not print a Cartesian orientation for its modes.")
    coordinates = []
    for index, symbol in enumerate(elements, start=1):
        row = lines[first + index - 1].split()
        if len(row) != 6 or row[:2] != [str(index), str(xyz.ELEMENTS.index(symbol) + 1)]:
            raise ValueError("Frequency geometry atom order differs from the submitted parent.")
        coords = [float(v) for v in row[3:]]
        if not all(math.isfinite(v) for v in coords):
            raise ValueError("Frequency geometry contains non-finite coordinates.")
        coordinates.append(coords)
    if set(lines[first + len(elements)].strip()) != {"-"}:
        raise ValueError("Frequency geometry atom count differs from the submitted parent.")
    return coordinates


def _projection(
    index: int,
    frequency: float,
    unit: list[float],
    first: list[str],
    second: list[str],
    largest: float,
) -> dict:
    """Bond evidence for one imaginary mode; `largest` is its largest atom displacement."""
    delta = [float(b) - float(a) for a, b in zip(first, second, strict=True)]
    length = math.hypot(*delta)
    projection = math.fsum(d * u for d, u in zip(delta, unit, strict=True))
    # Each printed component was rounded by at most half a unit in its last place.
    # Propagate both atoms' rounding through the dot product to distinguish motion from zero.
    resolution = 0.0
    for a, b, u in zip(first, second, unit, strict=True):
        for value in (a, b):
            decimals = len(value.partition(".")[2])
            resolution += abs(u) * 0.5 * 10.0**-decimals
    alignment = min(1.0, abs(projection) / length) if length else 0.0
    share = abs(projection) / largest if largest else 0.0
    return {
        "mode_index": index,
        "frequency_cm1": frequency,
        "relative_displacement": length,
        "bond_projection": projection,
        "alignment": alignment,
        "bond_share": share,
        "resolved": abs(projection) > resolution,  # D273: the stretch is more than rounding
        "eligible": abs(projection) > resolution
        and alignment >= MIN_ALIGNMENT
        and share >= MIN_BOND_SHARE,
    }


def _mode_count(coordinates: list[list[float]], point_group: str | None) -> int:
    # Gaussian's full point group identifies a linear rotor even for an almost-linear
    # printed geometry. With symmetry disabled, check collinearity in Cartesian space.
    n = len(coordinates)
    group = (point_group or "").upper()
    if n == 2 or group in LINEAR_POINT_GROUPS:
        return 3 * n - 5
    if group in {"", "C1"}:
        centered = np.asarray(coordinates) - np.mean(coordinates, axis=0)
        axis = np.linalg.svd(centered, full_matrices=False)[2][0]
        perpendicular = centered - np.outer(centered @ axis, axis)
        if np.linalg.norm(perpendicular, axis=1).max() <= 2e-6:  # six-decimal XYZ precision
            return 3 * n - 5
    return 3 * n - 6


def coordinate_change(
    positions: list[list[float]], mode: list[list[float]], atoms: list[int], rounding: float
) -> dict:
    """A202: how much an angle or dihedral changes along a mode, per unit of its displacements,
    and how much their printed rounding (`rounding` per component) could account for, through
    the coordinate's gradient."""

    def value(moved: list[list[float]]) -> float:
        return saga_prepare.coordinate_value(moved, atoms)

    def turned(after: float, before: float) -> float:
        return (after - before + 180.0) % 360.0 - 180.0  # a dihedral across ±180°

    h = 1e-4
    start = value(positions)
    along = turned(
        value([[p[k] + h * m[k] for k in range(3)] for p, m in zip(positions, mode, strict=True)]),
        value([[p[k] - h * m[k] for k in range(3)] for p, m in zip(positions, mode, strict=True)]),
    ) / (2 * h)
    error = 0.0
    for atom in atoms:
        for k in range(3):
            moved = [p[:] for p in positions]
            moved[atom - 1][k] += h
            error += abs(turned(value(moved), start) / h) * rounding
    letter = saga_prepare.SCAN_LETTERS[len(atoms)]
    return {
        "type": saga_prepare.SCAN_NAMES[letter],
        "atoms": list(atoms),
        "change": along,
        "rounding": error,
        "resolved": abs(along) > error,
    }


def _frequency_evidence(
    lines: list[str],
    elements: list[str],
    pair: list[int],
    optimized: list[xyz.Atom],
    point_group: str | None = None,
) -> dict:
    """The D269 evidence of one bond for each imaginary mode."""
    found = _frequency_modes(lines, elements, [pair], optimized, point_group)
    return {
        "frequency_geometry": found["frequency_geometry"],
        "modes": [mode["bonds"][0] for mode in found["modes"]],
    }


def _frequency_modes(
    lines: list[str],
    elements: list[str],
    pairs: list[list[int]],
    optimized: list[xyz.Atom],
    point_group: str | None = None,
    others: list[list[int]] = (),
) -> dict:
    """Each imaginary mode with the D269 evidence of every bond in `pairs` and the A202 change
    of every angle or dihedral in `others`."""
    coordinates = _frequency_frame(lines, elements)
    frame = [[symbol, *v] for symbol, v in zip(elements, coordinates, strict=True)]
    if not all(math.isfinite(v) for a in optimized for v in (a.x, a.y, a.z)):
        raise ValueError("The converged frozen geometry contains non-finite coordinates.")
    if not matches(
        [[a.element, a.x, a.y, a.z] for a in optimized],
        frame,
        2e-6,  # Each Cartesian coordinate is printed to six decimal places in angstroms.
    ):
        raise ValueError("The frequency geometry differs from the converged frozen geometry.")
    units = []
    for pair in pairs:
        i, j = (atom - 1 for atom in pair)
        bond = [b - a for a, b in zip(coordinates[i], coordinates[j], strict=True)]
        length = math.hypot(*bond)
        if not math.isfinite(length) or not length:
            raise ValueError("Cannot determine a bond direction from the frequency geometry.")
        units.append((i, j, [v / length for v in bond]))
    modes, count = [], 0
    atomic_numbers = [str(xyz.ELEMENTS.index(symbol) + 1) for symbol in elements]
    for n, line in enumerate(lines):
        if not (match := _MODE_LINE.match(line)):
            continue
        frequencies = [float(v) for v in match[1].split()]
        if not 1 <= len(frequencies) <= 3 or not all(map(math.isfinite, frequencies)):
            raise ValueError("Incomplete or invalid Gaussian frequency block.")
        numbers = [str(k) for k in range(count + 1, count + len(frequencies) + 1)]
        if n < 2 or numbers not in [lines[n - 2].split(), lines[n - 1].split()]:
            raise ValueError("Gaussian mode numbers are missing or out of sequence.")
        header = next(
            (
                k
                for k in range(n + 1, min(n + 15, len(lines)))
                if lines[k].split()[:2] == ["Atom", "AN"]
            ),
            None,
        )
        if header is None or any(_MODE_LINE.match(s) for s in lines[n + 1 : header]):
            raise ValueError("The frequency block is missing its Cartesian displacement table.")
        rows = []
        for k, number in enumerate(atomic_numbers, start=1):
            fields = lines[header + k].split()
            values = fields[2:]
            if (
                fields[:2] != [str(k), number]
                or len(values) != 3 * len(frequencies)
                or any(not re.fullmatch(r"[+-]?\d{1,3}\.\d{1,12}", v) for v in values)
            ):
                raise ValueError("Incomplete displacement table or mismatched atom order.")
            rows.append(values)
        if re.match(r"^\s*\d+\s+\d+\s+[+-]?\d+\.\d+", lines[header + len(rows) + 1]):
            raise ValueError("Displacement table atom count differs from the submitted parent.")
        for offset, frequency in enumerate(frequencies):
            count += 1
            if frequency < 0:
                col = slice(3 * offset, 3 * offset + 3)
                largest = max(math.hypot(*map(float, row[col])) for row in rows)
                vectors = [[float(v) for v in row[col]] for row in rows]
                places = min(len(v.partition(".")[2]) for row in rows for v in row[col])
                changes = [
                    coordinate_change(coordinates, vectors, atoms, 0.5 * 10.0**-places)
                    for atoms in others
                ]
                bonds = [
                    _projection(count, frequency, unit, rows[i][col], rows[j][col], largest)
                    for i, j, unit in units
                ]
                modes.append({"mode_index": count, "frequency_cm1": frequency, "bonds": bonds,
                              "coordinates": changes})  # fmt: skip
    if not count:
        raise ValueError("The final step did not print frequencies and displacements.")
    expected = _mode_count(coordinates, point_group)
    if count != expected:
        raise ValueError(
            f"Expected {expected} vibrational frequencies for this geometry, found {count}."
        )
    return {"frequency_geometry": frame, "modes": modes}


def preoptimization_modes(
    text: str, submitted: str, stem: str, pair: list[int], rule: bool = False
) -> dict:
    """The imaginary modes at the frozen geometry of a submitted parent with one frozen pair:
    Jonas's five steps, or with `rule` a Saga node parent laid out by the rule of D279d, whose
    Freq on the optimization's route runs as a second, internal job step."""
    if rule:
        atoms, frozen, charge_spin, _ = node_parent_geometry(submitted, stem)
        kinds, _ = saga_prepare.layout(submitted, "parent's input", frequency=True)
        frozen = frozen[0] if len(frozen) == 1 else None
    else:
        atoms, frozen, charge_spin, _ = parent_geometry(submitted, stem)
        kinds = ["sp", "sp", "sp", "opt", "freq"]
    if pair != frozen:
        raise ValueError("Expected the frozen atom pair in the submitted parent.")
    steps, endings, at = _parent_steps(text, submitted, kinds, charge_spin)
    opt = steps[at]
    bond_names = {
        f"frozen {letter}({a},{b})".upper() for a, b in (pair, pair[::-1]) for letter in ("B", "R")
    }
    if len(opt.constraints) != 1 or opt.constraints[0].upper() not in bond_names:
        raise ValueError("The optimized frozen bond does not match the selected parent distance.")
    optimized = opt.geometries[opt.converged_geometries[-1]]
    elements = [atom.element for atom in atoms]
    return _frequency_evidence(
        text[endings[at].end() :].splitlines(),
        elements,
        pair,
        optimized,
        steps[at + 1].thermo.get("point_group"),
    )


def _constraint_names(atoms: list[int]) -> set[str]:
    """How Gaussian names a frozen coordinate, its atoms either way round."""
    letters = {2: ("B", "R"), 3: ("A",), 4: ("D",)}[len(atoms)]
    return {
        f"FROZEN {letter}({','.join(map(str, order))})"
        for letter in letters
        for order in (atoms, atoms[::-1])
    }


def node_parent_modes(text: str, submitted: str, stem: str, freeze: list[list[int]]) -> dict:
    """D302c: the imaginary modes at the frozen geometry of a Saga node parent laid out by the
    rule of D279d, with the D269 evidence of every frozen bond and the A202 change of every
    frozen angle and dihedral. A mode is eligible as a TS guess when it meets the D269 floor on
    at least one frozen bond, or with no frozen bond when it changes a frozen angle or dihedral
    by more than the printed rounding of its displacements; `met_by` names the coordinates
    that make it so (A215)."""
    atoms, frozen, charge_spin, _ = node_parent_geometry(submitted, stem)
    if frozen != freeze:
        raise ValueError("Expected the frozen coordinates in the submitted parent (D302).")
    kinds, _ = saga_prepare.layout(submitted, "parent's input", frequency=True)
    steps, endings, at = _parent_steps(text, submitted, kinds, charge_spin)
    opt = steps[at]
    names = [_constraint_names(coordinate) for coordinate in freeze]
    matched = [
        [n for n, found in enumerate(names) if constraint.upper() in found]
        for constraint in opt.constraints
    ]
    if len(opt.constraints) != len(freeze) or sorted(sum(matched, [])) != list(range(len(freeze))):
        raise ValueError("The optimized frozen coordinates do not match the parent's (D302).")
    optimized = opt.geometries[opt.converged_geometries[-1]]
    bonds = [coordinate for coordinate in freeze if len(coordinate) == 2]
    others = [coordinate for coordinate in freeze if len(coordinate) > 2]
    found = _frequency_modes(
        text[endings[at].end() :].splitlines(),
        [atom.element for atom in atoms],
        bonds,
        optimized,
        steps[at + 1].thermo.get("point_group"),
        others,
    )
    modes = []
    for mode in found["modes"]:
        evidence = [
            {"atoms": list(pair), **{k: v for k, v in bond.items()
                                     if k not in ("mode_index", "frequency_cm1")}}
            for pair, bond in zip(bonds, mode["bonds"], strict=True)
        ]  # fmt: skip
        if bonds:
            met_by = [bond["atoms"] for bond in evidence if bond["eligible"]]
        else:
            met_by = [change["atoms"] for change in mode["coordinates"] if change["resolved"]]
        modes.append(
            {
                "mode_index": mode["mode_index"],
                "frequency_cm1": mode["frequency_cm1"],
                "bonds": evidence,
                "coordinates": mode["coordinates"],
                "eligible": bool(met_by),
                "met_by": met_by,
            }
        )
    return {"frequency_geometry": found["frequency_geometry"], "modes": modes}


def _parent_steps(
    text: str, submitted: str, kinds: list[str], charge_spin: list[str]
) -> tuple[list, list, int]:
    """The parent's printed steps checked against its input's layout and routes; the index of
    its converged optimization."""
    inputs = LINK.split(submitted.replace("\r\n", "\n"))
    # each printed job step: what it does and its input step (None for an internal Freq)
    printed: list[tuple[str, int | None]] = []
    for index, kind in enumerate(kinds):
        printed += [("opt", index), ("freq", None)] if kind == "optfreq" else [(kind, index)]
    count = len(printed)
    endings = list(_NORMAL_END.finditer(text))
    if (
        len(endings) != count
        or text[endings[-1].end() :].strip()
        or re.search(r"^[ \t]*Error termination\b", text, re.M)
    ):
        raise ValueError(f"Expected {count} normally terminated Gaussian parent steps.")
    steps = gaussian.parse(text).steps
    if len(steps) != count:
        raise ValueError(f"Expected {count} Gaussian parent steps.")
    start = 0
    for step, (kind, index), end in zip(steps, printed, endings, strict=True):
        chunk = text[start : end.start()]
        start = end.end()
        words = gaussian.split_route_words(step.route.text if step.route else "")
        keys = {gaussian.keyword_of(word)[0] for word in words}
        does = {"sp": set(), "opt": {"OPT"}, "freq": {"FREQ"}}[kind]
        if (
            step.termination != "normal"
            or (keys & {"OPT", "FREQ"}) - {"FREQ" if kind == "opt" else ""} != does
            or not re.search(r"^[ \t]*-{10,}[ \t]*\r?\n #", chunk, re.M)
        ):
            raise ValueError("Expected normally terminated steps as the parent's input lays out.")
        if index is not None:
            header = re.split(r"\n[ \t]*\n", inputs[index].strip(), maxsplit=1)[0]
            approved_words = gaussian.split_route_words(header[header.index("#") :])
            if sorted(w.upper() for w in words) != sorted(w.upper() for w in approved_words):
                raise ValueError(
                    "The printed parent route differs from the approved project input."
                )
            if (step.charge, step.multiplicity) != tuple(map(int, charge_spin)):
                raise ValueError(
                    "The reported parent charge or multiplicity differs from its input."
                )
    at = next(n for n, (kind, _) in enumerate(printed) if kind == "opt")
    opt = steps[at]
    if (
        opt.job_type != "optimization"
        or not opt.optimization_converged
        or not opt.converged_geometries
    ):
        raise ValueError("The constrained parent optimization did not converge.")
    return steps, endings, at


def completed_copyback(log: str, log_path: Path, stem: str, job_id: str) -> tuple[float, bool]:
    report = saga_job.parse(log, job_id, log_path.as_posix())
    start = report.start_timestamp()
    if (
        report.job_name != stem
        or report.state != "completed"
        or report.wrapper_termination != "normal"
        or not report.copy_announced
        or start is None
    ):
        raise ValueError("The wrapper log must confirm this job and its copied output.")
    copy = f"Copying './{stem}.fchk.gz' to submission folder..."
    failure = f"File './{stem}.fchk.gz' could not be copied back home!"
    lines = {line.strip() for line in log[saga_job.last_start(log, job_id).end() :].splitlines()}
    return start, copy in lines and failure not in lines


def inspect_preoptimization(
    submission: Path,
    stem: str,
    job_id: str,
    pair: list[int],
    *,
    submitted_input: bytes | None = None,
    rule: bool = False,
) -> dict:
    """Read the parent's copied output and report every imaginary mode at the frozen geometry
    of its one frozen pair."""

    def evidence(output: str, submitted: str) -> dict:
        return preoptimization_modes(output, submitted, stem, pair, rule)

    return {
        "freeze_distance": list(pair),
        **_inspected(submission, stem, job_id, submitted_input, evidence),
    }


def inspect_node_parent(
    submission: Path, stem: str, job_id: str, freeze: list[list[int]], *, submitted_input: bytes
) -> dict:
    """D302c: read a Saga node parent's copied output and report every imaginary mode at the
    frozen geometry, with the evidence of each frozen coordinate."""

    def evidence(output: str, submitted: str) -> dict:
        return node_parent_modes(output, submitted, stem, freeze)

    return {
        "freeze": [list(atoms) for atoms in freeze],
        **_inspected(submission, stem, job_id, submitted_input, evidence),
    }


def _inspected(submission, stem, job_id, submitted_input, read) -> dict:
    """The copied output's modes by `read`, its digest and the copy-back evidence."""
    if (
        submission.name != "submission"
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", stem)
        or not re.fullmatch(r"[0-9]+", job_id)
    ):
        raise ValueError("Expected the named geometry and receipt from the parent submission.")
    log_path = submission / (stem + ".log")
    try:
        contents, log_meta = read_snapshot(log_path, 1024**2)
        log = contents.decode("utf-8").replace("\r\n", "\n")
        start, checkpoint_copy = completed_copyback(log, log_path, stem, job_id)
        data, meta = read_snapshot(submission / (stem + ".out"), 64 * 1024**2)
        if not start <= meta.st_mtime <= log_meta.st_mtime:
            raise ValueError("Cannot attribute the copied output's modification time to this job.")
        if submitted_input is None:
            submitted_input, _ = read_snapshot(submission / (stem + ".inp"), 256_000)
        evidence = read(data.decode("utf-8"), submitted_input.decode("utf-8"))
    except (IndexError, UnicodeError, OSError) as exc:
        raise ValueError("Parent result files are missing, incomplete or unreadable.") from exc

    return {
        "output_sha256": hashlib.sha256(data).hexdigest(),
        **evidence,
        "checkpoint_copy_announced": checkpoint_copy,
        "start_timestamp": start,
        "log_mtime": log_meta.st_mtime,
    }
