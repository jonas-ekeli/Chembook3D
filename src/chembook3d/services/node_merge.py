"""Merge two nodes holding the same molecule (D262, FR-NODE-09, A181).

One node (A, `source`) dissolves into the other (B, `into`): its calculations, edges and every
record pointing at it move onto B, which keeps its id, label, role, status, place and canvas.

- *Refused* (D262b) when one is a free species and the other a canvas node, the atoms, charge
  or multiplicity differ, one is a TS and the other a minimum, Match atoms finds an inverted
  centre, or a local or cloud job naming A is not imported yet. *Warned* when a real bond forms
  or breaks (within 1.2 × the covalent radii in one geometry and beyond 1.5 × in the other,
  A181), when Match atoms has other doubts, and when the two nodes' geometries at one geometry
  level differ by more than the duplicate tolerance (D62). `runs` names the levels at which
  both hold an optimization of their own (A194: two runs that ended on one structure, which the
  import keeps as two nodes, D246); Claude's merge of such a pair waits for `anyway`.
- *Atom map* (D262c): A's per-atom data in the database are written in B's numbering; each
  moved calculation stores the map to its file's numbering (`Calculation.atom_map`), which is
  never rewritten, and frames read from the file go through it (`atom_maps.mapped_step`).
- *Energies* (D262d): at a composite level both nodes have, the node with the lower energy
  counts (G_qh when both have it, else E); the other node's calculations there are set aside
  (`Calculation.set_aside`), shown and not counted. B shows the geometry at the highest-ranked
  level of either node (D246a), at one level the lower energy's. Every single point or
  frequency job is first linked to the calculation it is at (D255), so no value moves.
- One write in one transaction, with one history entry "merge_nodes" on B holding every row
  changed, before and after, for Undo merge (D262h).

`plan` changes nothing; `apply` writes what it planned.
"""

import base64
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Delete, Table, Update, delete, or_, select, update
from sqlalchemy.orm import Session

from chembook3d import cloud_jobs, local_jobs
from chembook3d.models import (
    AlignmentSetAtoms,
    Base,
    Branch,
    Calculation,
    CalculationResult,
    ConformerEquilibrium,
    EnergyProfile,
    GroupNode,
    HistoryEntry,
    InvestigationInfo,
    Node,
    NodeKind,
    NodeNote,
    NormalModes,
    Role,
    Selectivity,
    SelectivityMember,
    SelectivityOutcome,
    StericProfileAtoms,
    SubInvestigation,
    Transition,
    TransitionSpecies,
    Turnover,
    pack_modes,
    unpack_modes,
    utcnow,
)
from chembook3d.services import (
    atom_maps,
    atom_matching,
    energies,
    geometry,
    history,
    levels,
    paper_nodes,
    reported_energies,
    reported_merge,
    thermo_settings,
)
from chembook3d.services.records import RecordError, get

ACTION = "merge_nodes"
UNDO_KIND = "node_merge"  # HistoryOut.undo; "merge" is a playground's (D235j)
BRANCH_CHOICES = ("none", "keep", "take")


class MergeError(RecordError):
    pass


@dataclass
class Options:
    pairs: list[list[int]] = field(default_factory=list)  # 1-based [B atom, A atom], fixed
    branch: str = "none"  # D262f: on two different branches: none, keep B's, take A's
    anyway: bool = False  # merge despite the warnings


def name(node: Node) -> str:
    return node.label or "Untitled node"


def _quoted(node: Node) -> str:
    return f"“{name(node)}”"


@dataclass
class Level:
    """D262d: one composite level both nodes have values at, and which node counts there."""

    key: energies.LevelKey
    label: str
    energy_type: str
    into_value: float | None
    source_value: float | None
    counts: str  # "into" or "source"

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key.encode(),
            "label": self.label,
            "energy_type": self.energy_type,
            "into_value": self.into_value,
            "from_value": self.source_value,
            "counts": "into" if self.counts == "into" else "from",
        }


@dataclass
class Merge:
    into: Node
    source: Node
    options: Options
    refusals: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    match: atom_matching.Match | None = None
    mapping: list[int] | None = None  # for each of B's atoms, A's (0-based)
    real_formed: list[tuple[int, int]] = field(default_factory=list)
    real_broken: list[tuple[int, int]] = field(default_factory=list)
    geometries: list[dict[str, Any]] = field(default_factory=list)  # same-level comparisons
    levels: list[Level] = field(default_factory=list)
    card: dict[str, Any] | None = None  # the geometry B shows after the merge
    calculations: list[Calculation] = field(default_factory=list)  # A's, IRC parts too
    maps: dict[str, list[int] | None] = field(default_factory=dict)  # per A calculation
    set_aside: dict[str, list[str]] = field(default_factory=dict)  # calculation -> keys added
    links: dict[str, str] = field(default_factory=dict)  # D255 links pinned first
    changes: list[str] = field(default_factory=list)  # what the merge does, for the preview
    edges_moved: list[str] = field(default_factory=list)
    edges_dropped: list[str] = field(default_factory=list)
    ops: list[Callable[[Session], None]] = field(default_factory=list)
    new_geometry: list[Any] | None = None  # None: B keeps its own
    runs: list[str] = field(default_factory=list)  # A194: levels both optimized at

    @property
    def blocked(self) -> bool:
        return bool(self.refusals) or (bool(self.warnings) and not self.options.anyway)

    def as_dict(self) -> dict[str, Any]:
        match = self.match
        return {
            "into": _node_dict(self.into),
            "from": _node_dict(self.source),
            "refusals": self.refusals,
            "warnings": self.warnings,
            "match": None
            if match is None
            else {
                **atom_matching.summary(match),
                "real_formed": [[a + 1, b + 1] for a, b in self.real_formed],
                "real_broken": [[a + 1, b + 1] for a, b in self.real_broken],
            },
            "geometries": self.geometries,
            "levels": [level.as_dict() for level in self.levels],
            "card": self.card,
            "calculations": [
                {
                    **_describe(c),
                    "set_aside": [
                        energies.key_label(self._session, energies.LevelKey.decode(k))
                        for k in self.set_aside.get(c.id, [])
                    ],
                }
                for c in self.calculations
            ],
            "set_aside_on_into": [
                {
                    **_describe(c),
                    "set_aside": [
                        energies.key_label(self._session, energies.LevelKey.decode(k))
                        for k in self.set_aside[c.id]
                    ],
                }
                for c in self.into.calculations
                if self.set_aside.get(c.id)
            ],
            "edges_moved": self.edges_moved,
            "edges_dropped": self.edges_dropped,
            "changes": self.changes,
            "runs": self.runs,
            "branch": self.options.branch,
            "branch_choice": self._branch_choice,
            "can_merge": not self.refusals,
        }

    _session: Session = field(default=None, repr=False)  # type: ignore[assignment]
    _branch_choice: bool = False  # the two are on two different branches (D262f)


def runs(a: Node, b: Node) -> list[str]:
    """A194: the levels at which both nodes hold an optimization of their own (not an IRC
    part): two runs that ended on one structure, which the import keeps as two nodes (D246)."""

    def held(node: Node) -> dict[str, Any]:
        return {c.level_id: c.level for c in levels.optimizations(node) if c.irc_part is None}

    mine, theirs = held(a), held(b)
    return sorted(levels.label(level) or "a level" for k, level in mine.items() if k in theirs)


def _node_dict(node: Node) -> dict[str, Any]:
    return {
        "id": node.id,
        "label": node.label,
        "kind": node.kind,
        "role": node.role,
    }


def _describe(calculation: Calculation) -> dict[str, Any]:
    source = calculation.source_file
    return {
        "id": calculation.id,
        "type": calculation.type,
        "level": levels.composite_label(
            calculation.level, calculation.geometry_level if calculation.geometry_level_id else None
        ),
        "file": source.original_name if source else None,
        "step": calculation.step_index,
        "irc_part": calculation.irc_part,
    }


# ---------- checks ----------


def _refusals(session: Session, into: Node, source: Node, folder: Path | None) -> list[str]:
    found: list[str] = []
    a, b = _quoted(source), _quoted(into)
    if (into.kind == NodeKind.SPECIES) != (source.kind == NodeKind.SPECIES):
        found.append("One is a free species and the other a node on the canvas")
    for what, x, y in (
        ("charge", into.charge, source.charge),
        ("multiplicity", into.multiplicity, source.multiplicity),
    ):
        if x is not None and y is not None and x != y:
            found.append(f"{b} has {what} {x} and {a} {what} {y}")
    roles = {into.role, source.role} - {Role.UNSPECIFIED}
    if len(roles) > 1:
        found.append(f"One is a transition state and the other a minimum ({b}, {a})")
    for node in (into, source):
        if not node.geometry:
            found.append(f"{_quoted(node)} has no coordinates")
    if into.geometry and source.geometry:
        differs = atom_matching.atom_difference(into.geometry, source.geometry)
        if differs:
            found.append(differs[:1].upper() + differs[1:])
    if folder is not None:
        found.extend(_waiting_jobs(folder, source))
    return found


def _waiting_jobs(folder: Path, node: Node) -> list[str]:
    """D262b: a local or cloud job naming A that is not imported yet (its coordinates are in
    A's numbering, and it would import onto a node that is gone)."""
    found = []
    for job in local_jobs.list_jobs(folder):
        names = {job.get("node_id"), *((job.get("ts_guess") or {}).get(k) for k in ("start_id",))}
        names.add((job.get("ts_guess") or {}).get("end_id"))
        if node.id in names and (job.get("active") or job.get("importable")):
            found.append(
                f"The local job “{job.get('name') or job['id']}” on {_quoted(node)} is not "
                "imported yet: import it, or cancel it, first"
            )
    for job in cloud_jobs.list_jobs(folder):
        names = {item.get("node_id") for item in job.get("inputs") or []}
        names |= {(job.get("scan_path") or {}).get(k) for k in ("start_id", "end_id")}
        if node.id in names and not job.get("imported"):
            found.append(
                f"The cloud job “{job.get('name') or job.get('id')}” on {_quoted(node)} is not "
                "imported yet: import or delete it first"
            )
    return found


# A181's rule lives with the atom match, which the folder tools share (D263).
real_changes = atom_matching.real_changes


def _bond_text(into: Node, rows: list[Any], pair: tuple[int, int]) -> str:
    i, j = pair
    return f"{rows[i][0]}{i + 1}–{rows[j][0]}{j + 1}"


# ---------- the plan ----------


def plan(
    session: Session,
    source_id: str,
    into_id: str,
    options: Options | None = None,
    folder: Path | None = None,
) -> Merge:
    """What merging node `source_id` (A) into `into_id` (B) would do. Changes nothing."""
    options = options or Options()
    if options.branch not in BRANCH_CHOICES:
        raise MergeError(f"branch is one of {', '.join(BRANCH_CHOICES)}")
    if source_id == into_id:
        raise MergeError("Choose two different nodes to merge")
    into = get(session, Node, into_id, "Node")
    source = get(session, Node, source_id, "Node")
    merge = Merge(into, source, options, _session=session)
    merge.refusals = _refusals(session, into, source, folder)
    if merge.refusals:
        return merge
    # A pair fixed by hand that does not fit raises, answered as any RecordError is.
    result = atom_matching.match(
        into.geometry, source.geometry, atom_matching.pairs_from(options.pairs)
    )
    merge.match = result
    merge.mapping = result.mapping
    if result.inverted:
        centres = ", ".join(f"{into.geometry[i][0]}{i + 1}" for i in result.inverted)
        merge.refusals.append(
            f"Match atoms finds {centres} of {_quoted(into)} the other way round in "
            f"{_quoted(source)}: a mirror image is another molecule"
        )
        return merge
    merge.real_formed, merge.real_broken = real_changes(into.geometry, source.geometry, result)
    for pair in merge.real_formed:
        merge.warnings.append(
            f"{_bond_text(into, into.geometry, pair)} is bonded in {_quoted(source)} but not "
            f"in {_quoted(into)}"
        )
    for pair in merge.real_broken:
        merge.warnings.append(
            f"{_bond_text(into, into.geometry, pair)} is bonded in {_quoted(into)} but not "
            f"in {_quoted(source)}"
        )
    for doubt in result.doubts:
        if "mirror" not in doubt and "bonds form or break" not in doubt:
            merge.warnings.append(f"Match atoms: {doubt}")

    settings = thermo_settings.settings(session)
    tolerance = settings.geometry_tolerance
    _plan_calculations(session, merge, tolerance)
    if merge.refusals:
        return merge
    merge.runs = runs(into, source)
    if merge.runs:
        merge.changes.append(
            "Both hold an optimization at " + ", ".join(merge.runs) + ": two runs that ended on "
            "one structure, which the import keeps as two nodes (D246, A194)"
        )
    _plan_energies(merge, settings)
    _plan_geometry(merge, settings, tolerance)
    _plan_fields(session, merge)
    _plan_edges(session, merge)
    _plan_records(session, merge)
    return merge


def _plan_calculations(session: Session, merge: Merge, tolerance: float) -> None:
    into, source, mapping = merge.into, merge.source, merge.mapping
    assert mapping is not None
    merge.calculations = list(
        session.scalars(
            select(Calculation)
            .where(Calculation.node_id == source.id)
            .order_by(Calculation.created_at, Calculation.step_index, Calculation.id)
        )
    )
    order = geometry.elements(source.geometry)
    for calculation in merge.calculations:
        rows = calculation.geometry or calculation.start_geometry
        if not rows or geometry.elements(rows) == order:
            merge.maps[calculation.id] = mapping
            continue
        # D246c: a free species' geometry added beside it from elsewhere may number its
        # atoms otherwise; it is matched on its own.
        try:
            own = atom_matching.match(into.geometry, rows)
        except RecordError:
            merge.refusals.append(
                f"A calculation of {_quoted(source)} ({_describe(calculation)['file']}) holds "
                "other atoms than the node"
            )
            continue
        if own.inverted:
            merge.refusals.append(
                f"A calculation of {_quoted(source)} ({_describe(calculation)['file']}) is the "
                f"mirror image of {_quoted(into)}"
            )
            continue
        merge.maps[calculation.id] = own.mapping
    # D255: every single point and frequency job of both is linked to the calculation it is
    # at before anything moves, so neither node's values move with the other's geometries.
    for node in (into, source):
        for calculation in node.calculations:
            if calculation.type in levels.LINKED_TYPES and calculation.geometry_source_id is None:
                found = levels.rule_source(calculation, tolerance)
                if found is not None:
                    merge.links[calculation.id] = found.id
    merge.changes.append(
        f"{len(merge.calculations)} calculation(s) move from {_quoted(source)} to "
        f"{_quoted(into)}" + ("" if atom_maps.is_identity(mapping) else ", renumbered as it is")
    )


def _plan_energies(merge: Merge, settings: Any) -> None:
    """D262d: at each composite level both have values at, the lower energy's node counts."""
    session = merge._session
    made = {
        role: energies.NodeEnergies(
            node,
            settings.qh_temperature,
            settings.qh_cutoff,
            settings.standard_state,
            tolerance=settings.geometry_tolerance,
        )
        for role, node in (("into", merge.into), ("source", merge.source))
    }
    available = {role: found.available() for role, found in made.items()}
    shared = [k for k in available["into"] if k in available["source"]]
    shared.sort(key=lambda k: energies.key_label(session, k))
    for key in shared:
        types = available["into"][key] & available["source"][key]
        energy_type = "G_qh" if "G_qh" in types else "E"
        into_value = made["into"].value(key, energy_type).value
        source_value = made["source"].value(key, energy_type).value
        counts = (
            "source"
            if source_value is not None and (into_value is None or source_value < into_value)
            else "into"
        )
        merge.levels.append(
            Level(
                key,
                energies.key_label(session, key),
                energy_type,
                into_value,
                source_value,
                counts,
            )
        )
        loser = made["into" if counts == "source" else "source"]
        aside = list(loser.by_key.get(key, []))
        if key.geometry_level_id is not None:
            at_geometry = energies.LevelKey(key.geometry_level_id, key.geometry_level_id)
            aside += [
                c
                for c in loser.by_key.get(at_geometry, [])
                if c.type == "frequency" and c not in aside
            ]
        for calculation in aside:
            merge.set_aside.setdefault(calculation.id, []).append(key.encode())
    for level in merge.levels:
        winner = merge.source if level.counts == "source" else merge.into
        merge.changes.append(
            f"At {level.label}, {_quoted(winner)}'s calculations count ({level.energy_type} "
            "lower); the other's are set aside"
        )


def _rank(calculation: Calculation) -> int:
    return levels.method_rank(levels.fields_of(calculation.level))


def _plan_geometry(merge: Merge, settings: Any, tolerance: float) -> None:
    """D262d, D246a: B shows the geometry at the highest-ranked level of either node; at one
    level, the one with the lower energy. Same-level geometries further apart than the
    duplicate tolerance are warned about (Q84)."""
    into, source = merge.into, merge.source
    own = levels.node_geometries(into, tolerance)
    other = levels.node_geometries(source, tolerance)

    def rows_of(calculation: Calculation) -> list[Any]:
        if calculation.node_id == into.id:
            return calculation.geometry
        return atom_maps.reordered(calculation.geometry, merge.maps.get(calculation.id))

    for calculation in other:
        same = [c for c in own if c.level_id == calculation.level_id]
        if not same or calculation.level_id is None:
            continue
        rmsd = geometry.aligned_rmsd(same[-1].geometry, rows_of(calculation))
        label = levels.label(calculation.level)
        warned = rmsd is not None and rmsd > settings.duplicate_tolerance
        merge.geometries.append({"level": label, "rmsd": rmsd, "warned": warned})
        if warned:
            merge.warnings.append(
                f"At {label} the two geometries differ by {rmsd:.3f} Å after fitting, more than "
                f"the duplicate tolerance ({settings.duplicate_tolerance:g} Å)"
            )
    if merge.match is not None:
        merge.geometries.insert(0, {"level": None, "rmsd": merge.match.rmsd, "warned": False})

    candidates = own + other
    if not candidates:
        return
    top = max(_rank(c) for c in candidates)
    card_into = levels.node_geometry_optimization(into, tolerance)
    card_source = levels.node_geometry_optimization(source, tolerance)
    if card_into is not None and card_into in own and _rank(card_into) == top:
        level_id = card_into.level_id
    elif card_source is not None and card_source in other and _rank(card_source) == top:
        level_id = card_source.level_id
    else:
        level_id = next(c.level_id for c in candidates if _rank(c) == top)
    at_into = [c for c in own if c.level_id == level_id]
    at_source = [c for c in other if c.level_id == level_id]
    winner = "into" if at_into else "source"
    if at_into and at_source:
        found = next(
            (lv for lv in merge.levels if lv.key == energies.LevelKey(level_id, level_id)), None
        )
        winner = found.counts if found is not None else "into"
    if winner == "into":
        chosen = (
            card_into if card_into is not None and card_into.level_id == level_id else at_into[-1]
        )
        if card_into is not None and chosen is card_into:
            merge.card = {"from": "into", "level": levels.label(chosen.level)}
            return
    else:
        chosen = (
            card_source
            if card_source is not None and card_source.level_id == level_id
            else at_source[-1]
        )
    merge.new_geometry = [list(row) for row in rows_of(chosen)]
    merge.card = {
        "from": "into" if winner == "into" else "from",
        "level": levels.label(chosen.level),
    }
    owner = into if winner == "into" else source
    merge.changes.append(
        f"{_quoted(into)} shows {_quoted(owner)}'s geometry at {levels.label(chosen.level)}"
    )


def _plan_fields(session: Session, merge: Merge) -> None:
    """D262a, f: what B keeps and takes of A's own fields."""
    into, source = merge.into, merge.source
    values: dict[str, Any] = {}
    tags = list(into.tags or [])
    # A250: B keeps its coordinates, so A's do not make it a paper's node (D347).
    added = [t for t in source.tags or [] if t not in tags and t != paper_nodes.TAG]
    if added:
        values["tags"] = tags + added
        merge.changes.append(f"Tags added: {', '.join(map(str, added))}")
    reported, not_taken = _reported_merged(into, source)
    if reported:
        values["reported"] = [*into.reported, *reported]
        merge.changes.append(f"{len(reported)} reported energy value(s) added")
    merge.changes += not_taken
    if (source.notes or "").strip():
        values["notes"] = (
            (into.notes.rstrip() + "\n\n" if (into.notes or "").strip() else "")
            + f"From {_quoted(source)}:\n"
            + source.notes.strip()
        )
        merge.changes.append(f"{_quoted(source)}'s notes are added to {_quoted(into)}'s")
    if into.step_id is None and source.step_id is not None:
        values["step_id"] = source.step_id
        merge.changes.append(f"{_quoted(into)} takes {_quoted(source)}'s step")
    group_id = into.group_id
    if group_id is None and source.group_id is not None:
        if source.canvas_id == into.canvas_id:
            group_id = source.group_id
            values["group_id"] = group_id
            values["group_position"] = source.group_position
            values["branch_id"] = None
            merge.changes.append(f"{_quoted(into)} joins {_quoted(source)}'s group")
        else:
            merge.changes.append(
                f"{_quoted(source)}'s group is on another canvas; {_quoted(into)} does not join it"
            )
    if group_id is None:
        a, b = source.branch_id, into.branch_id
        if b is None and a is not None:
            values["branch_id"] = a
            merge.changes.append(f"{_quoted(into)} takes {_quoted(source)}'s branch")
        elif a is not None and b is not None and a != b:
            merge._branch_choice = True
            choice = merge.options.branch
            if choice == "none":
                values["branch_id"] = None
                merge.changes.append(
                    "The two are on different branches: the merged node is on no branch of its "
                    "own, so it is shared by both (D67)"
                )
            elif choice == "take":
                values["branch_id"] = a
                merge.changes.append(f"{_quoted(into)} takes {_quoted(source)}'s branch")
            else:
                merge.changes.append(f"{_quoted(into)} keeps its branch")
    if into.origin_branch_id is None and source.origin_branch_id is not None:
        values["origin_branch_id"] = source.origin_branch_id
    if into.path_edge_id is None and source.path_edge_id is not None:
        values["path_edge_id"] = source.path_edge_id
        values["on_edge_only"] = source.on_edge_only
        merge.changes.append(f"{_quoted(into)} takes {_quoted(source)}'s place on its edge")
    derived = into.derived_from_id
    if derived == source.id:
        derived = None
    if derived is None and source.derived_from_id not in (None, into.id):
        derived = source.derived_from_id
    if derived != into.derived_from_id:
        values["derived_from_id"] = derived
    if merge.new_geometry is not None:
        values["geometry"] = merge.new_geometry
    into_id = into.id

    def write(session: Session) -> None:
        if values:
            session.execute(update(Node).where(Node.id == into_id).values(**values))

    merge.ops.append(write)


def _reported_merged(into: Node, source: Node) -> tuple[list[dict[str, Any]], list[str]]:
    """D343c, A250: A's reported values of sets B holds no value of, which B takes; and a
    sentence for each other one that says something else than B's, which is not taken, as a
    node holds one value of a set."""
    held = {entry["set_id"]: entry for entry in into.reported}
    added, not_taken = [], []
    for entry in source.reported:
        own = held.get(entry["set_id"])
        if own is None:
            held[entry["set_id"]] = entry
            added.append(entry)
        elif reported_energies.content(own) != reported_energies.content(entry):
            theirs, kept = reported_merge.texts([entry, own])
            not_taken.append(
                f"{_quoted(source)}'s reported energy {theirs} ({entry['citation']}) is not "
                f"taken: {_quoted(into)} keeps its own of that set, {kept}"
            )
    return added, not_taken


def _ends(edge: Transition) -> tuple[str, str]:
    return edge.source_id, edge.target_id


def _edge_label(session: Session, edge: Transition) -> str:
    def end(node_id: str | None, group_id: str | None) -> str:
        if node_id is not None:
            node = session.get(Node, node_id)
            return _quoted(node) if node else "?"
        group = session.get(GroupNode, group_id)
        return f"“{group.label or 'Untitled group'}”" if group else "?"

    return (
        f"{end(edge.source_node_id, edge.source_group_id)} → "
        f"{end(edge.target_node_id, edge.target_group_id)}"
    )


def _plan_edges(session: Session, merge: Merge) -> None:
    """D262e: A's edges move to B; an A–B edge is dropped; one parallel to B's edge (same
    neighbour, same direction) is dropped, its scan paths going to B's edge (D321) and its free
    species where B's edge has none. As a free species, A's places on transitions become B's."""
    a, b = merge.source.id, merge.into.id
    touching = list(
        session.scalars(
            select(Transition).where(
                or_(
                    Transition.source_node_id.in_([a, b]),
                    Transition.target_node_id.in_([a, b]),
                )
            )
        )
    )
    others = {_ends(e): e for e in touching if a not in (e.source_node_id, e.target_node_id)}
    chips: dict[str, list[Node]] = {}
    for node in session.scalars(
        select(Node).where(Node.path_edge_id.in_([e.id for e in touching])).order_by(Node.seq)
    ):
        chips.setdefault(node.path_edge_id, []).append(node)
    moves: list[tuple[str, str]] = []  # (edge id, "source"/"target")
    drops: list[str] = []
    species_moves: list[tuple[str, str]] = []  # (row id, onto edge id)
    chip_moves: list[tuple[str, str]] = []  # (path node id, onto edge id)
    for edge in touching:
        if a not in (edge.source_node_id, edge.target_node_id):
            continue
        label = _edge_label(session, edge)
        source_end = b if edge.source_node_id == a else edge.source_id
        target_end = b if edge.target_node_id == a else edge.target_id
        if source_end == target_end:
            drops.append(edge.id)
            merge.edges_dropped.append(f"{label} (between the two)")
            for node in chips.get(edge.id, []):
                merge.changes.append(f"Scan path {_quoted(node)} is no longer shown on an edge")
            continue
        twin = others.get((source_end, target_end))
        if twin is not None:
            drops.append(edge.id)
            merge.edges_dropped.append(f"{label} ({_quoted(merge.into)} has the same edge)")
            have = {s.species_id for s in twin.species}
            for item in edge.species:
                if item.species_id not in have:
                    species_moves.append((item.id, twin.id))
            chip_moves += [(node.id, twin.id) for node in chips.get(edge.id, [])]
            continue
        if edge.source_node_id == a:
            moves.append((edge.id, "source"))
        if edge.target_node_id == a:
            moves.append((edge.id, "target"))
        merge.edges_moved.append(label)
        others[(source_end, target_end)] = edge

    # A free species on transitions (D69).
    species_rows = list(
        session.scalars(select(TransitionSpecies).where(TransitionSpecies.species_id == a))
    )
    on_b = {
        s.transition_id
        for s in session.scalars(select(TransitionSpecies).where(TransitionSpecies.species_id == b))
    }
    species_renamed = [s.id for s in species_rows if s.transition_id not in on_b]
    species_dropped = [s.id for s in species_rows if s.transition_id in on_b]
    if species_rows:
        merge.changes.append(
            f"{_quoted(merge.into)} takes {_quoted(merge.source)}'s place on "
            f"{len(species_rows)} transition(s)"
            + (f", keeping its own count on {len(species_dropped)}" if species_dropped else "")
        )

    def write(session: Session) -> None:
        for row_id, edge_id in species_moves:
            session.execute(
                update(TransitionSpecies)
                .where(TransitionSpecies.id == row_id)
                .values(transition_id=edge_id)
            )
        for node_id, edge_id in chip_moves:
            session.execute(update(Node).where(Node.id == node_id).values(path_edge_id=edge_id))
        if drops:
            session.execute(delete(Transition).where(Transition.id.in_(drops)))
        for edge_id, end in moves:
            column = Transition.source_node_id if end == "source" else Transition.target_node_id
            session.execute(update(Transition).where(Transition.id == edge_id).values({column: b}))
        if species_dropped:
            session.execute(
                delete(TransitionSpecies).where(TransitionSpecies.id.in_(species_dropped))
            )
        if species_renamed:
            session.execute(
                update(TransitionSpecies)
                .where(TransitionSpecies.id.in_(species_renamed))
                .values(species_id=b)
            )

    merge.ops.append(write)


def _renamed(ids: list[Any], a: str, b: str, adjacent: bool = True) -> list[Any]:
    """A list of ids with A replaced by B; a B next to a B (adjacent) or anywhere after the
    first (not adjacent) is kept once."""
    out: list[Any] = []
    for item in ids:
        item = b if item == a else item
        if item == b and ((adjacent and out and out[-1] == b) or (not adjacent and b in out)):
            continue
        out.append(item)
    return out


def _renumbered(atoms: list[Any], back: list[int]) -> list[Any]:
    return [back[n - 1] + 1 if isinstance(n, int) and 1 <= n <= len(back) else n for n in atoms]


def _plan_records(session: Session, merge: Merge) -> None:
    """D262f, g: everything else that names A is repointed to B, one kind of record at a time.

    Each step finds the records naming A, says in `merge.changes` what becomes of them and adds
    its writes to `merge.ops`. The order of the steps is the order the preview lists the changes
    in and the order `apply` writes them in."""
    _plan_derived_nodes(session, merge)
    _plan_split_branches(session, merge)
    _plan_represented_groups(session, merge)
    _plan_box_faces(session, merge)
    _plan_pinned_notes(session, merge)
    _plan_atom_lists(session, merge)
    _plan_selectivities(session, merge)
    _plan_saved_profiles(session, merge)
    _plan_turnovers(session, merge)
    _plan_equilibria(session, merge)
    _plan_energy_reference(session, merge)


def _write_later(merge: Merge, statement: Update | Delete) -> None:
    """Adds one statement to what `apply` writes; the plan itself writes nothing."""

    def write(session: Session) -> None:
        session.execute(statement)

    merge.ops.append(write)


def _plan_derived_nodes(session: Session, merge: Merge) -> None:
    """Nodes derived from A (ID-5). B itself is left out: `_plan_fields` decides what it derives
    from, so that it never derives from itself."""
    source_id, into_id = merge.source.id, merge.into.id
    derived = list(
        session.scalars(
            select(Node.id).where(Node.derived_from_id == source_id, Node.id != into_id)
        )
    )
    if not derived:
        return
    merge.changes.append(
        f"{len(derived)} node(s) derived from {_quoted(merge.source)} now derive from "
        f"{_quoted(merge.into)}"
    )
    _write_later(merge, update(Node).where(Node.id.in_(derived)).values(derived_from_id=into_id))


def _plan_split_branches(session: Session, merge: Merge) -> None:
    """Branches that were split off at A."""
    splits_here = Branch.split_node_id == merge.source.id
    branches = list(session.scalars(select(Branch).where(splits_here)))
    if not branches:
        return
    for branch in branches:
        merge.changes.append(f"Branch “{branch.name}” is split at {_quoted(merge.into)}")
    _write_later(merge, update(Branch).where(splits_here).values(split_node_id=merge.into.id))


def _in_group_after(merge: Merge, group: GroupNode) -> bool:
    """Whether B is a member of `group` once merged. As `_plan_fields` has it, B stays in the
    group it is in; when it is in none, it joins A's if both are on the same canvas."""
    into, source = merge.into, merge.source
    if into.group_id is not None:
        return into.group_id == group.id
    return source.group_id == group.id and source.canvas_id == into.canvas_id


def _plan_represented_groups(session: Session, merge: Merge) -> None:
    """Groups A stands for: B does so in its place, but only as a member of the group."""
    groups = list(
        session.scalars(select(GroupNode).where(GroupNode.representative_id == merge.source.id))
    )
    for group in groups:
        if _in_group_after(merge, group):
            representative_id = merge.into.id
            merge.changes.append(f"{_quoted(merge.into)} represents group “{group.label}”")
        else:
            representative_id = None
            merge.changes.append(f"Group “{group.label}” loses its representative")
        _write_later(
            merge,
            update(GroupNode)
            .where(GroupNode.id == group.id)
            .values(representative_id=representative_id),
        )


def _plan_box_faces(session: Session, merge: Merge) -> None:
    """Sub-investigations whose closed box shows A's structure."""
    shows_source = SubInvestigation.face_id == merge.source.id
    boxes = list(session.scalars(select(SubInvestigation).where(shows_source)))
    if not boxes:
        return
    for box in boxes:
        merge.changes.append(f"Sub-investigation “{box.label}” shows {_quoted(merge.into)}")
    _write_later(merge, update(SubInvestigation).where(shows_source).values(face_id=merge.into.id))


def _plan_pinned_notes(session: Session, merge: Merge) -> None:
    """Notes pinned to A's card (D85)."""
    on_source = NodeNote.node_id == merge.source.id
    notes = list(session.scalars(select(NodeNote.id).where(on_source)))
    if not notes:
        return
    merge.changes.append(f"{len(notes)} pinned note(s) move to {_quoted(merge.into)}")
    _write_later(merge, update(NodeNote).where(on_source).values(node_id=merge.into.id))


# The tables that keep one row of atom numbers per node (D80, D81): the column naming the
# alignment set or steric profile the row belongs to, and the columns holding the numbers.
_ATOM_LISTS = (
    (AlignmentSetAtoms, "set_id", ("atoms",)),
    (StericProfileAtoms, "profile_id", ("centre", "z_axis", "xz_plane", "excluded")),
)


def _plan_atom_lists(session: Session, merge: Merge) -> None:
    """A's atoms in alignment sets and steric profiles move to B in B's numbering. A set or
    profile has one list per node, so where B is in it already, B's stays and A's is dropped."""
    source_id, into_id = merge.source.id, merge.into.id
    assert merge.mapping is not None
    to_new_number = atom_maps.inverse(merge.mapping)
    moved = dropped = 0
    for model, owner, atom_columns in _ATOM_LISTS:
        lists_of_into = session.scalars(select(model).where(model.node_id == into_id))
        has_into = {getattr(row, owner) for row in lists_of_into}
        for row in session.scalars(select(model).where(model.node_id == source_id)):
            owner_id = getattr(row, owner)
            this_row = (model.node_id == source_id, getattr(model, owner) == owner_id)
            if owner_id in has_into:
                dropped += 1
                _write_later(merge, delete(model).where(*this_row))
                continue
            moved += 1
            atoms = {
                column: _renumbered(getattr(row, column), to_new_number) for column in atom_columns
            }
            _write_later(merge, update(model).where(*this_row).values(node_id=into_id, **atoms))
    if moved or dropped:
        merge.changes.append(
            f"{moved + dropped} alignment or steric atom list(s) of {_quoted(merge.source)} "
            + ("move to it, renumbered" if moved else "are dropped")
            + ("; where both are in one set, its own is kept" if dropped else "")
        )


def _outcomes_after(
    session: Session, merge: Merge, selectivity: Selectivity
) -> tuple[list[SelectivityOutcome], list[SelectivityOutcome]]:
    """The outcomes B is in once merged, A's own places aside: by its name, and through the
    group it is in then."""
    named, through_group = [], []
    for outcome in selectivity.outcomes:
        if any(member.node_id == merge.into.id for member in outcome.members):
            named.append(outcome)
        groups = [session.get(GroupNode, m.group_id) for m in outcome.members if m.group_id]
        if any(_in_group_after(merge, group) for group in groups):
            through_group.append(outcome)
    return named, through_group


def _plan_outcomes(session: Session, merge: Merge, selectivity: Selectivity) -> None:
    """A's places in one selectivity's outcomes (D83) become B's. B keeps one place: a transition
    state in two outcomes makes the selectivity refused, so where B is in another outcome
    already it stays there, A's place goes, and the preview warns."""
    into, source = merge.into, merge.source
    named, through_group = _outcomes_after(session, merge, selectivity)
    own = {outcome.id: outcome for outcome in [*named, *through_group]}
    clash = None
    for outcome in selectivity.outcomes:
        for member in outcome.members:
            if member.node_id != source.id:
                continue
            this_member = SelectivityMember.id == member.id
            if own and outcome.id not in own:
                clash = outcome
            if clash is outcome or outcome in named:
                _write_later(merge, delete(SelectivityMember).where(this_member))
            else:
                _write_later(
                    merge, update(SelectivityMember).where(this_member).values(node_id=into.id)
                )
    if clash is not None:
        stays = next(iter(own.values()))
        merge.warnings.append(
            f"{_quoted(source)} is in outcome “{clash.name}” of selectivity "
            f"“{selectivity.name}” and {_quoted(into)} in “{stays.name}”: only "
            f"{_quoted(into)}'s place stays"
        )
    joins_group = into.group_id is None and source.group_id is not None
    if joins_group and named and any(outcome not in named for outcome in through_group):
        merge.warnings.append(
            f"{_quoted(into)} joins {_quoted(source)}'s group, which puts it in two outcomes of "
            f"selectivity “{selectivity.name}”: take it out of one of them afterwards"
        )


def _plan_selectivities(session: Session, merge: Merge) -> None:
    """Selectivities with A among an outcome's transition states, itself or with its group (D83),
    or as the reference their free species are balanced from (D103)."""
    source_id, into_id = merge.source.id, merge.into.id
    for selectivity in session.scalars(select(Selectivity).order_by(Selectivity.seq)):
        _plan_outcomes(session, merge, selectivity)
        members = [member for outcome in selectivity.outcomes for member in outcome.members]
        is_reference = selectivity.reference_id == source_id
        if is_reference or any(member.node_id == source_id for member in members):
            merge.changes.append(f"Selectivity “{selectivity.name}” names {_quoted(merge.into)}")
        if is_reference:
            this_one = Selectivity.id == selectivity.id
            _write_later(merge, update(Selectivity).where(this_one).values(reference_id=into_id))


def _plan_saved_profiles(session: Session, merge: Merge) -> None:
    """Saved energy profiles with A on a pathway or as their reference."""
    source_id, into_id = merge.source.id, merge.into.id
    for profile in session.scalars(select(EnergyProfile)):
        is_reference = profile.reference_id == source_id
        names_source = is_reference
        paths = []
        for path in profile.paths or []:
            if isinstance(path, dict) and source_id in (path.get("ids") or []):
                names_source = True
                path = {**path, "ids": _renamed(path["ids"], source_id, into_id)}
            paths.append(path)
        if not names_source:
            continue
        merge.changes.append(f"Saved profile “{profile.name}” names {_quoted(merge.into)}")
        reference_id = into_id if is_reference else profile.reference_id
        _write_later(
            merge,
            update(EnergyProfile)
            .where(EnergyProfile.id == profile.id)
            .values(paths=paths, reference_id=reference_id),
        )


def _plan_turnovers(session: Session, merge: Merge) -> None:
    """Turnovers with A on their pathway."""
    source_id, into_id = merge.source.id, merge.into.id
    for turnover in session.scalars(select(Turnover)):
        if source_id not in (turnover.path or []):
            continue
        merge.changes.append(f"Turnover “{turnover.name}” names {_quoted(merge.into)}")
        path = _renamed(turnover.path, source_id, into_id)
        _write_later(merge, update(Turnover).where(Turnover.id == turnover.id).values(path=path))


def _names_in_equilibrium(equilibrium: ConformerEquilibrium) -> set[Any]:
    """The ids of the nodes and groups a conformer equilibrium names."""
    members = [member for member in equilibrium.members or [] if isinstance(member, dict)]
    return (
        {member.get("id") for member in members}
        | {equilibrium.start_id}
        | set(equilibrium.next_ids or [])
    )


def _members_with_one(members: list[Any], source_id: str, into_id: str) -> list[Any]:
    """An equilibrium's members with A named as B. Where both are listed B's entry stays, with
    its own count of equivalent structures, and A's goes."""
    named = {member.get("id") for member in members if isinstance(member, dict)}
    if into_id in named:
        return [m for m in members if not (isinstance(m, dict) and m.get("id") == source_id)]
    return [
        {**m, "id": into_id} if isinstance(m, dict) and m.get("id") == source_id else m
        for m in members
    ]


def _plan_equilibria(session: Session, merge: Merge) -> None:
    """Conformer equilibria with A as a member, as the start or as a transition state of the
    next step."""
    source_id, into_id = merge.source.id, merge.into.id
    for equilibrium in session.scalars(select(ConformerEquilibrium)):
        if source_id not in _names_in_equilibrium(equilibrium):
            continue
        merge.changes.append(
            f"Conformer equilibrium “{equilibrium.name}” names {_quoted(merge.into)}"
        )
        starts_at_source = equilibrium.start_id == source_id
        _write_later(
            merge,
            update(ConformerEquilibrium)
            .where(ConformerEquilibrium.id == equilibrium.id)
            .values(
                members=_members_with_one(equilibrium.members or [], source_id, into_id),
                start_id=into_id if starts_at_source else equilibrium.start_id,
                next_ids=_renamed(equilibrium.next_ids or [], source_id, into_id, adjacent=False),
            ),
        )


def _plan_energy_reference(session: Session, merge: Merge) -> None:
    """The node the cards' relative energies are measured from, kept with the view (D105)."""
    info = session.scalars(select(InvestigationInfo)).first()
    if info is None or (info.view_state or {}).get("reference_id") != merge.source.id:
        return
    merge.changes.append(f"The energy reference is {_quoted(merge.into)}")
    view_state = {**info.view_state, "reference_id": merge.into.id}
    _write_later(
        merge,
        update(InvestigationInfo)
        .where(InvestigationInfo.id == info.id)
        .values(view_state=view_state),
    )


# ---------- the write ----------


def _json_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    return value


def _row(table: Table, row: Any) -> dict[str, Any]:
    return {c: _json_safe(v) for c, v in row._mapping.items()}


# The rows a merge may change, by table: a condition on the two nodes (and the edges touching
# them) read before and after. Normal modes are left out: they are only reordered, and the
# entry keeps the map instead (`modes`).
def _watched(a: str, b: str, edges: list[str], calcs: list[str]) -> dict[str, Any]:
    t = Base.metadata.tables
    return {
        "nodes": or_(
            t["nodes"].c.id.in_([a, b]),
            t["nodes"].c.derived_from_id.in_([a, b]),
            t["nodes"].c.path_edge_id.in_(edges),
        ),
        "calculations": t["calculations"].c.node_id.in_([a, b]),
        "calculation_results": t["calculation_results"].c.calculation_id.in_(calcs),
        "transitions": t["transitions"].c.id.in_(edges),
        "transition_species": or_(
            t["transition_species"].c.transition_id.in_(edges),
            t["transition_species"].c.species_id.in_([a, b]),
        ),
        "branches": t["branches"].c.split_node_id.in_([a, b]),
        "group_nodes": t["group_nodes"].c.representative_id.in_([a, b]),
        "sub_investigations": t["sub_investigations"].c.face_id.in_([a, b]),
        "node_notes": t["node_notes"].c.node_id.in_([a, b]),
        "alignment_set_atoms": t["alignment_set_atoms"].c.node_id.in_([a, b]),
        "steric_profile_atoms": t["steric_profile_atoms"].c.node_id.in_([a, b]),
        "selectivity_members": t["selectivity_members"].c.node_id.in_([a, b]),
        "selectivities": None,
        "energy_profiles": None,
        "turnovers": None,
        "conformer_equilibria": None,
        "investigation_info": None,
    }


def _key(table: Table, row: dict[str, Any]) -> tuple:
    return tuple(row[c.name] for c in table.primary_key.columns)


Watched = dict[str, dict[tuple, dict[str, Any]]]  # table -> primary key -> row


def _read(session: Session, watched: dict[str, Any], seen: Watched | None = None) -> Watched:
    """The watched rows as they are now, with those `seen` before the merge that no longer name
    either node: a link the merge emptied (a group's representative) is a change of its row,
    not the row's removal (D321)."""
    found: Watched = {}
    for name, where in watched.items():
        table = Base.metadata.tables[name]
        query = select(table) if where is None else select(table).where(where)
        rows = [_row(table, r) for r in session.execute(query)]
        found[name] = {_key(table, r): r for r in rows}
        for key in (seen or {}).get(name, {}):
            if key not in found[name]:
                same = [c == v for c, v in zip(table.primary_key.columns, key, strict=True)]
                row = session.execute(select(table).where(*same)).first()
                if row is not None:
                    found[name][key] = _row(table, row)
    return found


def apply(session: Session, merge: Merge) -> HistoryEntry:
    """Write the merge planned. Refused while it is refused, or warned and not `anyway`."""
    if merge.refusals:
        raise MergeError(merge.refusals[0])
    if merge.warnings and not merge.options.anyway:
        raise MergeError("Check the warnings first: " + "; ".join(merge.warnings))
    into, source = merge.into, merge.source
    a, b = source.id, into.id
    session.flush()
    edges = list(
        session.scalars(
            select(Transition.id).where(
                or_(
                    Transition.source_node_id.in_([a, b]),
                    Transition.target_node_id.in_([a, b]),
                )
            )
        )
    )
    calc_ids = [c.id for c in merge.calculations] + [c.id for c in into.calculations]
    watched = _watched(a, b, edges, calc_ids)
    before = _read(session, watched)

    summary = merge.as_dict()
    at = utcnow()
    entry = history.record(
        session,
        "node",
        b,
        ACTION,
        old=None,
        new={
            "from_id": a,
            "from_label": source.label,
            "into_label": into.label,
            "summary": {
                k: summary[k]
                for k in ("levels", "card", "edges_moved", "edges_dropped", "changes", "warnings")
            },
        },
    )
    session.flush()
    origin = {"node_id": a, "label": source.label, "at": at.isoformat(), "entry_id": entry.id}

    # D255 links first, then the set-aside marks, while every calculation is where it was.
    for calculation_id, found in merge.links.items():
        session.execute(
            update(Calculation)
            .where(Calculation.id == calculation_id)
            .values(geometry_source_id=found)
        )
    for calculation in into.calculations:
        added = merge.set_aside.get(calculation.id)
        if added:
            session.execute(
                update(Calculation)
                .where(Calculation.id == calculation.id)
                .values(set_aside=list(dict.fromkeys([*(calculation.set_aside or []), *added])))
            )
    modes: dict[str, list[int]] = {}
    for calculation in merge.calculations:
        mapping = merge.maps.get(calculation.id)
        values: dict[str, Any] = {
            "node_id": b,
            "merged_from": origin,
            "set_aside": list(
                dict.fromkeys(
                    [*(calculation.set_aside or []), *merge.set_aside.get(calculation.id, [])]
                )
            ),
        }
        if not atom_maps.is_identity(mapping):
            assert mapping is not None
            values["geometry"] = atom_maps.reordered(calculation.geometry, mapping)
            values["start_geometry"] = atom_maps.reordered(calculation.start_geometry, mapping)
            values["atom_map"] = atom_maps.compose(calculation.atom_map, mapping)
            values["constraints"] = [
                atom_maps.constraint_text(c, mapping) for c in calculation.constraints or []
            ]
            result = calculation.result
            if result is not None and result.mode_check:
                session.execute(
                    update(CalculationResult)
                    .where(CalculationResult.calculation_id == calculation.id)
                    .values(mode_check=atom_maps.mode_check(result.mode_check, mapping))
                )
            stored = session.get(NormalModes, calculation.id)
            if stored is not None:
                data = atom_maps.modes(unpack_modes(stored.data), mapping)
                session.execute(
                    update(NormalModes)
                    .where(NormalModes.calculation_id == calculation.id)
                    .values(data=pack_modes(data))
                )
                modes[calculation.id] = mapping
        session.execute(update(Calculation).where(Calculation.id == calculation.id).values(values))
    for op in merge.ops:
        op(session)
    session.execute(delete(Node).where(Node.id == a))
    session.flush()
    session.expire_all()

    after = _read(session, watched, before)
    rows = []
    for name in watched:
        for key in dict.fromkeys([*before[name], *after[name]]):
            old, new = before[name].get(key), after[name].get(key)
            if old != new:
                rows.append({"table": name, "key": list(key), "before": old, "after": new})
    entry = session.get(HistoryEntry, entry.id)
    assert entry is not None
    entry.old_value = {"rows": rows, "modes": modes}
    session.flush()
    return entry


def merge_nodes(
    session: Session,
    source_id: str,
    into_id: str,
    options: Options | None = None,
    folder: Path | None = None,
) -> tuple[Merge, HistoryEntry]:
    found = plan(session, source_id, into_id, options, folder)
    return found, apply(session, found)
