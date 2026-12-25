"""Holes in a mechanism Claude builds from a folder, and the bound on filling them (D265,
FR-PANEL-10, FR-MCP-24).

`find` lists the holes of D265a in the open investigation (a playground in practice), each with
its kind, the nodes involved, the bond changes (A181's rule with metal–hydrogen contacts weak,
A184, through `structure_compare`) and a suggested fill with the tools there are (D265b). It
changes nothing. A195: the holes are ordered by usefulness across kinds (`Hole.order`: an edge
alone closes it, a certain fill, one TS guess, evidence first, a choice), each kind keeps its
first places in a listing (`_listed`), and weak ones (a mode-follow end that returned to its
TS, a TS with no imaginary mode) are listed apart, never counted. The kinds:

- `ts_end`: a transition state with no edge on a side. What lies there comes from the cheapest
  evidence at hand: a finished mode-follow job of the TS (`follow_mode.ends`), else its IRC's
  ends matched against the minima (A184's `end_match`), else only the bonds its imaginary mode
  moves; the hole says which.
- `missing_mirror_image` (D267): a TS side's minimum is the mirror image of a node there is: a
  mode-follow end or the IRC's end matches that node only reflected, else `find_ts_partners`
  finds it on the side only reflected. A mirror image is another molecule, so the minimum is
  missing; it is made exactly by the builder's `mirror` step on that node, then refined.
- `missing_ts`: two minima joined by an edge, or next to each other in the steps' order with
  nothing joining them, one elementary step apart (one to three bonds formed or broken, A184),
  with the same atoms or balanced by the edge's free species, and no TS between them; or two that
  nothing joins, each the other's nearest conformer (D334, `open_steps`). An edge that only binds
  a species or a ligand arm to a metal, or skips over steps there are, lacks nothing (D335).
- `unbalanced`: an edge whose two sides, with its free species, differ in atoms (D69).
- `missing_intermediate`: two minima linked in the same way but more than one step apart.
- `cycle`: the chain of steps starts from a metal complex and its last minimum is not the same
  molecule as its first, so the catalyst is not given back.

D347: a paper's nodes (`paper_nodes.of_papers`) are never offered as what the user's structures
link to, and the steps' order is followed per mechanism (`_canvas_sets`), so a paper's
sub-investigation or a side path in a box is no part of the user's chain. A249: an IRC's end is
compared with every member of a group, by its optimized structure alone when the files hold one.

No branch is invented (D265d).
Each hole has a stable id (its kind and the records in it), which `propose_mechanism` takes
when Claude fills it (`hole` on an edge, `filled` for its nodes): `mark_filled` marks a filled
node planned, "MACE guess" (label and tag), and refuses one holding results above the MACE
level (D265c, D246's method ranks); `check_bound` refuses an 11th hole filled since Work on its
own was turned on (or in the playground when it is off), D265d.
"""

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import combinations
from pathlib import Path, PurePath
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from chembook3d import local_jobs, xyz
from chembook3d.autonomy import AGENT
from chembook3d.models import (
    CalculationType,
    GroupNode,
    HistoryEntry,
    Node,
    NodeKind,
    ReactionStep,
    Role,
    Status,
    Transition,
)
from chembook3d.pathtools import METALS
from chembook3d.services import (
    atom_matching,
    follow_mode,
    levels,
    paper_nodes,
    thermo_settings,
    ts_partners,
)
from chembook3d.services import nodes as node_service
from chembook3d.services import structure_compare as compare
from chembook3d.services import transitions as transition_service
from chembook3d.services.records import RecordError

MAX_FILLED = 10  # D265d: holes filled in one run; the rest are flagged
MAX_LISTED = 25  # holes listed in one answer, most useful first
MAX_PAIRS = 40  # pairs of minima compared in one call
MIN_PER_KIND = 3  # A195: places each kind keeps in a listing, so one kind cannot flood it
MAX_WEAK = 10  # A195: weak holes (a failed follow) listed apart, at most this many
# A195: how useful a hole is, across kinds, smaller first: an edge alone closes it; a fill
# the evidence makes certain (an end that left the TS and matches nothing, a mirror image);
# one TS guess between minima an edge joins (or a species that balances an edge); evidence
# first (a TS never followed, minima only the steps' order links); a choice the files do
# not make (an intermediate, a cycle).
EDGE_ONLY, CERTAIN, ONE_STEP, EVIDENCE_FIRST, CHOICE = range(5)
MACE_GUESS = "MACE guess"  # D265c: the filled node's label suffix and tag (A185)
FILLED = "Filled by Claude"  # D265c, A184: the evidence of an edge that fills a hole
KINDS = (
    "ts_end",
    "missing_mirror_image",
    "missing_ts",
    "unbalanced",
    "missing_intermediate",
    "cycle",
)
_HOLE_ID = re.compile(r"\b((?:" + "|".join(KINDS) + r")-[0-9a-f]{8})\b")
_FILLED_EDGE = re.compile(r"^\s*filled by claude", re.IGNORECASE)


def hole_id(kind: str, *parts: str) -> str:
    digest = hashlib.sha1("|".join((kind, *parts)).encode()).hexdigest()[:8]
    return f"{kind}-{digest}"


def check_hole_id(value: Any) -> str:
    text = str(value or "").strip()
    if not _HOLE_ID.fullmatch(text):
        raise RecordError(f"“{text}” is not a hole id from find_gaps (e.g. “missing_ts-1a2b3c4d”)")
    return text


# ---------- the records, as the mechanism's units ----------


@dataclass
class _Unit:
    """A node, or a group standing for its members (EN-7), as an end of edges."""

    id: str
    label: str
    node: Node | None  # the node whose structure stands for it
    ts: bool
    step_id: str | None
    branch_id: str | None
    seq: int
    members: list[Node] = field(default_factory=list)  # a group's nodes; none for a node
    canvas_id: str | None = None
    paper: bool = False  # D347: a paper's, with nothing computed on it

    @property
    def nodes(self) -> list[Node]:
        """The nodes it stands for: a group's members, or the node itself."""
        return self.members or ([self.node] if self.node is not None else [])

    def ref(self) -> dict[str, Any]:
        found = {"id": self.id, "label": self.label, "role": "TS" if self.ts else "minimum"}
        if self.node is not None and self.node.id != self.id:
            # A237: the member a job on the group's structure takes; edges go to the group.
            found["member_id"] = self.node.id
            found["member"] = self.node.label or "Untitled node"
        return found

    def with_member(self, member: Node) -> "_Unit":
        """The group with another of its nodes standing for it (A237)."""
        return replace(self, node=member)


@dataclass
class _Mechanism:
    units: dict[str, _Unit]
    of_node: dict[str, str]  # node id → its unit's id
    edges: list[Transition]
    paper: set[str] = field(default_factory=set)  # D347: the ids of the papers' nodes
    incoming: dict[str, list[Transition]] = field(default_factory=lambda: defaultdict(list))
    outgoing: dict[str, list[Transition]] = field(default_factory=lambda: defaultdict(list))

    def unit(self, record_id: str) -> _Unit | None:
        return self.units.get(self.of_node.get(record_id, record_id))

    def own(self) -> list[_Unit]:
        """The user's units: every one but a paper's (D347)."""
        return [unit for unit in self.units.values() if not unit.paper]

    def neighbours(self, unit_id: str) -> set[str]:
        out = {self.of_node.get(t.source_id, t.source_id) for t in self.incoming[unit_id]}
        return out | {self.of_node.get(t.target_id, t.target_id) for t in self.outgoing[unit_id]}

    def leads_to(self, start: str, end: str) -> bool:
        """Whether edges lead from `start` to `end` over at least one record between them."""
        first = {self.of_node.get(t.target_id, t.target_id) for t in self.outgoing[start]}
        seen = {start} | (first - {end})
        todo = list(first - {end, start})
        while todo:
            for edge in self.outgoing[todo.pop()]:
                other = self.of_node.get(edge.target_id, edge.target_id)
                if other == end:
                    return True
                if other not in seen:
                    seen.add(other)
                    todo.append(other)
        return False

    def component(self, unit_id: str) -> set[str]:
        seen, todo = {unit_id}, [unit_id]
        while todo:
            for other in self.neighbours(todo.pop()) - seen:
                seen.add(other)
                todo.append(other)
        return seen


def _representative(group: GroupNode, members: list[Node]) -> Node | None:
    """The group's representative when it is one of `members`: a paper's node stands for no
    group that holds nodes of the user's (D347, A250)."""
    return next((m for m in members if m.id == group.representative_id), None)


def _group_node(group: GroupNode, members: list[Node]) -> Node | None:
    representative = _representative(group, members)
    if representative is not None and representative.geometry:
        return representative
    return next((m for m in members if m.geometry), None)


def _is_ts_group(group: GroupNode, members: list[Node]) -> bool:
    """A249: whether a group stands for a TS when steps are linked: its representative decides;
    without one it does when all its members are TSs. (Profiles and the canvas's arrows keep
    D111's rule, `transitions.is_ts`: without a representative there is no energy to show.)"""
    representative = _representative(group, members)
    if representative is not None:
        return transition_service.is_ts(representative)
    return bool(members) and all(m.role == Role.TRANSITION_STATE for m in members)


def _standing(members: list[Node], paper: set[str]) -> list[Node]:
    """The members that may stand for their group: the user's, or a paper's when it has no
    others (D347)."""
    return [member for member in members if member.id not in paper] or members


def is_ts_group(session: Session, group: GroupNode, members: list[Node]) -> bool:
    """`_is_ts_group` for a group on its own, by the members that may stand for it."""
    if len({m.role == Role.TRANSITION_STATE for m in members}) > 1:  # else all say the same
        members = _standing(members, paper_nodes.of_papers(session))
    return _is_ts_group(group, members)


def _group_step(group: GroupNode, members: list[Node]) -> str | None:
    """A group's reaction step; the one its members share when it has none itself (A249)."""
    if group.step_id is not None:
        return group.step_id
    steps = {member.step_id for member in members if member.step_id is not None}
    return steps.pop() if len(steps) == 1 else None


def _group_unit(group: GroupNode, members: list[Node], paper: set[str]) -> _Unit:
    """The group as a unit: a paper's when all its members are, else without the paper's."""
    standing = _standing(members, paper)
    found = _group_node(group, standing)
    return _Unit(
        group.id,
        group.label or "Untitled group",
        found,
        _is_ts_group(group, standing),
        _group_step(group, standing),
        found.branch_id if found is not None else None,
        group.seq,
        standing,
        group.canvas_id,
        bool(members) and all(member.id in paper for member in members),
    )


def _mechanism(session: Session) -> _Mechanism:
    units: dict[str, _Unit] = {}
    of_node: dict[str, str] = {}
    paper = paper_nodes.of_papers(session)
    members: dict[str, list[Node]] = defaultdict(list)
    for node in node_service.list_nodes(session, with_calculations=True):
        if node.kind == NodeKind.SPECIES:
            continue
        if node.group_id:
            members[node.group_id].append(node)
            of_node[node.id] = node.group_id
            continue
        units[node.id] = _Unit(
            node.id,
            node.label or "Untitled node",
            node,
            node.role == Role.TRANSITION_STATE,
            node.step_id,
            node.branch_id,
            node.seq,
            canvas_id=node.canvas_id,
            paper=node.id in paper,
        )
    for group in session.scalars(select(GroupNode).order_by(GroupNode.seq)):
        units[group.id] = _group_unit(group, members[group.id], paper)
    mechanism = _Mechanism(units, of_node, transition_service.list_transitions(session), paper)
    for edge in mechanism.edges:
        source = of_node.get(edge.source_id, edge.source_id)
        target = of_node.get(edge.target_id, edge.target_id)
        mechanism.outgoing[source].append(edge)
        mechanism.incoming[target].append(edge)
    return mechanism


def _rows(unit: _Unit) -> compare.Rows | None:
    return _node_rows(unit.node)


def _structure(session: Session, folder: Path, unit: _Unit, tolerance: float):
    if unit.node is None or not unit.node.geometry:
        return None
    found = compare.resolve(session, folder, {"node_id": unit.node.id}, tolerance)
    found.label = unit.label
    return found


def _node_rows(node: Node | None) -> compare.Rows | None:
    if node is None or not node.geometry:
        return None
    return [[r[0], float(r[1]), float(r[2]), float(r[3])] for r in node.geometry]


def _bond_names(pairs: list[dict[str, Any]]) -> list[str]:
    return [p["bond"] for p in pairs]


# ---------- holes ----------


@dataclass
class Hole:
    kind: str
    id: str
    nodes: list[dict[str, Any]]
    what: str  # the hole, in a sentence
    fill: str  # the suggested fill (D265b)
    bonds: dict[str, Any] | None = None
    difference: str | None = None
    evidence: str | None = None  # what the hole rests on
    weight: float = 0.0  # within its tier: smaller first
    tier: int = ONE_STEP  # A195: how useful, across kinds (EDGE_ONLY … CHOICE), smaller first
    weak: str | None = None  # A195: why it is no real hole (a failed follow): listed apart
    rows: compare.Rows | None = field(default=None, repr=False)  # A195: the end's structure
    state: tuple[int | None, int | None] = (None, None)  # its charge and multiplicity (A249)
    linked: bool = False  # A195: an end of a TS joined on its other side

    def order(self) -> tuple[int, float, int]:
        return (self.tier, self.weight, KINDS.index(self.kind))

    def out(self) -> dict[str, Any]:
        found: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "nodes": self.nodes,
            "what": self.what,
            "fill": self.fill,
        }
        for name in ("bonds", "difference", "evidence", "weak"):
            if getattr(self, name):
                found[name] = getattr(self, name)
        return found


TS_GUESS_FILL = (
    "start_local_ts_guess between them (mace-omol; correct=true only when the person asked for "
    "the PBE correction, D239), then propose_mechanism with the two edges through the new TS, "
    "low, hole set, and filled naming the TS node"
)
REFINE = "start_local_refine with method mace-omol"
# A240: an end the files optimized is a result of the program, not a guess of Claude's
IRC_NODE_FILL = (
    "make_irc_end_node for that end ({direction}): its optimization is in the files, so the node "
    "holds the program's own result. Do not refine it and do not name it in filled; propose the "
    "edge, high from the IRC, without hole (not a filled gap)."
)
IRC_GUESS_FILL = (
    "The files hold no optimization of that end: create_node with its structure "
    f"(compare_structures gives it), then {REFINE}, then propose_mechanism with the edge, low, "
    "hole set, and filled naming the new node."
)
MIRROR_FILL = (
    "build_structure from node “{label}” (node_id {node_id}) with the one step mirror, "
    "create_node with its build_id (planned), then " + REFINE + " on it, then "
    "propose_mechanism with the edge to the TS, low, hole set, and filled naming the new node."
)


def _mirror_hole(unit: "_Unit", image: dict[str, Any], where: str, evidence: str) -> Hole:
    """D267: the TS `unit` needs the mirror image of the node `image` (node_id, label, rmsd
    reflected) on the side `where` says."""
    rmsd = image.get("rmsd")
    return Hole(
        "missing_mirror_image",
        hole_id("missing_mirror_image", unit.id, image["node_id"]),
        [unit.ref(), {"id": image["node_id"], "label": image["label"]}],
        f"Missing mirror image of “{image['label']}”, needed by “{unit.label}”: {where} "
        f"matches “{image['label']}” only reflected"
        + (f" ({rmsd:.2f} Å)" if rmsd is not None else "")
        + ", and a mirror image is another molecule (D267).",
        MIRROR_FILL.format(label=image["label"], node_id=image["node_id"]),
        evidence=evidence,
        tier=CERTAIN,
    )


def _follow_job(folder: Path, node_ids: set[str]) -> tuple[str, str] | None:
    """The newest finished mode-follow of any of these TSs, and whose it is."""
    for job in local_jobs.list_jobs(folder):  # newest first
        ts_id = (job.get("follow_mode") or {}).get("ts_node_id")
        if job.get("kind") != local_jobs.FOLLOW_MODE or ts_id not in node_ids:
            continue
        if job.get("status") in ("converged", "not_converged"):
            return job["id"], ts_id
    return None


def _follow_rows(session: Session, folder: Path, job_id: str) -> dict[str, compare.Rows]:
    """A mode-follow job's two end structures, in the TS's numbering."""
    try:
        found = follow_mode._read(session, folder, job_id)
    except (RecordError, local_jobs.LocalJobError):
        return {}
    return {name: follow_mode._end_rows(found, name) for name in follow_mode.ENDS}


def _optimized_irc_ends(
    session: Session, folder: Path, node: Node, tolerance: float
) -> dict[str, compare.Structure]:
    """A240: the optimized end points of a TS's IRC, by direction: the minima the files hold."""
    out = {}
    for calc in node.irc_calculations:
        if calc.irc_part == "path" or calc.type != CalculationType.OPTIMIZATION:
            continue
        try:
            found = compare.resolve(session, folder, {"calculation_id": calc.id}, tolerance)
        except compare.StructureError:
            continue
        out[calc.irc_direction or ""] = found  # the last one, as make_irc_end_node takes
    return out


def _irc_ends(session: Session, folder: Path, node: Node, tolerance: float) -> dict[str, Any]:
    out = {}
    for calc in node.irc_calculations:
        if calc.irc_part != "path":
            continue
        for direction in ("forward", "reverse"):
            if direction in out:
                continue
            ref = {"calculation_id": calc.id, "irc_end": direction}
            try:
                out[direction] = compare.resolve(session, folder, ref, tolerance)
            except compare.StructureError:
                continue
    return out


@dataclass
class _IrcEnd:
    """One end of a TS's IRC and the minima it matches."""

    direction: str
    structure: compare.Structure  # its minimum when `optimized`, else the path's last point
    optimized: bool  # the files hold its optimization
    matches: list["_Match"]


@dataclass
class _Match:
    """A minimum an IRC end matches (A184); of a group, its member nearest to the end."""

    unit: _Unit
    rmsd: float

    @property
    def name(self) -> str:
        return _member_name(self.unit.ref())


def _member_name(ref: dict[str, Any]) -> str:
    """A matched node in words; one in a group with its group, which the edge goes to (A194)."""
    if "member" not in ref:
        return f"“{ref['label']}”"
    return f"“{ref['member']}” of the group “{ref['label']}”"


def _matching_units(end: compare.Structure, minima: list[_Unit]) -> list[_Match]:
    """A184: the minima the end is, nearest first: those with a member of its charge and
    multiplicity (where both are known), its bonds and an RMSD under 0.5 Å (A249)."""
    found = []
    for unit in minima:
        near = []
        for member in unit.nodes:
            rows = _node_rows(member)
            if rows is None or member.role == Role.TRANSITION_STATE:
                continue
            if not follow_mode._compatible(member, end.charge, end.multiplicity):
                continue
            same = compare.end_match(end.rows, rows)
            if same is not None:
                near.append(_Match(unit.with_member(member), same.rmsd))
        if near:
            found.append(min(near, key=lambda match: match.rmsd))
    return sorted(found, key=lambda match: match.rmsd)


def _partner_mirrors(
    session: Session,
    folder: Path,
    mechanism: _Mechanism,
    unit: _Unit,
    ts: compare.Structure,
    tolerance: float,
    made: dict[Any, Any],
) -> list[Hole]:
    """D267: the sides of a TS with neither a mode-follow nor an IRC that `find_ts_partners`
    finds a minimum on only reflected (`mirror_of`), unless an edge already joins the TS to a
    candidate of that side. `made` keeps the candidates per geometry level, and the IRC end
    nodes (A192), for every TS of the call."""
    from chembook3d.services import irc_ends  # it imports the import code

    node = unit.node
    assert node is not None
    if "ends" not in made:
        made["ends"] = irc_ends.end_nodes(session, folder, tolerance)
    level = ts_partners.ts_level(session, {"node_id": node.id})
    key = ("level", level.id if level is not None else None)
    if key not in made:
        made[key] = ts_partners.from_investigation(session, folder, tolerance, None, level)
    candidates, species, _ = made[key]
    others = {n for n, ts_id in made["ends"].items() if ts_id != node.id} | {node.id}
    candidates = [c for c in candidates if c.entry.get("node_id") not in others]
    species = [c for c in species if c.entry.get("node_id") != node.id]
    found = ts_partners.find(ts, candidates, species, tolerance, level=level)
    if (found.get("check") or {}).get("verdict") == "links":
        return []
    near = mechanism.neighbours(unit.id)
    holes = []
    for side in found["sides"]:
        image = side.get("mirror_of")
        if not image or not image.get("node_id"):
            continue
        linked = {
            mechanism.of_node.get(c.get("node_id"), c.get("node_id")) for c in side["candidates"]
        }
        if linked & near:
            continue
        holes.append(
            _mirror_hole(
                unit,
                image,
                f"its mode's {side['side']} side (find_ts_partners)",
                found["summary"],
            )
        )
    return holes


@dataclass
class _OpenTs:
    """A TS that no edge joins on one side or on both."""

    unit: _Unit
    sides: list[str]  # the open ones: "reactant", "product"
    joined: set[str]  # the units its edges join it to

    @property
    def node(self) -> Node | None:
        return self.unit.node

    @property
    def side_text(self) -> str:
        return " and ".join(self.sides)

    @property
    def linked(self) -> bool:
        """Whether an edge joins it on its other side."""
        return len(self.sides) == 1

    @property
    def is_guess(self) -> bool:
        """A TS Claude made to fill a gap: it was built between two minima that are known."""
        if self.node is None:
            return False
        named_so = (self.node.label or "").startswith("TS guess")
        return named_so or MACE_GUESS in (self.node.tags or [])


def _ts_end_holes(
    session: Session, folder: Path, mechanism: _Mechanism, tolerance: float
) -> list[Hole]:
    """The open sides of the mechanism's TSs, with what is known to lie there."""
    finder = _TsEndFinder(session, folder, mechanism, tolerance)
    holes = []
    for unit in mechanism.own():
        ts = _open_ts(mechanism, unit) if unit.ts else None
        if ts is not None:
            ts.unit = _best_known_member(folder, unit)
            holes += finder.holes(ts)
    _shared_ends(holes)
    return holes


def _best_known_member(folder: Path, unit: _Unit) -> _Unit:
    """A237: a group of TSs by the member of which most is known: the last one followed along
    its mode, else one with an IRC, else the one that stands for the group."""
    if not unit.members:
        return unit
    of_id = {member.id: member for member in unit.members}
    followed = _follow_job(folder, set(of_id))
    if followed is not None:
        return unit.with_member(of_id[followed[1]])
    for member in unit.members:
        if any(calc.irc_part == "path" for calc in member.irc_calculations):
            return unit.with_member(member)
    return unit


def _open_ts(mechanism: _Mechanism, unit: _Unit) -> _OpenTs | None:
    """The TS with its open sides; None when edges join it on both."""
    sides = []
    if not mechanism.incoming[unit.id]:
        sides.append("reactant")
    if not mechanism.outgoing[unit.id]:
        sides.append("product")
    if not sides:
        return None
    return _OpenTs(unit, sides, mechanism.neighbours(unit.id))


class _TsEndFinder:
    """Finds the holes at the open sides of one TS after another, from the cheapest evidence
    there is: a finished mode-follow, else an IRC, else only the TS's imaginary mode."""

    def __init__(self, session: Session, folder: Path, mechanism: _Mechanism, tolerance: float):
        self.session = session
        self.folder = folder
        self.mechanism = mechanism
        self.tolerance = tolerance
        self.minima = [unit for unit in mechanism.own() if not unit.ts]
        # D267: the candidates `_partner_mirrors` makes, kept for every TS of the call.
        self.made: dict[Any, Any] = {}

    def holes(self, ts: _OpenTs) -> list[Hole]:
        if ts.is_guess:
            return [_guess_hole(ts)]
        # None: there is no such evidence. An empty list: there is, and it shows no hole.
        holes = self._from_mode_follow(ts)
        if holes is None:
            holes = self._from_irc(ts)
        if holes is None:
            holes = self._from_mode(ts)
        return holes

    # ---------- a finished mode-follow ----------

    def _from_mode_follow(self, ts: _OpenTs) -> list[Hole] | None:
        """A hole for each end of the TS's latest mode-follow that no edge joins it to; None
        without a finished one that can be read."""
        found = _follow_job(self.folder, {ts.node.id}) if ts.node is not None else None
        if found is None:
            return None
        job_id, _ = found
        try:
            follow = follow_mode.ends(self.session, self.folder, job_id)
        except (RecordError, compare.StructureError):
            return None
        rows = _follow_rows(self.session, self.folder, job_id)
        holes = []
        for name in follow["ends"]:
            hole = self._mode_follow_hole(ts, job_id, name, follow, rows.get(name))
            if hole is not None:
                holes.append(hole)
        return holes

    def _mode_follow_hole(
        self,
        ts: _OpenTs,
        job_id: str,
        name: str,
        follow: dict[str, Any],
        rows: compare.Rows | None,
    ) -> Hole | None:
        """The hole at the end `name` of a mode-follow (`follow`: what `follow_mode.ends` gives,
        `rows`: the end's structure); None when an edge already joins it."""
        end = follow["ends"][name]
        shown = follow_mode.SHOWN[name]
        bonds = {"formed": _bond_names(end["formed"]), "broken": _bond_names(end["broken"])}
        if end["matches"]:
            matched = {match["node_id"] for match in end["matches"]}
            if {self.mechanism.of_node.get(i, i) for i in matched} & ts.joined:
                return None
            first = end["matches"][0]
            ref = self._matched_ref(first)
            if follow["outcome"] == "same_structure":
                return _same_ends_hole(
                    ts.unit, ref, name, f"mode-follow (job {job_id})", follow["verdict"]
                )
            confidence = follow["confidence"] or "low, as only this end matches"
            return Hole(
                "ts_end",
                hole_id("ts_end", ts.unit.id, name),
                [ts.unit.ref(), ref],
                f"The {shown} end of “{ts.unit.label}”'s mode-follow (job {job_id}) matches "
                f"{_member_name(ref)} ({first['rmsd']:.2f} Å), but no edge joins them.",
                f"No structure is needed: propose the edge{_to_the_group(ref)}, {confidence} "
                "(not a filled gap).",
                bonds=bonds,
                evidence=follow["verdict"],
                tier=EDGE_ONLY,
            )
        if end.get("mirror_of"):
            return _mirror_hole(
                ts.unit,
                end["mirror_of"],
                f"the {shown} end of its mode-follow (job {job_id})",
                follow["verdict"],
            )
        return _follow_end_hole(
            ts.unit, [ts.unit.ref()], job_id, name, end, follow, bonds, rows, ts.linked
        )

    def _matched_ref(self, match: dict[str, Any]) -> dict[str, Any]:
        """The record an edge to a matched node goes to: its group with the node beside it as
        the member (A194), else the node itself."""
        unit = self.mechanism.unit(match["node_id"])
        if unit is None or unit.id == match["node_id"]:
            return {"id": match["node_id"], "label": match["label"]}
        return {
            "id": unit.id,
            "label": unit.label,
            "member_id": match["node_id"],
            "member": match["label"],
        }

    # ---------- an IRC ----------

    def _from_irc(self, ts: _OpenTs) -> list[Hole] | None:
        """A hole for each end of the TS's IRC that no edge joins it to, and for the side an IRC
        of one direction says nothing of (A249); None without an IRC."""
        ends = self._read_irc(ts.node) if ts.node is not None else []
        if not ends:
            return None
        if len(ends) == 2 and all(end.matches for end in ends):
            first, second = (end.matches[0] for end in ends)
            if first.unit.id == second.unit.id:  # A249: as a mode-follow's ends (A240)
                evidence = f"Both ends of the IRC match {first.name}"
                holes = [
                    _same_ends_hole(ts.unit, first.unit.ref(), end.direction, "IRC", evidence)
                    for end in ends
                ]
                return holes[: len(ts.sides)]
        structure = _structure(self.session, self.folder, ts.unit, self.tolerance)
        found = [self._irc_hole(ts, structure, end) for end in ends]
        holes = [hole for hole in found if hole is not None]
        if len(ends) == 1 and len(holes) < len(ts.sides):
            holes.append(_other_direction_hole(ts, structure, ends[0].direction))
        return holes

    def _read_irc(self, node: Node) -> list[_IrcEnd]:
        """The ends of the TS's IRC. A249: where the files hold an end's optimization, that
        structure alone says which minimum it is: a path's last point can lie nearer to another
        conformer than to the minimum it leads to."""
        optimized = _optimized_irc_ends(self.session, self.folder, node, self.tolerance)
        ends = []
        for direction, last in _irc_ends(self.session, self.folder, node, self.tolerance).items():
            end = optimized.get(direction, last)
            matches = _matching_units(end, self.minima)
            ends.append(_IrcEnd(direction, end, direction in optimized, matches))
        return ends

    def _irc_hole(
        self, ts: _OpenTs, structure: compare.Structure | None, irc_end: _IrcEnd
    ) -> Hole | None:
        """The hole at one end of an IRC (`structure`: the TS's own); None when an edge already
        joins it."""
        direction, end = irc_end.direction, irc_end.structure
        if {match.unit.id for match in irc_end.matches} & ts.joined:
            return None
        bonds = _bonds_to_end(structure, end)
        if irc_end.matches:
            first = irc_end.matches[0]
            return Hole(
                "ts_end",
                hole_id("ts_end", ts.unit.id, direction),
                [ts.unit.ref(), first.unit.ref()],
                f"The IRC's {direction} end of “{ts.unit.label}” matches {first.name} "
                f"({first.rmsd:.2f} Å), but no edge joins them.",
                f"No structure is needed: propose the edge{_to_the_group(first.unit.ref())}, "
                "high from the IRC (not a filled gap).",
                bonds=bonds,
                tier=EDGE_ONLY,
            )
        image = replace(end, rows=atom_matching.mirrored(end.rows))
        reflected = _matching_units(image, self.minima)
        if reflected:
            node = reflected[0].unit.node
            return _mirror_hole(
                ts.unit,
                {
                    "node_id": node.id,
                    "label": node.label or "Untitled node",
                    "rmsd": reflected[0].rmsd,
                },
                f"the IRC's {direction} end",
                "IRC end compared with every minimum and their mirror images (A184, D267)",
            )
        return Hole(
            "ts_end",
            hole_id("ts_end", ts.unit.id, direction),
            [ts.unit.ref()],
            f"The IRC's {direction} end of “{ts.unit.label}” matches no minimum.",
            IRC_NODE_FILL.format(direction=direction) if irc_end.optimized else IRC_GUESS_FILL,
            bonds=bonds,
            evidence="IRC end compared with every minimum (A184: same bonds, RMSD under 0.5 Å)",
            weight=_end_weight(ts.linked),
            tier=CERTAIN,
            rows=end.rows,
            state=(end.charge, end.multiplicity),
            linked=ts.linked,
        )

    # ---------- only the TS itself ----------

    def _from_mode(self, ts: _OpenTs) -> list[Hole]:
        """The sides whose minimum is there only reflected (D267); unless those are all the
        open ones, also one hole for the TS, with the bonds its imaginary mode moves."""
        structure = _structure(self.session, self.folder, ts.unit, self.tolerance)
        mode = compare._active(structure) if structure is not None else None
        if structure is None or mode is None:
            return [_no_mode_hole(ts)]
        mirrors = _partner_mirrors(
            self.session,
            self.folder,
            self.mechanism,
            ts.unit,
            structure,
            self.tolerance,
            self.made,
        )
        if len(mirrors) >= len(ts.sides):
            return mirrors
        along_mode = [compare._bond(structure.rows, i, j) for i, j, _ in mode.active]
        return [*mirrors, _unfollowed_hole(ts, along_mode)]


def _to_the_group(ref: dict[str, Any]) -> str:
    return " to the group" if "member" in ref else ""


def _bonds_to_end(
    structure: compare.Structure | None, end: compare.Structure
) -> dict[str, list[str]] | None:
    """The bonds that change from the TS to an IRC's end; None when they cannot be compared."""
    if structure is None or not compare.same_atoms(structure.rows, end.rows):
        return None
    found = compare.compare(structure, end, count_weak=True)
    return {"formed": _bond_names(found["formed"]), "broken": _bond_names(found["broken"])}


def _guess_hole(ts: _OpenTs) -> Hole:
    return Hole(
        "ts_end",
        hole_id("ts_end", ts.unit.id, ts.side_text),
        [ts.unit.ref()],
        f"“{ts.unit.label}” is a TS guess with no edge on its {ts.side_text} side.",
        "propose_mechanism with its edges to the two minima it was made between "
        "(low, with the hole id of the gap it fills).",
        tier=EDGE_ONLY,
    )


def _unfollowed_hole(ts: _OpenTs, along_mode: list[str]) -> Hole:
    """A TS of which only the bonds along its imaginary mode are known."""
    return Hole(
        "ts_end",
        hole_id("ts_end", ts.unit.id, ts.side_text),
        [ts.unit.ref()],
        f"No edge joins “{ts.unit.label}” on its {ts.side_text} side. Only that is known: "
        "no IRC or finished mode-follow says what lies there.",
        "start_local_follow_mode on it (a group's member_id) first (cheapest evidence), "
        "then find_gaps again: "
        "an end that matches nothing becomes the filled minimum (make_node_from_end; "
        "a converged end carries its MACE optimization, an unconverged one needs "
        f"{REFINE}).",
        bonds={"along_mode": along_mode},
        tier=EVIDENCE_FIRST,
    )


def _other_direction_hole(ts: _OpenTs, structure: compare.Structure | None, direction: str) -> Hole:
    """A249: the side of a TS that its IRC, run in `direction` only, says nothing of."""
    missing = "reverse" if direction == "forward" else "forward"
    mode = compare._active(structure) if structure is not None else None
    hole = Hole(
        "ts_end",
        hole_id("ts_end", ts.unit.id, missing),
        [ts.unit.ref()],
        f"The IRC of “{ts.unit.label}” went {direction} only: no edge joins the TS on its "
        "other side, and nothing says what lies there.",
        "start_local_follow_mode on it (a group's member_id), then find_gaps again; an IRC in "
        f"the {missing} direction would say it with more certainty.",
        tier=EVIDENCE_FIRST,
    )
    if structure is None or mode is None:
        hole.fill = f"Flag it: only an IRC in the {missing} direction can say it."
        hole.weak = NO_MODE
    else:
        hole.bonds = {
            "along_mode": [compare._bond(structure.rows, i, j) for i, j, _ in mode.active]
        }
    return hole


NO_MODE = "no imaginary mode to follow"


def _no_mode_hole(ts: _OpenTs) -> Hole:
    """A TS without an imaginary mode: nothing says what it links, so its hole is weak."""
    return Hole(
        "ts_end",
        hole_id("ts_end", ts.unit.id, ts.side_text),
        [ts.unit.ref()],
        f"No edge joins “{ts.unit.label}” on its {ts.side_text} side. Only that is known: "
        "no IRC or finished mode-follow says what lies there, and it has no imaginary mode "
        "to follow.",
        "Flag it: without an imaginary mode there is nothing to follow.",
        tier=EVIDENCE_FIRST,
        weak=NO_MODE,
    )


def _follow_end_hole(
    unit: _Unit,
    involved: list[dict[str, Any]],
    job_id: str,
    name: str,
    end: dict[str, Any],
    ends: dict[str, Any],
    bonds: dict[str, list[str]],
    rows: compare.Rows | None,
    linked: bool,
) -> Hole:
    """A mode-follow end that matches no structure. A195: one that left the TS is a missing
    minimum, a certain fill: first when the TS is joined on its other side (the fill
    completes a step), then a converged end; one that returned to the TS is a failed follow,
    no evidence of a missing minimum: weak, listed apart."""
    shown = follow_mode.SHOWN[name]
    what = f"The {shown} end of “{unit.label}”'s mode-follow (job {job_id}) matches no structure"
    weak = None
    if end.get("returned_to_ts"):
        weak = "follow failed: the end returned to the TS"
        what += ": it returned to the TS (its distances along the mode are the TS's, A188)."
    else:
        what += (
            "; it left the TS"
            + ("" if end.get("converged") else f" (not converged after {end.get('cycles')} steps)")
            + (
                ", and the TS is joined on its other side, so its fill completes the step."
                if linked
                else "."
            )
        )
    if like := end.get("conformer_of"):  # A241
        what += (
            f" It is another conformer of “{like['label']}” ({like['rmsd']:.2f} Å), the other "
            "end's minimum: a missing conformer of that molecule."
        )
    return Hole(
        "ts_end",
        hole_id("ts_end", unit.id, name),
        involved,
        what,
        "Flag it: a failed follow says nothing about this side (find_ts_partners may still "
        "settle it); make no node from this end."
        if weak
        else f"make_node_from_end (job {job_id}, end {name}): a converged end already carries "
        f"its MACE optimization (D319), so refine only an unconverged end ({REFINE} on it) or "
        "when a higher level is wanted; then propose_mechanism with the edge, low, hole set, "
        "and filled naming the new node.",
        bonds=bonds,
        evidence=ends["verdict"],
        weight=_end_weight(linked) + (0 if end.get("converged") else 0.5),
        tier=CERTAIN,
        weak=weak,
        rows=rows,
        state=(unit.node.charge, unit.node.multiplicity) if unit.node is not None else (None, None),
        linked=linked,
    )


def _same_ends_hole(
    unit: _Unit, ref: dict[str, Any], name: str, source: str, evidence: str
) -> Hole:
    """A240, A249: both ends of a mode-follow or an IRC (`source`; `name`: the end) on one
    structure (`ref`) do not say what the TS links: weak."""
    kind = source.split(" ")[0]
    return Hole(
        "ts_end",
        hole_id("ts_end", unit.id, name),
        [unit.ref(), ref],
        f"The {follow_mode.SHOWN.get(name, name)} end of “{unit.label}”'s {source} "
        f"matches {_member_name(ref)}, and so does the other end.",
        "Flag it: the two ends do not tell the TS's sides apart (find_ts_partners may still "
        f"settle it); propose no edge from this {kind}.",
        evidence=evidence,
        tier=EDGE_ONLY,
        weak=f"both ends of the {kind} match the same structure",
    )


def _end_weight(linked: bool) -> float:
    """A195: a certain end ranks by what its fill does, two for each hole it closes and each
    step it completes (its TS joined on the other side), a completed step first on a tie."""
    return (0 if linked else 1) - 2 * (1 + int(linked))


def _shared_ends(holes: list[Hole]) -> None:
    """A195: ends of different TSs that match each other (A184's `end_match`) are one missing
    minimum: one node fills them all, so each says so, and ranks by all the holes it closes
    and steps it completes (`_end_weight`)."""
    open_ = [h for h in holes if h.rows is not None and not h.weak]
    same: dict[str, set[str]] = {h.id: {h.id} for h in open_}
    for a, b in combinations(open_, 2):
        if a.nodes[0]["id"] == b.nodes[0]["id"] or not compare.same_atoms(a.rows, b.rows):
            continue
        if any(
            None not in pair and pair[0] != pair[1] for pair in zip(a.state, b.state, strict=True)
        ):
            continue  # A249: another charge or multiplicity
        if compare.end_match(a.rows, b.rows) is None:
            continue
        joined = same[a.id] | same[b.id]
        for hole_id_ in joined:
            same[hole_id_] = joined
    by_id = {h.id: h for h in open_}
    for hole in open_:
        others = [by_id[i] for i in sorted(same[hole.id]) if i != hole.id]
        if not others:
            continue
        names = ", ".join(f"“{o.nodes[0]['label']}”" for o in others[:3])
        more = f" and {len(others) - 3} more" if len(others) > 3 else ""
        hole.what += (
            f" The same structure is the open end of {names}{more} (A184): one node fills "
            f"{len(others) + 1} holes; after it, find_gaps gives the others as edges."
        )
        hole.weight -= 2 * sum(1 + int(o.linked) for o in others)


def _composition(rows: compare.Rows | None) -> Counter[str] | None:
    return None if rows is None else Counter(r[0] for r in rows)


def _side_atoms(
    session: Session, mechanism: _Mechanism, edge: Transition
) -> tuple[Counter[str], Counter[str], list, list] | None:
    """The atoms before (source + species joining) and after (target + species leaving) an
    edge, with the species' rows; None when something has no coordinates."""
    source, target = mechanism.unit(edge.source_id), mechanism.unit(edge.target_id)
    if source is None or target is None:
        return None
    before, after = _composition(_rows(source)), _composition(_rows(target))
    if before is None or after is None:
        return None
    joins, leaves = [], []
    for entry in edge.species:
        rows = _node_rows(session.get(Node, entry.species_id))
        if rows is None:
            return None
        for _ in range(entry.count):
            (joins if entry.direction == "joins" else leaves).append(rows)
            (before if entry.direction == "joins" else after).update(r[0] for r in rows)
    return before, after, joins, leaves


def _difference(before: Counter[str], after: Counter[str]) -> str:
    parts = []
    if before - after:
        parts.append(f"{xyz.formula_of(before - after)} more before than after")
    if after - before:
        parts.append(f"{xyz.formula_of(after - before)} more after than before")
    return "; ".join(parts)


def _unbalanced_holes(session: Session, mechanism: _Mechanism) -> list[Hole]:
    holes = []
    for edge in mechanism.edges:
        found = _side_atoms(session, mechanism, edge)
        if found is None:
            continue
        before, after, _, _ = found
        if before == after:
            continue
        source, target = mechanism.unit(edge.source_id), mechanism.unit(edge.target_id)
        assert source is not None and target is not None
        missing = before - after or after - before
        direction = "leaves" if before - after else "joins"
        holes.append(
            Hole(
                "unbalanced",
                hole_id("unbalanced", edge.id),
                [source.ref(), target.ref()],
                f"The edge “{source.label}” → “{target.label}” does not balance: "
                f"{_difference(before, after)}.",
                f"A free species of {xyz.formula_of(missing)} that {direction} on the edge: "
                "the one there is if it fits, else built from SMILES (build_structure, then "
                f"create_node with kind species and {REFINE}); attach it with propose_mechanism "
                "(the edge's species), hole set, and filled naming a new species.",
                difference=_difference(before, after),
                weight=sum(missing.values()),
                tier=ONE_STEP,
            )
        )
    return holes


@dataclass
class _Pair:
    a: _Unit
    b: _Unit
    edge: Transition | None  # the edge joining them, or None when the steps' order links them
    why: str


def _step_pairs(session: Session, mechanism: _Mechanism) -> list[_Pair]:
    """Per chain (a branch, with what has none), each two steps next to each other whose
    records nothing joins: the last minimum of the first (one with no edge out, else the
    latest) and the first of the second (one with no edge in, else the earliest)."""
    pairs = []
    for chain in _chains(session, mechanism):
        for (first_step, a_units), (second_step, b_units) in zip(chain, chain[1:], strict=False):
            reach = set().union(*(mechanism.component(u.id) for u in a_units))
            if reach & {u.id for u in b_units}:
                continue
            a = _end_of(mechanism, a_units, last=True)
            b = _end_of(mechanism, b_units, last=False)
            if a is None or b is None:
                continue
            pairs.append(
                _Pair(
                    a,
                    b,
                    None,
                    f"steps “{first_step.name}” and “{second_step.name}” follow "
                    "each other with nothing joining them",
                )
            )
    return pairs


def _end_of(mechanism: _Mechanism, units: list[_Unit], last: bool) -> _Unit | None:
    minima = [u for u in units if not u.ts and u.node is not None and u.node.geometry]
    if not minima:
        return None
    free = [u for u in minima if not (mechanism.outgoing if last else mechanism.incoming)[u.id]]
    chosen = free or minima
    return max(chosen, key=lambda u: u.seq) if last else min(chosen, key=lambda u: u.seq)


def _canvas_sets(mechanism: _Mechanism) -> list[set[str | None]]:
    """D347: the canvases each of the user's mechanisms lies on. Two are one mechanism when an
    edge joins them, or when their minima share no step (a mechanism split over boxes); boxes
    with the same steps are ways beside each other, and stay apart."""
    steps: dict[str | None, set[str]] = defaultdict(set)
    for unit in mechanism.own():
        found = steps[unit.canvas_id]
        if unit.step_id is not None and not unit.ts:
            found.add(unit.step_id)
    set_of = {canvas: {canvas} for canvas in steps}

    def merge(a: str | None, b: str | None) -> None:
        if set_of[a] is not set_of[b]:
            joined = set_of[a] | set_of[b]
            set_of.update(dict.fromkeys(joined, joined))

    def steps_of(canvas: str | None) -> set[str]:
        return set().union(*(steps[c] for c in set_of[canvas]))

    for edge in mechanism.edges:
        ends = (mechanism.unit(edge.source_id), mechanism.unit(edge.target_id))
        if all(end is not None and not end.paper for end in ends):
            merge(*(end.canvas_id for end in ends))
    for a, b in combinations(steps, 2):
        if not steps_of(a) & steps_of(b):
            merge(a, b)
    return list({id(found): found for found in set_of.values()}.values())


def _chains(session: Session, mechanism: _Mechanism) -> list[list[tuple[ReactionStep, list]]]:
    """The steps in order with the user's units, per mechanism (`_canvas_sets`) and branch
    (units with no branch are in each)."""
    steps = list(session.scalars(select(ReactionStep).order_by(ReactionStep.position)))
    if not steps:
        return []
    chains = []
    for canvases in _canvas_sets(mechanism):
        units = [unit for unit in mechanism.own() if unit.canvas_id in canvases]
        for branch in sorted({u.branch_id for u in units if u.branch_id}) or [None]:
            inside = [u for u in units if branch is None or u.branch_id in (None, branch)]
            chain = _chain(steps, inside)
            if len(chain) >= 2:
                chains.append(chain)
    return chains


def _chain(steps: list[ReactionStep], units: list[_Unit]) -> list[tuple[ReactionStep, list]]:
    """The steps that hold a minimum of these units, each with its units in order."""
    chain = []
    for step in steps:
        inside = sorted((u for u in units if u.step_id == step.id), key=lambda u: u.seq)
        if any(not unit.ts for unit in inside):
            chain.append((step, inside))
    return chain


def _edge_pairs(mechanism: _Mechanism) -> list[_Pair]:
    pairs = []
    for edge in mechanism.edges:
        a, b = mechanism.unit(edge.source_id), mechanism.unit(edge.target_id)
        if a is None or b is None or a.ts or b.ts:
            continue
        between = mechanism.neighbours(a.id) & mechanism.neighbours(b.id)
        if any(mechanism.units[u].ts for u in between if u in mechanism.units):
            continue  # a TS joins them too (a TS guess made for this edge, D238)
        if mechanism.leads_to(a.id, b.id):
            continue  # D335: a shortcut over steps that are there one by one
        pairs.append(_Pair(a, b, edge, "an edge joins them with no TS"))
    return pairs


def _species_placed(
    a: compare.Structure, b: compare.Structure, joins: list, leaves: list
) -> tuple[list[int], bool] | None:
    """D335: the match of an edge's two sides through its one free species, found in the larger
    structure by its bonds, and whether the species only binds to the metal (or leaves it): a
    complete step, with no TS to look for. None when the edge has no single such species."""
    from chembook3d.services import direct_links  # it imports this module

    if len(joins) + len(leaves) != 1:
        return None
    free, bound = (a, b) if joins else (b, a)
    found = direct_links.placed(free.rows, (joins or leaves)[0], bound.rows)
    if found is None or joins:
        return found
    mapping, binds_only = found  # here from the sum b to a: the match runs from a
    return sorted(range(len(mapping)), key=mapping.__getitem__), binds_only


def _is_coordination(a: compare.Structure, found: dict[str, Any]) -> bool:
    """D335: whether an edge only binds a ligand arm or an olefin to the metal, or lets it go."""
    from chembook3d.services import open_steps  # it imports this module

    formed, broken = (
        [(i - 1, j - 1) for i, j in (row["atoms"] for row in found.get(name, []))]
        for name in ("formed", "broken")
    )
    return open_steps.is_coordination(a.rows, formed, broken)


OPEN_STEP_WHY = "nothing joins them, and each is the other's nearest conformer"


def _open_step_holes(
    session: Session, folder: Path, mechanism: _Mechanism, tolerance: float, notes: list[str]
) -> list[Hole]:
    """D334: the TSs missing between minima that nothing joins, found by their structures."""
    from chembook3d.services import direct_links, open_steps  # they import this module

    items, _ = direct_links._items(session, mechanism, tolerance)
    unlinked = []
    for unit in mechanism.own():
        ts = _open_ts(mechanism, unit) if unit.ts else None
        for member in unit.nodes if ts is not None else []:
            structure = _structure(session, folder, unit.with_member(member), tolerance)
            if structure is not None:
                unlinked.append((unit.id, structure))
    steps, note = open_steps.find(mechanism, items, unlinked)
    if note is not None:
        notes.append(note)
    return [_open_step_hole(mechanism, step) for step in steps]


def _open_step_hole(mechanism: _Mechanism, step: Any) -> Hole:
    """The hole of an `open_steps.OpenStep`."""
    a, b = step.a, step.b
    involved = [
        {"id": item.node.id, "label": item.label, "role": "minimum", **_group_of(item)}
        for item in (a, b)
    ]
    ids = sorted([a.unit, b.unit])
    hole = Hole(
        "missing_ts",
        hole_id("missing_ts", *ids),
        involved,
        f"“{a.label}” and “{b.label}”: {OPEN_STEP_WHY} ({step.rmsd:.2f} Å); {step.count} "
        "bond(s) change, one elementary step, with no TS between them (D334).",
        "propose_mechanism with a planned edge between them first (a grouped one as its "
        "group; low, hole set), then " + TS_GUESS_FILL + ". When the guess finds no TS between "
        "them, delete that edge and flag the pair.",
        bonds=step.bonds(),
        evidence="structures alone (D334): a suggestion the TS guess tests",
        weight=step.count + step.rmsd,
        tier=ONE_STEP if step.count == 1 else EVIDENCE_FIRST,
    )
    if step.ts_unit is not None:
        ts = mechanism.units[step.ts_unit]
        hole.nodes.append(ts.ref())
        if len(step.ts_lacks) == 1:  # A249: only the edge that is missing
            (open_end,) = step.ts_lacks
            state = "joined on its other side"
            edges = (
                f"the one edge missing, between “{ts.label}” and "
                f"“{open_end.group or open_end.label}”"
            )
        else:
            state = "not linked yet"
            edges = f"the two edges through “{ts.label}”"
        hole.what += f" “{ts.label}”, a TS {state}, links the two by the bond check (A184)."
        hole.fill = (
            f"No structure is needed: propose {edges}, medium from the bond check (not a filled "
            "gap)."
        )
        hole.tier = EDGE_ONLY
    return hole


def _group_of(item: Any) -> dict[str, str]:
    """A grouped minimum's group, which its edges go to (A194)."""
    return {"group_id": item.node.group_id, "group": item.group} if item.group else {}


def _nearest_members(pair: _Pair) -> _Pair:
    """A237: an edge between groups, each by the conformer nearest to one of the other's, one
    step apart: a TS guess between two others would turn a ligand on its way."""
    from chembook3d.services import open_steps  # it imports this module

    if not (pair.a.members or pair.b.members) or (pair.edge is not None and pair.edge.species):
        return pair
    ours, theirs = pair.a.nodes, pair.b.nodes
    step = open_steps.nearest(ours, theirs)
    if step is None:
        return pair
    a, b = step.a.node, step.b.node
    return replace(pair, a=pair.a.with_member(a), b=pair.b.with_member(b))


def _pair_holes(
    session: Session, folder: Path, mechanism: _Mechanism, tolerance: float, notes: list[str]
) -> list[Hole]:
    holes = []
    pairs = _edge_pairs(mechanism) + _step_pairs(session, mechanism)
    if len(pairs) > MAX_PAIRS:
        notes.append(f"{len(pairs)} pairs of linked minima; the first {MAX_PAIRS} were compared.")
        pairs = pairs[:MAX_PAIRS]
    for pair in map(_nearest_members, pairs):
        a = _structure(session, folder, pair.a, tolerance)
        b = _structure(session, folder, pair.b, tolerance)
        if a is None or b is None:
            continue
        joins = leaves = []
        if pair.edge is not None:
            found = _side_atoms(session, mechanism, pair.edge)
            if found is None:
                continue
            before, after, joins, leaves = found
            if before != after:
                continue  # `unbalanced` says so
        involved = [pair.a.ref(), pair.b.ref()]
        ids = sorted([pair.a.id, pair.b.id])
        placed = _species_placed(a, b, joins, leaves)
        if placed is not None and placed[1]:
            continue
        if joins or leaves:
            a = compare.summed([a, *(compare.Structure("species", r) for r in joins)])
            b = compare.summed([b, *(compare.Structure("species", r) for r in leaves)])
        if not compare.same_atoms(a.rows, b.rows):
            difference = _difference(Counter(r[0] for r in a.rows), Counter(r[0] for r in b.rows))
            holes.append(
                Hole(
                    "missing_intermediate",
                    hole_id("missing_intermediate", *ids),
                    involved,
                    f"“{pair.a.label}” and “{pair.b.label}”: {pair.why}, and they differ in "
                    f"atoms ({difference}).",
                    "The steps between them, with the free species that joins or leaves: look "
                    "for it in the folder first; build it from SMILES only when the reaction "
                    "class says which it is.",
                    difference=difference,
                    weight=99,
                    tier=CHOICE,
                )
            )
            continue
        mappings = (placed[0], None) if placed is not None else None
        found = compare.compare(a, b, tolerance=tolerance, mappings=mappings)
        formed = [r["bond"] for r in found.get("formed", [])]
        broken = [r["bond"] for r in found.get("broken", [])]
        count = len(formed) + len(broken)
        if count == 0:
            continue  # a conformer change or an association by weak contacts
        if pair.edge is not None and _is_coordination(a, found):
            continue
        bonds = {"formed": formed, "broken": broken}
        species = joins or leaves
        if compare.LINK_BONDS[0] <= count <= compare.LINK_BONDS[1]:
            if species:
                fill = (
                    "The TS guess needs the same atoms at both ends: build the complex of the "
                    "free species with the side that lacks it (build_structure), "
                    f"{REFINE}, then " + TS_GUESS_FILL + ". A plain association may have no "
                    "barrier: fill it only when the reaction class expects one."
                )
            elif pair.edge is None:
                fill = (
                    "propose_mechanism with a planned edge between them first (low, hole set: "
                    "the steps' order links them), then " + TS_GUESS_FILL + "."
                )
            else:
                fill = TS_GUESS_FILL + "."
            holes.append(
                Hole(
                    "missing_ts",
                    hole_id("missing_ts", *ids),
                    involved,
                    f"“{pair.a.label}” and “{pair.b.label}”: {pair.why}; {count} bond(s) "
                    "change, one elementary step, with no TS between them.",
                    fill,
                    bonds=bonds,
                    weight=count + (2 if species else 0),
                    tier=ONE_STEP if pair.edge is not None else EVIDENCE_FIRST,
                )
            )
            continue
        holes.append(
            Hole(
                "missing_intermediate",
                hole_id("missing_intermediate", *ids),
                involved,
                f"“{pair.a.label}” and “{pair.b.label}”: {pair.why}; {count} bonds change, "
                "more than one elementary step (A184: one to three).",
                "An intermediate between them built with the structure tools (build_structure "
                f"and its edits, create_node), {REFINE}, then a TS guess on each side as for "
                "missing_ts; the literature first when the reaction class leaves the "
                "intermediate unclear (D263h).",
                bonds=bonds,
                weight=count,
                tier=CHOICE,
            )
        )
    return holes


def _cycle_holes(
    session: Session, folder: Path, mechanism: _Mechanism, tolerance: float
) -> list[Hole]:
    holes = []
    for chain in _chains(session, mechanism):
        first = _end_of(mechanism, chain[0][1], last=False)
        last = _end_of(mechanism, chain[-1][1], last=True)
        if first is None or last is None or first.id == last.id:
            continue
        if last.id in mechanism.neighbours(first.id):
            continue  # an edge closes it; `unbalanced` checks its atoms
        rows_first, rows_last = _rows(first), _rows(last)
        if rows_first is None or rows_last is None:
            continue
        if not {r[0] for r in rows_first} & METALS:
            continue  # no catalyst to give back
        involved = [first.ref(), last.ref()]
        ids = sorted([first.id, last.id])
        if compare.same_atoms(rows_first, rows_last):
            same, _, _ = compare._same_molecule(rows_first, rows_last, False)
            if same:
                continue
            a = _structure(session, folder, first, tolerance)
            b = _structure(session, folder, last, tolerance)
            found = compare.compare(a, b, tolerance=tolerance)
            bonds = {
                "formed": [r["bond"] for r in found["formed"]],
                "broken": [r["bond"] for r in found["broken"]],
            }
            holes.append(
                Hole(
                    "cycle",
                    hole_id("cycle", *ids),
                    involved,
                    f"The chain of steps starts at “{first.label}” and ends at “{last.label}”, "
                    "an isomer of it: the catalyst is not given back.",
                    "The steps from the last minimum back to the first, as missing_ts or "
                    "missing_intermediate; flag it when the reaction class does not say them.",
                    bonds=bonds,
                    weight=len(bonds["formed"]) + len(bonds["broken"]),
                    tier=CHOICE,
                )
            )
            continue
        a, b = Counter(r[0] for r in rows_first), Counter(r[0] for r in rows_last)
        difference = _difference(a, b)
        extra = b - a
        fill = (
            f"A release of {xyz.formula_of(extra)} from the last minimum back to the first: "
            "the free species (from SMILES if there is none), an edge last → first with it "
            "leaving, and a TS guess when a bond breaks."
            if extra and not (a - b)
            else "Flag it: the last minimum is not the first one with a species added."
        )
        holes.append(
            Hole(
                "cycle",
                hole_id("cycle", *ids),
                involved,
                f"The chain of steps starts at “{first.label}” and ends at “{last.label}”, "
                f"which differ in atoms ({difference}): the catalyst is not given back.",
                fill,
                difference=difference,
                weight=sum((a - b).values()) + sum(extra.values()),
                tier=CHOICE,
            )
        )
    return holes


def _listed(ordered: list[Hole], limit: int) -> list[Hole]:
    """A195: the first `limit` holes in order, each kind keeping its first MIN_PER_KIND
    places, so one kind (a ts_end per unlinked TS) cannot hide the others."""
    keep: set[str] = set()
    for kind in KINDS:
        keep.update(h.id for h in [h for h in ordered if h.kind == kind][:MIN_PER_KIND])
    for hole in ordered:
        if len(keep) >= limit:
            break
        keep.add(hole.id)
    return [h for h in ordered if h.id in keep]


def _said_already(hole: Hole, holes: list[Hole]) -> bool:
    """Whether the hole asks for the edges of a TS (D334) that a `ts_end` hole asks for too,
    from the better evidence of its mode-follow or IRC."""
    if hole.kind != "missing_ts" or hole.tier != EDGE_ONLY:
        return False
    ts_id = hole.nodes[-1]["id"]
    ends = (h for h in holes if h.kind == "ts_end" and h.tier == EDGE_ONLY and not h.weak)
    return any(end.nodes[0]["id"] == ts_id for end in ends)


WEAK = "weak"  # A195: the `kind` that lists the weak holes


def find(
    session: Session,
    folder: Path,
    since: datetime | None = None,
    kind: str | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """D265a: the holes, most useful first across kinds (A195), at most MAX_LISTED; the weak
    ones (a failed follow) apart. `kind` lists one kind only (or WEAK), from `offset`.
    Nothing is written."""
    if kind is not None and kind not in (*KINDS, WEAK):
        raise RecordError(f"No hole kind “{kind}”: one of {', '.join((*KINDS, WEAK))}")
    tolerance = thermo_settings.settings(session).duplicate_tolerance
    mechanism = _mechanism(session)
    notes = [paper_nodes.left_out_note(len(mechanism.paper))] if mechanism.paper else []
    holes = (
        _ts_end_holes(session, folder, mechanism, tolerance)
        + _pair_holes(session, folder, mechanism, tolerance, notes)
        + _open_step_holes(session, folder, mechanism, tolerance, notes)
        + _unbalanced_holes(session, mechanism)
        + _cycle_holes(session, folder, mechanism, tolerance)
    )
    unique = {h.id: h for h in holes if not _said_already(h, holes)}
    ordered = sorted(unique.values(), key=Hole.order)
    weak = [h for h in ordered if h.weak]
    real = [h for h in ordered if not h.weak]
    if kind is None:
        shown = _listed(real, MAX_LISTED)
        more = len(real) - len(shown)
    else:
        chosen = weak if kind == WEAK else [h for h in real if h.kind == kind]
        shown = chosen[offset : offset + MAX_LISTED]
        more = max(0, len(chosen) - offset - len(shown))
    filled = filled_holes(session, since)
    count = Counter(h.kind for h in real)
    why = Counter(h.weak for h in weak)
    return {
        "count": len(real),
        "by_kind": {k: count.get(k, 0) for k in KINDS},
        "holes": [h.out() for h in shown],
        "more": more,
        "weak": {
            "count": len(weak),
            "why": dict(why),
            "holes": [] if kind == WEAK else [h.out() for h in weak[:MAX_WEAK]],
        },
        "filled": {"count": len(filled), "limit": MAX_FILLED, "ids": sorted(filled)},
        "notes": notes,
        "summary": (
            (
                f"{len(real)} hole(s)"
                + (
                    f", {len(shown)} listed (most useful first, each kind kept in view)"
                    if more and kind is None
                    else ""
                )
                if real
                else "No holes found"
            )
            + (
                f"; {len(weak)} weak (a failed follow or no mode: flag, do not fill)"
                if weak
                else ""
            )
            + f"; {len(filled)} of at most {MAX_FILLED} filled in this run (D265d)."
        ),
        "key": (
            "Holes of D265a, most useful first across kinds (A195): those an edge alone "
            "closes, then certain fills (a mode-follow or IRC end that left the TS and matches "
            "nothing, a missing mirror image, D267, made exactly by build_structure's mirror "
            "step), then one TS guess between minima an edge joins (missing_ts) or a species "
            "an edge lacks (unbalanced), then holes that need evidence first (a TS never "
            "followed, minima only the steps' order links), then missing_intermediate and "
            "cycle; each kind keeps its first places, and `kind` lists one kind (with `offset` "
            "while `more`). weak: no real hole (a follow whose end returned to the TS or lies on "
            "another TS, a follow or IRC with both ends on one structure, a TS without an "
            "imaginary mode): flag it, never fill it. A node with a member_id is a group: its "
            "edges go to the group, a job on its structure to the member. bonds: formed "
            "and broken by A181's rule (weak and metal–hydrogen contacts left out; a TS "
            "against an end counts its partial bonds), or along_mode: the pairs the TS's "
            "imaginary mode moves. A missing_ts that nothing joins rests on structures alone "
            "(D334): the TS guess tests it. No branch is invented. Fill the certain holes in "
            "order, up to 10 a run, each with MACE guesses only, through "
            "propose_mechanism with the hole id (hole on its edges, "
            "filled for its nodes); flag the rest."
        ),
    }


# ---------- marking a filled hole and the bound (D265c, d) ----------


def _after(stamp: datetime | None, since: datetime | None) -> bool:
    return since is None or stamp is None or stamp >= since


def filled_holes(session: Session, since: datetime | None) -> set[str]:
    """The holes filled (since `since`, a naive UTC time; None: ever): ids named in the
    evidence of edges that fill one and in the notes of nodes marked MACE guess."""
    found: set[str] = set()
    for edge in session.scalars(select(Transition).where(Transition.evidence != "")):
        if _FILLED_EDGE.match(edge.evidence or "") and _after(edge.created_at, since):
            found.update(_HOLE_ID.findall(edge.evidence.split("\n", 1)[0]))
    for node in session.scalars(select(Node)):
        if MACE_GUESS in (node.tags or []) and _after(node.created_at, since):
            for line in (node.notes or "").splitlines():
                if line.startswith(FILLED):
                    found.update(_HOLE_ID.findall(line))
    return found


def check_bound(session: Session, new: set[str], since: datetime | None) -> None:
    """D265d: at most MAX_FILLED holes filled in a run."""
    done = filled_holes(session, since)
    total = done | new
    if len(total) > MAX_FILLED:
        raise RecordError(
            f"At most {MAX_FILLED} gaps are filled in one run (D265d): {len(done)} are filled "
            "already"
            + (" since Work on its own was turned on" if since else "")
            + f" and this call adds {len(total - done)}. Flag the rest in the summary instead."
        )


def is_filled_evidence(evidence: str) -> bool:
    return bool(_FILLED_EDGE.match(evidence or ""))


def filled_evidence(hole: str, evidence: str) -> str:
    """A filling edge's evidence: “Filled by Claude (hole …): …” (A184)."""
    rest = _FILLED_EDGE.sub("", evidence, count=1).strip()
    rest = re.sub(r"^\(hole [^)]*\)", "", rest).lstrip(" :;,.—-").strip()
    return f"{FILLED} (hole {hole})" + (f": {rest}" if rest else "")


def _higher_than_mace(node: Node) -> str | None:
    for calc in [*node.calculations, *node.irc_calculations]:
        for level in (calc.level, calc.geometry_level):
            if level is None:
                continue
            if levels.method_rank(levels.fields_of(level)) > levels.MACHINE_LEARNED:
                return levels.label(level) or level.method
    return None


def _is_claudes(session: Session, node: Node) -> bool:
    """A249: whether Claude built the node: Claude created it, or it was imported from a local
    job's result alone, as a TS guess or a mode-follow's end is (by the open page, often)."""
    created = session.scalar(
        select(HistoryEntry.source)
        .where(HistoryEntry.record_id == node.id, HistoryEntry.action == "create")
        .order_by(HistoryEntry.id)
        .limit(1)
    )
    if created != "import":
        return created == AGENT
    results = (local_jobs.RESULT, local_jobs.CORRECTED)
    sources = [calc.source_file for calc in [*node.calculations, *node.irc_calculations]]
    return bool(sources) and all(
        source is not None and PurePath(source.origin_path or "").name in results
        for source in sources
    )


def mark_filled(session: Session, hole: str, node_id: str, what: str = "") -> Node:
    """D265c: a node built to fill a hole: planned, “(MACE guess)” after its label and the tag
    MACE guess, the hole in its notes; refused when it holds a result above the MACE level, so
    its energy never shares a profile with DFT numbers (EN-3 keeps levels apart), and when
    Claude did not build it (A249): a node of the user's is no guess."""
    node = session.get(Node, node_id)
    if node is None:
        raise RecordError(f"No node has the id {node_id}")
    name = node.label or "Untitled node"
    higher = _higher_than_mace(node)
    if higher is not None:
        raise RecordError(
            f"“{name}” holds a result at {higher}: a filled gap holds MACE guesses only "
            "(D265c). Fill it with a node of its own."
        )
    if not _is_claudes(session, node):
        raise RecordError(
            f"“{name}” is not a node you built, so it is no MACE guess (A249): propose the edge "
            "to it as it is, and name in filled only the nodes made for the hole"
        )
    changes: dict[str, Any] = {"status": Status.PLANNED.value}
    if MACE_GUESS.lower() not in name.lower():
        changes["label"] = f"{name} ({MACE_GUESS})"[:200]
    if MACE_GUESS not in (node.tags or []):
        changes["tags"] = [*(node.tags or []), MACE_GUESS]
    line = f"{FILLED} (hole {hole})" + (f": {what.strip()}" if what.strip() else ".")
    if line not in (node.notes or ""):
        changes["notes"] = f"{node.notes}\n{line}".strip() if node.notes else line
    try:
        return node_service.update(session, node.id, changes)
    except node_service.NodeError as exc:
        raise RecordError(str(exc)) from exc
