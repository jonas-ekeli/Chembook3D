"""IRC calculations of a TS node (D131, A76; the connection check D132, A77).

A TS node holds its IRC as calculations marked as IRC parts (`Calculation.irc_part`): the path
in each direction ("path", from a file whose IRC follows one direction or both) and the jobs
run on each end point ("end_opt", "end_freq"). They are never the node's own calculations
(`Node.calculations` leaves them out), so they give the node no energy, geometry or match, and
the card does not change. Everything here is read from the copied files when asked, as the
step movie does (D101).

- Directions are the program's labels: "forward" follows the imaginary mode as the program
  printed it, whose sign is arbitrary, so neither side is the reactant by name.
- A direction holds one run: a later file that starts where the run ended continues it (a
  restarted IRC); one that starts again from the TS replaces it, and the earlier file is listed
  as not used.
- The path is drawn through the TS: the reverse side on the left, the forward side on the
  right, against the distance along the path in mass-weighted coordinates (amu^1/2 bohr),
  which the app computes from the structures for every program (each fitted onto the TS
  first). The energies are each file's own, relative to its own TS point, so a path is always
  compared at one level.
- An end point's optimization and frequency job give E, G and G_qh relative to the TS node at
  the same composite level (EN-3); they never feed profiles, the energy table, energetic span
  or selectivity.
- The connection check compares each end (its optimized structure, else the IRC's last point)
  with the nodes on the TS's edges, on the reacting atoms (D118): an end connects a neighbour
  whose bonds among those atoms are the same. It never changes an edge. The chart is drawn by
  the edges: the side that reaches the node an incoming edge comes from goes on the left (Q39).
- An optimized end point that is the same structure as a node (the import's duplicate check,
  ID-7) says so; otherwise it can be made a node of its own by importing its files again.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
from sqlalchemy.orm import Session

from chembook3d import pathtools, thermochem
from chembook3d import settings as app_settings
from chembook3d.models import Calculation, CalculationType, Node, Role
from chembook3d.parsers.common import IrcRun, ParsedStep
from chembook3d.services import (
    atom_maps,
    atom_matching,
    geometry,
    imports,
    levels,
    thermo_settings,
    trajectory,
    transitions,
)
from chembook3d.services import energies as energy_service
from chembook3d.services import files as file_service
from chembook3d.services import groups as group_service
from chembook3d.services.records import RecordError, get

DIRECTIONS = ("reverse", "forward")  # the order the path is drawn in, left to right
BOHR = 0.529177210903  # Å
ENERGY_TYPES = ("E", "G", "G_qh")


@dataclass
class Point:
    side: str  # "ts", "forward" or "reverse"
    number: int  # the program's point number; 0 is the TS
    coordinate: float  # amu^1/2 bohr along the path from the TS, negative on the reverse side
    program_coordinate: float | None  # the program's own, as printed (from the TS, unsigned)
    energy: float | None  # hartree
    relative: float | None  # hartree, to the TS point of the same file
    rows: list[list[Any]]  # fitted onto the TS
    calculation_id: str
    file: str


@dataclass
class Part:
    """One imported file's IRC parts, as listed in the window."""

    source_file_id: str | None
    file: str
    part: str  # "path" or "end"
    direction: str  # "forward", "reverse" or "both" (a path file running both ways)
    calculation_ids: list[str]
    types: list[str]
    program: str
    level: str
    termination: str
    imported_at: str
    used: bool = True  # False: a later run of the same direction replaced it
    note: str = ""
    endings: dict[str, str] = field(default_factory=dict)  # direction -> how it ended
    max_points: int | None = None
    points: dict[str, int] = field(default_factory=dict)  # direction -> points after the TS


@dataclass
class EndPoint:
    direction: str
    optimization_id: str | None
    frequency_id: str | None
    level: str
    converged: bool | None
    imaginary: int | None
    start_rmsd: float | None  # Å, the optimization's first structure to the IRC's last point
    values: dict[str, Any]  # energy type -> {value, relative, message}


@dataclass
class Neighbour:
    """A node on one of the TS's edges, compared with an end of the IRC."""

    node_id: str
    label: str
    edge: str  # "incoming" (its edge comes to the TS) or "outgoing"
    rmsd: float | None  # Å over the reacting atoms after fitting; None: other atoms
    rmsd_all: float | None  # Å over all atoms
    same_bonds: bool  # the same bonds among the reacting atoms
    note: str = ""


@dataclass
class Connection:
    """D132: where an end of the IRC leads. `verdict` is "connects" (a neighbour with the same
    bonds among the reacting atoms, the nearest such), "elsewhere" (no neighbour has them),
    "no_neighbours" (the TS has no edges) or "unknown" (no structure to judge)."""

    verdict: str
    judged_on: str  # "optimized end point" or "last IRC point"
    node_id: str | None = None  # the neighbour it connects, or the nearest one
    label: str = ""
    rmsd: float | None = None
    atoms: int = 0  # the reacting atoms it is judged on; 0: all
    neighbours: list[Neighbour] = field(default_factory=list)


@dataclass
class Side:
    direction: str
    ending: str | None
    max_points: int | None
    points: int  # after the TS
    last_relative: float | None  # hartree, the last point to the TS
    end_point: EndPoint | None
    connection: Connection | None = None
    # Nodes the optimized end point is the same structure as (ID-7's tolerance), nearest first.
    same_as: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Irc:
    node_id: str
    label: str
    is_ts: bool
    parts: list[Part]
    points: list[Point]
    sides: list[Side]
    ts_energy: float | None
    # level id (of an end point's optimization) -> energy type -> the TS node's value at it
    ts_values: dict[str, Any]
    warnings: list[str]
    left: str = "reverse"  # the direction drawn on the left (Q39); its distances are negative


def _read_step(folder: Path, calculation: Calculation) -> tuple[ParsedStep, str] | None:
    source = calculation.source_file
    if source is None or calculation.step_index is None:
        return None
    path = file_service.absolute_path(folder, source)
    try:
        stat = path.stat()
        parsed = trajectory._read(str(path), stat.st_mtime_ns, stat.st_size)
    except (OSError, imports.ImportFailed):
        return None
    if parsed is None:
        return None
    step = next((s for s in parsed.steps if s.index == calculation.step_index), None)
    if step is None:
        return None
    # D262c: a merged calculation's frames in its node's numbering.
    return atom_maps.mapped_step(step, calculation.atom_map), source.original_name


def _masses(rows: list[list[Any]]) -> np.ndarray:
    from morfeus.data import atomic_masses  # most abundant isotopes, as Gaussian's IRC uses

    from chembook3d.xyz import ELEMENTS

    return np.array([atomic_masses[ELEMENTS.index(row[0]) + 1] for row in rows], dtype=float)


def mass_weighted_distance(a: list[list[Any]], b: list[list[Any]], masses: np.ndarray) -> float:
    """sqrt(Σ m_i |Δr_i|²) between two structures in the same frame, in amu^1/2 bohr."""
    p = np.array([row[1:4] for row in a], dtype=float)
    q = np.array([row[1:4] for row in b], dtype=float)
    return float(np.sqrt((masses * ((p - q) ** 2).sum(axis=1)).sum())) / BOHR


class _RunPoint(NamedTuple):
    """One point a run printed after its TS."""

    number: int
    rows: geometry.Rows
    energy: float | None  # hartree
    coordinate: float | None  # the program's own distance from the TS


@dataclass
class _Run:
    """One file's points in one direction."""

    calculation: Calculation
    file: str
    run: IrcRun
    path: int
    ts: geometry.Rows | None
    ts_energy: float | None
    points: list[_RunPoint]

    @property
    def ending(self) -> str:
        return self.run.endings.get(self.path, "stopped")


def _runs(step: ParsedStep, calculation: Calculation, file: str) -> dict[str, _Run]:
    """The runs of an IRC job step by direction: one, or two when it ran both ways."""
    run = step.irc
    if run is None:
        return {}
    ts = next((p for p in run.points if p.number == 0), None)
    ts_rows = imports._rows(step.geometries[ts.structure]) if ts else None
    found: dict[str, _Run] = {}
    for path, direction in run.directions.items():
        printed = sorted(
            (p for p in run.points if p.path == path and p.number > 0), key=lambda p: p.number
        )
        points = [
            _RunPoint(
                p.number,
                imports._rows(step.geometries[p.structure]) or [],
                p.energy,
                p.coordinate,
            )
            for p in printed
        ]
        found[direction] = _Run(calculation, file, run, path, ts_rows, run.ts_energy, points)
    return found


def read(session: Session, folder: Path, node_id: str, structures: bool = True) -> Irc:
    """The node's IRC; without `structures` the points carry no coordinates (Claude's read)."""
    node = get(session, Node, node_id, "Node")
    settings = thermo_settings.settings(session)  # D159: the investigation's G_qh
    tolerance = settings.duplicate_tolerance

    files = _read_files(folder, node)
    chains = _chain_runs(files, tolerance)
    path = _path_through_ts(node, chains, tolerance)
    warnings = path.warnings + _level_warnings(files, chains)
    ts_values = _read_end_points(folder, node, files.ends, path, settings)
    _check_connections(session, node, path.sides, path.last_rows, tolerance)
    left = _left_side(path.sides)
    if left == "forward":
        path.turn_round()
    if not structures:
        for point in path.points:
            point.rows = []
    return Irc(
        node_id=node.id,
        label=node.label,
        is_ts=node.role == Role.TRANSITION_STATE,
        parts=list(files.parts.values()),
        points=path.points,
        sides=path.sides,
        ts_energy=path.ts_energy,
        ts_values=ts_values,
        warnings=warnings,
        left=left,
    )


# ---------- the imported files ----------


@dataclass
class _Files:
    """What the files of a node's IRC hold, each list in the order they were imported."""

    parts: dict[str, Part] = field(default_factory=dict)  # by `_file_key`
    runs: dict[str, list[_Run]] = field(default_factory=lambda: {d: [] for d in DIRECTIONS})
    # The jobs run on each direction's end point.
    ends: dict[str, list[Calculation]] = field(default_factory=lambda: {d: [] for d in DIRECTIONS})

    def part_of(self, calculation: Calculation) -> Part:
        return self.parts[_file_key(calculation)]


def _file_key(calculation: Calculation) -> str:
    """What the calculations of one imported file have in common; a calculation without a
    source file stands for itself."""
    return calculation.source_file_id or calculation.id


def _read_files(folder: Path, node: Node) -> _Files:
    """The node's IRC calculations sorted into files, runs and end-point jobs; the paths are
    read from the copied files."""
    files = _Files()
    for calculation in node.irc_calculations:
        key = _file_key(calculation)
        if key not in files.parts:
            files.parts[key] = _new_part(calculation)
        part = files.parts[key]
        part.calculation_ids.append(calculation.id)
        part.types.append(calculation.type)
        if calculation.termination != "normal":
            part.termination = calculation.termination
        if calculation.irc_part == "path":
            _read_path(folder, calculation, part, files.runs)
        elif calculation.irc_direction in files.ends:
            files.ends[calculation.irc_direction].append(calculation)
    return files


def _new_part(calculation: Calculation) -> Part:
    """The listing of the file `calculation` is the first one of."""
    source = calculation.source_file
    return Part(
        source_file_id=calculation.source_file_id,
        file=source.original_name if source else "",
        part="path" if calculation.irc_part == "path" else "end",
        direction=calculation.irc_direction or "",
        calculation_ids=[],
        types=[],
        program=calculation.program,
        level=levels.label(calculation.level) or "unknown level",
        termination=calculation.termination,
        imported_at=source.imported_at.isoformat() if source else "",
    )


def _read_path(
    folder: Path, calculation: Calculation, part: Part, runs: dict[str, list[_Run]]
) -> None:
    """Adds the calculation's run in each direction to `runs`, and how it went to `part`."""
    read_back = _read_step(folder, calculation)
    if read_back is None:
        part.used = False
        part.note = "The copy of this file cannot be read"
        return
    step, file = read_back
    for direction, run in _runs(step, calculation, file).items():
        part.endings[direction] = run.ending
        part.max_points = run.run.max_points
        part.points[direction] = len(run.points)
        runs[direction].append(run)


# ---------- the path, drawn through the TS ----------


def _chain_runs(files: _Files, tolerance: float) -> dict[str, list[_Run]]:
    """Each direction's runs that together make its side of the path: a later file that starts
    where the one before ended continues it, any other later file starts the side again. A file
    none of whose runs is used is marked so in its part."""
    chains: dict[str, list[_Run]] = {}
    replaced_by: dict[str, str] = {}  # a replaced run's calculation id -> the file replacing it
    for direction, found in files.runs.items():
        chain: list[_Run] = []
        for run in found:
            if not _continues(chain, run, tolerance):
                for earlier in chain:
                    replaced_by[earlier.calculation.id] = f"{run.file} ({direction})"
                chain = []
            chain.append(run)
        chains[direction] = chain

    used = {run.calculation.id for chain in chains.values() for run in chain}
    for found in files.runs.values():
        for run in found:
            if run.calculation.id not in used:
                part = files.part_of(run.calculation)
                part.used = False
                part.note = f"Replaced by a later IRC: {replaced_by[run.calculation.id]}"
    return chains


def _continues(chain: list[_Run], run: _Run, tolerance: float) -> bool:
    """Whether `run` starts on the structure the chain ends on."""
    if not chain or not chain[-1].points:
        return False
    start = run.points[0].rows if run.points else run.ts
    return geometry.matches(start, chain[-1].points[-1].rows, tolerance)


@dataclass
class _Path:
    """The IRC through the TS, as it is drawn from left to right."""

    points: list[Point] = field(default_factory=list)
    sides: list[Side] = field(default_factory=list)
    # Each direction's last point, fitted onto the TS.
    last_rows: dict[str, geometry.Rows] = field(default_factory=dict)
    ts_energy: float | None = None
    warnings: list[str] = field(default_factory=list)

    def turn_round(self) -> None:
        """Puts the forward side on the left."""
        self.points.reverse()
        for point in self.points:
            point.coordinate = -point.coordinate
        self.sides.reverse()


def _path_through_ts(node: Node, chains: dict[str, list[_Run]], tolerance: float) -> _Path:
    """The reverse side, the TS and the forward side, every structure fitted onto the node's
    own (onto the first run's TS when the node has none)."""
    starts = [chain[0] for chain in chains.values() if chain and chain[0].ts]
    ts_run = starts[0] if starts else None  # the TS point is this run's
    reference = node.geometry or (ts_run.ts if ts_run else None)

    path = _Path(ts_energy=ts_run.ts_energy if ts_run else None)
    points_of: dict[str, list[Point]] = {}
    for direction in DIRECTIONS:
        chain = chains[direction]
        if chain:
            path.warnings += _start_warnings(node, direction, chain[0], tolerance)
        points = _side_points(direction, chain, reference)
        points_of[direction] = points
        path.sides.append(_side(direction, chain, points))
        if points:
            path.last_rows[direction] = points[-1].rows

    path.points += reversed(points_of["reverse"])
    if ts_run is not None:
        path.points.append(_ts_point(ts_run, reference))
    path.points += points_of["forward"]
    return path


def _start_warnings(node: Node, direction: str, first: _Run, tolerance: float) -> list[str]:
    """Says so when a side's first run started from another structure than the TS node's."""
    if not first.ts or not node.geometry:
        return []
    distance = geometry.aligned_rmsd(first.ts, node.geometry)
    if distance is None:
        return [
            f"The {direction} IRC ({first.file}) has other atoms than the TS node, or the same "
            "in another order, so it cannot be compared with the TS's structure."
        ]
    if distance <= tolerance:
        return []
    return [
        f"The {direction} IRC ({first.file}) starts {distance:.3f} Å from the TS "
        "node's structure: it was run from another structure."
    ]


def _side_points(
    direction: str,
    chain: list[_Run],
    reference: geometry.Rows | None,
) -> list[Point]:
    """The points of one side from the TS outwards, each with the distance travelled to it."""
    if not chain:
        return []
    points: list[Point] = []
    sign = -1 if direction == "reverse" else 1
    travelled = 0.0
    ts = chain[0].ts
    if ts and reference and geometry.elements(ts) != geometry.elements(reference):
        reference = ts  # another molecule, or another atom order: fitted onto its own TS
    before = _placed(reference, ts)  # the structure the next step is measured from
    last_read: geometry.Rows | None = None  # the point before, as its file gives it
    for run in chain:
        for number, rows, energy, coordinate in run.points:
            if last_read is not None and geometry.matches(rows, last_read, 1e-4):
                continue  # a continuation repeats the point it starts from
            last_read = rows
            placed = _placed(reference, rows) or rows
            if before is not None and len(before) == len(placed):
                travelled += mass_weighted_distance(before, placed, _masses(placed))
            before = placed
            relative = None
            if energy is not None and run.ts_energy is not None:
                relative = energy - run.ts_energy
            points.append(
                Point(
                    side=direction,
                    number=number,
                    coordinate=sign * travelled,
                    program_coordinate=coordinate,
                    energy=energy,
                    relative=relative,
                    rows=placed,
                    calculation_id=run.calculation.id,
                    file=run.file,
                )
            )
    return points


def _side(direction: str, chain: list[_Run], points: list[Point]) -> Side:
    """How one side of the path went; its end point and connection are filled in later."""
    last = chain[-1] if chain else None
    return Side(
        direction=direction,
        ending=last.ending if last else None,
        max_points=last.run.max_points if last else None,
        points=len(points),
        last_relative=points[-1].relative if points else None,
        end_point=None,
    )


def _ts_point(run: _Run, reference: geometry.Rows | None) -> Point:
    return Point(
        side="ts",
        number=0,
        coordinate=0.0,
        program_coordinate=0.0,
        energy=run.ts_energy,
        relative=0.0 if run.ts_energy is not None else None,
        rows=_placed(reference, run.ts) or run.ts,
        calculation_id=run.calculation.id,
        file=run.file,
    )


def _level_warnings(files: _Files, chains: dict[str, list[_Run]]) -> list[str]:
    """Says so when the runs that make the path are at more than one level."""
    path_levels = {files.part_of(run.calculation).level for c in chains.values() for run in c}
    if len(path_levels) <= 1:
        return []
    return [
        "The forward and reverse IRCs are at different levels ("
        + " and ".join(sorted(path_levels))
        + "); each side's energies are relative to its own TS point."
    ]


# ---------- the end points and what they connect ----------


def _read_end_points(
    folder: Path,
    node: Node,
    ends: dict[str, list[Calculation]],
    path: _Path,
    settings: app_settings.Settings,
) -> dict[str, Any]:
    """Fills in each side's end point from the jobs run on it. Returns the TS node's own values
    at the levels of those jobs (level id -> energy type -> value), which they are relative to."""
    ts_values: dict[str, Any] = {}
    if not any(ends.values()):
        return ts_values
    node_energies = energy_service.NodeEnergies(
        node, settings.qh_temperature, settings.qh_cutoff, settings.standard_state
    )
    for side in path.sides:
        jobs = ends[side.direction]
        if not jobs:
            continue
        side.end_point = _end_point(
            folder,
            side.direction,
            jobs,
            node_energies,
            settings,
            path.last_rows.get(side.direction),
        )
        level_id = next(
            (job.level_id for job in reversed(jobs) if job.type == CalculationType.OPTIMIZATION),
            None,
        )
        if level_id and level_id not in ts_values:
            key = energy_service.LevelKey(level_id, level_id)
            ts_values[level_id] = {t: _value(node_energies.value(key, t)) for t in ENERGY_TYPES}
    return ts_values


def _neighbours(session: Session, node: Node) -> list[tuple[Node, str]]:
    """The nodes on the TS's edges (and on its group's), each with whether its edge comes in;
    a group end stands for each of its members."""
    ends = [node.id] + ([node.group_id] if node.group_id else [])
    found: dict[str, tuple[Node, str]] = {}
    for edge in transitions.touching(session, ends):
        incoming = edge.target_id in ends
        other = edge.source_id if incoming else edge.target_id
        if other in ends:
            continue
        other_node = session.get(Node, other)
        members = [other_node] if other_node else group_service.members(session, other)
        for member in members:
            if member.id != node.id and member.geometry:
                found.setdefault(member.id, (member, "incoming" if incoming else "outgoing"))
    return list(found.values())


def _in_order(rows: list[list[Any]], other: list[list[Any]]) -> list[list[Any]] | None:
    """`other` in `rows`'s atom order: as it is when the elements line up, else matched by
    their bonds (D113); None when the atoms differ."""
    if geometry.elements(rows) == geometry.elements(other):
        return other
    if sorted(geometry.elements(rows)) != sorted(geometry.elements(other)):
        return None
    try:
        found = atom_matching.match(rows, other)
    except RecordError:
        return None
    return atom_matching.renumbered(rows, other, found.mapping)


def _subset(rows: list[list[Any]], atoms: list[int]) -> list[list[Any]]:
    return [rows[a - 1] for a in atoms] if atoms else rows


def _bonds_among(rows: list[list[Any]], atoms: list[int]) -> set[tuple[int, int]]:
    keep = set(atoms) if atoms else set(range(1, len(rows) + 1))
    return {pair for pair in pathtools.bonds(rows) if set(pair) <= keep}


def _check_connections(
    session: Session,
    node: Node,
    sides: list[Side],
    last_rows: dict[str, list[list[Any]]],
    tolerance: float,
) -> None:
    """Each end against the TS's neighbours, on the atoms that react between the two ends (or
    between the TS and the one end there is), D118's reacting atoms."""
    ends: dict[str, tuple[list[list[Any]], str]] = {}
    for side in sides:
        optimization = (
            session.get(Calculation, side.end_point.optimization_id)
            if side.end_point and side.end_point.optimization_id
            else None
        )
        if optimization is not None and optimization.geometry:
            ends[side.direction] = (optimization.geometry, "optimized end point")
            side.same_as = imports._duplicates(
                session,
                optimization.geometry,
                node.charge,
                node.multiplicity,
                {node.id},
                tolerance,
            )
        elif side.direction in last_rows:
            ends[side.direction] = (last_rows[side.direction], "last IRC point")
    reference = node.geometry
    found = [rows for rows, _ in ends.values()]
    atoms: list[int] = []
    if len(found) == 2 and len(found[0]) == len(found[1]):
        atoms = pathtools.active_atoms(found[0], found[1])
    elif found and reference and len(found[0]) == len(reference):
        atoms = pathtools.active_atoms(reference, found[0])
    neighbours = _neighbours(session, node)
    for side in sides:
        if side.direction not in ends:
            continue
        rows, judged_on = ends[side.direction]
        compared = []
        for other, edge in neighbours:
            ordered = _in_order(rows, other.geometry or [])
            if ordered is None:
                compared.append(
                    Neighbour(other.id, other.label, edge, None, None, False, "other atoms")
                )
                continue
            compared.append(
                Neighbour(
                    other.id,
                    other.label,
                    edge,
                    geometry.aligned_rmsd(_subset(rows, atoms), _subset(ordered, atoms)),
                    geometry.aligned_rmsd(rows, ordered),
                    _bonds_among(rows, atoms) == _bonds_among(ordered, atoms),
                )
            )
        compared.sort(key=lambda n: (n.rmsd is None, n.rmsd or 0.0))
        same = [n for n in compared if n.same_bonds]
        best = (same or [n for n in compared if n.rmsd is not None] or [None])[0]
        verdict = "connects" if same else "elsewhere" if compared else "no_neighbours"
        side.connection = Connection(
            verdict=verdict,
            judged_on=judged_on,
            node_id=best.node_id if best else None,
            label=best.label if best else "",
            rmsd=best.rmsd if best else None,
            atoms=len(atoms),
            neighbours=compared,
        )


def _left_side(sides: list[Side]) -> str:
    """Q39: the side reaching the node an incoming edge comes from is drawn on the left; one
    reaching an outgoing edge's node on the right; reverse on the left otherwise."""
    for side in sides:
        connection = side.connection
        if connection is None or connection.verdict != "connects":
            continue
        edge = next(n.edge for n in connection.neighbours if n.node_id == connection.node_id)
        if (edge == "incoming") == (side.direction == "forward"):
            return "forward"
        return "reverse"
    return "reverse"


def _refuse_known(
    session: Session, folder: Path, ts: Node, direction: str, end: Calculation, window: float
) -> None:
    """A249: refuses an end point that is a node already: one of its charge and multiplicity
    with its bonds, within `window` Å (a paper's nodes left out, D347)."""
    from chembook3d.services import follow_mode  # it imports much of the app

    charge = ts.charge if end.charge is None else end.charge
    multiplicity = ts.multiplicity if end.multiplicity is None else end.multiplicity
    candidates = follow_mode._node_candidates(session, ts.id, folder)
    matches = [
        match
        for match in follow_mode._matches(end.geometry, charge, multiplicity, candidates)
        if match["rmsd"] <= window and not follow_mode._is_ts(match)
    ]
    if not matches:
        return
    first = matches[0]
    group = f" in the group “{first['group']}”" if "group" in first else ""
    raise RecordError(
        f"The {direction} end point is “{first['label']}”{group} already ({first['rmsd']:.2f} Å "
        f"apart): join “{ts.label or 'the TS'}” to {'that group' if group else 'that node'}, or "
        "pass anyway to make a node all the same"
    )


def make_node(
    session: Session,
    folder: Path,
    staging: imports.Staging,
    node_id: str,
    direction: str,
    known_within: float | None = None,
) -> str:
    """Q38: an optimized end point becomes a node of its own: its optimization's file, and the
    frequency job's when it is another file, imported again as a new node beside the TS. The
    IRC keeps its parts; the new node is an ordinary import, undone like one (D102). Refused
    when a node is that end point already, within `known_within` Å (None: not looked for)."""
    node = get(session, Node, node_id, "Node")
    found = [c for c in node.irc_calculations if c.irc_direction == direction]
    optimizations = [c for c in found if c.type == CalculationType.OPTIMIZATION]
    if not optimizations:
        raise RecordError(f"The {direction} end point has no optimization to make a node from")
    optimization = optimizations[-1]
    if known_within is not None and optimization.geometry:
        _refuse_known(session, folder, node, direction, optimization, known_within)
    frequencies = [
        c
        for c in found
        if c.type == CalculationType.FREQUENCY
        # D253: the investigation's tolerance (D252), as `_end_point` finds the frequency job
        and geometry.matches(c.geometry, optimization.geometry, thermo_settings.tolerance(session))
    ]
    sources = [optimization.source_file]
    if frequencies and frequencies[-1].source_file_id != optimization.source_file_id:
        sources.append(frequencies[-1].source_file)
    sign = 1 if direction == "forward" else -1
    basis = (optimization.parsed_level or {}).get("basis_given")
    new_id: str | None = None
    for source in sources:
        if source is None:
            raise RecordError("The end point's file was not imported, so it cannot be read again")
        data = file_service.absolute_path(folder, source).read_bytes()
        staged = staging.add(
            data, source.original_name, source.origin_path, device=source.origin_device or None
        )
        options = imports.ImportOptions(
            target_node_id=new_id,
            duplicate_action="new",
            label=f"{node.label or 'TS'} {direction} end" if new_id is None else None,
            pos_x=node.pos_x + sign * END_NODE_OFFSET[0] if new_id is None else None,
            pos_y=node.pos_y + END_NODE_OFFSET[1] if new_id is None else None,
            branch_id=node.branch_id if new_id is None else None,
            canvas_id=node.canvas_id,  # D193: beside the TS
            missing_basis=basis,
        )
        try:
            result = imports.commit(session, folder, staged, options)
        finally:
            staging.discard(staged.token)
        new_id = new_id or result.derived_node_id or result.node_id
    assert new_id is not None
    return new_id


END_NODE_OFFSET = (320.0, 180.0)  # where a node made from an end point goes, from the TS


def _placed(
    reference: list[list[Any]] | None, rows: list[list[Any]] | None
) -> list[list[Any]] | None:
    """`rows` fitted onto `reference` when they have the same atoms."""
    if not rows:
        return None
    if not reference or geometry.elements(reference) != geometry.elements(rows):
        return rows
    return geometry.place(reference, rows).rows


def _value(found: energy_service.Value) -> dict[str, Any]:
    return {"value": found.value, "message": found.message}


def _end_point(
    folder: Path,
    direction: str,
    found: list[Calculation],
    node_energies: energy_service.NodeEnergies,
    settings: app_settings.Settings,
    last_rows: list[list[Any]] | None,
) -> EndPoint:
    """The latest optimization on this end and the latest frequency job on its structure (or
    the latest one, when none matches); their energies relative to the TS at the same level."""
    tolerance = settings.geometry_tolerance
    optimizations = [c for c in found if c.type == CalculationType.OPTIMIZATION]
    optimization = optimizations[-1] if optimizations else None
    frequencies = [c for c in found if c.type == CalculationType.FREQUENCY]
    on_it = [
        c
        for c in frequencies
        if optimization is not None
        and geometry.matches(c.geometry, optimization.geometry, tolerance)
    ]
    frequency = (on_it or frequencies or [None])[-1]
    start_rmsd = None
    if optimization is not None and last_rows:
        read_back = _read_step(folder, optimization)
        if read_back is not None and read_back[0].geometries:
            first = imports._rows(read_back[0].geometries[0])
            start_rmsd = geometry.aligned_rmsd(first, last_rows)
    owner = optimization or frequency
    level = owner.level if owner is not None else None
    result = frequency.result if frequency is not None else None
    optimized = optimization.result if optimization is not None else None
    return EndPoint(
        direction=direction,
        optimization_id=optimization.id if optimization else None,
        frequency_id=frequency.id if frequency else None,
        level=levels.label(level) or "unknown level",
        converged=optimized.optimization_converged if optimized is not None else None,
        imaginary=result.imaginary_count if result is not None else None,
        start_rmsd=start_rmsd,
        values={
            t: _end_value(t, optimization, frequency, node_energies, settings) for t in ENERGY_TYPES
        },
    )


def _end_value(
    energy_type: str,
    optimization: Calculation | None,
    frequency: Calculation | None,
    node_energies: energy_service.NodeEnergies,
    settings: app_settings.Settings,
) -> dict[str, Any]:
    if optimization is None or optimization.result is None or optimization.result.energy is None:
        return {"value": None, "relative": None, "message": "no optimization of this end point"}
    energy = optimization.result.energy
    value: float | None = energy
    message = None
    if energy_type != "E":
        if frequency is None or frequency.result is None:
            value, message = None, "no frequency job on this end point"
        elif frequency.level_id != optimization.level_id:
            value, message = None, "the frequency job is at another level than the optimization"
        else:
            # D325: read as a node's (a G printed at another pressure than 1 atm is refused).
            found = energy_service.correction_of(
                frequency,
                energy_type,
                lambda c: energy_service.quasi_harmonic(
                    c, settings.qh_temperature, settings.qh_cutoff
                ),
                settings.qh_temperature,
            )
            value = None if found.value is None else energy + found.value
            message = found.message
            if value is not None and energy_type != "H" and settings.standard_state == "1 M":
                # D95: H never shifts. D160: G at its own job temperature, G_qh at the G_qh one.
                value += thermochem.standard_state_correction(found.temperature)
    relative = None
    if value is not None and optimization.level_id:
        key = energy_service.LevelKey(optimization.level_id, optimization.level_id)
        ts = node_energies.value(key, energy_type)
        if ts.value is not None:
            relative = value - ts.value
        else:
            message = f"the TS has no {energy_type} at this level"
    return {"value": value, "relative": relative, "message": message}


def summary(session: Session, node_id: str) -> dict[str, Any]:
    """What the node's IRC holds, without reading its files: for the node panel's line."""
    node = get(session, Node, node_id, "Node")
    found: dict[str, Any] = {
        "is_ts": node.role == Role.TRANSITION_STATE,
        "paths": {d: 0 for d in DIRECTIONS},
        "optimizations": {d: 0 for d in DIRECTIONS},
        "frequencies": {d: 0 for d in DIRECTIONS},
        "count": len(node.irc_calculations),
    }
    for calculation in node.irc_calculations:
        direction = calculation.irc_direction or ""
        names = DIRECTIONS if direction == "both" else (direction,)
        group = {"path": "paths", "end_opt": "optimizations", "end_freq": "frequencies"}.get(
            calculation.irc_part or ""
        )
        for name in names:
            if group and name in DIRECTIONS:
                found[group][name] += 1
    return found


def remove(session: Session, node_id: str, source_file_id: str) -> str:
    """Take one imported file's IRC parts off the node: the undo of its import (D102), so the
    history keeps both. Returns the stored copy's folder for the caller to remove once the
    transaction has committed."""
    from chembook3d.services import import_undo  # it reads the history of imports

    node = get(session, Node, node_id, "Node")
    if not any(c.source_file_id == source_file_id for c in node.irc_calculations):
        raise RecordError("This file is not part of the node's IRC")
    undo = import_undo.plan(session, import_undo.records_of(session, source_file_id))
    return import_undo.apply(session, undo)
