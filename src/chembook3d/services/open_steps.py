"""Elementary steps between minima that nothing joins yet (D334, D265a's `missing_ts`).

A folder can lack a transition state altogether: its two minima are there, and no edge says that
they belong together. `find` looks for such pairs, by structure only, never by energy (P5):

1. *One step apart* (`_change`): the same atoms, charge and multiplicity, one to three bonds
   formed or broken (A184), at least one of them between two non-metals. Changes at a metal alone
   are a coordination or a dissociation, which `find_direct_links` lists and needs no TS. No
   stereocentre turns (D267), and the two lie within `NEAR_RMSD` of each other.
2. *Elementary* (`_composite`): not made of two shorter steps through a molecule there is, as an
   olefin complex and its exchange partner are through their metallacycle.
3. *Open on both sides* (`_Joined`): neither minimum is joined yet to a conformer of the other.
4. *Nearest both ways* (`_mutual`): of all conformers of the other molecule, each is the other's
   nearest, so a conformer is paired with the one its own step leads to.

A TS in the investigation that is not linked yet may be the missing one:
`_link_transition_states` checks the nearest with A184's bond check, and the step then needs
edges only.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import numpy as np

from chembook3d.models import Node
from chembook3d.pathtools import METALS
from chembook3d.services import atom_matching, geometry
from chembook3d.services import structure_compare as compare
from chembook3d.services.direct_links import _Item as Item
from chembook3d.services.records import RecordError

NEAR_RMSD = 1.0  # Å: two minima of one step lie this near (0.3–1.0 Å in a real mechanism)
MAX_COMPARED = 600  # pairs of minima whose atoms are matched in one call
TS_TRIED = 3  # unlinked TSs, nearest first, checked against each step found

Pair = tuple[int, int]


@dataclass
class OpenStep:
    """Two minima one elementary step apart that nothing joins."""

    a: Item
    b: Item
    formed: list[Pair]  # a's atoms, from 0, as the pairs below
    broken: list[Pair]
    rmsd: float
    mapping: list[int] = field(repr=False)  # b's atom for each of a's
    ts_unit: str | None = None  # a TS there is that links the two

    @property
    def count(self) -> int:
        return len(self.formed) + len(self.broken)

    def nearness(self) -> tuple[int, float]:
        return (self.count, self.rmsd)

    def bonds(self) -> dict[str, list[str]]:
        return {
            "formed": [compare._bond(self.a.rows, i, j) for i, j in self.formed],
            "broken": [compare._bond(self.a.rows, i, j) for i, j in self.broken],
        }


def at_metal_only(rows: compare.Rows, pairs: Iterable[Pair]) -> bool:
    """Whether every one of the changed bonds has a metal at one end."""
    return all(rows[i][0] in METALS or rows[j][0] in METALS for i, j in pairs)


def is_coordination(rows: compare.Rows, formed: list[Pair], broken: list[Pair]) -> bool:
    """Whether a ligand arm or an olefin only binds to the metal, or only lets go of it: metal
    bonds alone change, all one way. Such a step has no TS to look for."""
    one_way = bool(formed) != bool(broken)
    return one_way and at_metal_only(rows, [*formed, *broken])


# ---------- one pair of minima ----------


def _changes(a: compare.Rows, b: compare.Rows, mapping: list[int]) -> tuple[list[Pair], list[Pair]]:
    """The real bonds formed and broken from a to b (A181, metal–hydrogen contacts weak)."""
    formed, broken = atom_matching.changes(a, b, mapping)
    formed, broken, _, _ = compare.split(a, b, mapping, formed, broken)
    return formed, broken


def _mapping(a: Item, b: Item) -> list[int] | None:
    """b's atom for each of a's: the same numbering when one bond changes under it, else Match
    atoms, ended at the first match that changes one bond."""
    found = _matched(_frozen(a.rows), _frozen(b.rows))
    return None if found is None else list(found)


def _frozen(rows: compare.Rows) -> tuple:
    return tuple(tuple(row) for row in rows)


@lru_cache(maxsize=4096)
def _matched(a: tuple, b: tuple) -> tuple[int, ...] | None:
    """`_mapping` of bare rows, kept: every call of `find` asks for the same pairs again."""

    def one_bond(mapping: list[int]) -> bool:
        return sum(map(len, _changes(a, b, mapping))) == 1

    identity = list(range(len(a)))
    if geometry.elements(a) == geometry.elements(b) and one_bond(identity):
        return tuple(identity)
    try:
        return tuple(atom_matching.match(a, b, enough=one_bond).mapping)
    except RecordError:
        return None


def _change(a: Item, b: Item) -> OpenStep | None:
    """What changes from a to b, when it can be one step (see 1. above)."""
    mapping = _mapping(a, b)
    if mapping is None:
        return None
    formed, broken = _changes(a.rows, b.rows, mapping)
    changed = [*formed, *broken]
    fewest, most = compare.LINK_BONDS
    if not fewest <= len(changed) <= most or at_metal_only(a.rows, changed):
        return None
    if atom_matching.stereo_flips(a.rows, b.rows, mapping):
        return None
    rmsd = geometry.aligned_rmsd(a.rows, [b.rows[j] for j in mapping])
    if rmsd is None:
        return None
    return OpenStep(a, b, formed, broken, rmsd, mapping)


def _fewest_changes(a: Item, b: Item) -> float:
    """The fewest bonds that can change between a and b, whatever the numbering: each changed
    bond moves the neighbour counts of its two atoms by one."""
    ours, theirs = a.counts(), b.counts()
    moved = 0
    for kind in ours.strict:
        if "H" in kind and set(kind) & METALS:
            continue  # metal–hydrogen contacts are weak (`compare.split`)
        moved += np.clip(ours.strict[kind] - theirs.loose[kind], 0, None).sum()
        moved += np.clip(theirs.strict[kind] - ours.loose[kind], 0, None).sum()
    return moved / 2


# ---------- what the mechanism joins already ----------


class _Joined:
    """Which molecules each unit is joined to already, by an edge or through one TS."""

    def __init__(self, mechanism: Any, items: list[Item], table: dict):
        self.molecules: dict[str, set] = defaultdict(set)  # unit → its molecules
        for item in items:
            self.molecules[item.unit].add(item.print_(table))
        self.reached: dict[str, set] = {
            unit: self._around(mechanism, unit) for unit in self.molecules
        }

    def _around(self, mechanism: Any, unit: str) -> set:
        found = set()
        for near in mechanism.neighbours(unit):
            beyond = mechanism.neighbours(near) if self._is_ts(mechanism, near) else {near}
            for other in beyond - {unit}:
                found |= self.molecules.get(other, set())
        return found

    @staticmethod
    def _is_ts(mechanism: Any, unit: str) -> bool:
        return unit in mechanism.units and mechanism.units[unit].ts

    def steps(self) -> set[frozenset]:
        """The pairs of molecules that a step of the mechanism joins, in any conformer."""
        return {
            frozenset((own, other))
            for unit, reached in self.reached.items()
            for own in self.molecules[unit]
            for other in reached
            if own != other
        }


def nearest(ours: list[Node | None], theirs: list[Node | None]) -> OpenStep | None:
    """The nearest one-step pair of a node of each list (the conformers of two groups)."""
    a_items, b_items = (
        [_item(node, side) for node in nodes if node is not None and node.geometry]
        for side, nodes in (("a", ours), ("b", theirs))
    )
    pairs = [
        (compare.lower_bound(a.shape(), b.shape()), a, b)
        for a in a_items
        for b in b_items
        if compare.same_atoms(a.rows, b.rows)
    ]
    pairs = [pair for pair in pairs if pair[0] <= NEAR_RMSD]
    steps = _steps(sorted(pairs, key=lambda pair: pair[0]), {})
    return min(steps, key=OpenStep.nearness, default=None)


def _item(node: Node, unit: str) -> Item:
    rows = [[r[0], float(r[1]), float(r[2]), float(r[3])] for r in node.geometry]
    return Item(node, unit, rows, node.charge, node.multiplicity, None)


# ---------- the search ----------


def _candidates(items: list[Item], joined: _Joined, table: dict) -> list[tuple[float, Item, Item]]:
    """The pairs worth matching, each after the least RMSD it can have: other molecules of the
    same atoms, near enough, few enough bonds apart, and open on both sides."""
    alike: dict[tuple, list[Item]] = defaultdict(list)
    for item in items:
        key = (tuple(sorted(item.atoms.items())), item.charge, item.multiplicity)
        alike[key].append(item)
    pairs = []
    for members in alike.values():
        for n, a in enumerate(members):
            for b in members[n + 1 :]:
                ours, theirs = a.print_(table), b.print_(table)
                if a.unit == b.unit or ours == theirs:
                    continue
                if theirs in joined.reached[a.unit] or ours in joined.reached[b.unit]:
                    continue
                bound = compare.lower_bound(a.shape(), b.shape())
                if bound <= NEAR_RMSD and _fewest_changes(a, b) <= compare.LINK_BONDS[1]:
                    pairs.append((bound, a, b))
    return sorted(pairs, key=lambda pair: pair[0])


def _steps(pairs: list[tuple[float, Item, Item]], table: dict) -> list[OpenStep]:
    """The steps among the pairs (nearest possible first). A pair is not matched when either
    side has a step of one bond nearer than the two can lie: it could not be the nearest."""
    nearest: dict[tuple, float] = {}
    steps = []
    for bound, a, b in pairs:
        sides = ((a.unit, b.print_(table)), (b.unit, a.print_(table)))
        if any(nearest.get(side, NEAR_RMSD) < bound for side in sides):
            continue
        step = _change(a, b)
        if step is None:
            continue
        steps.append(step)
        if step.count == 1:
            for side in sides:
                nearest[side] = min(step.rmsd, nearest.get(side, NEAR_RMSD))
    return steps


def _composite(steps: list[OpenStep], known: set[frozenset], table: dict) -> set[frozenset]:
    """The pairs of molecules more than one bond apart that two shorter steps lead between."""
    fewest: dict[frozenset, int] = dict.fromkeys(known, 1)
    for step in steps:
        pair = frozenset((step.a.print_(table), step.b.print_(table)))
        fewest[pair] = min(step.count, fewest.get(pair, step.count))
    around: dict[Any, dict[Any, int]] = defaultdict(dict)
    for pair, count in fewest.items():
        one, other = tuple(pair)
        around[one][other] = around[other][one] = count
    return {
        pair
        for pair, count in fewest.items()
        if any(
            around[one][middle] < count and around[middle].get(other, count) < count
            for one, other in [tuple(pair)]
            for middle in around[one]
        )
    }


def _mutual(steps: list[OpenStep], table: dict) -> list[OpenStep]:
    """The steps whose two units are each the other's nearest, of its molecule's conformers."""
    nearest: dict[tuple, OpenStep] = {}
    ordered = sorted(steps, key=OpenStep.nearness)
    for step in ordered:
        nearest.setdefault((step.a.unit, step.b.print_(table)), step)
        nearest.setdefault((step.b.unit, step.a.print_(table)), step)
    return [
        step
        for step in ordered
        if nearest[(step.a.unit, step.b.print_(table))] is step
        and nearest[(step.b.unit, step.a.print_(table))] is step
    ]


def _link_transition_states(
    steps: list[OpenStep], transition_states: list[tuple[str, compare.Structure]]
) -> None:
    """Names on each step the unlinked TS that links its two minima by A184's bond check. A TS
    belongs to one step, so the nearest pairs of a step and a TS are tried first."""
    near = []
    for step in steps:
        shapes = (step.a.shape(), step.b.shape())
        for unit, ts in transition_states:
            if compare.same_atoms(step.a.rows, ts.rows):
                shape = compare.signature(ts.rows)
                near.append(
                    (sum(compare.lower_bound(end, shape) for end in shapes), step, unit, ts)
                )
    near.sort(key=lambda found: found[0])
    taken: set[str] = set()
    tried: dict[int, int] = defaultdict(int)
    for _, step, unit, ts in near:
        if step.ts_unit is not None or unit in taken or tried[id(step)] >= TS_TRIED:
            continue
        tried[id(step)] += 1
        if _links(step, ts):
            step.ts_unit = unit
            taken.add(unit)


def _links(step: OpenStep, ts: compare.Structure) -> bool:
    a = compare.Structure(step.a.label, step.a.rows)
    b = compare.Structure(step.b.label, step.b.rows)
    in_a = [step.b.rows[j] for j in step.mapping]
    changed = [*step.formed, *step.broken]
    return compare._links(a, b, ts, step.mapping, in_a, changed, False)["verdict"] == "links"


def find(
    mechanism: Any,
    items: list[Item],
    transition_states: list[tuple[str, compare.Structure]],
) -> tuple[list[OpenStep], str | None]:
    """The open steps between the minima `items`, nearest first, and a note when not every pair
    was compared. `transition_states`: the unlinked TSs, each with its unit's id."""
    table: dict = {}
    joined = _Joined(mechanism, items, table)
    pairs = _candidates(items, joined, table)
    note = None
    if len(pairs) > MAX_COMPARED:
        note = f"{len(pairs)} pairs of unlinked minima; {MAX_COMPARED} were compared."
        pairs = pairs[:MAX_COMPARED]
    steps = _steps(pairs, table)
    composite = _composite(steps, joined.steps(), table)
    near = [
        step
        for step in steps
        if step.rmsd <= NEAR_RMSD
        and frozenset((step.a.print_(table), step.b.print_(table))) not in composite
    ]
    found = _mutual(near, table)
    _link_transition_states(found, transition_states)
    return found, note
