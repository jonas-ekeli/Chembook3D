"""Node rules (docs/spec/02 §3): identity is the geometry, coordinates may be edited in place
only while a node has no calculations (ID-4), otherwise an edit creates a derived node
(ID-5, D23). Every change is written to the history in the same transaction."""

import math
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from chembook3d import xyz
from chembook3d.models import (
    AlignmentSetAtoms,
    Branch,
    Calculation,
    GroupNode,
    Node,
    NodeKind,
    ReactionStep,
    Role,
    Status,
    StericProfile,
    StericProfileAtoms,
    SubInvestigation,
    TransitionSpecies,
)
from chembook3d.services import concentrations, history, sterics, transitions
from chembook3d.services.records import RecordError, finite
from chembook3d.services.steps import step_of_record

EDITABLE_FIELDS = (
    "label",
    "role",
    "charge",
    "multiplicity",
    "status",
    "tags",
    "notes",
    "step_id",
    "branch_id",
    "concentration",  # D160: a free species only
)
# Canvas positions and the saved 3D orientation: how a node is shown, not recorded in history.
LAYOUT_FIELDS = ("pos_x", "pos_y", "view_rotation")
DERIVED_NODE_OFFSET = 60.0
MAX_CHARGE = 1000  # D329, either sign
MAX_MULTIPLICITY = 1000
# D243: how far apart two coordinates may be and still be the same atom moved to another line
# (the xyz text keeps 8 decimals).
SAME_ATOM = 1e-5


class NodeError(RecordError):
    pass


class NodeNotFound(LookupError):
    pass


def _geometry_from_atoms(atoms: list[xyz.Atom]) -> list[list[Any]]:
    return [[a.element, a.x, a.y, a.z] for a in atoms]


def atoms_of(node: Node) -> list[xyz.Atom]:
    return [xyz.Atom(e, x, y, z) for e, x, y, z in (node.geometry or [])]


def calculation_counts(session: Session) -> dict[str, int]:
    """Each node's own calculations (IRC parts left out, as `calculation_count(own=True)`), for
    every node in one query; a node with none is missing."""
    query = (
        select(Calculation.node_id, func.count())
        .where(Calculation.irc_part.is_(None))
        .group_by(Calculation.node_id)
    )
    return {node_id: count for node_id, count in session.execute(query).all()}


def calculation_count(session: Session, node_id: str, own: bool = False) -> int:
    """Every calculation on the node, its IRC parts (D131) included: they are deleted with it and
    belong to its geometry. With `own`, only the node's own calculations, as its panel lists."""
    query = select(func.count()).select_from(Calculation).where(Calculation.node_id == node_id)
    if own:
        query = query.where(Calculation.irc_part.is_(None))
    return session.scalar(query) or 0


def snapshot(node: Node) -> dict[str, Any]:
    return {
        "label": node.label,
        "kind": node.kind,
        "role": node.role,
        "charge": node.charge,
        "multiplicity": node.multiplicity,
        "status": node.status,
        "tags": list(node.tags),
        "notes": node.notes,
        "geometry": node.geometry,
        "derived_from_id": node.derived_from_id,
        "step_id": node.step_id,
        "branch_id": node.branch_id,
        "group_id": node.group_id,
        "path_edge_id": node.path_edge_id,
        "concentration": node.concentration,
        "reported": list(node.reported),
    }


def _validate_link(session: Session, node: Node | None, field: str, value: Any) -> Any:
    """FR-STEP-02: at most one step. P5, FR-BR-03: at most one branch, set only by the user.
    Group members keep and change their branch like any node (D66)."""
    if value is None:
        return None
    if node is not None and node.kind == NodeKind.SPECIES:
        raise NodeError("A free species has no reaction step or branch (D69)")
    if not isinstance(value, str):
        raise NodeError(f"{field} must be an id")
    model = ReactionStep if field == "step_id" else Branch
    if session.get(model, value) is None:
        raise NodeError("unknown reaction step" if field == "step_id" else "unknown branch")
    return value


def _canvas(session: Session, node: Node, value: Any) -> str | None:
    """D193: a new node goes on the canvas that is open: the main one (None) or a
    sub-investigation's. A free species is on none."""
    if value is None:
        return None
    if node.kind == NodeKind.SPECIES:
        raise NodeError("A free species is not drawn on any canvas (D69)")
    if not isinstance(value, str) or session.get(SubInvestigation, value) is None:
        raise NodeError("unknown sub-investigation")
    return value


def _concentration(node: Node, value: Any) -> dict[str, Any] | None:
    """D160: only a free species has a concentration of its own."""
    if value is not None and node.kind != NodeKind.SPECIES:
        raise NodeError("Only a free species has a concentration (D160)")
    try:
        return concentrations.clean(value)
    except concentrations.Invalid as exc:
        raise NodeError(str(exc)) from exc


def _validate(field: str, value: Any) -> Any:
    if field == "label" or field == "notes":
        if not isinstance(value, str):
            raise NodeError(f"{field} must be text")
        return value
    if field == "role":
        if value not in {r.value for r in Role}:
            raise NodeError(f"unknown role '{value}'")
        return value
    if field == "status":
        if value not in {s.value for s in Status}:
            raise NodeError(f"unknown status '{value}'")
        return value
    if field == "charge":
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            raise NodeError("charge must be a whole number")
        if value is not None and abs(value) > MAX_CHARGE:
            raise NodeError(f"charge must be from -{MAX_CHARGE} to {MAX_CHARGE}")
        return value
    if field == "multiplicity":
        if value is not None and (
            not isinstance(value, int) or isinstance(value, bool) or value < 1
        ):
            raise NodeError("multiplicity must be a whole number of at least 1")
        if value is not None and value > MAX_MULTIPLICITY:
            raise NodeError(f"multiplicity must be at most {MAX_MULTIPLICITY}")
        return value
    if field == "tags":
        if not isinstance(value, list) or not all(isinstance(t, str) and t for t in value):
            raise NodeError("tags must be a list of non-empty text labels")
        return list(dict.fromkeys(t.strip() for t in value))  # unique, in order
    if field == "view_rotation":
        return _rotation(value)
    if field in LAYOUT_FIELDS:
        if not finite(value):
            raise NodeError(f"{field} must be a number")
        return float(value)
    raise NodeError(f"'{field}' cannot be edited")


def _rotation(value: Any) -> list[float] | None:
    """A unit quaternion [x, y, z, w], normalised here, or None for the default orientation."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 4 or not all(finite(v) for v in value):
        raise NodeError("view_rotation must be a quaternion [x, y, z, w]")
    length = math.hypot(*value)  # no overflow for huge parts
    if length < 1e-9:
        raise NodeError("view_rotation must not be zero")
    return [float(v) / length for v in value]


def get(session: Session, node_id: str) -> Node:
    node = session.get(Node, node_id)
    if node is None:
        raise NodeNotFound(node_id)
    return node


def list_nodes(session: Session, with_calculations: bool = False) -> list[Node]:
    """Every node in canvas order. `with_calculations` loads their calculations and results
    in two more queries, for callers that read them for every node (warnings, the canvas):
    loaded one node at a time they cost two queries per node."""
    query = select(Node).order_by(Node.seq)
    if with_calculations:
        query = query.options(selectinload(Node.calculations).selectinload(Calculation.result))
    return list(session.scalars(query))


def create(session: Session, fields: dict[str, Any], xyz_text: str | None = None) -> Node:
    """FR-NODE-01: no field is required. New nodes start as planned."""
    node = Node()
    kind = fields.pop("kind", NodeKind.NODE)
    if kind not in {k.value for k in NodeKind}:
        raise NodeError(f"unknown kind '{kind}'")
    node.kind = kind
    for field, value in fields.items():
        if field in ("step_id", "branch_id"):
            setattr(node, field, _validate_link(session, node, field, value))
        elif field == "canvas_id":
            node.canvas_id = _canvas(session, node, value)
        elif field == "concentration":
            node.concentration = _concentration(node, value)
        else:
            setattr(node, field, _validate(field, value))
    if xyz_text is not None and xyz_text.strip():
        node.geometry = _geometry_from_atoms(xyz.parse_xyz(xyz_text))
    session.add(node)
    session.flush()
    history.record(session, "node", node.id, "create", new=snapshot(node))
    return node


def update(session: Session, node_id: str, changes: dict[str, Any]) -> Node:
    node = get(session, node_id)
    for field, value in changes.items():
        if field == "canvas_id":
            raise NodeError("A node changes canvas with Move to… (D193), not by editing it")
        if field not in EDITABLE_FIELDS and field not in LAYOUT_FIELDS:
            raise NodeError(f"'{field}' cannot be edited")
        if field in ("step_id", "branch_id"):
            value = _validate_link(session, node, field, value)
        elif field == "concentration":
            value = _concentration(node, value)
        else:
            value = _validate(field, value)
        old = getattr(node, field)
        if old == value:
            continue
        setattr(node, field, value)
        if field in EDITABLE_FIELDS:
            history.record(
                session,
                "node",
                node.id,
                "update",
                field,
                list(old) if field == "tags" else old,
                value,
            )
    session.flush()
    return node


@dataclass
class GeometryResult:
    node: Node
    derived: bool  # True when a new node was created (ID-5)


def set_geometry(
    session: Session, node_id: str, xyz_text: str, new_node: bool = False
) -> GeometryResult:
    """Save edited coordinates. Invalid text raises xyz.XyzParseError and changes nothing.
    Empty text removes the coordinates of a node with no calculations (D90). With `new_node`
    (D139), the coordinates always become a new node derived from this one."""
    node = get(session, node_id)
    if not xyz_text.strip():
        if new_node:
            raise NodeError("A new node needs coordinates")
        return GeometryResult(clear_geometry(session, node), derived=False)
    geometry = _geometry_from_atoms(xyz.parse_xyz(xyz_text))

    if not new_node and calculation_count(session, node.id) == 0:  # ID-4: edit in place
        edit_in_place(session, node, geometry)
        return GeometryResult(node, derived=False)

    return GeometryResult(derive(session, node, geometry), derived=True)


def edit_in_place(session: Session, node: Node, geometry: list[list[Any]]) -> None:
    """ID-4: new coordinates on a node with no calculations, in the history. When they are the
    same atoms in another order (D243: renumbered by Match atoms, or that change restored from
    the history), the node's atoms in alignment sets and steric profiles follow them."""
    if node.geometry == geometry:
        return
    order = reordering(node.geometry, geometry)
    history.record(session, "node", node.id, "update", "geometry", node.geometry, geometry)
    if order is None:
        node.geometry = geometry
    else:
        _renumber_atom_lists(session, node, geometry, order)
    session.flush()


def use_calculation_geometry(session: Session, node: Node, calculation: Calculation) -> bool:
    """D308: the calculation's final structure becomes the node's geometry, so the node's
    geometry level and energies follow it. Not an ID-4/ID-5 edit: the structure is one of the
    node's own calculations (as in D305), so no derived node. Refused for a calculation on
    another node, with no structure, or with other atoms. False when the node already has it."""
    if calculation.node_id != node.id:
        raise NodeError("That calculation is not on this node")
    rows = calculation.geometry
    if not rows:
        raise NodeError("That calculation has no structure to use")
    if not node.geometry or [r[0] for r in rows] != [r[0] for r in node.geometry]:
        raise NodeError("That calculation's atoms are not the node's atoms")
    if node.geometry == rows:
        return False
    history.record(session, "node", node.id, "update", "geometry", node.geometry, rows)
    node.geometry = rows
    session.flush()
    return True


def reordering(old: list[list[Any]] | None, new: list[list[Any]]) -> list[int] | None:
    """D243: for each atom of `new` (0-based) the atom of `old` it is, when `new` is `old`'s
    atoms in another order (same element, coordinates within SAME_ATOM); otherwise None."""
    if not old or len(old) != len(new):
        return None
    free: dict[str, list[int]] = {}
    for j, row in enumerate(old):
        free.setdefault(row[0], []).append(j)
    order = []
    for row in new:
        candidates = free.get(row[0], [])
        hit = next(
            (
                j
                for j in candidates
                if all(abs(a - b) <= SAME_ATOM for a, b in zip(old[j][1:4], row[1:4], strict=True))
            ),
            None,
        )
        if hit is None:
            return None
        candidates.remove(hit)
        order.append(hit)
    return None if order == list(range(len(order))) else order


def _renumber_atom_lists(
    session: Session, node: Node, geometry: list[list[Any]], order: list[int]
) -> None:
    """D243: the node takes `geometry`, its atoms in another order, and its 1-based atom numbers
    in alignment sets (D80) and steric profiles (D81) move with the atoms. Neither list is in
    the history (A31, A32). A steric result that was up to date stays so: the same atoms bury
    the same volume, whatever their numbers."""
    number = {old + 1: new + 1 for new, old in enumerate(order)}

    def moved(atoms: list[Any]) -> list[Any]:
        return [number.get(a, a) for a in atoms]

    for entry in session.scalars(
        select(AlignmentSetAtoms).where(AlignmentSetAtoms.node_id == node.id)
    ):
        entry.atoms = moved(entry.atoms)
    current = []
    for entry in session.scalars(
        select(StericProfileAtoms).where(StericProfileAtoms.node_id == node.id)
    ):
        profile = session.get(StericProfile, entry.profile_id)
        if profile is not None and entry.result is not None:
            if sterics.stale_reason(profile, entry, node) is None:
                current.append((profile, entry))
        for field in sterics.ATOM_LISTS:
            setattr(entry, field, moved(getattr(entry, field)))
    node.geometry = geometry
    for profile, entry in current:
        entry.result_inputs = sterics.inputs(profile, entry, node)


def derive(
    session: Session, node: Node, geometry: list[list[Any]], label: str | None = None
) -> Node:
    """ID-5: the original keeps its geometry and calculations; the edit becomes a new node."""
    derived = Node(
        label=label or (f"{node.label} (derived)" if node.label else "derived"),
        kind=node.kind,
        role=node.role,
        charge=node.charge,
        multiplicity=node.multiplicity,
        status=Status.PLANNED,
        tags=[t for t in node.tags if t != "optimization-incomplete"],
        geometry=geometry,
        derived_from_id=node.id,
        # The derived node starts at the same place in the mechanism; the user can move it.
        step_id=step_of_record(session, node),  # D348
        branch_id=node.branch_id,
        # D193: on its parent's canvas, beside it; a group member's on its group's.
        canvas_id=node.canvas_id,
        pos_x=node.pos_x + DERIVED_NODE_OFFSET,
        pos_y=node.pos_y + DERIVED_NODE_OFFSET,
        view_rotation=node.view_rotation,
        concentration=node.concentration,  # D160: the same species
    )
    session.add(derived)
    session.flush()
    history.record(session, "node", derived.id, "create", new=snapshot(derived))
    return derived


def clear_geometry(session: Session, node: Node) -> Node:
    """D90: a node with no calculations can go back to having no coordinates, recorded in the
    history like any edit. A node with calculations keeps its coordinates: they are the
    geometry its calculations belong to (ID-4, ID-5)."""
    if calculation_count(session, node.id) > 0:
        raise NodeError(
            "This node has calculations, so its coordinates cannot be removed: they are the "
            "geometry its calculations were run on"
        )
    if node.geometry is not None:
        history.record(session, "node", node.id, "update", "geometry", node.geometry, None)
        node.geometry = None
        session.flush()
    return node


def delete(session: Session, node_id: str) -> dict[str, Any]:
    """Delete a node, its calculations and the transitions touching it. The API lists all of
    them for confirmation first (INV-7, P3, NFR-UX-01); no other edge is rewired."""
    node = get(session, node_id)
    edges = transitions.touching(session, [node.id])
    attached = session.scalars(
        select(TransitionSpecies).where(TransitionSpecies.species_id == node.id)
    ).all()
    removed = {
        "node": node.id,
        "calculations": calculation_count(session, node.id),
        "transitions": [t.id for t in edges],
        # D69: a free species is taken off the transitions it joins or leaves on.
        "species_on": [e.transition_id for e in attached],
    }
    for entry in attached:
        transition = entry.transition
        before = transitions.snapshot(transition)["species"]
        transition.species.remove(entry)
        session.flush()
        after = transitions.snapshot(transition)["species"]
        history.record(session, "transition", transition.id, "update", "species", before, after)
    transitions.remove(session, edges)
    if node.group_id is not None:
        group = session.get(GroupNode, node.group_id)
        if group is not None and group.representative_id == node.id:
            history.record(session, "group", group.id, "update", "representative_id", node.id, None)
            group.representative_id = None
    # D193: a sub-investigation it was the face of shows none until another is picked.
    for sub in session.scalars(select(SubInvestigation).where(SubInvestigation.face_id == node.id)):
        history.record(session, "sub_investigation", sub.id, "update", "face_id", node.id, None)
        sub.face_id = None
    history.record(session, "node", node.id, "delete", old=snapshot(node))
    session.delete(node)
    session.flush()
    return removed


def to_xyz(node: Node) -> str:
    if not node.geometry:
        raise NodeError("node has no coordinates")
    return xyz.format_xyz(atoms_of(node), comment=node.label)
