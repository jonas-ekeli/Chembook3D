"""Conformer equilibrium (D171, FR-EQ-01…05): the populations of conformers the user chose,
the rates of the TSs between them, and how long the set takes to reach equilibrium.

- Members are nodes and groups the user chose (X5); a group counts with its members. A node
  marked as a TS is a barrier, every other node a conformer. Rejected, failed and superseded
  nodes are left out and a duplicate counts once (as D156). All must have the same atoms and
  charge (D171a).
- A TS joins the two conformers of the set it has edges to; an edge to a group counts for its
  representative (EN-7). Any other TS joins none; parallel TSs add their rates; a direct "no TS"
  edge joins nothing (D53, Q53, D171b).
- One composite level and energy type with no fallback (EN-3): a conformer without a value
  makes the result n/a; a TS without one joins nothing. G_qh at the analysis's temperature (S4).
- Each member has a count n (D171d): a conformer's weight is n·e^(−G/RT), and the rate from
  conformer i over a TS is (n_TS/n_i)·(k_BT/h)·e^(−(G_TS − G_i)/RT), so detailed balance holds.
  A TS below one of its conformers is taken at that conformer's energy (ΔG‡ 0 from there).
- The rate matrix of each set of conformers joined by links (master equation) gives its
  relaxation times, the time from the start conformer (unless chosen, the start that takes
  longest) until every population is within 1 percentage point of equilibrium, and the
  populations against time from it (D171f, A112).
- D173, Curtin–Hammett: the TSs of the step that follows, each balanced by the free species
  along its route from the lowest conformer (D72, as D103), are summed from the pool of the
  lowest conformer's set; their rate is set beside that set's slowest relaxation. The same TS
  imported twice counts once there too (D328, as D156).
- The result says what was computed, not whether the chemistry is right (X6).
"""

import math
from collections import Counter
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from chembook3d import settings as app_settings
from chembook3d import xyz
from chembook3d.models import (
    ConformerEquilibrium,
    GroupNode,
    Node,
    NodeKind,
    Role,
    Transition,
)
from chembook3d.services import history, thermo_settings
from chembook3d.services import species as species_service
from chembook3d.services import transitions as transition_service
from chembook3d.services.energies import (
    ENERGY_TYPES,
    Energies,
    LevelKey,
    check_text,
    distinct_temperatures,
    key_label,
    level_gone,
    same_temperature,
    temperatures_text,
)
from chembook3d.services.records import RecordError, get, number_value, text_value, unique_name
from chembook3d.services.selectivity import LEFT_OUT, drop_duplicates
from chembook3d.units import HARTREE_PER_KCAL, K_OVER_H, R_HARTREE

FIELDS = (
    "name",
    "members",
    "level",
    "energy_type",
    "temperature",
    "start_id",
    "next_ids",
    "notes",
)
MAX_COUNT = 100  # A112
WITHIN = 0.01  # A112: every population within 1 percentage point of equilibrium
RESOLVED = 1e-12  # A112: slower relaxation rates than this share of the fastest are not resolved
CURVE_POINTS = 80  # A112
SMALLEST = 1e-290  # rates (1/s) and shares below this are out of a floating-point number's range


def list_all(session: Session) -> list[ConformerEquilibrium]:
    return list(session.scalars(select(ConformerEquilibrium).order_by(ConformerEquilibrium.seq)))


def _snapshot(equilibrium: ConformerEquilibrium) -> dict[str, Any]:
    return {field: getattr(equilibrium, field) for field in FIELDS}


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise RecordError("a count must be a whole number")
    if not 1 <= value <= MAX_COUNT:
        raise RecordError(f"a count must be from 1 to {MAX_COUNT}")
    return int(value)


def _members(session: Session, value: Any) -> list[dict[str, Any]]:
    """[{"id", "count"}]; a plain id counts once. Nodes and groups, no free species, each once."""
    if not isinstance(value, list):
        raise RecordError("the members must be a list of node and group ids")
    found = []
    seen: set[str] = set()
    for entry in value:
        if isinstance(entry, str):
            entry = {"id": entry}
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise RecordError("each member needs the id of a node or group")
        record_id = entry["id"]
        if record_id in seen:
            raise RecordError("the same member is listed twice")
        seen.add(record_id)
        node = session.get(Node, record_id)
        if node is None:
            get(session, GroupNode, record_id, "Node or group")
        elif node.kind != NodeKind.NODE:
            raise RecordError("a free species cannot be a conformer or a barrier")
        found.append({"id": record_id, "count": _count(entry.get("count", 1))})
    return found


def _field(session: Session, equilibrium: ConformerEquilibrium, field: str, value: Any) -> Any:
    if field == "name":
        return unique_name(
            session, ConformerEquilibrium, value, "a conformer equilibrium", equilibrium.id
        )
    if field == "members":
        return _members(session, value)
    if field == "level":
        if value is None:
            return None
        LevelKey.decode(text_value("level", value))
        return value
    if field == "energy_type":
        if value not in ENERGY_TYPES:
            raise RecordError(f"unknown energy type '{value}'")
        return value
    if field == "temperature":
        if value is None:
            return None
        temperature = number_value("temperature", value)
        if temperature <= 0:
            raise RecordError("the temperature must be above zero")
        return temperature
    if field == "start_id":
        if value is None:
            return None
        node = get(session, Node, text_value("start", value), "Start conformer")
        return node.id
    if field == "next_ids":
        return _next_ids(session, value)
    if field == "notes":
        return text_value("notes", value)
    raise RecordError(f"'{field}' cannot be edited")


def _next_ids(session: Session, value: Any) -> list[str]:
    """D173: TS nodes and groups of the next step, each once, no free species."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise RecordError("the next step must be a list of node and group ids")
    if len(set(value)) != len(value):
        raise RecordError("the same TS of the next step is listed twice")
    for record_id in value:
        node = session.get(Node, record_id)
        if node is None:
            get(session, GroupNode, record_id, "Node or group")
        elif node.kind != NodeKind.NODE:
            raise RecordError("a free species cannot be a TS of the next step")
    return list(value)


def create(session: Session, fields: dict[str, Any]) -> ConformerEquilibrium:
    equilibrium = ConformerEquilibrium(
        name=unique_name(
            session, ConformerEquilibrium, fields.get("name", ""), "a conformer equilibrium"
        )
    )
    session.add(equilibrium)
    session.flush()
    for field, value in fields.items():
        setattr(equilibrium, field, _field(session, equilibrium, field, value))
    session.flush()
    history.record(session, "equilibrium", equilibrium.id, "create", new=_snapshot(equilibrium))
    return equilibrium


def update(session: Session, equilibrium_id: str, changes: dict[str, Any]) -> ConformerEquilibrium:
    """Every changed field is one history entry (as S7)."""
    equilibrium = get(session, ConformerEquilibrium, equilibrium_id, "Conformer equilibrium")
    for field, value in changes.items():
        old = getattr(equilibrium, field, None)
        new = _field(session, equilibrium, field, value)
        setattr(equilibrium, field, new)
        if old != new:
            history.record(session, "equilibrium", equilibrium.id, "update", field, old, new)
    session.flush()
    return equilibrium


def delete(session: Session, equilibrium_id: str) -> None:
    equilibrium = get(session, ConformerEquilibrium, equilibrium_id, "Conformer equilibrium")
    history.record(session, "equilibrium", equilibrium.id, "delete", old=_snapshot(equilibrium))
    session.delete(equilibrium)
    session.flush()


# ---------- the kinetics (D171e–g), on plain numbers so it can be tested alone ----------


def eyring(barrier: float, temperature: float) -> float:
    """k = (k_BT/h)·e^(−ΔG‡/RT) in 1/s, κ = 1 (A112); the barrier in hartree."""
    return K_OVER_H * temperature * _exp(-barrier / (R_HARTREE * temperature))


def _exp(x: float) -> float:
    return math.inf if x > 709 else math.exp(x)


def _time(rate: float, factor: float = 1.0) -> float | None:
    """factor/rate in s; None when the rate is out of range."""
    return factor / rate if SMALLEST < rate < 1 / SMALLEST else None


def rate_matrix(
    values: list[float],
    counts: list[int],
    links: list[tuple[int, int, float, int]],
    temperature: float,
) -> np.ndarray:
    """K with dP/dt = K·P: K[j, i] is the rate from conformer i to j. `links` are
    (i, j, G_TS, n_TS); parallel links add (D171b, D171d). A TS below one of its conformers
    counts at that conformer's energy, so detailed balance holds."""
    size = len(values)
    matrix = np.zeros((size, size))
    for i, j, top, n_ts in links:
        height = max(top, values[i], values[j])
        for a, b in ((i, j), (j, i)):
            rate = n_ts / counts[a] * eyring(height - values[a], temperature)
            matrix[b, a] += rate
            matrix[a, a] -= rate
    return matrix


def shares(values: list[float], counts: list[int], temperature: float) -> list[float]:
    """Boltzmann shares n·e^(−G/RT), normalised (D171d, e)."""
    rt = R_HARTREE * temperature
    low = min(values)
    weights = [n * math.exp(-(v - low) / rt) for v, n in zip(values, counts, strict=True)]
    total = sum(weights)
    return [w / total for w in weights]


class Relaxation:
    """The master equation of one connected set solved by its symmetric form: with π the
    equilibrium shares, S = π^(−1/2)·K·π^(1/2) is symmetric (detailed balance), so P(t) =
    π^(1/2)·V·e^(Λt)·Vᵀ·π^(−1/2)·P(0)."""

    def __init__(self, matrix: np.ndarray, equilibrium: list[float]):
        self.pi = np.array(equilibrium)
        root = np.sqrt(self.pi)
        symmetric = matrix * root[np.newaxis, :] / root[:, np.newaxis]
        symmetric = (symmetric + symmetric.T) / 2
        rates, vectors = np.linalg.eigh(symmetric)
        order = np.argsort(-rates)  # 0 (equilibrium) first, then ever faster decays
        self.rates = -rates[order]
        self.vectors = vectors[:, order]
        self.root = root
        fastest = float(self.rates[-1]) if len(self.rates) > 1 else 0.0
        slowest = max(RESOLVED * fastest, SMALLEST)
        self.resolved = [float(r) for r in self.rates[1:] if r > slowest]
        self.unresolved = len(self.rates) - 1 - len(self.resolved)

    def populations(self, start: int, time: float) -> np.ndarray:
        weights = self.vectors[start, :] / self.root[start]
        decay = np.exp(-np.maximum(self.rates, 0.0) * time)
        decay[0] = 1.0
        return self.root * (self.vectors @ (decay * weights))

    def can_start_from(self, start: int) -> bool:
        """Whether the solution gives back the pure conformer it starts from. It does not when
        the conformer's share is so small that rounding errors outweigh it."""
        pure = np.eye(len(self.pi))[start]
        return float(np.max(np.abs(self.populations(start, 0.0) - pure))) < WITHIN / 10

    def deviation(self, start: int, time: float) -> float:
        return float(np.max(np.abs(self.populations(start, time) - self.pi)))

    def time_to_equilibrium(self, start: int) -> float | None:
        """The first time after which every population stays within WITHIN of equilibrium;
        None when the set relaxes too slowly to resolve."""
        if self.deviation(start, 0.0) <= WITHIN:
            return 0.0
        if not self.resolved or self.unresolved:
            return None
        slowest, fastest = 1 / min(self.resolved), 1 / max(self.resolved)
        grid = np.logspace(math.log10(fastest) - 3, math.log10(slowest) + 3, 600)
        above = [t for t in grid if self.deviation(start, t) > WITHIN]
        if not above:
            return float(grid[0])
        low = above[-1]
        high = next((t for t in grid if t > low), None)
        if high is None:  # still away from equilibrium at the end: not resolved
            return None
        for _ in range(60):
            middle = math.sqrt(low) * math.sqrt(high)  # low·high can be out of range
            if self.deviation(start, middle) > WITHIN:
                low = middle
            else:
                high = middle
        return high

    def curve(self, start: int, until: float) -> dict[str, Any]:
        fastest = 1 / max(self.resolved)
        times = np.logspace(math.log10(fastest / 100), math.log10(until), CURVE_POINTS)
        rows = [self.populations(start, t) for t in times]
        return {
            "times": [float(t) for t in times],
            "populations": [[float(max(row[i], 0.0)) for row in rows] for i in range(len(self.pi))],
        }


def bottlenecks(
    values: list[float], links: list[tuple[int, int, float, int]], start: int
) -> list[float | None]:
    """D171g: for each conformer, the highest point on the way from `start` whose highest point
    is lowest (a minimax path), or None when no link reaches it."""
    best: list[float | None] = [None] * len(values)
    best[start] = values[start]
    todo = {start}
    while todo:
        here = min(todo, key=lambda i: best[i])
        todo.discard(here)
        for i, j, top, _ in links:
            if here not in (i, j):
                continue
            other = j if here == i else i
            height = max(best[here], top, values[other])
            if best[other] is None or height < best[other] - 1e-15:
                best[other] = height
                todo.add(other)
    return best


# ---------- the result (D171) ----------


def _name_of(node: Node) -> str:
    return node.label or "Untitled node"


def _expand(session: Session, equilibrium: ConformerEquilibrium, notes: list[str]):
    """(node, count) for every live member, each node once; groups count with their members."""
    found: list[tuple[Node, int]] = []
    seen: set[str] = set()
    for entry in equilibrium.members:
        node = session.get(Node, entry["id"])
        if node is not None:
            nodes = [node]
        else:
            group = session.get(GroupNode, entry["id"])
            if group is None:
                notes.append("A member was deleted from the investigation and is left out.")
                continue
            nodes = list(
                session.scalars(select(Node).where(Node.group_id == group.id).order_by(Node.seq))
            )
            if not nodes:
                notes.append(f"Group “{group.label or 'Group'}” has no members.")
        for member in nodes:
            if member.id in seen:
                continue
            seen.add(member.id)
            if member.status in LEFT_OUT:
                notes.append(f"“{_name_of(member)}” is {member.status} and left out.")
                continue
            found.append((member, entry["count"]))
    return found


def check_atoms(nodes: list[Node]) -> str | None:
    """D171a: conformers and their TSs are one molecule: the same atoms and charge."""
    for node in nodes:
        if not node.geometry:
            return f"“{_name_of(node)}” has no structure, so its atoms cannot be compared."
    first = nodes[0]
    atoms = Counter(row[0] for row in first.geometry)
    for node in nodes[1:]:
        other = Counter(row[0] for row in node.geometry)
        if other != atoms:
            return (
                f"Conformers and their TSs must have the same atoms: “{_name_of(first)}” is "
                f"{xyz.formula_of(atoms)}, “{_name_of(node)}” is {xyz.formula_of(other)}."
            )
    charged = [n for n in nodes if n.charge is not None]
    for node in charged[1:]:
        if node.charge != charged[0].charge:
            return (
                f"Conformers and their TSs must have the same charge: “{_name_of(charged[0])}” "
                f"has {charged[0].charge}, “{_name_of(node)}” has {node.charge}."
            )
    return None


def _atoms(session: Session, node: Node, balance: species_service.Balance) -> Counter | None:
    """The atoms of a node with the free species of its balance, or None without structures."""
    if not node.geometry:
        return None
    atoms = Counter(row[0] for row in node.geometry)
    for species_id, count in balance.items():
        species = session.get(Node, species_id)
        if not species.geometry:
            return None
        for element, n in Counter(row[0] for row in species.geometry).items():
            atoms[element] += count * n
    return +atoms


class _NextStepReader:
    """Reads the energies of the next step's TSs, each measured from the lowest conformer and
    balanced by the free species that join or leave on the way to it (D72, D173)."""

    def __init__(
        self,
        session: Session,
        energies: Energies,
        key: LevelKey,
        energy_type: str,
        lowest: dict[str, Any],
        notes: list[str],
    ):
        self.session = session
        self.energies = energies
        self.key = key
        self.energy_type = energy_type
        self.lowest = lowest  # the row of the lowest conformer
        self.notes = notes
        # Every TS, with its free species, must have the atoms of the lowest conformer.
        reference = session.get(Node, lowest["id"])
        self.atoms = Counter(row[0] for row in reference.geometry)
        # The balance of every node that transitions join to the lowest conformer, by node id.
        self.balances = species_service.balances_from(session, lowest["id"])
        # Every TS read so far, by its id, and the balances of those that have a barrier.
        self.nodes: dict[str, Node] = {}
        self.balances_used: list[species_service.Balance] = []

    def read(self, next_ids: list[str]) -> list[dict[str, Any]]:
        """One row for each TS chosen for the next step, each TS once; a group counts with its
        members."""
        rows = []
        for record_id in next_ids:
            nodes = self._nodes_of(record_id)
            if nodes is None:
                self.notes.append("A TS of the next step was deleted and is left out.")
                continue
            for node in nodes:
                if node.id not in self.nodes:
                    self.nodes[node.id] = node
                    rows.append(self._row(node))
        return rows

    def _nodes_of(self, record_id: str) -> list[Node] | None:
        """The node with this id, or the members of the group with it; None when deleted."""
        node = self.session.get(Node, record_id)
        if node is not None:
            return [node]
        group = self.session.get(GroupNode, record_id)
        if group is None:
            return None
        members = select(Node).where(Node.group_id == group.id).order_by(Node.seq)
        return list(self.session.scalars(members))

    def _row(self, node: Node) -> dict[str, Any]:
        row: dict[str, Any] = {
            "id": node.id,
            "label": _name_of(node),
            "value": None,
            "species": [],
            "barrier": None,
            "message": None,
        }
        row["message"] = self._fill_barrier(row, node)
        return row

    def _fill_barrier(self, row: dict[str, Any], node: Node) -> str | None:
        """Fill in the TS's free species, energy and barrier; returns why it has no barrier, or
        None when it has one."""
        if node.status in LEFT_OUT:
            return f"{node.status}, left out"
        if node.role != Role.TRANSITION_STATE:
            self.notes.append(f"“{row['label']}” is not marked as a transition state.")
        if node.id not in self.balances:
            return f"not joined to “{self.lowest['label']}” by transitions"
        balance = self.balances[node.id]
        row["species"] = species_service.describe(self.session, balance)
        if _atoms(self.session, node, balance) != self.atoms:
            return "not the conformers' atoms with its free species"

        value = self.energies.value(node.id, self.key, self.energy_type)
        shown = check_text(value.check, ("W-TEMP",))
        if shown is not None:
            self.notes.append(f"“{row['label']}”: {shown}.")
        if value.value is None:
            return value.message
        added, message = species_service.energy(
            self.session, self.energies, balance, self.key, self.energy_type
        )
        if message is not None:
            return message
        self._note_species_issues(balance)
        row["value"] = value.value + added
        row["barrier"] = row["value"] - self.lowest["value"]
        self.balances_used.append(balance)
        return None

    def _note_species_issues(self, balance: species_service.Balance) -> None:
        """D249: what the free species' calculations say, once per species and issue."""
        for issue in species_service.issues(
            self.session, self.energies, balance, self.key, self.energy_type, ("W-TEMP",)
        ):
            note = f"{issue['message'][0].upper()}{issue['message'][1:]}."
            if note not in self.notes:
                self.notes.append(note)

    def note_standard_state(self) -> None:
        """Note what free species that join or leave mean for the barriers and the rate."""
        note = species_service.standard_state_note(
            self.session, self.energies, self.balances_used, self.key, self.energy_type
        )
        if note is not None:
            self.notes.append(note["message"])
        if any(self.balances_used):
            self.notes.append(
                "Free species join or leave on the way to the next step, so its rate is at the "
                "standard state of the joining species (pseudo-first-order)."
            )


def _next_step(
    session: Session,
    equilibrium: ConformerEquilibrium,
    energies: Energies,
    key: LevelKey,
    states: list[dict[str, Any]],
    pool: list[int],
    interconversion: dict[str, Any] | None,
    temperature: float,
    tolerance: float,
) -> dict[str, Any]:
    """D173: the next step's TSs from the pool of the lowest conformer's set, beside how fast
    that set interconverts. `states` are the rows of the conformers, `pool` the positions in it
    of that set's conformers, lowest first, and `interconversion` that set's relaxation, None
    when the lowest conformer is alone. `tolerance` is the duplicate tolerance (Å, D156).
    Energies in hartree, rates in 1/s, times in s."""
    found: dict[str, Any] = {
        "members": [],
        "pool": None,  # G of the pool from the lowest conformer (≤ 0)
        "effective_barrier": None,
        "rate": None,
        "time": None,  # 1/rate, to set beside the slowest relaxation time
        "interconversion_time": None,
        "interconversion_barrier": None,
        "ratio": None,  # time / interconversion_time
        "ddg": None,  # RT ln ratio
        "faster": None,  # "interconversion" or "next step"
        "message": None,
        "notes": [],
    }
    notes = found["notes"]
    pool_states = [states[i] for i in pool]
    lowest = pool_states[0]

    reader = _NextStepReader(session, energies, key, equilibrium.energy_type, lowest, notes)
    found["members"] = reader.read(equilibrium.next_ids)
    reader.note_standard_state()

    # D328: a TS imported twice counts once, as D156; the values hold the free species.
    with_barrier = [row for row in found["members"] if row["barrier"] is not None]
    counted, twins, dropped = drop_duplicates(
        with_barrier, reader.nodes, tolerance, key.geometry_level_id
    )
    notes.extend(dropped)
    for row in found["members"]:
        if row["id"] in twins:
            kept = reader.nodes[twins[row["id"]]]
            row["barrier"] = None
            row["message"] = f"duplicates “{_name_of(kept)}”, counted once"

    if not found["members"]:
        found["message"] = "Choose the TSs of the step that follows."
        return found
    if not counted:
        found["message"] = "No TS of the next step has a value here."
        return found
    _add_next_step_rate(found, counted, pool_states, temperature)
    if found["time"] is None:
        found["message"] = (
            "The next step's effective barrier is too far from zero at this temperature for a "
            "time to be computed."
        )
        return found
    if interconversion is None:
        found["message"] = (
            f"No conformer is joined to “{lowest['label']}” by a computed TS, so how fast they "
            "interconvert is not known."
        )
        return found
    if interconversion["slowest"] is None or interconversion["unresolved"]:
        found["message"] = (
            f"The slowest relaxation in the set of “{lowest['label']}” is not resolved, so how "
            "fast its conformers interconvert is not known."
        )
        return found
    _compare_with_interconversion(found, interconversion["slowest"], pool_states, temperature)
    return found


def _add_next_step_rate(
    found: dict[str, Any],
    counted: list[dict[str, Any]],
    pool_states: list[dict[str, Any]],
    temperature: float,
) -> None:
    """The effective barrier from the pool over all the `counted` TSs together, and the rate
    and time it gives."""
    rt = R_HARTREE * temperature
    # The pool: the conformers of the lowest one's set, weighted as their populations.
    lowest = pool_states[0]["value"]
    found["pool"] = -rt * math.log(
        sum(state["count"] * math.exp(-(state["value"] - lowest) / rt) for state in pool_states)
    )
    # Curtin–Hammett: every TS reached from the pool counts, as a Boltzmann sum.
    lowest_barrier = min(row["barrier"] for row in counted)
    total = sum(math.exp(-(row["barrier"] - lowest_barrier) / rt) for row in counted)
    found["effective_barrier"] = lowest_barrier - rt * math.log(total) - found["pool"]
    found["rate"] = eyring(found["effective_barrier"], temperature)
    found["time"] = _time(found["rate"])
    if found["time"] is None:
        found["rate"] = None


def _compare_with_interconversion(
    found: dict[str, Any],
    interconversion_time: float,
    pool_states: list[dict[str, Any]],
    temperature: float,
) -> None:
    """Set the time of the next step beside the time the pool's conformers take to
    interconvert, and say which of the two is faster."""
    found["interconversion_time"] = interconversion_time
    barriers = [state["effective_barrier"] for state in pool_states]
    found["interconversion_barrier"] = max((b for b in barriers if b is not None), default=None)
    found["ratio"] = found["time"] / found["interconversion_time"]
    orders = math.log(found["time"]) - math.log(found["interconversion_time"])
    found["ddg"] = R_HARTREE * temperature * orders
    found["faster"] = "interconversion" if found["ratio"] > 1 else "next step"


def _empty_result(
    equilibrium: ConformerEquilibrium, settings: app_settings.Settings, temperature: float
) -> dict[str, Any]:
    """The result before anything is computed; what stays empty could not be."""
    return {
        "status": "ok",
        "message": None,
        "level": equilibrium.level,
        "level_label": None,
        "energy_type": equilibrium.energy_type,
        "temperature": temperature,
        "temperature_from_settings": equilibrium.temperature is None,
        "cutoff": settings.qh_cutoff,
        "standard_state": settings.standard_state,
        "job_temperatures": [],  # D160: of the frequency jobs H and G are read from
        "unit": settings.energy_unit,
        "lowest_id": None,
        "start_id": None,
        "conformers": [],
        "barriers": [],
        "sets": [],
        "next_step": None,  # D173
        "notes": [],
    }


def _problem_with_members(
    members: list[tuple[Node, int]], notes: list[str]
) -> tuple[str, str] | None:
    """The status and message when there is nothing to compute for these members, or None. A
    conformer the user has not marked as a minimum is only noted."""
    conformers = [node for node, _ in members if node.role != Role.TRANSITION_STATE]
    if len(conformers) < 2:
        return "incomplete", "Add at least two conformers (and the TSs between them)."
    for node in conformers:
        if node.role != Role.MINIMUM:
            notes.append(
                f"“{_name_of(node)}” is not marked as a minimum; it counts as a conformer."
            )
    refused = check_atoms([node for node, _ in members])
    if refused:
        return "refused", refused
    return None


def _read_values(
    equilibrium: ConformerEquilibrium,
    members: list[tuple[Node, int]],
    energies: Energies,
    key: LevelKey,
    notes: list[str],
) -> tuple[list[dict[str, Any]], list[str], set[float]]:
    """One row for every member that has a value; the conformers without one, each with the
    reason; and the temperatures of the frequency jobs. A TS without a value is only noted,
    because the result can do without it."""
    rows: list[dict[str, Any]] = []
    missing = []
    job_temperatures = set()
    for node, count in members:
        name = _name_of(node)
        is_ts = node.role == Role.TRANSITION_STATE
        value = energies.value(node.id, key, equilibrium.energy_type)
        # D154: what the frequency job says against the node's role. D160: a job at another
        # temperature (W-TEMP) is noted once for all members, by `_note_energy_type`.
        shown = check_text(value.check, ("W-TEMP",))
        if shown is not None:
            notes.append(f"“{name}”: {shown}.")
        if value.details.get("job_temperature") is not None:
            job_temperatures.add(value.details["job_temperature"])
        if value.value is not None:
            rows.append(
                {
                    "id": node.id,
                    "label": name,
                    "is_ts": is_ts,
                    "count": count,
                    "value": value.value,
                    "check": value.check,
                }
            )
        elif is_ts:
            notes.append(
                f"“{name}” has no {equilibrium.energy_type} at this level "
                f"({value.message}), so it joins no conformers."
            )
        else:
            missing.append(f"“{name}” ({value.message})")
    return rows, missing, job_temperatures


def _note_energy_type(
    energy_type: str, job_temperatures: list[float], temperature: float, notes: list[str]
) -> None:
    """Note what the energy type leaves out: E the thermal correction, H and G the analysis's
    own temperature when the frequency jobs ran at another one."""
    if energy_type == "E":
        notes.append("E is the electronic energy, with no thermal correction.")
    elif energy_type in ("H", "G"):
        other = [t for t in job_temperatures if not same_temperature(t, temperature)]
        if other:
            notes.append(
                f"W-TEMP: {energy_type} is read from the files at the job "
                f"temperature ({temperatures_text(other)}); only the Boltzmann factors and "
                f"rates use {temperature:g} K. G_qh is recomputed at {temperature:g} K."
            )


def _connected_sets(size: int, links: list[tuple[int, int, float, int]]) -> list[list[int]]:
    """The positions 0 to `size` − 1 divided into sets, so that links lead from any position of
    a set to every other one of it and never to another set."""
    # A union–find: each position points to another one of its set, up to the set's root, which
    # points to itself.
    parent = list(range(size))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]  # a shorter way for the next search
            i = parent[i]
        return i

    for first, second, _, _ in links:
        parent[root(first)] = root(second)
    sets: dict[int, list[int]] = {}
    for i in range(size):
        sets.setdefault(root(i), []).append(i)
    return list(sets.values())


class _Network:
    """The conformers of an equilibrium and the TSs between them (D171b).

    `conformers` and `barriers` are the rows the result shows; the methods add to them what
    they compute, and to `notes` what the reader should know. Everywhere else a conformer is
    its position in `conformers`. The steps come in the order `result` calls them."""

    def __init__(
        self,
        session: Session,
        rows: list[dict[str, Any]],
        twins: dict[str, str],
        temperature: float,
        notes: list[str],
    ):
        self.session = session
        self.twins = twins  # {id of a duplicate that was dropped: id of the node kept for it}
        self.temperature = temperature
        self.notes = notes
        self.conformers = [row for row in rows if not row["is_ts"]]
        self.barriers = [row for row in rows if row["is_ts"]]
        self.position = {row["id"]: i for i, row in enumerate(self.conformers)}
        self.values = [row["value"] for row in self.conformers]
        self.counts = [row["count"] for row in self.conformers]
        self.lowest = min(range(len(self.conformers)), key=lambda i: self.values[i])
        # What `join_by_ts` finds: the two conformers each TS joins, by the TS's id, and the
        # same as links for `rate_matrix` and `bottlenecks`.
        self.joined_by: dict[str, tuple[int, int]] = {}
        self.links: list[tuple[int, int, float, int]] = []

    # ---------- which conformers are joined ----------

    def conformer(self, node_id: str | None) -> int | None:
        """The conformer this node is, or was dropped as a duplicate of; None for any other."""
        return self.position.get(self.twins.get(node_id, node_id))

    def _conformer_at(self, record_id: str) -> int | None:
        """D171b: the conformer an edge end stands for: the node, or a group's representative
        (EN-7)."""
        group = self.session.get(GroupNode, record_id)
        if group is not None:
            return self.conformer(group.representative_id)
        return self.conformer(record_id)

    def join_by_ts(self) -> None:
        """D171b: a TS joins the two conformers it has edges to; any other TS joins none."""
        for barrier in self.barriers:
            ends = self._conformers_beside(barrier["id"])
            barrier["joins"] = sorted(self.conformers[i]["id"] for i in ends)
            if len(ends) != 2:
                self.notes.append(
                    f"“{barrier['label']}” has edges to {len(ends)} of the conformers, not two, "
                    "so it joins none."
                )
                continue
            first, second = sorted(ends)
            self.joined_by[barrier["id"]] = (first, second)
            self.links.append((first, second, barrier["value"], barrier["count"]))

    def _conformers_beside(self, ts_id: str) -> set[int]:
        """The conformers at the other end of the TS's edges."""
        found: set[int] = set()
        for transition in transition_service.touching(self.session, [ts_id]):
            if transition.status in LEFT_OUT:
                continue
            other_id = transition.source_id
            if other_id == ts_id:
                other_id = transition.target_id
            conformer = self._conformer_at(other_id)
            if conformer is not None:
                found.add(conformer)
        return found

    def note_direct_edges(self) -> None:
        """Q53: an edge drawn straight from one conformer to another has no barrier, so it joins
        nothing. Say so for each two that no TS joins, once."""
        joined = set(self.joined_by.values())
        noted: set[tuple[int, int]] = set()
        for transition in transition_service.touching(self.session, list(self.position)):
            pair = self._directly_joined(transition)
            if pair is None or pair in joined or pair in noted:
                continue
            noted.add(pair)
            first, second = pair
            self.notes.append(
                f"“{self.conformers[first]['label']}” and “{self.conformers[second]['label']}” "
                "are joined only by a direct edge (no TS, D53), so no exchange is computed "
                "between them."
            )

    def _directly_joined(self, transition: Transition) -> tuple[int, int] | None:
        """The two conformers at the ends of an edge, in order; None when an end is a TS or
        something else, or both are the same conformer."""
        if transition.status in LEFT_OUT:
            return None
        for end_id in (transition.source_id, transition.target_id):
            if transition_service.is_ts(transition_service.endpoint(self.session, end_id)):
                return None
        source = self._conformer_at(transition.source_id)
        target = self._conformer_at(transition.target_id)
        if source is None or target is None or source == target:
            return None
        return min(source, target), max(source, target)

    # ---------- populations and rates (D171d, D171e) ----------

    def add_populations(self) -> None:
        """Each conformer's energy above the lowest and its share at equilibrium in %."""
        population = shares(self.values, self.counts, self.temperature)
        for conformer, share in zip(self.conformers, population, strict=True):
            conformer["relative"] = conformer["value"] - self.values[self.lowest]
            conformer["population"] = 100.0 * share
            # Filled in with the conformer's set, by `describe_set`.
            conformer["set"] = None
            conformer["effective_barrier"] = None
            conformer["barrier_from_id"] = None

    def add_rates(self) -> None:
        """Each TS's energy above the lowest conformer and, when it joins two conformers, its
        barrier, rate and half-life from either side."""
        for barrier in self.barriers:
            barrier["relative"] = barrier["value"] - self.values[self.lowest]
            barrier["directions"] = []
            if barrier["id"] not in self.joined_by:
                continue
            first, second = self.joined_by[barrier["id"]]
            height = max(barrier["value"], self.values[first], self.values[second])
            if height > barrier["value"]:
                self._note_below_conformer(barrier, height)
            barrier["directions"] = [
                self._direction(barrier, height, first, second),
                self._direction(barrier, height, second, first),
            ]

    def _note_below_conformer(self, barrier: dict[str, Any], height: float) -> None:
        """Note a TS below a conformer it joins, and that it counts at `height` instead."""
        first, second = self.joined_by[barrier["id"]]
        below = first if self.values[first] == height else second
        self.notes.append(
            f"“{barrier['label']}” is {(height - barrier['value']) / HARTREE_PER_KCAL:.2f} "
            f"kcal/mol below “{self.conformers[below]['label']}”, so it counts at that "
            "conformer's energy (ΔG‡ 0 from there)."
        )

    def _direction(
        self, barrier: dict[str, Any], height: float, start: int, end: int
    ) -> dict[str, Any]:
        """The way over a TS at `height` from one of its conformers to the other."""
        energy = height - self.values[start]
        rate = barrier["count"] / self.counts[start] * eyring(energy, self.temperature)
        return {
            "from_id": self.conformers[start]["id"],
            "to_id": self.conformers[end]["id"],
            "barrier": energy,
            "rate": rate,
            "half_life": _time(rate, math.log(2)),
        }

    # ---------- the sets of joined conformers (D171f, D171g) ----------

    def connected_sets(self) -> list[list[int]]:
        """The conformers in sets joined by TSs: the lowest conformer's set first, then by the
        lowest energy in each."""
        sets = _connected_sets(len(self.conformers), self.links)
        return sorted(
            sets,
            key=lambda members: (
                self.lowest not in members,
                min(self.values[i] for i in members),
            ),
        )

    def describe_set(self, number: int, members: list[int], start: int | None) -> dict[str, Any]:
        """The entry of one set of conformers: how fast it relaxes, from the chosen `start` when
        that is in the set. Its conformers get the set's number and their barriers."""
        for i in members:
            self.conformers[i]["set"] = number
        self._add_effective_barriers(members)
        entry: dict[str, Any] = {
            "conformer_ids": [self.conformers[i]["id"] for i in members],
            "start_id": None,
            "start_chosen": False,
            "relaxation_times": [],
            "unresolved": 0,
            "slowest": None,
            "equilibrium_time": None,
            "curve": None,
        }
        if len(members) > 1:
            self._add_relaxation(entry, members, start)
        return entry

    def _add_effective_barriers(self, members: list[int]) -> None:
        """D171g: the height each conformer of the set is reached over from its lowest one."""
        lowest = min(members, key=lambda i: self.values[i])
        heights = bottlenecks(self.values, self.links, lowest)
        for i in members:
            if i != lowest and heights[i] is not None:
                self.conformers[i]["effective_barrier"] = heights[i] - self.values[lowest]
                self.conformers[i]["barrier_from_id"] = self.conformers[lowest]["id"]

    def _add_relaxation(self, entry: dict[str, Any], members: list[int], start: int | None) -> None:
        """D171f: the set's relaxation times, the time it takes to reach equilibrium and the
        populations until then."""
        solved, place = self._solve(members)
        entry["start_chosen"] = start in place
        if solved is None:
            highest = max(members, key=lambda i: self.values[i])
            entry["start_id"] = self.conformers[start if start in place else highest]["id"]
            self._note_too_high(members)
            return
        entry["relaxation_times"] = [1 / rate for rate in solved.resolved]
        entry["unresolved"] = solved.unresolved
        entry["slowest"] = 1 / min(solved.resolved) if solved.resolved else None

        # A112: from the chosen start, else from the start that takes longest, which is one
        # whose time could not be resolved when there is one.
        times = {
            i: solved.time_to_equilibrium(place[i])
            for i in ([start] if start in place else members)
        }
        first = max(times, key=lambda i: math.inf if times[i] is None else times[i])
        entry["start_id"] = self.conformers[first]["id"]
        self._note_unresolved(solved, first)
        if not all(solved.can_start_from(place[i]) for i in times):
            self._note_too_high(members)
            return
        entry["equilibrium_time"] = time = times[first]
        if solved.resolved:
            # Without a time to equilibrium, or when it starts there, the slowest relaxation
            # says how long the curve must be.
            until = 10 * time if time else 10 * entry["slowest"]
            entry["curve"] = solved.curve(place[first], until)

    def _note_unresolved(self, solved: Relaxation, first: int) -> None:
        """Note the relaxation that is too slow to resolve, if any, in the set of `first`."""
        if not solved.unresolved:
            return
        slow = (
            "more than 10¹² times slower than the fastest and is not resolved"
            if solved.resolved
            else "too slow for a time to be computed"
        )
        self.notes.append(
            f"Some relaxation in the set of “{self.conformers[first]['label']}” is {slow}."
        )

    def _note_too_high(self, members: list[int]) -> None:
        """Note that the set's energies lie too far apart for its time to equilibrium."""
        lowest = min(members, key=lambda i: self.values[i])
        highest = max(members, key=lambda i: self.values[i])
        self.notes.append(
            f"“{self.conformers[highest]['label']}” lies too far above "
            f"“{self.conformers[lowest]['label']}” at {self.temperature:g} K for the time to "
            "equilibrium of their set to be computed."
        )

    def _solve(self, members: list[int]) -> tuple[Relaxation | None, dict[int, int]]:
        """The solved kinetics of one set, None when a share in it is out of range, and the
        place in it of each of its conformers."""
        place = {i: k for k, i in enumerate(members)}
        values = [self.values[i] for i in members]
        counts = [self.counts[i] for i in members]
        links = [
            (place[first], place[second], top, count)
            for first, second, top, count in self.links
            if first in place
        ]
        equilibrium = shares(values, counts, self.temperature)
        if min(equilibrium) < SMALLEST:
            return None, place
        matrix = rate_matrix(values, counts, links, self.temperature)
        return Relaxation(matrix, equilibrium), place

    def note_separate_sets(self, others: list[list[int]]) -> None:
        """Name the conformers that no path of TSs joins to the lowest one."""
        if not others:
            return
        names = ", ".join(f"“{self.conformers[i]['label']}”" for members in others for i in members)
        self.notes.append(
            f"No computed path of TSs joins {names} to “{self.conformers[self.lowest]['label']}”: "
            "their shares come from the energies alone, and how fast they exchange is not known."
        )


def result(
    session: Session,
    equilibrium: ConformerEquilibrium,
    settings: app_settings.Settings | None = None,
) -> dict[str, Any]:
    """The populations, rates and relaxation of a saved conformer equilibrium. When they cannot
    be computed, "status" is "incomplete", "refused" or "n/a", "message" says why and the rest
    holds what was found until then."""
    settings = settings or thermo_settings.settings(session)  # D159: the investigation's
    temperature = equilibrium.temperature or settings.qh_temperature
    found = _empty_result(equilibrium, settings, temperature)
    notes: list[str] = found["notes"]

    def stop(status: str, message: str) -> dict[str, Any]:
        found["status"] = status
        found["message"] = message
        return found

    members = _expand(session, equilibrium, notes)
    problem = _problem_with_members(members, notes)
    if problem is not None:
        return stop(*problem)
    if equilibrium.level is None:
        return stop("incomplete", "Choose a level of theory.")
    key = LevelKey.decode(equilibrium.level)
    gone = level_gone(session, key)  # D251: also a level no calculation is at any more
    if gone is not None:
        return stop("n/a", gone)
    found["level_label"] = key_label(session, key)

    # EN-3: one level and type, no fallback; G_qh at this analysis's temperature (S4).
    energies = Energies(session, settings, temperature=temperature)
    rows, missing, job_temperatures = _read_values(equilibrium, members, energies, key, notes)
    if equilibrium.energy_type in ("H", "G"):
        found["job_temperatures"] = distinct_temperatures(job_temperatures)
    if missing:
        return stop("n/a", f"No {equilibrium.energy_type} at this level for {', '.join(missing)}.")
    rows, twins, dropped = drop_duplicates(
        rows,
        {node.id: node for node, _ in members},
        settings.duplicate_tolerance,
        key.geometry_level_id,
    )
    notes.extend(dropped)
    _note_energy_type(equilibrium.energy_type, found["job_temperatures"], temperature, notes)

    network = _Network(session, rows, twins, temperature, notes)
    found["lowest_id"] = network.conformers[network.lowest]["id"]
    network.join_by_ts()
    network.note_direct_edges()
    network.add_populations()
    network.add_rates()

    start = network.conformer(equilibrium.start_id)
    if start is not None:
        found["start_id"] = network.conformers[start]["id"]
    elif equilibrium.start_id is not None:
        notes.append("The start conformer is not one of the conformers; the slowest start is used.")
    sets = network.connected_sets()
    found["sets"] = [network.describe_set(i, members, start) for i, members in enumerate(sets)]
    network.note_separate_sets(sets[1:])
    factor = _exp(HARTREE_PER_KCAL / (R_HARTREE * temperature))
    shown = f"{factor:.1f}" if factor < math.inf else "more than 10³⁰⁰"  # below 0.71 K
    notes.append(
        f"An error of 1 kcal/mol in a ΔG changes a ratio by a factor of {shown} at "
        f"{temperature:g} K, and a rate by the same factor."
    )

    if equilibrium.next_ids:
        pool = sorted(sets[0], key=lambda i: network.values[i])  # the lowest conformer's set
        found["next_step"] = _next_step(
            session,
            equilibrium,
            energies,
            key,
            network.conformers,
            pool,
            found["sets"][0] if len(pool) > 1 else None,
            temperature,
            settings.duplicate_tolerance,
        )
    found["conformers"] = network.conformers
    found["barriers"] = network.barriers
    return found
