"""A scan path between two connected nodes (D114, A60, D318).

The user selects two nodes (or groups) joined by an edge and presses "Scan path…". `plan`
checks the ends, matches the end's atoms to the start's numbering (D113) and, for an end that
is a transition state, suggests the coordinates to hold at its values so the scan does not
relax it away: from its imaginary mode when it has a frequency job, otherwise the partial
bonds of the guess and the coordinates that differ most from the other end, for the user to
tick. The path runs on this computer by a recipe (`local_jobs.create_scan_path`, D318b). Since
D318 no new scan path goes to a cloud session; the result of one made before
(`outputs/path.xyz`) still imports (`import_result`, D115).
"""

import json
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from chembook3d import cloud_jobs, pathtools
from chembook3d.models import GroupNode, Node, Role, Status, Transition
from chembook3d.services import atom_matching, imports, scan_species, species
from chembook3d.services.geometry import _coords, _fit
from chembook3d.services.records import RecordError, get

# xTB's ALPB solvents, and the names other programs give some of them (Gaussian, ORCA).
ALPB_SOLVENTS = {
    "acetone", "acetonitrile", "aniline", "benzaldehyde", "benzene", "ch2cl2", "chcl3", "cs2",
    "dioxane", "dmf", "dmso", "ether", "ethylacetate", "furane", "hexandecane", "hexane",
    "methanol", "nitromethane", "octanol", "woctanol", "phenol", "toluene", "thf", "water",
}  # fmt: skip
SOLVENT_NAMES = {
    "dichloromethane": "ch2cl2", "methylenechloride": "ch2cl2", "chloroform": "chcl3",
    "trichloromethane": "chcl3", "tetrahydrofuran": "thf", "diethylether": "ether",
    "n,n-dimethylformamide": "dmf", "dimethylformamide": "dmf", "dimethylsulfoxide": "dmso",
    "1,4-dioxane": "dioxane", "carbondisulfide": "cs2", "h2o": "water",
    "ethylethanoate": "ethylacetate",
    "n-hexane": "hexane", "1-octanol": "octanol", "n-octanol": "octanol", "furan": "furane",
    "hexadecane": "hexandecane", "n-hexadecane": "hexandecane", "mecn": "acetonitrile",
}  # fmt: skip

MODE_SHARE = 0.35  # a distance is suggested when it changes this much of the most-changing one
MAX_SUGGESTED = 6
PARTIAL = (1.2, 1.8)  # × the sum of covalent radii: a bond forming or breaking at a TS
KINDS = {2: "distance", 3: "angle", 4: "dihedral"}
MAX_HELD = 12
MAX_DRIVE = 8  # the user's own coordinates (D119)
DRIVE_ORDERS = ("together", "staged")  # one concerted scan, or one stage per row in order
MAX_CONSTRAIN = 8  # coordinates the user keeps fixed along the whole path (D196)


@dataclass
class End:
    node: Node
    group: GroupNode | None  # the group selected, when its member stands for it
    members: list[Node] = field(default_factory=list)  # the group's members with coordinates

    @property
    def name(self) -> str:
        return self.node.label or "Untitled node"

    def ids(self) -> set[str]:
        """The ids an edge to this end can name: the node, and the group it is in."""
        found = {self.node.id}
        if self.group is not None:
            found.add(self.group.id)
        if self.node.group_id:
            found.add(self.node.group_id)
        return found


def _members(session: Session, group: GroupNode) -> list[Node]:
    query = select(Node).where(Node.group_id == group.id).order_by(Node.group_position, Node.seq)
    return [n for n in session.scalars(query) if n.geometry]


def resolve(session: Session, item_id: str, member_id: str | None = None) -> End:
    """A node, or a group standing for its representative (or `member_id`, one of its
    members)."""
    group = session.get(GroupNode, item_id)
    if group is None:
        return End(get(session, Node, item_id, "Node"), None)
    members = _members(session, group)
    if not members:
        raise RecordError(f"no member of group “{group.label or 'Group'}” has coordinates")
    chosen = member_id or group.representative_id
    node = next((n for n in members if n.id == chosen), None)
    if member_id and node is None:
        raise RecordError("the member chosen is not in that group or has no coordinates")
    return End(node or members[0], group, members)


def edge_between(session: Session, a: End, b: End) -> Transition | None:
    """An edge joining the two ends, in either direction, through their groups too (D108)."""
    ids_a, ids_b = a.ids(), b.ids()
    query = select(Transition).where(
        or_(
            Transition.source_node_id.in_(ids_a | ids_b),
            Transition.source_group_id.in_(ids_a | ids_b),
        )
    )
    for edge in session.scalars(query.order_by(Transition.seq)):
        if (edge.source_id in ids_a and edge.target_id in ids_b) or (
            edge.source_id in ids_b and edge.target_id in ids_a
        ):
            return edge
    return None


def solvent_of(node: Node) -> str | None:
    """xTB's ALPB name for the solvent of the node's latest calculation, if it has one."""
    for calc in sorted(node.calculations, key=lambda c: c.created_at, reverse=True):
        level = calc.level
        if level is None or not level.solvent:
            continue
        name = level.solvent.strip().lower().replace(" ", "")
        name = SOLVENT_NAMES.get(name, name)
        return name if name in ALPB_SOLVENTS else None
    return None


def imaginary_mode(node: Node) -> tuple[float, list[list[float]]] | None:
    """The node's latest imaginary mode (wavenumber, [atom][xyz]) for its own geometry."""
    calcs = sorted(node.calculations, key=lambda c: c.created_at, reverse=True)
    for calc in calcs:
        result = calc.result
        if result is None or not result.frequencies or result.frequencies[0] >= 0:
            continue
        modes = result.normal_modes
        if not modes or len(modes[0]) != len(node.geometry or []):
            continue
        return float(result.frequencies[0]), modes[0]
    return None


def has_frequency_job(node: Node) -> bool:
    return any(c.result is not None and c.result.frequencies for c in node.calculations)


def value(rows: list[list[Any]], atoms: list[int]) -> float:
    """A distance (Å), angle or dihedral (degrees) of 1-based atoms."""
    return pathtools.measure(rows, atoms)


def _radii(rows) -> np.ndarray:
    return np.array([atom_matching.RADII.get(r[0], atom_matching.DEFAULT_RADIUS) for r in rows])


def _distances(rows) -> np.ndarray:
    xyz = np.array([r[1:4] for r in rows], dtype=float)
    return np.linalg.norm(xyz[:, None, :] - xyz[None, :, :], axis=2)


def _close_in_graph(adjacency: np.ndarray) -> np.ndarray:
    """Pairs at most two bonds apart (bonded or sharing a neighbour)."""
    a = adjacency.astype(int)
    return (a + a @ a) > 0


def suggest(
    ts_rows: list[list[Any]],
    other_rows: list[list[Any]],
    mode: list[list[float]] | None,
    changed: list[list[int]],
) -> list[dict[str, Any]]:
    """Coordinates to hold at a TS end (1-based, in the start's numbering), ticked when they
    come from the imaginary mode; the partial bonds and largest differences of a guess are left
    for the user to tick (D114)."""
    n = len(ts_rows)
    d = _distances(ts_rows)
    radii = _radii(ts_rows)
    reach = radii[:, None] + radii[None, :]
    found: dict[tuple[int, int], dict[str, Any]] = {}

    def add(i: int, j: int, ticked: bool, why: str) -> None:
        key = (min(i, j), max(i, j))
        if key in found or len(found) >= MAX_SUGGESTED:
            return
        atoms = [key[0] + 1, key[1] + 1]
        found[key] = {"kind": "distance", "atoms": atoms, "ticked": ticked, "why": why}

    if mode is not None:
        u = np.array(mode, dtype=float)
        xyz = np.array([r[1:4] for r in ts_rows], dtype=float)
        candidates = []
        for i in range(n):
            for j in range(i + 1, n):
                if d[i, j] < PARTIAL[1] * reach[i, j]:
                    along = np.dot(u[i] - u[j], xyz[i] - xyz[j]) / d[i, j]
                    candidates.append((abs(along), i, j))
        candidates.sort(reverse=True)
        if candidates and candidates[0][0] > 0:
            top = candidates[0][0]
            for share, i, j in candidates:
                if share < MODE_SHARE * top:
                    break
                add(i, j, True, "changes along the imaginary mode")
        for a, b in changed:
            add(a - 1, b - 1, False, "a bond that forms or breaks between the ends")
        return list(found.values())

    for a, b in changed:
        i, j = a - 1, b - 1
        if PARTIAL[0] * reach[i, j] <= d[i, j] < PARTIAL[1] * reach[i, j]:
            add(i, j, False, "a partial bond of the guess that forms or breaks")
    close = _close_in_graph(
        atom_matching.bonds(np.array([r[1:4] for r in ts_rows]), [r[0] for r in ts_rows])
    )
    partial = [
        (d[i, j] / reach[i, j], i, j)
        for i in range(n)
        for j in range(i + 1, n)
        if PARTIAL[0] * reach[i, j] <= d[i, j] < PARTIAL[1] * reach[i, j] and not close[i, j]
    ]
    other = _distances(other_rows)
    partial.sort(key=lambda item: -abs(other[item[1], item[2]] - d[item[1], item[2]]))
    for _, i, j in partial[:3]:
        add(i, j, False, "a partial bond of the guess")
    for a, b in changed:
        add(a - 1, b - 1, False, "a bond that forms or breaks between the ends")
    return list(found.values())


def _charge_multiplicity(start: End, end: End) -> tuple[int, int]:
    values = {}
    for what in ("charge", "multiplicity"):
        a, b = getattr(start.node, what), getattr(end.node, what)
        if a is not None and b is not None and a != b:
            raise RecordError(
                f"“{start.name}” and “{end.name}” have different {what}s ({a} and {b}); a path "
                "keeps the same electrons"
            )
        known = a if a is not None else b
        if known is None:
            raise RecordError(
                f"neither “{start.name}” nor “{end.name}” has a {what}; set it on either node"
            )
        values[what] = known
    return values["charge"], values["multiplicity"]


@dataclass
class Plan:
    start: End
    end: End
    edge: Transition
    match: atom_matching.Match
    renumbered: list[list[Any]]  # the path's end in the start's numbering
    charge: int
    multiplicity: int
    solvent: str | None
    ts_ends: list[dict[str, Any]]
    # A TS end's imaginary mode (wavenumber, vectors) in the start's numbering, turned with
    # the end as it is placed on the start, for `inputs/<end>_mode.json` (D116).
    modes: dict[str, tuple[float, list[list[float]]]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    # D120: the species joining or leaving, and the path's start in the start's numbering
    # (the separated structure when the species joins; else the start node's geometry).
    species: scan_species.Joining | None = None
    start_rows: list[list[Any]] = field(default_factory=list)
    # The two structures the match was made on, in their own numbering (the start beside the
    # species, or the end beside it), for the review.
    match_rows: tuple[list[list[Any]], list[list[Any]]] | None = None

    def __post_init__(self):
        if not self.start_rows:
            self.start_rows = self.start.node.geometry


NO_BOND_CHANGE = (
    "No bond forms or breaks between these two structures by the app's rule, so the path will "
    "mostly change their conformation. Check that these are the two structures you meant; a "
    "path that ends in a nearby conformer is returned with a note."
)


def _turned(vectors: list[list[float]], stored: list[list[Any]], placed: list[list[Any]]):
    """Mode vectors of `stored` turned the way `stored` was turned onto `placed`."""
    a, b = _coords(stored), _coords(placed)
    rotation, _ = _fit(a - a.mean(axis=0), b - b.mean(axis=0), allow_mirror=False)
    return (np.array(vectors, dtype=float) @ rotation).tolist()


def _formula(counts: Counter) -> str:
    order = sorted(counts, key=lambda e: (e != "C", e != "H", e))
    return "".join(f"{e}{counts[e] if counts[e] > 1 else ''}" for e in order)


def _species_charge(small: End, bound: End, joining: Node) -> tuple[int, int]:
    """The path's charge and multiplicity with a species (D120): the bound end's, which must
    be the small end's charge plus the species'."""
    parts = [small.node.charge, joining.charge]
    if bound.node.charge is not None and all(c is not None for c in parts):
        if sum(parts) != bound.node.charge:
            raise RecordError(
                f"“{small.name}” ({small.node.charge}) with “{species.label(joining)}” "
                f"({joining.charge}) does not have the charge of “{bound.name}” "
                f"({bound.node.charge})"
            )
    charge = bound.node.charge
    if charge is None and all(c is not None for c in parts):
        charge = sum(parts)
    multiplicity = bound.node.multiplicity or small.node.multiplicity
    if charge is None or multiplicity is None:
        what = "charge" if charge is None else "multiplicity"
        raise RecordError(f"“{bound.name}” has no {what}; set it on the node")
    return charge, multiplicity


def _joining(
    session: Session,
    start: End,
    end: End,
    edge: Transition,
    pairs: list[list[int]] | None,
    clearance: float,
) -> tuple[atom_matching.Match, scan_species.Joining, list[list[Any]], list[list[Any]], tuple]:
    """D120: the species on the edge matched across the two ends, and the separated end.
    Returns the match, the species, the path's start and end in the start's numbering and the
    two structures the match was made on."""
    a, b = start.node.geometry, end.node.geometry
    found = scan_species.on_edge(session, edge, start.ids())
    if found is None:
        big, small = (a, b) if len(a) > len(b) else (b, a)
        missing = Counter(r[0] for r in big) - Counter(r[0] for r in small)
        extra = Counter(r[0] for r in small) - Counter(r[0] for r in big)
        what = f": {_formula(missing)} joins or leaves" if missing and not extra else ""
        raise RecordError(
            f"“{start.name}” has {len(a)} atoms and “{end.name}” {len(b)}{what}. Attach the "
            "species that joins or leaves to the edge as a free species, and the scan path "
            "follows it"
        )
    node, direction = found
    if not node.geometry:
        raise RecordError(f"the free species “{species.label(node)}” has no coordinates")
    if not scan_species.CLEARANCE_RANGE[0] <= clearance <= scan_species.CLEARANCE_RANGE[1]:
        low, high = scan_species.CLEARANCE_RANGE
        raise RecordError(f"the separated species' closest contact is {low:g} to {high:g} Å")
    joins = direction == species.JOINS
    small, bound = (start, end) if joins else (end, start)
    if small.node.role == Role.TRANSITION_STATE:
        raise RecordError(
            f"“{small.name}” is a TS without “{species.label(node)}”; with a species that joins "
            "or leaves, a TS end is the one where the species is bound"
        )
    scan_species.check_atoms(
        small.node.geometry,
        node.geometry,
        bound.node.geometry,
        (small.name, species.label(node), bound.name),
    )
    match, start_side, end_side = scan_species.matched(
        a, b, node.geometry, direction, atom_matching.pairs_from(pairs or [])
    )
    n_small = len(small.node.geometry)
    atoms = scan_species.species_atoms(match, direction, n_small, len(start_side))
    bonds = scan_species.crossing(match, atoms)
    if joins:
        bound_rows = [end_side[j] for j in match.mapping]  # the end's own coordinates
        own = start_side
    else:
        bound_rows = [list(r) for r in a]
        own = [end_side[j] for j in match.mapping]
    separated, pull, closest, anchor, complex_rmsd = scan_species.separate(
        bound_rows, own, atoms, bonds, clearance
    )
    match = scan_species.steady_doubts(match, complex_rmsd, bonds, anchor)
    joining = scan_species.Joining(
        node=node,
        direction=direction,
        bound="end" if joins else "start",
        atoms=[i + 1 for i in atoms],
        bonds=[[i + 1, j + 1] for i, j in bonds],
        anchor=[i + 1 for i in anchor],
        separated=separated,
        clearance=clearance,
        pull=pull,
        closest=closest,
        complex_rmsd=complex_rmsd,
    )
    if joins:
        # The review shows the separated start (the start's numbering) beside the end.
        return match, joining, separated, bound_rows, (separated, end_side)
    in_end_order = [None] * len(end_side)
    for i, j in enumerate(match.mapping):
        in_end_order[j] = separated[i]
    return match, joining, bound_rows, separated, (bound_rows, in_end_order)


def ts_sides(
    session: Session, ts_id: str, start_id: str | None = None, end_id: str | None = None
) -> tuple[End, str, str]:
    """D283: a transition state node and the structures on its two sides, joined to it by
    edges: the ones named, else the only two that are not transition states, the one an edge
    leads in from first."""
    ts = resolve(session, ts_id)
    if ts.node.role != Role.TRANSITION_STATE:
        raise RecordError(f"“{ts.name}” is not a transition state node")
    ids = ts.ids()
    query = select(Transition).where(
        or_(
            Transition.source_node_id.in_(ids),
            Transition.source_group_id.in_(ids),
            Transition.target_node_id.in_(ids),
            Transition.target_group_id.in_(ids),
        )
    )
    sides: list[tuple[int, str, str]] = []  # (0 in, 1 out), other end's id, its name
    for edge in session.scalars(query.order_by(Transition.seq)):
        outgoing = edge.source_id in ids
        other = edge.target_id if outgoing else edge.source_id
        found = resolve(session, other)
        if found.node.role == Role.TRANSITION_STATE or other in (s[1] for s in sides):
            continue
        sides.append((int(outgoing), other, found.name))
    named = [i for i in (start_id, end_id) if i is not None]
    if named:
        if len(named) != 2:
            raise RecordError("name both start_id and end_id, or neither")
        known = {s[1] for s in sides} | {
            m.id for s in sides for m in session.scalars(select(Node).where(Node.group_id == s[1]))
        }
        for item in named:
            if item not in known:
                raise RecordError(f"“{resolve(session, item).name}” is not joined to “{ts.name}”")
        return ts, named[0], named[1]
    if len(sides) != 2:
        listed = ", ".join(f"“{s[2]}”" for s in sides) or "none"
        raise RecordError(
            f"“{ts.name}” needs one structure joined to it on each side; it has {listed}. "
            "Name start_id and end_id"
        )
    sides.sort(key=lambda s: s[0])
    return ts, sides[0][1], sides[1][1]


def plan(
    session: Session,
    start_id: str,
    end_id: str,
    pairs: list[list[int]] | None = None,
    start_member_id: str | None = None,
    end_member_id: str | None = None,
    clearance: float = scan_species.CLEARANCE,
    through: End | None = None,
) -> Plan:
    """D114: the checks, the atom match and the suggested TS coordinates for a scan path; with
    a species joining or leaving on the edge (D120), the separated end, its species
    `clearance` Å from the complex. D283: `through` a TS node, the two ends are each joined to
    it by an edge rather than to each other, and must hold the same atoms."""
    if start_id == end_id:
        raise RecordError("choose two different structures")
    start = resolve(session, start_id, start_member_id)
    end = resolve(session, end_id, end_member_id)
    if start.node.id == end.node.id:
        raise RecordError("both ends are the same structure")
    for item in (start, end):
        if not item.node.geometry:
            raise RecordError(f"“{item.name}” has no coordinates")
    a, b = start.node.geometry, end.node.geometry
    if through is not None:
        edges = [edge_between(session, start, through), edge_between(session, through, end)]
        for item, found in zip((start, end), edges, strict=True):
            if found is None:
                raise RecordError(f"no edge joins “{item.name}” to “{through.name}”")
        if len(a) != len(b) or any(e.species for e in edges if e is not None):
            raise RecordError(
                f"the structures on the two sides of “{through.name}” must hold the same atoms "
                "(no species joining or leaving on its edges)"
            )
        edge = edges[0]
    else:
        edge = edge_between(session, start, end)
    if edge is None:
        raise RecordError("a scan path runs along an edge; draw one between the two first")
    joining = None
    match_rows = None
    if len(a) != len(b) or edge.species:
        match, joining, start_rows, renumbered, match_rows = _joining(
            session, start, end, edge, pairs, clearance
        )
        small, bound = (start, end) if joining.direction == species.JOINS else (end, start)
        charge, multiplicity = _species_charge(small, bound, joining.node)
    else:
        charge, multiplicity = _charge_multiplicity(start, end)
        match = atom_matching.match(a, b, atom_matching.pairs_from(pairs or []))
        renumbered = atom_matching.renumbered(a, b, match.mapping)
        start_rows = a
    changed = [[i + 1, j + 1] for i, j in match.formed + match.broken]
    ts_ends = []
    modes = {}
    # The end in the start's order as it is stored (not fitted), so its mode vectors fit it.
    for which, item in (("start", start), ("end", end)):
        if item.node.role != Role.TRANSITION_STATE:
            continue
        own = item.node.geometry
        reordered = own if which == "start" else [own[j] for j in match.mapping]
        rows, other = (start_rows, renumbered) if which == "start" else (reordered, start_rows)
        mode = imaginary_mode(item.node)
        renumbered_mode = None
        wavenumber = None
        if mode is not None:
            wavenumber, vectors = mode
            renumbered_mode = vectors if which == "start" else [vectors[j] for j in match.mapping]
            modes[which] = (
                wavenumber,
                renumbered_mode
                if which == "start"
                else _turned(renumbered_mode, reordered, renumbered),
            )
        suggested = suggest(rows, other, renumbered_mode, changed)
        for row in suggested:
            row["start_value"] = value(start_rows, row["atoms"])
            row["end_value"] = value(renumbered, row["atoms"])
        ts_ends.append(
            {
                "end": which,
                "node_id": item.node.id,
                "label": item.name,
                "imaginary": wavenumber,
                "guess": mode is None,
                "frequency_job": has_frequency_job(item.node),
                "suggested": suggested,
            }
        )
    solvent = solvent_of(start.node) or solvent_of(end.node)
    warnings = [] if match.formed or match.broken else [NO_BOND_CHANGE]
    return Plan(
        start,
        end,
        edge,
        match,
        renumbered,
        charge,
        multiplicity,
        solvent,
        ts_ends,
        modes,
        warnings,
        joining,
        start_rows,
        match_rows,
    )


def check_held(plan_: Plan, held: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The coordinates to hold, checked: which TS end, 2 to 4 atoms of the structure; with
    their values at that end."""
    ts = {t["end"]: t for t in plan_.ts_ends}
    if len(held) > MAX_HELD:
        raise RecordError(f"hold at most {MAX_HELD} coordinates")
    count = len(plan_.start_rows)
    out = []
    for row in held:
        which, atoms = row.get("end"), row.get("atoms")
        if which not in ts:
            raise RecordError("coordinates are held only at an end that is a transition state")
        if (
            not isinstance(atoms, list)
            or len(atoms) not in KINDS
            or not all(isinstance(x, int) and 1 <= x <= count for x in atoms)
            or len(set(atoms)) != len(atoms)
        ):
            raise RecordError(f"a held coordinate names 2 to 4 different atoms from 1 to {count}")
        rows, other = plan_.start_rows, plan_.renumbered
        if which == "end":
            rows, other = other, rows
        out.append(
            {
                "end": which,
                "kind": KINDS[len(atoms)],
                "atoms": atoms,
                "value": value(rows, atoms),
                "other_value": value(other, atoms),
            }
        )
    missing = [
        t["label"]
        for t in plan_.ts_ends
        if t["guess"] and not any(r["end"] == t["end"] for r in out)
    ]
    if missing:
        raise RecordError(
            f"“{missing[0]}” is a TS guess with no imaginary mode to read: tick the coordinates "
            "that make it a TS"
        )
    return out


def _same(a: list[int], b: list[int]) -> bool:
    return a == b or a == b[::-1]


def check_drive(
    plan_: Plan, drive: list[dict[str, Any]], order: str, held: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The user's own coordinates to drive (D119), checked: 2 to 4 atoms of the structure,
    each from its `from` value (the start's, unless given) to its `to` value (the end's, unless
    given; a dihedral's may lie past ±180°, scanned as written). None when there are none."""
    if not drive:
        return None
    if order not in DRIVE_ORDERS:
        raise RecordError("drive the coordinates together or staged, in the order given")
    if len(drive) > MAX_DRIVE:
        raise RecordError(f"drive at most {MAX_DRIVE} coordinates")
    count = len(plan_.start_rows)
    out: list[dict[str, Any]] = []
    for row in drive:
        atoms = row.get("atoms")
        if (
            not isinstance(atoms, list)
            or len(atoms) not in KINDS
            or not all(isinstance(x, int) and 1 <= x <= count for x in atoms)
            or len(set(atoms)) != len(atoms)
        ):
            raise RecordError(
                f"a coordinate to drive names 2 to 4 different atoms from 1 to {count}"
            )
        kind = KINDS[len(atoms)]
        name = f"{kind} {'–'.join(map(str, atoms))}"
        if any(_same(atoms, h["atoms"]) for h in held):
            raise RecordError(
                f"{name} is held at the TS, so it is driven to the other end's value already"
            )
        if any(_same(atoms, o["atoms"]) for o in out):
            raise RecordError(f"{name} is listed twice")
        start_value = value(plan_.start_rows, atoms)
        end_value = value(plan_.renumbered, atoms)
        ends = []
        for key, default in (("from", start_value), ("to", end_value)):
            given = row.get(key)
            number = default if given is None else float(given)
            _check_value(name, kind, number)
            ends.append(number)
        out.append(
            {
                "kind": kind,
                "atoms": atoms,
                "from": round(ends[0], 4),
                "to": round(ends[1], 4),
                "start_value": round(start_value, 4),
                "end_value": round(end_value, 4),
            }
        )
    return {"order": order, "coordinates": out}


def _check_value(name: str, kind: str, number: float) -> None:
    """The ranges a typed value of a distance, angle or dihedral keeps to (A65)."""
    if not np.isfinite(number):
        raise RecordError(f"{name}: give a number")
    if kind == "distance" and not 0.5 <= number <= 15:
        raise RecordError(f"{name}: a distance from 0.5 to 15 Å")
    if kind == "angle" and not 0 < number < 180:
        raise RecordError(f"{name}: an angle between 0° and 180°")
    if kind == "dihedral" and not -540 <= number <= 540:
        raise RecordError(f"{name}: a dihedral from −540° to 540°")


def check_constrain(
    plan_: Plan,
    constrain: list[dict[str, Any]],
    held: list[dict[str, Any]],
    driven: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """The coordinates the user keeps fixed along the whole path (D196), checked: 2 to 4 atoms
    of the structure, none a coordinate that is held at a TS, driven, or a bond that forms or
    breaks between the ends; each at its `value` (the start's, unless given)."""
    if len(constrain) > MAX_CONSTRAIN:
        raise RecordError(f"constrain at most {MAX_CONSTRAIN} coordinates")
    count = len(plan_.start_rows)
    summary = atom_matching.summary(plan_.match)
    changing = [list(pair) for pair in summary["formed"] + summary["broken"]]
    if plan_.species is not None:
        changing += [list(pair) for pair in plan_.species.bonds]
    out: list[dict[str, Any]] = []
    for row in constrain:
        atoms = row.get("atoms")
        if (
            not isinstance(atoms, list)
            or len(atoms) not in KINDS
            or not all(isinstance(x, int) and 1 <= x <= count for x in atoms)
            or len(set(atoms)) != len(atoms)
        ):
            raise RecordError(
                f"a coordinate to constrain names 2 to 4 different atoms from 1 to {count}"
            )
        kind = KINDS[len(atoms)]
        name = f"{kind} {'–'.join(map(str, atoms))}"
        if any(_same(atoms, h["atoms"]) for h in held):
            raise RecordError(
                f"{name} is held at the TS and driven to the other end's value, so it cannot "
                "stay fixed"
            )
        if driven and any(_same(atoms, d["atoms"]) for d in driven["coordinates"]):
            raise RecordError(f"{name} is driven, so it cannot stay fixed")
        if any(_same(atoms, pair) for pair in changing):
            raise RecordError(f"{name} forms or breaks along the path, so it cannot stay fixed")
        if any(_same(atoms, o["atoms"]) for o in out):
            raise RecordError(f"{name} is listed twice")
        start_value = value(plan_.start_rows, atoms)
        given = row.get("value")
        number = start_value if given is None else float(given)
        _check_value(name, kind, number)
        out.append(
            {
                "kind": kind,
                "atoms": atoms,
                "value": round(number, 4),
                "start_value": round(start_value, 4),
                "end_value": round(value(plan_.renumbered, atoms), 4),
            }
        )
    return out


# ---------- the result (PR 4) ----------

PATH_FILE = "outputs/path.xyz"
FEEDBACK_FILE = "outputs/feedback.md"  # the session's notes on the brief and helper (D118)
NODE_GAP = 0.5  # the new node sits halfway between the ends


def _place(session: Session, node: Node) -> tuple[float, float]:
    """Where a node is drawn: a group member inside its group's box is drawn at the group."""
    if node.group_id:
        group = session.get(GroupNode, node.group_id)
        if group is not None:
            return group.pos_x, group.pos_y
    return node.pos_x, node.pos_y


def place_between(session: Session, options: imports.ImportOptions, ends: dict[str, Any]) -> None:
    """A path's node: on the edge it was run on (D121, A68: a chip, its box off the canvas),
    in the start's step, branch and canvas, halfway between the ends. `ends` is a job's
    `scan_path` (start_id, end_id, edge_id); D297's local paths are placed as the cloud's."""
    start = session.get(Node, ends["start_id"])
    end = session.get(Node, ends["end_id"])
    edge_id = ends.get("edge_id")
    if isinstance(edge_id, str) and session.get(Transition, edge_id) is not None:
        options.path_edge_id, options.on_edge_only = edge_id, True
    if start is not None:
        group = session.get(GroupNode, start.group_id) if start.group_id else None
        options.step_id = start.step_id or (group.step_id if group else None)
        options.branch_id = start.branch_id or (group.outgoing_branch_id if group else None)
        options.canvas_id = start.canvas_id  # D193
        a = _place(session, start)
        b = _place(session, end) if end is not None else (a[0] + 400.0, a[1])
        options.pos_x = a[0] + NODE_GAP * (b[0] - a[0])
        options.pos_y = a[1] + NODE_GAP * (b[1] - a[1])


def _ts_check_text(check: Any) -> str:
    """The session's TS check (`pathtools.py mode --json`, D116), or its own words."""
    if not isinstance(check, dict):
        return str(check)
    parts = []
    wavenumber = check.get("wavenumber")
    if isinstance(wavenumber, int | float):
        parts.append(
            f"imaginary mode {abs(wavenumber):.0f}i cm⁻¹"
            if wavenumber < 0
            else f"no imaginary mode (lowest {wavenumber:.0f} cm⁻¹)"
        )
    runs = check.get("runs_along")
    if runs is not None:
        parts.append("runs along the held coordinates" if runs else "does not run along them")
    held = check.get("coordinates")
    if isinstance(held, list):
        shares = [
            f"{c.get('atoms')} {c['share']:.0%}"
            for c in held
            if isinstance(c, dict) and isinstance(c.get("share"), int | float)
        ]
        if shares:
            parts.append("held distances " + ", ".join(shares) + " of the largest change")
    return "; ".join(parts) + "." if parts else json.dumps(check)


def _species_note(joining: dict[str, Any], report: Any) -> str:
    """D120: the species that joins or leaves, and what the energies at its far end mean."""
    name = joining.get("label") or "the species"
    far = joining.get("separated") or "far"
    text = (
        f"“{name}” {joining.get('direction', 'joins')} along this path (D120). The energies are "
        f"GFN2-xTB with “{name}” a few Å from the complex at the {far} end, not apart"
    )
    report = report if isinstance(report, dict) else {}
    closest, leftover = report.get("closest_contact"), report.get("leftover_kcal")
    if isinstance(closest, int | float):
        text += f" (closest contact {float(closest):.1f} Å)"
    text += "."
    if isinstance(leftover, int | float):
        side = "below" if leftover < 0 else "above"
        text += (
            f" There the path lies {abs(float(leftover)):.1f} kcal/mol {side} the complex and "
            f"“{name}” each optimised alone."
        )
    return text


def _constrain_note(constrain: list[dict[str, Any]], report: Any) -> str:
    """D196: the coordinates kept fixed, and those the path let go of by `check`'s report."""
    rows = []
    for row in constrain:
        number = float(row.get("value", 0))
        shown = f"{number:.2f} Å" if row.get("kind") == "distance" else f"{number:.1f}°"
        rows.append(f"{row.get('kind')} {'–'.join(map(str, row.get('atoms', [])))} at {shown}")
    text = "Kept fixed as you asked (D196): " + ", ".join(rows) + "."
    if isinstance(report, list):
        loose = [
            f"{r.get('atoms')} (by {float(r['largest_change']):.2f})"
            for r in report
            if isinstance(r, dict)
            and r.get("kept") is False
            and isinstance(r.get("largest_change"), int | float)
        ]
        if loose:
            text += " The path let go of " + ", ".join(loose) + "."
    return text


def _notes(
    job: dict[str, Any], result: dict[str, Any], start: str, end: str, feedback: bool = False
) -> str:
    path = result.get("path") if isinstance(result.get("path"), dict) else {}
    lines = [f"Scan path from “{start}” to “{end}”, cloud job {job['id']} (D114)."]
    summary = str(result.get("summary") or "").strip()
    if summary:
        lines.append(summary)
    if path.get("gate") == "missed":
        missed = path.get("missed")
        reasons = (
            "; ".join(str(x) for x in missed if str(x).strip())
            if isinstance(missed, list)
            else str(missed or "").strip()
        )
        lines.append(
            "Did not pass the quality check (D116)" + (f": {reasons}." if reasons else ".")
        )
    if path.get("reached_end") is not None:
        reached = "reached" if path["reached_end"] else "not reached"
        active, whole = path.get("active_end_rmsd"), path.get("end_rmsd")
        if isinstance(active, int | float):
            # D118: judged on the reacting atoms; the whole structure may differ in conformer.
            whole_text = (
                f", {float(whole):.2f} Å over all atoms" if isinstance(whole, int | float) else ""
            )
            lines.append(
                f"End {reached} over the reacting atoms (RMSD {float(active):.2f} Å{whole_text})."
            )
        else:
            rmsd_text = f" (RMSD {float(whole):.2f} Å)" if isinstance(whole, int | float) else ""
            lines.append(f"End {reached}{rmsd_text}.")
    joining = (job.get("scan_path") or {}).get("species")
    if isinstance(joining, dict):
        lines.append(_species_note(joining, path.get("species")))
    if isinstance(path.get("barrier_kcal"), int | float):
        lines.append(
            f"Highest point {float(path['barrier_kcal']):.1f} kcal/mol above the start (GFN2-xTB)."
        )
    user = path.get("user_strategy")
    if isinstance(user, dict):
        # D119: whether the path is the user's own design, and if not, why theirs missed.
        why = str(user.get("why") or "").strip()
        if user.get("chosen"):
            lines.append("Driven by your coordinates (D119)." + (f" {why}" if why else ""))
        else:
            verdict = "passed too" if user.get("gate") == "passed" else "missed"
            lines.append(
                f"The agent's own design (yours {verdict}" + (f": {why})." if why else ").")
            )
    constrain = (job.get("scan_path") or {}).get("constrain")
    if isinstance(constrain, list) and constrain:
        lines.append(_constrain_note(constrain, path.get("constrained")))
    design = str(path.get("design") or "").strip()
    if design:
        lines.append(f"Design: {design}")
    conformer = str(path.get("conformer_note") or "").strip()
    if conformer:
        lines.append(f"Conformers: {conformer}")
    if path.get("ts_check"):
        lines.append(f"TS check: {_ts_check_text(path['ts_check'])}")
    if feedback:
        lines.append(f"The session left feedback in jobs/{job['id']}/{FEEDBACK_FILE}.")
    return "\n\n".join(lines)


def import_result(
    session: Session, folder: Path, job_id: str, again: bool = False
) -> dict[str, Any]:
    """D115: the path a scan path job returned, imported as a new node halfway between its
    ends, with no edges, in the start's step and branch, role unspecified, status planned, and
    notes naming the ends and the session's summary. Its geometry is the path's top, else its
    middle point (D112). The import can be undone like any other (D102); `again` imports a path
    whose node is gone (undone or deleted) once more, which the app never does by itself."""
    with _importing:
        return _import_result(session, folder, job_id, again)


_importing = threading.Lock()  # two tabs checking at once import a path once


def _import_result(session: Session, folder: Path, job_id: str, again: bool) -> dict[str, Any]:
    job = cloud_jobs.read_job(folder, job_id)
    if job.get("kind") != "scan_path":
        raise RecordError("this job is not a scan path")
    imported = job.get("imported") or {}
    if imported and (not again or session.get(Node, imported.get("node_id")) is not None):
        raise RecordError("this path is imported already")
    if not job.get("fetched"):
        try:
            cloud_jobs.fetch_results(folder, job_id)
        except cloud_jobs.CloudJobError as exc:
            raise RecordError(str(exc)) from exc
    base = cloud_jobs.jobs_dir(folder) / job_id
    path_file = base / PATH_FILE
    result = {}
    if (base / cloud_jobs.RESULT).is_file():
        try:
            result = json.loads((base / cloud_jobs.RESULT).read_text(encoding="utf-8"))
        except ValueError:
            result = {}
    if not path_file.is_file():
        why = str(result.get("summary") or "").strip()
        message = f"The session returned no {PATH_FILE}" + (f": {why}" if why else "")
        cloud_jobs.update_job(folder, job_id, import_error=message)
        raise RecordError(message)
    ends = job["scan_path"]
    start = session.get(Node, ends["start_id"])
    end = session.get(Node, ends["end_id"])
    start_name = start.label if start is not None else ends["start_label"]
    end_name = end.label if end is not None else ends["end_label"]
    options = imports.ImportOptions(
        duplicate_action="new",
        label=f"Path {start_name} to {end_name}"[:200],
        role=Role.UNSPECIFIED,
        status=Status.PLANNED,
        origin_path=str(path_file),
        original_name="path.xyz",
        notes=_notes(
            job,
            result if isinstance(result, dict) else {},
            start_name,
            end_name,
            (base / FEEDBACK_FILE).is_file(),
        ),
    )
    place_between(session, options, ends)
    staging = imports.Staging()
    try:
        staged = staging.add(path_file.read_bytes(), "path.xyz", str(path_file))
        try:
            committed = imports.commit(session, folder, staged, options)
        except imports.ImportBlocked as exc:
            message = "; ".join(exc.blockers)
            cloud_jobs.update_job(folder, job_id, import_error=message)
            raise RecordError(message) from exc
        except imports.ImportFailed as exc:
            cloud_jobs.update_job(folder, job_id, import_error=str(exc))
            raise RecordError(str(exc)) from exc
    finally:
        staging.clear()
    node = session.get(Node, committed.node_id)
    cloud_jobs.update_job(
        folder,
        job_id,
        imported={"node_id": committed.node_id, "at": cloud_jobs.now()},
        import_error=None,
    )
    return {
        "node_id": committed.node_id,
        "label": node.label if node else "",
        "job": job_id,
        "on_edge": bool(node and node.on_edge_only),  # D121: shown as its edge's chip
    }
