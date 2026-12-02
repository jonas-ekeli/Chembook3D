"""Claude's short lookups (D282, FR-MCP-30): `find_nodes` finds nodes, free species and groups
by name and `get_neighbours` lists a record's edges with what lies at their other end, so a
long investigation never needs the whole node or edge list (`services/lookup.py`)."""

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from chembook3d.api.routes import DbSession
from chembook3d.services import lookup

router = APIRouter(prefix="/api")


@router.get("/lookup/nodes")
def find_nodes(
    session: DbSession,
    name: str = Query(
        min_length=1,
        max_length=200,
        description="The name or part of it; case, accents, spaces and dashes do not matter, "
        "and a Greek letter may be spelled out (pi for π).",
    ),
) -> dict[str, Any]:
    found = lookup.find_by_name(session, name)
    answer: dict[str, Any] = {"found": found.rows}
    if found.more:
        answer["more"] = f"{found.more} more match; type more of the name to narrow it down."
    if not found.rows:
        answer["note"] = (
            "Nothing matches. Try a shorter part of the name; list_nodes lists every node."
        )
    return answer


@router.get("/lookup/neighbours/{record_id}")
def get_neighbours(record_id: str, session: DbSession) -> dict[str, Any]:
    found = lookup.neighbours(session, record_id)
    if found is None:
        raise HTTPException(404, "No node or group has this id; find_nodes finds one by name.")
    return found
