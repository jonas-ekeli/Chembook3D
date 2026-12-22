"""D320b: the handover note of a node (`saga_handover`): read it, and write the agent's part.
The app writes the facts part itself; the person reads the note in the node's Saga section."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from chembook3d import saga_handover
from chembook3d.api.routes import DbSession, _investigation
from chembook3d.models import Node
from chembook3d.services.records import get

router = APIRouter(prefix="/api")
_FIELD = Field(default="", max_length=saga_handover.FIELD_MAX)


class HandoverIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: str = Field(max_length=saga_handover.FIELD_MAX)
    tried: str = _FIELD
    waiting_for: str = _FIELD
    next_step: str = _FIELD


def _folder(request: Request, session, node_id: str):
    get(session, Node, node_id, "Node")
    return _investigation(request).folder


@router.get("/nodes/{node_id}/handover")
def read_node_handover(node_id: str, request: Request, session: DbSession):
    """The node's handover note: `{"node_id", "note": markdown | null, "agent_written": bool}`.
    The note is null until an attempt of the node or the agent wrote one."""
    folder = _folder(request, session, node_id)
    try:
        found = saga_handover.read(folder, node_id)
    except saga_handover.NoteError as exc:
        raise HTTPException(422, str(exc)) from exc
    note = None if found is None else saga_handover.text(folder, node_id)
    return {
        "node_id": node_id,
        "note": note,
        "agent_written": bool(found and found[1] and found[1] != saga_handover.NOT_WRITTEN),
    }


@router.put("/nodes/{node_id}/handover")
def write_node_handover(node_id: str, body: HandoverIn, request: Request, session: DbSession):
    """Rewrite the agent's part of the node's handover note; the app's facts stay."""
    folder = _folder(request, session, node_id)
    try:
        note = saga_handover.write_agent(
            folder, node_id, body.goal, body.tried, body.waiting_for, body.next_step
        )
    except saga_handover.NoteError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"node_id": node_id, "note": note}
