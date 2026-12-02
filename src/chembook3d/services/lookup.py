"""Finding records the way Claude names them (D282): a node or group by its name, however it
is typed, and the edges and neighbours of one node, in a few lines each.

A name matches when the typed text is the label, starts it or is part of it, compared after
`folded`: case and accents ignored, Greek letters spelled out (π and "pi" are one), and every
character that is not a letter or a digit dropped, so "ru pi com bridge 1" finds
"Ru-π-com-bridge-1"."""

import unicodedata
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from chembook3d.models import GroupNode, Node, Transition
from chembook3d.services import species as species_service

GREEK = {
    "α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta", "ε": "epsilon", "ϵ": "epsilon",
    "ζ": "zeta", "η": "eta", "θ": "theta", "ι": "iota", "κ": "kappa", "λ": "lambda",
    "μ": "mu", "ν": "nu", "ξ": "xi", "ο": "omicron", "π": "pi", "ρ": "rho", "σ": "sigma",
    "ς": "sigma", "τ": "tau", "υ": "upsilon", "φ": "phi", "ϕ": "phi", "χ": "chi", "ψ": "psi",
    "ω": "omega",
}  # fmt: skip

MAX_FOUND = 50  # D282: a name lookup answers in a few lines, never the whole list
RANKS = ("exact", "start", "part")


def folded(text: str) -> str:
    """The text as names are compared: lower case, Greek letters spelled out, accents and
    every character but letters and digits dropped."""
    lowered = unicodedata.normalize("NFKC", text).casefold()
    spelled = "".join(GREEK.get(c, c) for c in lowered)
    plain = unicodedata.normalize("NFKD", spelled)
    return "".join(c for c in plain if c.isalnum() and not unicodedata.combining(c))


def _rank(name: str, label: str) -> str | None:
    """How a label fits a typed name: exact, start, part, or not at all (None)."""
    if not name:
        return None
    if label.casefold() == name.casefold():
        return "exact"
    want, have = folded(name), folded(label)
    if not want:
        return None
    if have == want:
        return "exact"
    if have.startswith(want):
        return "start"
    if want in have:
        return "part"
    return None


@dataclass
class Found:
    rows: list[dict[str, Any]] = field(default_factory=list)
    more: int = 0


def find_by_name(session: Session, name: str, limit: int = MAX_FOUND) -> Found:
    """Nodes, free species and groups whose label fits `name`: exact matches first, then
    those it starts, then those it is part of, each in canvas order."""
    groups = {g.id: g for g in session.scalars(select(GroupNode).order_by(GroupNode.seq))}
    hits: list[tuple[int, int, dict[str, Any]]] = []
    for order, node in enumerate(session.scalars(select(Node).order_by(Node.seq))):
        rank = _rank(name, node.label or "")
        if rank is None:
            continue
        group = groups.get(node.group_id) if node.group_id else None
        hits.append(
            (
                RANKS.index(rank),
                order,
                {
                    "id": node.id,
                    "label": node.label,
                    "type": node.kind,  # node or species
                    "role": node.role,
                    "status": node.status,
                    "calculation_count": len(node.calculations),
                    "group": None if group is None else {"id": group.id, "label": group.label},
                    "canvas_id": node.canvas_id,
                    "match": rank,
                },
            )
        )
    for order, group in enumerate(groups.values()):
        rank = _rank(name, group.label or "")
        if rank is None:
            continue
        hits.append(
            (
                RANKS.index(rank),
                10**6 + order,
                {
                    "id": group.id,
                    "label": group.label,
                    "type": "group",
                    "representative_id": group.representative_id,
                    "canvas_id": group.canvas_id,
                    "match": rank,
                },
            )
        )
    hits.sort(key=lambda h: (h[0], h[1]))
    return Found([h[2] for h in hits[:limit]], max(0, len(hits) - limit))


def _end(session: Session, node_id: str | None, group_id: str | None) -> dict[str, Any]:
    if node_id is not None:
        node = session.get(Node, node_id)
        return {
            "id": node_id,
            "type": "node",
            "label": node.label if node else "",
            "role": node.role if node else None,
            "status": node.status if node else None,
        }
    group = session.get(GroupNode, group_id)
    representative = (
        session.get(Node, group.representative_id)
        if group is not None and group.representative_id
        else None
    )
    return {
        "id": group_id,
        "type": "group",
        "label": group.label if group else "",
        "role": representative.role if representative else None,
        "representative_id": representative.id if representative else None,
    }


def neighbours(session: Session, record_id: str) -> dict[str, Any] | None:
    """Every edge at a node or group, through the group a node is a member of too (D108), each
    with the record at its other end. None when no node or group has this id."""
    node = session.get(Node, record_id)
    group = session.get(GroupNode, record_id) if node is None else None
    if node is None and group is None:
        return None
    ids = {record_id}
    if node is not None and node.group_id:
        ids.add(node.group_id)
    query = select(Transition).where(
        or_(
            Transition.source_node_id.in_(ids),
            Transition.source_group_id.in_(ids),
            Transition.target_node_id.in_(ids),
            Transition.target_group_id.in_(ids),
        )
    )
    edges = []
    for edge in session.scalars(query.order_by(Transition.seq)):
        outgoing = edge.source_id in ids
        other = (
            _end(session, edge.target_node_id, edge.target_group_id)
            if outgoing
            else _end(session, edge.source_node_id, edge.source_group_id)
        )
        at = edge.source_id if outgoing else edge.target_id
        edges.append(
            {
                "transition_id": edge.id,
                "direction": "out" if outgoing else "in",
                "through_group": at != record_id,
                "other": other,
                "status": edge.status,
                "species": [
                    {
                        "species_id": e.species_id,
                        "label": species_service.label(s),
                        "direction": e.direction,
                        "count": e.count,
                    }
                    for e in edge.species
                    if (s := session.get(Node, e.species_id)) is not None
                ],
                **({"review": edge.review} if edge.review else {}),
            }
        )
    record = (
        {
            "id": node.id,
            "type": node.kind,
            "label": node.label,
            "role": node.role,
            "group_id": node.group_id,
        }
        if node is not None
        else {"id": group.id, "type": "group", "label": group.label}
    )
    return {"record": record, "edges": edges}
