"""A folder of outputs surveyed before anything is imported (D263, FR-MCP-23): per file and job
step what it is, and how the files relate to each other and to the investigation's nodes.

Built on the batch import's scan (`batch_import.scan`), with a staging of its own that is
dropped at the end, so the app's staged files are untouched and nothing is written to the
investigation. Structures are compared whatever their atom order
(`structure_compare.same_structure`), pruned first by an order-independent bound, so the
comparisons of a folder of hundreds of outputs take about a second past their parsing.

The answer is read by Claude, so it is kept short: what a file's steps share is said once for
the file, fields that say nothing are left out, and the files' final structures are numbered
(`geometry`): files with the same number end on the same geometry, and `starts_from` names the
geometry a file's first structure is.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from chembook3d import xyz
from chembook3d.parsers import crest
from chembook3d.parsers.common import ParsedStep
from chembook3d.services import batch_import, imports, irc_ends, thermo_settings
from chembook3d.services import nodes as node_service
from chembook3d.services import structure_compare as compare
from chembook3d.services.geometry import Rows

LOWEST_REAL = 3  # real frequencies listed when a step has no imaginary one
TITLE = 80  # characters of a title kept
SHARED = (
    "level",
    "formula",
    "atoms",
    "charge",
    "multiplicity",
)  # said once per file when steps agree


@dataclass
class _Shape:
    """One structure to compare: whose it is, its key and its order-independent print."""

    owner: int  # file position, or node position
    rows: Rows
    key: tuple  # formula, charge, multiplicity
    print_: compare.Print


def _shape(owner: int, rows: Rows | None, charge: int | None, multiplicity: int | None):
    if not rows:
        return None
    formula = xyz.formula_of(Counter(r[0] for r in rows))
    return _Shape(owner, rows, (formula, charge, multiplicity), compare.signature(rows))


def _kept(found: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in found.items() if v is not None and v != [] and v != {} and v != ""}


def _hartree(value: float | None) -> float | None:
    return None if value is None else round(float(value), 6)


def _step(session: Session, program: str, step: ParsedStep) -> dict[str, Any]:
    resolved = imports._resolve_level(session, program, step, imports.ImportOptions())
    rows = imports._rows(step.final_geometry) or []
    found: dict[str, Any] = {
        "step": step.index,
        "job": step.job_type,
        "level": imports._level_label(resolved.fields, step),
        "formula": xyz.formula_of(Counter(r[0] for r in rows)) if rows else None,
        "atoms": len(rows) or None,
        "charge": step.charge,
        "multiplicity": step.multiplicity,
        "energy": _hartree(step.scf_energy),
        "converged": step.optimization_converged,
        "termination": None if step.termination == "normal" else step.termination,
        "scan": step.scan,
        "constrained": step.constraints or None,
    }
    if step.frequencies:
        imaginary = [round(f, 1) for f in step.frequencies if f < 0]
        found["g"] = _hartree(step.thermo.get("g"))
        found["imaginary"] = imaginary
        found["imaginary_count"] = len(imaginary)
        if not imaginary:
            found["lowest_real"] = [round(f, 1) for f in sorted(step.frequencies)[:LOWEST_REAL]]
    if step.irc is not None:
        counts = Counter(p.path for p in step.irc.points if p.number > 0)
        found["irc"] = {
            step.irc.directions.get(path, f"path {path}"): _kept(
                {"points": counts.get(path, 0), "ending": step.irc.endings.get(path)}
            )
            for path in sorted(set(step.irc.directions) | set(counts))
        }
    return _kept(found)


def _candidates(shape: _Shape, others: list[_Shape], tolerance: float) -> list[_Shape]:
    """Those of the same formula, charge and multiplicity the bound does not rule out."""
    return [
        o
        for o in others
        if o is not shape
        and o.key == shape.key
        and compare.lower_bound(shape.print_, o.print_) <= tolerance
    ]


def survey(
    session: Session, folder: Path, recursive: bool = True, investigation: Path | None = None
) -> dict[str, Any]:
    """D263: what each output in `folder` is (per step: job type, level, charge, multiplicity,
    formula, atoms, energy, G with frequencies, imaginary frequencies, convergence, IRC
    directions) and how the files relate: the same content or the same final geometry as
    another file (a single point or a restart on an optimization), starting where another
    ended, imported before, or a node's structure. Writes nothing."""
    settings = thermo_settings.settings(session)
    staging = imports.Staging()
    try:
        batch = batch_import.scan(staging, folder, recursive, investigation)
        return _survey(
            session,
            batch,
            settings.geometry_tolerance,  # D252
            settings.duplicate_tolerance,  # D62
        )
    finally:
        staging.clear()


@dataclass
class Final:
    """A file's final structure, as the survey's `geometry` numbers compare them."""

    path: str  # inside the folder, with "/"
    step: int
    rows: Rows
    charge: int | None
    multiplicity: int | None
    role: str = "unspecified"  # the role the file suggests (a TS's is no mode-follow end, A188)
    irc_end: str | None = None  # A192: an IRC end's optimization: its IRC file's stem


def final_structures(
    folder: Path,
    recursive: bool = True,
    investigation: Path | None = None,
    tolerance: float = 0.05,
) -> list[Final]:
    """D263c: the final structure of each output in `folder` (the last step with one), read
    as the survey reads them, an IRC end's optimization marked (`irc_end`, A192, within the
    duplicate `tolerance`); nothing is staged for the app or written."""
    staging = imports.Staging()
    try:
        batch = batch_import.scan(staging, folder, recursive, investigation)
        ends = irc_ends.batch_ends(batch.files, tolerance)
        found = []
        for item in batch.files:
            if isinstance(item.staged.parsed, crest.Ensemble):
                continue
            last = batch_import._final(item.staged)
            rows = imports._rows(last.final_geometry) if last is not None else None
            if last is not None and rows:
                role = str(imports._suggested_role(item.staged.parsed.steps))
                end = irc_ends.stem(item.staged.original_name) if item.id in ends else None
                found.append(
                    Final(
                        item.relative, last.index, rows, last.charge, last.multiplicity, role, end
                    )
                )
        return found
    finally:
        staging.clear()


def _file(session: Session, staged: imports.StagedFile) -> dict[str, Any]:
    parsed = staged.parsed
    if isinstance(parsed, crest.Ensemble):
        return {
            "program": parsed.program,
            "conformers": len(parsed.conformers),
            "atoms": parsed.atom_count,
        }
    steps = [_step(session, parsed.program, s) for s in parsed.steps]
    title = next((s.title for s in parsed.steps if s.title), None)
    found: dict[str, Any] = {
        "program": parsed.program,
        "version": parsed.version,
        "title": title[:TITLE] if title else None,
        "role": str(imports._suggested_role(parsed.steps)),
    }
    for name in SHARED:  # said once when every step that gives it agrees
        values = {s[name] for s in steps if name in s}
        if len(values) == 1:
            found[name] = values.pop()
            for s in steps:
                s.pop(name, None)
    found["steps"] = steps
    return found


ANSWER_KEY = (
    "Energies and G in hartree, frequencies in cm-1. level: the number of its "
    "label in levels, from 1. A file's level, formula, atoms, charge and "
    "multiplicity are its steps' when they agree. geometry: files with "
    "the same number end on the same structure (within the same_geometry tolerance: "
    "a single point or restart on an optimization); renumbered: its atoms are "
    "numbered otherwise than the first file with that number; starts_from: the "
    "geometry numbers its first structure is (a restart or continuation); "
    "matches_node: a node's structure within the duplicate tolerance; role: what "
    "the import would suggest. Nothing was imported."
)


def _survey(
    session: Session, batch: batch_import.Batch, same_geometry: float, duplicate: float
) -> dict[str, Any]:
    files = _read_files(session, batch)
    finals = _shapes(_final_shape(i, item.staged) for i, item in enumerate(batch.files))
    firsts = _shapes(_first_shape(i, item.staged) for i, item in enumerate(batch.files))
    numbers = _number_geometries(files, finals, same_geometry)
    _mark_starts(files, firsts, finals, numbers, same_geometry)
    _mark_nodes(session, files, finals, duplicate)
    levels = _number_levels(files)

    files_per_geometry = Counter(numbers.values())
    return _kept(
        {
            "folder": batch.place,
            "outputs": len(files),
            "other_files": batch.other_count,
            "unreadable": batch.unreadable,
            "roles": dict(Counter(found["role"] for found in files if "role" in found)),
            "geometries": len(files_per_geometry),
            "shared_geometries": sum(count > 1 for count in files_per_geometry.values()),
            "tolerances": {"same_geometry": same_geometry, "duplicate": duplicate},
            "levels": levels,
            "key": ANSWER_KEY,
            "files": files,
        }
    )


def _read_files(session: Session, batch: batch_import.Batch) -> list[dict[str, Any]]:
    """What each file is by itself, whether an earlier one of the folder has the same content,
    and what was imported from that content before."""
    files: list[dict[str, Any]] = []
    first_with: dict[str, str] = {}  # checksum → the first file with that content
    imported: dict[str, list[dict[str, Any]]] = {}  # by checksum
    for item in batch.files:
        checksum = item.staged.checksum
        found: dict[str, Any] = {"path": item.relative, "size": item.staged.size}
        if checksum in first_with:
            found["same_content_as"] = first_with[checksum]
        else:
            first_with[checksum] = item.relative
            imported[checksum] = [
                {"name": earlier["original_name"], "nodes": earlier["nodes"]}
                for earlier in imports._already_imported(session, checksum)
            ]
        found["already_imported"] = imported[checksum]
        found.update(_file(session, item.staged))
        files.append(_kept(found))
    return files


def _shapes(shapes: Iterable[_Shape | None]) -> list[_Shape]:
    return [shape for shape in shapes if shape is not None]


def _final_shape(position: int, staged: imports.StagedFile) -> _Shape | None:
    """The structure the file at this position ends on; None for a conformer ensemble."""
    if isinstance(staged.parsed, crest.Ensemble):
        return None
    last = batch_import._final(staged)
    if last is None:
        return None
    rows = imports._rows(last.final_geometry)
    return _shape(position, rows, last.charge, last.multiplicity)


def _first_shape(position: int, staged: imports.StagedFile) -> _Shape | None:
    """The structure the file at this position starts from; None for a conformer ensemble."""
    if isinstance(staged.parsed, crest.Ensemble):
        return None
    start = next((step for step in staged.parsed.steps if step.geometries), None)
    if start is None:
        return None
    return _shape(position, imports._rows(start.geometries[0]), start.charge, start.multiplicity)


def _number_geometries(
    files: list[dict[str, Any]], finals: list[_Shape], tolerance: float
) -> dict[int, int]:
    """Number the final structures from 1: the same number for the same geometry (a single
    point or a restart on an optimization), whatever the atom order. Returns the number by
    file position."""
    numbers: dict[int, int] = {}
    latest = 0
    for shape in finals:
        if shape.owner in numbers:
            continue
        latest += 1
        numbers[shape.owner] = files[shape.owner]["geometry"] = latest
        for other in _candidates(shape, finals, tolerance):
            if other.owner in numbers:
                continue
            same = compare.same_structure(
                shape.rows, other.rows, tolerance, (shape.print_, other.print_)
            )
            if same is None:
                continue
            numbers[other.owner] = files[other.owner]["geometry"] = latest
            if same.mapping is not None:
                files[other.owner]["renumbered"] = True
    return numbers


def _mark_starts(
    files: list[dict[str, Any]],
    firsts: list[_Shape],
    finals: list[_Shape],
    numbers: dict[int, int],
    tolerance: float,
) -> None:
    """Mark the files that start where another file ended (a restart or a continuation)."""
    for first in firsts:
        starts: set[int] = set()
        for other in _candidates(first, finals, tolerance):
            if other.owner == first.owner or numbers[other.owner] in starts:
                continue
            if compare.same_structure(
                other.rows, first.rows, tolerance, (other.print_, first.print_)
            ):
                starts.add(numbers[other.owner])
        if starts:
            files[first.owner]["starts_from"] = sorted(starts)


def _mark_nodes(
    session: Session, files: list[dict[str, Any]], finals: list[_Shape], tolerance: float
) -> None:
    """Mark the files that end on a node's structure within the duplicate tolerance
    (FR-IMP-09, D62), the nearest node first."""
    nodes = [node for node in node_service.list_nodes(session) if node.geometry]
    node_shapes = _shapes(
        _shape(i, [list(row) for row in node.geometry], node.charge, node.multiplicity)
        for i, node in enumerate(nodes)
    )
    for shape in finals:
        matches = []
        for other in node_shapes:
            same = _same_as_node(shape, other, tolerance)
            if same is None:
                continue
            node = nodes[other.owner]
            match = {"node_id": node.id, "label": node.label, "rmsd": round(same.rmsd, 4)}
            if same.mapping is not None:
                match["renumbered"] = True
            matches.append(match)
        if matches:
            files[shape.owner]["matches_node"] = sorted(matches, key=lambda match: match["rmsd"])


def _same_as_node(shape: _Shape, node: _Shape, tolerance: float) -> compare.Same | None:
    """How a file's structure is the node's, or None. Unlike between two files, a charge or
    multiplicity the node does not give fits any."""
    if node.key[0] != shape.key[0] or not _compatible(node.key, shape.key):
        return None
    if compare.lower_bound(node.print_, shape.print_) > tolerance:
        return None
    return compare.same_structure(node.rows, shape.rows, tolerance, (node.print_, shape.print_))


def _number_levels(files: list[dict[str, Any]]) -> list[str]:
    """Replace the levels of theory, whose labels are long and repeat, by their numbers from 1
    in the list returned."""
    numbers: dict[str, int] = {}
    for found in files:
        for holder in [found, *found.get("steps", [])]:
            if "level" in holder:
                holder["level"] = numbers.setdefault(holder["level"], len(numbers) + 1)
    return list(numbers)


def _compatible(a: tuple, b: tuple) -> bool:
    """Charge and multiplicity agree where both are known (as the import's duplicate check)."""
    return all(x is None or y is None or x == y for x, y in zip(a[1:], b[1:], strict=True))
