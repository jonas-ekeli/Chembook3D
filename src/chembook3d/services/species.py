"""Free species and mass balance (D69).

- A free species (a substrate, or a fragment such as ethylene) is a node of kind "species":
  it has calculations, a geometry and energies like any node, but no step, branch, group or
  edges, and it is not drawn on the canvas.
- A transition lists the species that join (association) or leave (dissociation) on it,
  each with a count.
- The balance of a point on a pathway is what must be added to its energy so it has the
  atoms of the reference: walking from the reference, a species that leaves is added and one
  that joins is subtracted. The same change applies to the difference along one edge.
- Every node and group joined to the reference by transitions has one balance, found along
  the route from the reference with the fewest transitions walked backwards, then the fewest
  transitions (D72). Node cards in energy mode use it, and so does a pathway that does not
  pass through the reference, from its first point with a balance.
- W-BALANCE: when both ends and every attached species have coordinates, the atoms and the
  charge before an edge (source + joining species) must equal those after it (target +
  leaving species).
- W-COMPARE (D221, `mismatch`): a pathway point whose atoms or charge, with its balance, are
  not the profile reference's has no relative energy: a pathway of another system, or an
  edge that lacks a free species.
- A species' G and G_qh are at its own concentration when it has one (D160,
  `concentrations`), else at the investigation's standard state. W-STDSTATE notes species
  joining or leaving at the 1 atm standard state while the level has a solvation model.
"""

import heapq
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from chembook3d import settings as app_settings
from chembook3d import thermochem, units, xyz
from chembook3d.models import (
    GroupNode,
    LevelOfTheory,
    Node,
    NodeKind,
    SubInvestigation,
    Transition,
    TransitionSpecies,
)
from chembook3d.services import concentrations, history
from chembook3d.services import transitions as transition_service
from chembook3d.services.energies import ENERGY_TYPES, Energies, LevelKey
from chembook3d.services.records import RecordError, get
from chembook3d.services.warnings import Finding

JOINS, LEAVES = "joins", "leaves"
DIRECTIONS = (JOINS, LEAVES)
MAX_COUNT = 1000  # D329: of one species on a transition

Balance = dict[str, int]  # species id → how many times its energy is added (negative: taken)


def is_species(node: Node | None) -> bool:
    return node is not None and node.kind == NodeKind.SPECIES


def list_species(session: Session) -> list[Node]:
    query = select(Node).where(Node.kind == NodeKind.SPECIES).order_by(Node.seq)
    return list(session.scalars(query))


def label(node: Node) -> str:
    return node.label or "Untitled species"


def listing(transition: Transition) -> list[dict[str, Any]]:
    """The species on a transition as stored in the history."""
    return [
        {"species_id": e.species_id, "direction": e.direction, "count": e.count}
        for e in transition.species
    ]


def _species(session: Session, species_id: Any) -> Node:
    node = get(session, Node, species_id if isinstance(species_id, str) else None, "Species")
    if not is_species(node):
        raise RecordError(f"“{node.label or 'Untitled node'}” is not a free species")
    return node


def attach(
    session: Session, transition_id: str, species_id: Any, direction: Any, count: Any = 1
) -> Transition:
    """Add a species to a transition, or change its direction or count if it is on it."""
    transition = get(session, Transition, transition_id, "Transition")
    species = _species(session, species_id)
    if direction not in DIRECTIONS:
        raise RecordError("direction must be 'joins' or 'leaves'")
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise RecordError("count must be a whole number of at least 1")
    if count > MAX_COUNT:
        raise RecordError(f"count must be at most {MAX_COUNT}")
    before = listing(transition)
    entry = next((e for e in transition.species if e.species_id == species.id), None)
    if entry is None:
        transition.species.append(
            TransitionSpecies(species_id=species.id, direction=direction, count=count)
        )
    else:
        entry.direction, entry.count = direction, count
    session.flush()
    after = listing(transition)
    if after != before:
        history.record(session, "transition", transition.id, "update", "species", before, after)
    return transition


def detach(session: Session, transition_id: str, species_id: str) -> Transition:
    transition = get(session, Transition, transition_id, "Transition")
    entry = next((e for e in transition.species if e.species_id == species_id), None)
    if entry is None:
        raise RecordError("This species is not on this transition")
    before = listing(transition)
    transition.species.remove(entry)
    session.flush()
    history.record(
        session, "transition", transition.id, "update", "species", before, listing(transition)
    )
    return transition


def usage(session: Session, species_id: str) -> list[TransitionSpecies]:
    query = select(TransitionSpecies).where(TransitionSpecies.species_id == species_id)
    return list(session.scalars(query))


def set_kind(session: Session, node_id: str, kind: Any) -> Node:
    """Turn a node without edges or group into a free species, or a species that is on no
    transition back into a node. A new species leaves its step and branch."""
    node = get(session, Node, node_id, "Node")
    if kind not in {k.value for k in NodeKind}:
        raise RecordError(f"unknown kind '{kind}'")
    if node.kind == kind:
        return node
    if kind == NodeKind.SPECIES:
        if transition_service.touching(session, [node.id]):
            raise RecordError("Remove this node's transitions before making it a free species")
        if node.group_id is not None:
            raise RecordError("Take this node out of its group before making it a free species")
        # D193: a species is on no canvas, so it is nobody's face either.
        for field in ("step_id", "branch_id", "canvas_id"):
            if getattr(node, field) is not None:
                history.record(session, "node", node.id, "update", field, getattr(node, field))
                setattr(node, field, None)
        faced = select(SubInvestigation).where(SubInvestigation.face_id == node.id)
        for sub in session.scalars(faced):
            history.record(session, "sub_investigation", sub.id, "update", "face_id", node.id)
            sub.face_id = None
    elif usage(session, node.id):
        raise RecordError("Remove this species from its transitions before making it a node")
    elif node.concentration is not None:  # D160: only a free species has one
        history.record(
            session, "node", node.id, "update", "concentration", node.concentration, None
        )
        node.concentration = None
    history.record(session, "node", node.id, "update", "kind", node.kind, kind)
    node.kind = kind
    session.flush()
    return node


def refuse_on_canvas(node: Node) -> None:
    """A species has no edges, group, step or branch (D69)."""
    if is_species(node):
        raise RecordError(f"“{label(node)}” is a free species; add it to a transition instead")


# ---------- balance ----------


def change(transition: Transition, forward: bool) -> Balance:
    """What following this transition adds to the balance: a leaving species is added, a
    joining one subtracted; walking the transition backwards swaps them."""
    found: Balance = {}
    for entry in transition.species:
        sign = 1 if entry.direction == LEAVES else -1
        found[entry.species_id] = found.get(entry.species_id, 0) + sign * entry.count * (
            1 if forward else -1
        )
    return found


def combine(balance: Balance, other: Balance, sign: int = 1) -> Balance:
    found = dict(balance)
    for species_id, count in other.items():
        found[species_id] = found.get(species_id, 0) + sign * count
    return {k: v for k, v in found.items() if v}


def energy(
    session: Session, energies: Energies, balance: Balance, key: LevelKey, energy_type: str
) -> tuple[float | None, str | None]:
    """The energy the balance adds, or None and the reason when a species has no value at
    this composite level (EN-3: no fallback)."""
    if energy_type not in ENERGY_TYPES:
        raise RecordError(f"unknown energy type '{energy_type}'")
    total = 0.0
    for species_id, count in balance.items():
        value = energies.value(species_id, key, energy_type)
        if value.value is None:
            name = label(session.get(Node, species_id))
            return None, f"free species “{name}”: {value.message or 'no value at this level'}"
        total += count * value.value
    return total, None


def issues(
    session: Session,
    energies: Energies,
    balance: Balance,
    key: LevelKey,
    energy_type: str,
    leave_out: tuple[str, ...] = (),
) -> list[dict[str, str]]:
    """D249: the checks (D154, D158, D162, D163, D245) of the free species a balance adds, each
    message naming its species, so a profile, an edge, a card or an analysis says them as it
    says its own nodes'. Only species with a value: a missing one is already the reason there
    is no number. `leave_out`: codes the caller notes once for everything (W-TEMP)."""
    found: list[dict[str, str]] = []
    for species_id in balance:
        value = energies.value(species_id, key, energy_type)
        if value.value is None or not value.check:
            continue
        name = label(session.get(Node, species_id))
        for issue in value.check.get("issues") or []:
            if issue["code"] not in leave_out:
                found.append(
                    {"code": issue["code"], "message": f"free species “{name}”: {issue['message']}"}
                )
    return found


def balances_from(session: Session, reference_id: str) -> dict[str, Balance]:
    """D72: the balance of every node and group joined to the reference, whatever its
    distance. Following transitions forward is preferred to walking them backwards, so in a
    catalytic cycle the points after the reference are balanced forward from it and only the
    points before it (a precatalyst) backwards. A group and its members share one balance."""
    links: dict[str, list[tuple[str, Balance, int]]] = defaultdict(list)
    for t in session.scalars(select(Transition).order_by(Transition.seq)):
        links[t.source_id].append((t.target_id, change(t, forward=True), 0))
        links[t.target_id].append((t.source_id, change(t, forward=False), 1))
    for member in session.scalars(select(Node).where(Node.group_id.is_not(None))):
        links[member.group_id].append((member.id, {}, 0))
        links[member.id].append((member.group_id, {}, 0))
    found: dict[str, Balance] = {}
    order = 0  # ties go to the transition created first
    queue: list[tuple[int, int, int, str, Balance]] = [(0, 0, order, reference_id, {})]
    while queue:
        backward, steps, _, record_id, balance = heapq.heappop(queue)
        if record_id in found:
            continue
        found[record_id] = balance
        for other, step, back in links[record_id]:
            if other not in found:
                order += 1
                entry = (backward + back, steps + 1, order, other, combine(balance, step))
                heapq.heappush(queue, entry)
    return found


def describe(session: Session, balance: Balance) -> list[dict[str, Any]]:
    """The balance for display, in the order the species were created; `concentration` names
    a species' own concentration (D160), None when it follows the standard state."""
    nodes = [session.get(Node, species_id) for species_id in balance]
    return [
        {
            "species_id": n.id,
            "label": label(n),
            "count": balance[n.id],
            "concentration": concentrations.describe(n.concentration) if n.concentration else None,
        }
        for n in sorted(nodes, key=lambda n: n.seq)
    ]


def text(entries: list[dict[str, Any]]) -> str:
    """ "+ ethylene − 2 × styrene (1 M)" for the energy table."""
    parts = []
    for entry in entries:
        count = abs(entry["count"])
        amount = f"{count} × " if count != 1 else ""
        own = f" ({entry['concentration']})" if entry.get("concentration") else ""
        parts.append(f"{'+' if entry['count'] > 0 else '−'} {amount}{entry['label']}{own}")
    return " ".join(parts)


def solvation(session: Session, key: LevelKey) -> str | None:
    """The solvation model of the energy's level or its geometry level, as "SMD(THF)"."""
    for level_id in (key.level_id, key.geometry_level_id):
        level = session.get(LevelOfTheory, level_id) if level_id else None
        if level is not None and level.solvation_model:
            return (
                f"{level.solvation_model}({level.solvent})"
                if level.solvent
                else (level.solvation_model)
            )
    return None


def standard_state_note(
    session: Session,
    energies: Energies,
    balances: list[Balance],
    key: LevelKey,
    energy_type: str,
) -> dict[str, str] | None:
    """D160, W-STDSTATE: free species that change the number of molecules join or leave at the
    1 atm gas-phase standard state while the calculations are in a solvation model, so each
    association or dissociation is off by RT ln(V_m / 1 L mol⁻¹) against 1 M in solution.
    Species with a concentration of their own are not counted; None when nothing to note."""
    if energy_type not in ("G", "G_qh") or energies.standard_state == "1 M":
        return None
    following = {
        n.id
        for n in session.scalars(select(Node).where(Node.kind == NodeKind.SPECIES))
        if n.concentration is None
    }
    if not any(sum(n for s, n in b.items() if s in following) for b in balances):
        return None
    model = solvation(session, key)
    if model is None:
        return None
    unit = app_settings.load().energy_unit
    shift = thermochem.standard_state_correction(energies.temperature) * units.HARTREE_IN[unit]
    return {
        "code": "W-STDSTATE",
        "message": f"Free species join or leave here and the calculations use {model}, but "
        f"{energy_type} is at the 1 atm gas-phase standard state: each molecule gained or lost "
        f"is {shift:.{units.DECIMALS[unit]}f} {unit} off 1 M in solution "
        f"({energies.temperature:g} K). Choose 1 M for this investigation in Settings, or give "
        "the free species a concentration.",
    }


# ---------- W-BALANCE ----------


def _composition(session: Session, record_id: str) -> tuple[Counter[str], int | None] | None:
    """Element counts and charge of a node, or of a group's representative (EN-7); None when
    there are no coordinates to compare."""
    end: Node | GroupNode | None = session.get(Node, record_id)
    if end is None:
        group = session.get(GroupNode, record_id)
        if group is not None and group.representative_id:
            end = session.get(Node, group.representative_id)
    if end is None or not end.geometry:
        return None
    return Counter(row[0] for row in end.geometry), end.charge


def mismatch(session: Session, record_id: str, balance: Balance, reference_id: str) -> str | None:
    """D221, W-COMPARE: how a pathway point, with the free species its balance adds or takes,
    differs in atoms or charge from the reference: "C2H4 more, charge 1 against 0". None when
    they agree, and when the point, the reference or one of the species has no coordinates
    to compare. A relative energy across such a difference means nothing."""
    point, reference = _composition(session, record_id), _composition(session, reference_id)
    if point is None or reference is None:
        return None
    atoms: dict[str, int] = dict(point[0])
    charge = point[1]
    for species_id, count in balance.items():
        species = _composition(session, species_id)
        if species is None:
            return None
        for element, n in species[0].items():
            atoms[element] = atoms.get(element, 0) + n * count
        charge = None if charge is None or species[1] is None else charge + species[1] * count
    difference = Counter(atoms)
    difference.subtract(reference[0])
    more = Counter({e: n for e, n in difference.items() if n > 0})
    fewer = Counter({e: -n for e, n in difference.items() if n < 0})
    problems = []
    if more:
        problems.append(f"{xyz.formula_of(more)} more")
    if fewer:
        problems.append(f"{xyz.formula_of(fewer)} fewer")
    if charge is not None and reference[1] is not None and charge != reference[1]:
        problems.append(f"charge {charge} against {reference[1]}")
    return ", ".join(problems) or None


def balance_warnings(session: Session, transition: Transition) -> list[Finding]:
    sides: list[tuple[Counter[str], int | None]] = []
    for end_id, direction in ((transition.source_id, JOINS), (transition.target_id, LEAVES)):
        found = _composition(session, end_id)
        if found is None:
            return []
        atoms, charge = found
        atoms = Counter(atoms)
        for entry in transition.species:
            if entry.direction != direction:
                continue
            species = _composition(session, entry.species_id)
            if species is None:
                return []
            for element, n in species[0].items():
                atoms[element] += n * entry.count
            charge = (
                None if charge is None or species[1] is None else charge + species[1] * entry.count
            )
        sides.append((atoms, charge))
    (before, charge_before), (after, charge_after) = sides
    problems = []
    if before - after:
        problems.append(f"{xyz.formula_of(before - after)} more before than after")
    if after - before:
        problems.append(f"{xyz.formula_of(after - before)} more after than before")
    if charge_before is not None and charge_after is not None and charge_before != charge_after:
        problems.append(f"charge {charge_before} before, {charge_after} after")
    if not problems:
        return []
    return [Finding("W-BALANCE", "does not balance: " + "; ".join(problems))]
