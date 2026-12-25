"""Pathways, energy profiles and the energy table (FR-EN-05, 06, 09; D4, D39, D44, INV-2).

- A pathway is a sequence of nodes or group nodes where each neighbour pair is joined by an
  existing transition, followed in either direction. Nothing here builds a pathway by picking
  nodes per step, and energies are never used to choose a node or an edge (INV-2, EN-10).
- Extending a pathway follows an outgoing transition only while there is exactly one to
  follow. At a fork (two TS candidates, a split) it stops and lists the choices for the user.
  At its start it grows the same way along the transitions that lead in (D228). A transition
  drawn the other way is offered at either end, marked `against`, and never walked by itself.
- A group's transitions count for each of its members, and its members' transitions for the
  group, so a pathway carries on across an edge drawn to or from a group as well as one drawn
  node to node (D108). An edge into a group leads to the group, valued by its representative;
  a member is taken by swapping the step (`alternatives`, D228).
- A pathway visits each node once, except that it may end at a node it has already visited,
  closing a catalytic cycle (A13). The cycle is closed once; a further turnover would only
  repeat the same calculations.
- A profile plots X(n) − X(ref) for a reference node the user picks on one of the pathways
  (EN-8). A direct connection is marked "no TS" and never drawn as a barrier (D53, INV-8).
- Free species that join or leave on the transitions between the reference and a point are
  added to or subtracted from its value, so every point has the reference's atoms (D69). A
  pathway that does not pass through the reference is balanced from the first point it shares
  with one that does, or else from its first point joined to the reference by transitions,
  with that point's balance on the canvas (D72).
- D160: a profile names the temperatures of the frequency jobs its H or G values are read at
  (`job_temperatures`) and carries `notes`: W-TEMP where they differ from each other or from
  the G_qh temperature, W-STDSTATE where free species join or leave at 1 atm in a solvation
  model. The table's G and G_qh columns name their temperature and standard state.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from chembook3d import units
from chembook3d.models import Branch, GroupNode, Node, ReactionStep, Transition
from chembook3d.services import branches as branch_service
from chembook3d.services import species as species_service
from chembook3d.services import thermo_model
from chembook3d.services import transitions as transition_service
from chembook3d.services.energies import (
    ENERGY_TYPES,
    Energies,
    LevelKey,
    check_of,
    distinct_temperatures,
    key_label,
)
from chembook3d.services.records import RecordError, RecordNotFound, get
from chembook3d.services.steps import step_of_record

Endpoint = Node | GroupNode


@dataclass
class Segment:
    transition: Transition
    forward: bool  # the pathway follows the transition from its source to its target


def _label(end: Endpoint) -> str:
    if isinstance(end, Node):
        return end.label or "Untitled node"
    return end.label or "Group"


def _outgoing(session: Session, record_id: str) -> list[Transition]:
    query = select(Transition).where(
        or_(Transition.source_node_id == record_id, Transition.source_group_id == record_id)
    )
    return list(session.scalars(query.order_by(Transition.seq)))


def _incoming(session: Session, record_id: str) -> list[Transition]:
    query = select(Transition).where(
        or_(Transition.target_node_id == record_id, Transition.target_group_id == record_id)
    )
    return list(session.scalars(query.order_by(Transition.seq)))


def _members(session: Session, group_id: str) -> list[Node]:
    query = select(Node).where(Node.group_id == group_id)
    order = (Node.group_position.is_(None), Node.group_position, Node.seq)
    return list(session.scalars(query.order_by(*order)))


def _sides(session: Session, end: Endpoint) -> set[str]:
    """D108: the records whose transitions a pathway may follow at `end`: the end itself, the
    group a node is in and a group's members."""
    if isinstance(end, Node):
        return {end.id} | ({end.group_id} if end.group_id else set())
    return {end.id} | {m.id for m in _members(session, end.id)}


def _same_place(a: Endpoint, b: Endpoint) -> bool:
    """A record and itself, or a member and its own group: never a step of a pathway."""
    return (
        a.id == b.id
        or (isinstance(a, Node) and a.group_id == b.id)
        or (isinstance(b, Node) and b.group_id == a.id)
    )


def _leaving(session: Session, sides: set[str]) -> list[Transition]:
    """Transitions out of any of `sides` to a record outside them (D108), in creation order."""
    query = select(Transition).where(
        or_(Transition.source_node_id.in_(sides), Transition.source_group_id.in_(sides))
    )
    found = session.scalars(query.order_by(Transition.seq))
    return [t for t in found if t.target_id not in sides]


def _joining(session: Session, a: Endpoint, b: Endpoint) -> Segment | None:
    """The transition joining a and b: one drawn between them, else one drawn to or from the
    group either is in or a member of either (D108)."""
    forward = [t for t in _outgoing(session, a.id) if t.target_id == b.id]
    if forward:
        return Segment(forward[0], True)
    backward = [t for t in _outgoing(session, b.id) if t.target_id == a.id]
    if backward:
        return Segment(backward[0], False)
    if _same_place(a, b):
        return None
    sides_a, sides_b = _sides(session, a), _sides(session, b)
    forward = [t for t in _leaving(session, sides_a) if t.target_id in sides_b]
    if forward:
        return Segment(forward[0], True)
    backward = [t for t in _leaving(session, sides_b) if t.target_id in sides_a]
    if backward:
        return Segment(backward[0], False)
    return None


def resolve(session: Session, ids: list[str]) -> list[Segment]:
    """The transitions joining each neighbour pair, directly or through a group (D108).
    Refuses a pathway with a gap (INV-2)."""
    if not ids:
        raise RecordError("A pathway needs at least one node")
    if len(set(ids[:-1])) != len(ids) - 1:
        raise RecordError(
            "A pathway visits each node only once; only its last node may return to an "
            "earlier one, closing a cycle (A13)"
        )
    ends = [transition_service.endpoint(session, record_id) for record_id in ids]
    segments = []
    for a, b in zip(ends, ends[1:], strict=False):
        segment = _joining(session, a, b)
        if segment is not None:
            segments.append(segment)
        else:
            raise RecordError(
                f"No transition joins “{_label(a)}” and “{_label(b)}”: a pathway follows "
                "existing transitions only (INV-2)"
            )
    return segments


def _descendants(session: Session, branch: Branch) -> set[str]:
    seen: set[str] = set()
    stack = [branch.id]
    while stack:
        for child in branch_service.children(session, stack.pop()):
            if child.id not in seen:
                seen.add(child.id)
                stack.append(child.id)
    return seen


def _in(end: Endpoint, branch_ids: set[str]) -> bool:
    return bool(transition_service.branches_of(end) & branch_ids)


def _shared(end: Endpoint) -> bool:
    """A node on no branch (e.g. the intermediate a split starts from) belongs to every branch
    that reaches it along a transition, so a branch's pathway may pass through it (D67)."""
    return not transition_service.branches_of(end)


def _ways(session: Session, end: Endpoint, forward: bool) -> list[tuple[Transition, Endpoint]]:
    """D108: where a pathway at `end` can go next (`forward`), or where it can come from, each
    with the transition it follows, in the order the transitions were drawn. Transitions of
    the group a node is in and of a group's members count too. An edge drawn to or from a
    group leads to the group itself (D228). Between two groups, an edge from a member of one
    to a member of the other joins the groups, so collapsed groups read as one path (D66)."""
    sides = _sides(session, end)
    column = (
        (Transition.source_node_id, Transition.source_group_id)
        if forward
        else (Transition.target_node_id, Transition.target_group_id)
    )
    query = select(Transition).where(or_(column[0].in_(sides), column[1].in_(sides)))
    found: dict[str, tuple[Transition, Endpoint]] = {}
    for t in session.scalars(query.order_by(Transition.seq)):
        here, there = (t.source_id, t.target_id) if forward else (t.target_id, t.source_id)
        if there in sides:
            continue
        other = transition_service.endpoint(session, there)
        if isinstance(end, GroupNode) and here != end.id and isinstance(other, Node):
            if other.group_id:
                other = session.get(GroupNode, other.group_id)  # type: ignore[assignment]
        if other.id not in found and not _same_place(end, other):
            found[other.id] = (t, other)
    return list(found.values())


def _choices(
    session: Session, ways: list[tuple[Transition, Endpoint]], against: bool = False
) -> list[dict[str, Any]]:
    found = []
    for t, target in ways:
        group = (
            session.get(GroupNode, target.group_id)
            if isinstance(target, Node) and target.group_id
            else None
        )
        found.append(
            {
                "transition_id": t.id,
                "node_id": target.id,
                "label": _label(target),
                "status": target.status if isinstance(target, Node) else t.status,
                "kind": "node" if isinstance(target, Node) else "group",
                "group_label": _label(group) if group else None,
                "against": against,
            }
        )
    return found


def closed(path: list[str]) -> bool:
    """Whether the last node returns to an earlier one, closing a cycle (A13)."""
    return path[-1] in path[:-1]


@dataclass
class Extended:
    path: list[str]
    choices: list[dict[str, Any]]  # the ways on from the last node
    closed: bool
    before: list[dict[str, Any]]  # the ways in to the first node (D228)
    transitions: list[str]  # D344: the transition between each pair of neighbours of `path`


def _extended(
    session: Session,
    path: list[str],
    choices: list[dict[str, Any]] | None = None,
    before: list[dict[str, Any]] | None = None,
) -> Extended:
    """The pathway found, with whether it closed a cycle and the transitions it follows."""
    followed = [segment.transition.id for segment in resolve(session, path)]
    return Extended(path, choices or [], closed(path), before or [], followed)


def extend(
    session: Session,
    ids: list[str],
    branch_id: str | None = None,
    follow: bool = True,
    back: bool = False,
) -> Extended:
    """Follow outgoing transitions from the last node while exactly one leads on, directly or
    through a group (D108). With a branch, only edges into that branch's lineage (its
    ancestors and descendants) or into a node on no branch (D67) count, so an interconversion
    into a sibling branch is not followed. An edge into a group is followed into the group
    itself (D18, D228). Stops at an end, at a fork (listing the choices, which may include
    nodes already visited) and when the pathway returns to a node it visited, closing a cycle
    (A13). A closed pathway is complete. With `follow` off it walks no further and lists every
    way on from the last node, even a single one, so a pathway cut back by the drawer's Undo
    step can go on (D189).

    D228: with `back` it grows at its start instead, along the transitions that lead in to the
    first node, while exactly one leads in from a node it has not visited. `before` lists the
    ways in to the first node; a transition from a later reaction step is not one (it closes
    a cycle, A13). Both lists end with the transitions drawn the other way, marked
    `against`: a pathway may follow a transition in either direction (INV-2), but the walk
    never takes one against its arrow by itself."""
    path = list(ids)
    resolve(session, path)
    if closed(path):
        return _extended(session, path)
    related = None
    if branch_id is not None:
        branch = get(session, Branch, branch_id, "Branch")
        related = {branch.id} | branch_service.ancestors(branch) | _descendants(session, branch)

    def ways(at_end: bool, forward: bool) -> list[tuple[Transition, Endpoint]]:
        end = transition_service.endpoint(session, path[-1] if at_end else path[0])
        found = _ways(session, end, forward)
        return [(t, e) for t, e in found if related is None or _in(e, related) or _shared(e)]

    def onward() -> list[tuple[Transition, Endpoint]]:
        """The ways on along the arrows. The arrow the pathway just came along against its
        direction leads back where it came from: not a way on."""
        came = _joining(session, *_ends(session, path[-2:])) if len(path) > 1 else None
        back_along = came.transition.id if came is not None and not came.forward else None
        return [(t, e) for t, e in ways(True, True) if t.id != back_along]

    def unvisited(found: list[tuple[Transition, Endpoint]]) -> list[tuple[Transition, Endpoint]]:
        return [(t, e) for t, e in found if e.id not in path]

    steps = {s.id: s.position for s in session.scalars(select(ReactionStep))}

    def leading_in() -> list[tuple[Transition, Endpoint]]:
        """The ways in to the first node along the arrows. As in a branch's pathway, an arrow
        from a later reaction step is the one that closes a catalytic cycle, not a way in
        (A13): the cycle is closed at the pathway's end."""
        start = transition_service.endpoint(session, path[0])
        first = steps.get(step_of_record(session, start) or "")
        found = []
        for t, e in unvisited(ways(False, False)):
            position = steps.get(step_of_record(session, e) or "")
            if first is None or position is None or position <= first:
                found.append((t, e))
        return found

    def listed() -> Extended:
        on = onward()
        into = leading_in()
        on_against: list[tuple[Transition, Endpoint]] = []
        in_against: list[tuple[Transition, Endpoint]] = []
        # A pathway of one node has no direction yet: what leads in is offered before it and
        # what leads on after it, and neither a second time against its arrow.
        if len(path) > 1:
            offered = {e.id for _, e in on}
            on_against = [(t, e) for t, e in unvisited(ways(True, False)) if e.id not in offered]
            offered = {e.id for _, e in into}
            in_against = [(t, e) for t, e in unvisited(ways(False, True)) if e.id not in offered]
        return _extended(
            session,
            path,
            _choices(session, on) + _choices(session, on_against, against=True),
            _choices(session, into) + _choices(session, in_against, against=True),
        )

    while follow:
        options = leading_in() if back else onward()
        if len(options) != 1:
            break
        if back:
            path.insert(0, options[0][1].id)
        else:
            path.append(options[0][1].id)
            if closed(path):
                return _extended(session, path)
    return listed()


def _ends(session: Session, ids: list[str]) -> list[Endpoint]:
    return [transition_service.endpoint(session, record_id) for record_id in ids]


def alternatives(session: Session, ids: list[str], at: int) -> list[dict[str, Any]]:
    """D228: what the step at index `at` of a pathway can be swapped for: every node or group
    that the transitions join to both its neighbours (to its one neighbour at an end) and
    that is nowhere else on the pathway. The group the step is in and its fellow members come
    first: the usual swap is one conformer for another, or for the group. Each carries the
    `path` the swap gives; in a closed cycle the first and the last step are one node and
    change together. Energies never choose (EN-10): the list is in the order things were made."""
    resolve(session, ids)
    if not 0 <= at < len(ids):
        raise RecordError("The pathway has no such step")
    cycle = closed(ids) and at in (0, len(ids) - 1)
    places = {0, len(ids) - 1} if cycle else {at}
    current = transition_service.endpoint(session, ids[at])

    def relatives(end: Endpoint) -> list[Endpoint]:
        """The end, the group it is in and that group's members, or a group's members."""
        group_id = end.group_id if isinstance(end, Node) else end.id
        if not group_id:
            return [end]
        return [session.get(GroupNode, group_id), *_members(session, group_id)]  # type: ignore[list-item]

    pool: dict[str, Endpoint] = {e.id: e for e in relatives(current)}
    for place in sorted(places):
        for near in (place - 1, place + 1):
            if not 0 <= near < len(ids) or near in places:
                continue
            neighbour = transition_service.endpoint(session, ids[near])
            for forward in (True, False):
                for _, other in _ways(session, neighbour, forward):
                    for end in relatives(other):
                        pool.setdefault(end.id, end)
    found = []
    for end in pool.values():
        if end.id in ids:
            continue
        swapped = [end.id if i in places else record_id for i, record_id in enumerate(ids)]
        try:
            resolve(session, swapped)
        except RecordError:
            continue
        group = (
            session.get(GroupNode, end.group_id) if isinstance(end, Node) and end.group_id else None
        )
        found.append(
            {
                "node_id": end.id,
                "label": _label(end),
                "kind": "node" if isinstance(end, Node) else "group",
                "group_label": _label(group) if group else None,
                "path": swapped,
            }
        )
    return found


@dataclass
class Placement:
    """Where a node fits on one pathway: the ids to add after its last step (`after`) and
    before its first step (`before`), each None where it does not fit; `why` says so when it
    fits neither way."""

    after: list[str] | None
    before: list[str] | None
    why: str | None


def placements(
    session: Session, paths: list[tuple[list[str], str | None]], node_id: str
) -> list[Placement]:
    """D314 (d): where `node_id` can be added to each pathway (ids, branch) of a profile.
    After the last step: when a transition joins the node to it, either way, directly or
    through a group (D108), just the node; else when walking on from one way along the arrows
    (D189) reaches the node, the steps up to and including it, if exactly one way does. Before
    the first step: the same backwards (D228). A closed pathway takes nothing, and neither
    does one the node is already on, except that the node that starts it may close it (A13)."""
    node = transition_service.endpoint(session, node_id)
    name = _label(node)
    found = []
    for ids, branch_id in paths:
        if closed(ids):
            found.append(Placement(None, None, "The cycle is closed"))
            continue
        first = ids[0] == node_id
        taken = any(_same_place(e, node) for e in _ends(session, ids))
        if taken and not (first and len(ids) > 1):
            found.append(Placement(None, None, f"“{name}” is already on the pathway"))
            continue
        first_end, last_end = _ends(session, [ids[0], ids[-1]])
        after = before = None
        reasons = []
        if first or not taken:
            after, why = _placed_after(session, ids, branch_id, node, last_end)
            if why:
                reasons.append(why)
        if not taken:
            before, why = _placed_before(session, ids, branch_id, node, first_end)
            if why:
                reasons.append(why)
        # Said once: that it is reached more than one way if so, else why not after the last.
        reasons.sort(key=lambda r: "more than one way" not in r)
        found.append(Placement(after, before, None if after or before else reasons[0]))
    return found


def _placed_after(
    session: Session, ids: list[str], branch_id: str | None, node: Endpoint, last: Endpoint
) -> tuple[list[str] | None, str | None]:
    if _joining(session, last, node) is not None:
        return [node.id], None
    fits = []
    for way in extend(session, ids, branch_id, follow=False).choices:
        if way["against"]:
            continue
        walk = extend(session, ids + [way["node_id"]], branch_id).path[len(ids) :]
        if node.id in walk:
            fits.append(walk[: walk.index(node.id) + 1])
    if len(fits) == 1:
        return fits[0], None
    if fits:
        return None, f"“{_label(node)}” is reached more than one way from “{_label(last)}”"
    return None, f"No arrows lead from “{_label(last)}” to “{_label(node)}” without a fork"


def _placed_before(
    session: Session, ids: list[str], branch_id: str | None, node: Endpoint, first: Endpoint
) -> tuple[list[str] | None, str | None]:
    if _joining(session, node, first) is not None:
        return [node.id], None
    fits = []
    for way in extend(session, ids, branch_id, follow=False).before:
        if way["against"]:
            continue
        walk = extend(session, [way["node_id"]] + ids, branch_id, back=True).path
        walk = walk[: len(walk) - len(ids)]
        if node.id in walk:
            fits.append(walk[walk.index(node.id) :])
    if len(fits) == 1:
        return fits[0], None
    if fits:
        return None, f"“{_label(node)}” is reached more than one way to “{_label(first)}”"
    return None, f"No arrows lead from “{_label(node)}” to “{_label(first)}” without a fork"


def branch_pathway(session: Session, branch_id: str) -> Extended:
    """The pathway of one branch: from its first node, traced back through its ancestors and
    through nodes on no branch (D67) while one transition leads in, then forward through its
    lineage while one leads on. Tracing back never enters the branch itself or goes from a
    later reaction step to an earlier one, so the edge that closes a catalytic cycle is not
    mistaken for the way in (A13). The first node is one no arrow from the branch comes in to,
    directly or through its group; in a branch that closes a cycle every node has one, and
    the pathway starts at its earliest reaction step (D221)."""
    branch = get(session, Branch, branch_id, "Branch")
    steps = {s.id: s.position for s in session.scalars(select(ReactionStep))}
    members = list(session.scalars(select(Node).where(Node.branch_id == branch.id)))
    member_ids = {m.id for m in members}
    if not members:
        raise RecordError("The branch has no nodes")
    # D221: an arrow drawn to a member's group comes in to the member too, and one drawn from
    # a group of the branch comes from the branch, so a member of a group in the middle of
    # the branch is not taken for where the branch starts.
    places = member_ids | {m.group_id for m in members if m.group_id}

    def comes_in(member: Node) -> bool:
        sides = _sides(session, member)
        return any(
            t.source_id in places and t.source_id not in sides
            for side in sides
            for t in _incoming(session, side)
        )

    starts = [m for m in members if not comes_in(m)] or members
    start = min(starts, key=lambda n: (steps.get(step_of_record(session, n) or "", 10**6), n.seq))

    lineage = branch_service.ancestors(branch)

    def position(end: Endpoint) -> int | None:
        return steps.get(step_of_record(session, end) or "")

    def leads_in(t: Transition) -> bool:
        source = transition_service.endpoint(session, t.source_id)
        before, after = position(source), position(transition_service.endpoint(session, path[0]))
        later = before is not None and after is not None and before > after
        shared = _in(source, lineage) or _shared(source)
        return t.source_id not in path and shared and not later

    path = [start.id]
    while True:
        options = [t for t in _incoming(session, path[0]) if leads_in(t)]
        if len(options) != 1:
            break
        path.insert(0, options[0].source_id)
    return extend(session, path, branch.id)


# ---------- profiles and the table ----------


def _balances(
    session: Session,
    paths: list[list[str]],
    reference_id: str,
    resolved: list[list[Segment]],
) -> list[list[species_service.Balance]]:
    """D69: the free-species balance of every point of every pathway."""
    known: dict[str, species_service.Balance] = {reference_id: {}}
    found: list[list[species_service.Balance]] = [[] for _ in paths]
    graph: dict[str, species_service.Balance] | None = None
    # Pathways through the reference first, so the others can start from a shared point.
    for i in sorted(range(len(paths)), key=lambda i: reference_id not in paths[i]):
        path, segments = paths[i], resolved[i]
        start = next((j for j, record_id in enumerate(path) if record_id in known), None)
        anchor = known
        if start is None:
            # D72: no point shared with a pathway through the reference, so start from the
            # first point the reference reaches along transitions (the same balance as its
            # node card).
            graph = (
                graph if graph is not None else species_service.balances_from(session, reference_id)
            )
            start = next((j for j, record_id in enumerate(path) if record_id in graph), 0)
            anchor = graph
        balance: list[species_service.Balance] = [{} for _ in path]
        balance[start] = dict(anchor.get(path[start], {}))
        for j in range(start, len(path) - 1):
            step = species_service.change(segments[j].transition, segments[j].forward)
            balance[j + 1] = species_service.combine(balance[j], step)
        for j in range(start - 1, -1, -1):
            step = species_service.change(segments[j].transition, segments[j].forward)
            balance[j] = species_service.combine(balance[j + 1], step, -1)
        for record_id, value in zip(path, balance, strict=True):
            known.setdefault(record_id, value)
        found[i] = balance
    return found


def _point(
    session: Session,
    energies: Energies,
    end: Endpoint,
    key: LevelKey,
    energy_type: str,
    steps: dict[str, ReactionStep],
) -> dict[str, Any]:
    value = energies.value(end.id, key, energy_type)
    is_node = isinstance(end, Node)
    step = steps.get(step_of_record(session, end) or "")
    branch_id = end.branch_id if is_node else end.outgoing_branch_id
    return {
        "id": end.id,
        "kind": "node" if is_node else "group",
        "label": _label(end),
        "is_ts": transition_service.is_ts(end),
        "step_id": step.id if step else None,
        "step_name": step.name if step else None,
        "step_position": step.position if step else None,
        "branch_id": branch_id,
        **value.as_dict(),
    }


@dataclass
class Prepared:
    """What a profile needs that does not depend on the level or the energy type, so a
    read-only copy (A30) works it out once per reference rather than once per level and type."""

    paths: list[list[str]]
    reference_id: str
    segments: list[list[Segment]]
    balances: list[list[species_service.Balance]]
    species: list[list[list[dict[str, Any]]]]
    # D221: per point, how its atoms or charge differ from the reference's; None: comparable.
    mismatches: list[list[str | None]]
    ends: dict[str, Endpoint]
    steps: dict[str, ReactionStep]


def prepare(session: Session, paths: list[list[str]], reference_id: str | None) -> Prepared:
    if not paths:
        raise RecordError("Choose at least one pathway")
    on_paths = {record_id for path in paths for record_id in path}
    if reference_id is None:
        reference_id = paths[0][0]
    if reference_id not in on_paths:
        raise RecordError("The reference must be a node on one of the pathways (EN-8)")
    segments = [resolve(session, path) for path in paths]
    balances = _balances(session, paths, reference_id, segments)
    return Prepared(
        paths=paths,
        reference_id=reference_id,
        segments=segments,
        balances=balances,
        species=[[species_service.describe(session, b) for b in balance] for balance in balances],
        mismatches=[
            [
                species_service.mismatch(session, record_id, held, reference_id)
                for record_id, held in zip(path, balance, strict=True)
            ]
            for path, balance in zip(paths, balances, strict=True)
        ],
        ends={record_id: transition_service.endpoint(session, record_id) for record_id in on_paths},
        steps={s.id: s for s in session.scalars(select(ReactionStep))},
    )


def profiles(
    session: Session,
    paths: list[list[str]],
    reference_id: str | None,
    key: LevelKey,
    energy_type: str,
    *,
    prepared: Prepared | None = None,
    energies: Energies | None = None,
) -> dict[str, Any]:
    if energy_type not in ENERGY_TYPES:
        raise RecordError(f"unknown energy type '{energy_type}'")
    prepared = prepared or prepare(session, paths, reference_id)
    energies = energies or Energies(session)
    reference = energies.value(prepared.reference_id, key, energy_type).value
    shown = []
    temperatures: set[float] = set()
    for path, balance, species, mismatches, segments in zip(
        prepared.paths,
        prepared.balances,
        prepared.species,
        prepared.mismatches,
        prepared.segments,
        strict=True,
    ):
        points = []
        for record_id, held, described, mismatch in zip(
            path, balance, species, mismatches, strict=True
        ):
            end = prepared.ends[record_id]
            point = _point(session, energies, end, key, energy_type, prepared.steps)
            value = point["value"]
            if value is not None and energy_type in ("H", "G"):
                temperatures.add(point["details"].get("job_temperature"))
            added, missing = species_service.energy(session, energies, held, key, energy_type)
            # D249: the free species' checks come with the point's own.
            extra = species_service.issues(session, energies, held, key, energy_type)
            if extra:
                point["check"] = check_of([*((point["check"] or {}).get("issues") or []), *extra])
            point["species"] = described
            point["species_message"] = missing
            # D221: other atoms or another charge than the reference's: no relative energy.
            point["mismatch"] = mismatch
            point["relative"] = (
                value + added - reference
                if value is not None
                and reference is not None
                and added is not None
                and mismatch is None
                else None
            )
            points.append(point)
        # D181: the step's barrier of each TS point and the point it is measured from, for the
        # profile's tooltip (the same values as the table's D177 column).
        for point, (barrier, start) in zip(points, step_starts(points), strict=True):
            point["step_barrier"] = barrier
            point["step_barrier_from"] = start
        shown.append(
            {
                "points": points,
                "segments": [
                    {
                        "transition_id": s.transition.id,
                        "forward": s.forward,
                        "status": s.transition.status,
                        # D53, INV-8: drawn as a dotted "no TS" connector, never as a barrier.
                        # Judged on the pathway's own points, which differ from the
                        # transition's ends where it is drawn to or from a group (D108).
                        "direct": not transition_service.is_ts(prepared.ends[a])
                        and not transition_service.is_ts(prepared.ends[b]),
                    }
                    for s, a, b in zip(segments, path, path[1:], strict=False)
                ],
            }
        )
    job_temperatures = distinct_temperatures(temperatures)
    notes = [
        note
        for note in (
            energies.temperature_note(job_temperatures, energy_type),
            species_service.standard_state_note(
                session,
                energies,
                [b for balance in prepared.balances for b in balance],
                key,
                energy_type,
            ),
            _compare_note(prepared, shown),
        )
        if note is not None
    ]
    return {
        "level": key.encode(),
        # D161: the chart title and the table's Level column say when the BSSE was added.
        "level_label": key_label(session, key) + (" with BSSE" if energies.bsse else ""),
        "type": energy_type,
        "bsse": energies.bsse,  # D161: counterpoise BSSE added where a node has one
        "reference_id": prepared.reference_id,
        "reference_value": reference,
        "temperature": energies.temperature,
        "cutoff": energies.cutoff,
        "standard_state": energies.standard_state,
        "job_temperatures": job_temperatures,  # D160: of H and G
        "notes": notes,  # D160: W-TEMP, W-STDSTATE
        # D163: the models of the printed G behind the points, as "Gaussian's RRHO"
        "g_models": sorted(
            {
                thermo_model.label_of(t)
                for profile in shown
                for point in profile["points"]
                if (t := point["details"].get("thermo")) is not None
            }
        ),
        "profiles": shown,
    }


@dataclass
class Candidate:
    """A247: a pathway as one click would leave it. `path` has the way added and stands in the
    place of the drawn pathway it grows (`replaces`; None: one that is not drawn). With `follow`
    ("after" or "before", the end it was added at) it is walked on as the click walks it."""

    path: list[str]
    replaces: int | None = None
    follow: str | None = None
    branch_id: str | None = None


def profiles_with_candidates(
    session: Session,
    paths: list[list[str]],
    candidates: list[Candidate],
    reference_id: str | None,
    key: LevelKey,
    energy_type: str,
    *,
    energies: Energies,
) -> dict[str, Any]:
    """The profile of `paths`, as `profiles` gives it, and under "candidates" each candidate's
    own points (or its error). The reference may lie on a candidate alone; then there is no
    profile of `paths` to give."""
    drawn = {record_id for path in paths for record_id in path}
    offered = {record_id for candidate in candidates for record_id in candidate.path}
    if reference_id not in drawn and reference_id in offered:
        answer: dict[str, Any] = {"type": energy_type, "profiles": []}
    else:
        answer = profiles(session, paths, reference_id, key, energy_type, energies=energies)
        reference_id = answer["reference_id"]
    answer["candidates"] = [
        _candidate_points(session, paths, c, reference_id, key, energy_type, energies)
        for c in candidates
    ]
    return answer


def _candidate_points(
    session: Session,
    paths: list[list[str]],
    candidate: Candidate,
    reference_id: str | None,
    key: LevelKey,
    energy_type: str,
    energies: Energies,
) -> dict[str, Any]:
    """A247: the candidate's points in the profile the click would give: its pathway in the
    place of the one it grows (after the others when that one is not drawn), and no other
    candidate, whose free species would count towards shared nodes."""
    try:
        path = candidate.path
        if candidate.follow:
            back = candidate.follow == "before"
            path = extend(session, path, candidate.branch_id, back=back).path
        at = candidate.replaces
        if at is None or not 0 <= at < len(paths):
            at = len(paths)
        after_click = [*paths[:at], path, *paths[at + 1 :]]
        data = profiles(session, after_click, reference_id, key, energy_type, energies=energies)
    except (RecordError, RecordNotFound) as error:
        return {"error": str(error)}
    return {"points": data["profiles"][at]["points"]}


def _compare_note(prepared: Prepared, shown: list[dict[str, Any]]) -> dict[str, str] | None:
    """D221, W-COMPARE: the points left without a relative energy because their atoms or charge
    are not the reference's, by what differs; None when every point can be compared."""
    by_difference: dict[str, list[str]] = {}
    for profile in shown:
        for point in profile["points"]:
            if point["mismatch"] and point["label"] not in by_difference.setdefault(
                point["mismatch"], []
            ):
                by_difference[point["mismatch"]].append(point["label"])
    if not by_difference:
        return None
    parts = []
    for difference, labels in by_difference.items():
        names = ", ".join(labels[:3]) + (f" and {len(labels) - 3} more" if len(labels) > 3 else "")
        parts.append(f"{names} ({difference})")
    reference = _label(prepared.ends[prepared.reference_id])
    return {
        "code": "W-COMPARE",
        "message": f"No relative energy against the reference “{reference}” for "
        + "; ".join(parts)
        + ": the atoms or the charge differ. Check that the arrows on the way carry their "
        "free species, or give a pathway of another system a profile of its own.",
    }


def column_names(
    temperature: float, cutoff: float, standard_state: str, job_temperatures: list[float]
) -> tuple[str, str]:
    """D160: the G and G_qh columns, each with its own temperature and the standard state:
    "G 1 atm (353.15 K)", "G_qh 298.15 K 100 cm-1 1 atm"."""
    shown = ", ".join(f"{t:g} K" for t in job_temperatures)
    g = f"G {standard_state} ({shown})" if shown else f"G {standard_state}"
    return g, f"G_qh {temperature:g} K {cutoff:g} cm-1 {standard_state}"


def _absolute(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.8f}"


def relative_text(value: float | None, unit: str) -> str:
    """A relative energy in `unit` with its decimals, as the table and its CSV show it."""
    if value is None:
        return "n/a"
    text = f"{value * units.HARTREE_IN[unit]:.{units.DECIMALS[unit]}f}"
    return text[1:] if text.startswith("-") and not text.strip("-0.") else text  # no "-0.00"


BSSE_COLUMN = "BSSE correction (hartree)"  # D161
THERMO_COLUMN = "Thermochemistry"  # D163


def thermo_text(found: dict[str, Any] | None) -> str:
    """D163: the table's Thermochemistry cell, from a value's `details["thermo"]`: "Gaussian's
    RRHO; scale 1" or "ORCA's qRRHO; scale 0.97 (in its frequencies and so in G_qh)" (no comma, so
    the CSV cell needs no quotes)."""
    if not found:
        return ""
    text = f"{thermo_model.label_of(found)}; scale {thermo_model.scale_text(found['scale'])}"
    if found.get("frequencies_scaled") and not thermo_model.same_scale(found["scale"], 1.0):
        text += " (in its frequencies and so in G_qh)"
    return text


FREE_SPECIES = 9  # the "Free species" column, before which the BSSE column goes


def step_barriers(points: list[dict[str, Any]]) -> list[float | None]:
    """D177: ΔX‡ of the step for each TS point of a pathway, in hartree: the TS less the lowest
    point before it since the previous TS (the state the step starts from), not the reference.
    None for every other point, and for a TS with no point before it since the previous TS or
    with one of those (or itself) lacking a value. Points are balanced alike (D69), so the
    difference of their relative values is the step's own."""
    return [barrier for barrier, _ in step_starts(points)]


def step_starts(points: list[dict[str, Any]]) -> list[tuple[float | None, int | None]]:
    """D177, D181: each point's `step_barriers` value with the index of the point it is measured
    from (the first of the lowest, when two are equal); (None, None) where there is none."""
    found: list[tuple[float | None, int | None]] = []
    since: list[int] = []
    for index, point in enumerate(points):
        if not point["is_ts"]:
            found.append((None, None))
            since.append(index)
            continue
        value = point["relative"]
        known = [i for i in since if points[i]["relative"] is not None]
        if value is not None and known and len(known) == len(since):
            start = min(known, key=lambda i: points[i]["relative"])
            found.append((value - points[start]["relative"], start))
        else:
            found.append((None, None))
        since = []
    return found


def table(
    session: Session,
    paths: list[list[str]],
    reference_id: str | None,
    key: LevelKey,
    energy_type: str,
    unit: str,
    *,
    data: dict[str, Any] | None = None,
    energies: Energies | None = None,
) -> dict[str, Any]:
    """FR-EN-06, D44: one row per node on the pathways, in pathway order. Values are already
    formatted, so the screen and the CSV file show the same text (T-EN-08). `data` is the
    profile of the same pathways, reference, level and type when the caller has it already."""
    if unit not in units.HARTREE_IN:
        raise RecordError(f"unknown energy unit '{unit}'")
    energies = energies or Energies(session)
    if data is None:
        data = profiles(session, paths, reference_id, key, energy_type, energies=energies)
    branch_names = {b.id: b.name or "Unnamed branch" for b in session.scalars(select(Branch))}
    label = data["level_label"]
    rows: list[list[str]] = []
    # D177: what the screen needs beside each row (its point, branch, TS role and the step's
    # barrier); not in the CSV, whose columns stay as they are.
    shown: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    g_temperatures: set[float] = set()
    for profile in data["profiles"]:
        barriers = step_barriers(profile["points"])
        for point, barrier in zip(profile["points"], barriers, strict=True):
            # A point balanced with other free species (a closed cycle) gets its own row.
            balance = tuple((s["species_id"], s["count"]) for s in point["species"])
            if (point["id"], balance) in seen:
                continue
            seen.add((point["id"], balance))
            name = point["label"]
            representative = point["details"].get("representative_id")
            if point["kind"] == "group":
                rep = session.get(Node, representative) if representative else None
                name += f" (representative: {rep.label or 'Untitled node'})" if rep else ""
            found = {t: energies.value(point["id"], key, t) for t in ("E", "H", "G", "G_qh")}
            values = {t: v.value for t, v in found.items()}
            if values["G"] is not None:
                g_temperatures.add(found["G"].details.get("job_temperature"))
            thermo = next(
                (v.details["thermo"] for v in found.values() if "thermo" in v.details), None
            )
            row = [
                name,
                point["step_name"] or "",
                branch_names.get(point["branch_id"] or "", ""),
                label,
                _absolute(values["E"]),
                _absolute(values["H"]),
                _absolute(values["G"]),
                _absolute(values["G_qh"]),
                thermo_text(thermo),
                species_service.text(point["species"]),
                relative_text(point["relative"], unit),
                "; ".join(
                    text
                    for text in (
                        point["check"]["message"] if point["check"] else "",
                        # D221, W-COMPARE
                        f"Not the reference's atoms or charge: {point['mismatch']}"
                        if point["mismatch"]
                        else "",
                    )
                    if text
                ),
            ]
            if energies.bsse:
                bsse = (
                    point["details"].get("bsse") if point["details"].get("bsse_applied") else None
                )
                row.insert(FREE_SPECIES, "" if bsse is None else f"{bsse:.8f}")
            rows.append(row)
            shown.append(
                {
                    "id": point["id"],
                    "branch_id": point["branch_id"],
                    "is_ts": point["is_ts"],
                    "barrier": None if barrier is None else relative_text(barrier, unit),
                }
            )
    # D95, D160: the free energies name their standard state and their own temperatures.
    g, qh = column_names(
        data["temperature"],
        data["cutoff"],
        data["standard_state"],
        distinct_temperatures(g_temperatures),
    )
    shown_type = {"G": g.split(" (")[0], "G_qh": f"G_qh {data['standard_state']}"}.get(
        energy_type, energy_type
    )
    columns = [
        "Label",
        "Step",
        "Branch",
        "Level",
        "E (hartree)",
        "H (hartree)",
        f"{g} (hartree)",
        f"{qh} (hartree)",
        THERMO_COLUMN,  # D163
        "Free species",
        f"Δ{shown_type} ({unit})",
        "Check",  # D154
    ]
    if energies.bsse:
        # D161: the counterpoise BSSE each row's values have had added.
        columns.insert(FREE_SPECIES, BSSE_COLUMN)
    return {"columns": columns, "rows": rows, "points": shown, "notes": data.get("notes", [])}
