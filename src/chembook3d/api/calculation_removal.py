"""HTTP API for removing one calculation from a node (D259, FR-CALC-10). The rules live in
`services/calculation_removal.py`; these handlers only translate. The copies of files no
calculation comes from any more are removed only once the transaction has committed."""

from typing import Annotated, Any

from fastapi import APIRouter, Body, Request
from pydantic import BaseModel, ConfigDict

from chembook3d.api.routes import ChangeSession, DbSession, _investigation, remove_after_commit
from chembook3d.services import calculation_removal

router = APIRouter(prefix="/api")


@router.get("/calculations/{calculation_id}/removal")
def preview_removal(calculation_id: str, session: DbSession) -> dict[str, Any]:
    """What removing the calculation takes with it: the calculations stored as sitting on it
    (its frequency jobs and single points, D255) and the copied files nothing else comes from.
    Changes nothing."""
    return calculation_removal.plan(session, calculation_id).as_dict()


class RemovalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # D286: keep the coordinates the removed calculation's import gave the node
    keep_coordinates: bool = False


@router.delete("/calculations/{calculation_id}")
def remove_calculation(
    calculation_id: str,
    request: Request,
    session: ChangeSession,
    body: Annotated[RemovalIn | None, Body()] = None,
) -> dict[str, Any]:
    """Remove the calculation with those sitting on it. The node keeps its coordinates, unless
    they came from the import of a calculation that goes: then the preview's
    `earlier_coordinates` are put back, unless `keep_coordinates` (D286)."""
    removal = calculation_removal.plan(session, calculation_id)
    summary = removal.as_dict()
    keep = body is not None and body.keep_coordinates
    stored = calculation_removal.apply(session, removal, keep_coordinates=keep)
    summary["coordinates_put_back"] = removal.earlier is not None and not keep
    remove_after_commit(session, _investigation(request).folder, stored)
    return summary
