"""D306: the person's standing rules for one Saga exception, per investigation (05 §9).

`GET /api/saga-rules` lists them, also for Claude (the MCP tool list_saga_standing_rules).
Setting and ending a rule are the app's own page only, as the person's Stop of a Saga job is:
the MCP server sends no origin, and a request made as Claude is refused (tests/test_mcp.py
NOT_OFFERED). No confirmation Claude asks for reaches these routes (api/live.py ACTIONS).
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from chembook3d import standing_rules
from chembook3d.api.remote import _check
from chembook3d.api.routes import _investigation

router = APIRouter(prefix="/api/saga-rules")


class RuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["scan_top_clear"] = standing_rules.KIND
    # D306b: stop and salvage the scan (default), or keep it running with a snapshot
    choice: Literal["stop", "keep_running"] = standing_rules.DEFAULT_CHOICE
    hours: int = Field(standing_rules.DEFAULT_HOURS, ge=1, le=standing_rules.MAX_HOURS)
    uses: int = Field(standing_rules.DEFAULT_USES, ge=1, le=standing_rules.MAX_USES)


def _person_only(request: Request) -> None:
    """D306c: the app's own page, never Claude, nor a confirmation Claude asked for."""
    from chembook3d.api.live import AGENT, CLIENT_HEADER, confirmed_action

    _check(request, page_only=True)
    if request.headers.get(CLIENT_HEADER) == AGENT or confirmed_action.get() is not None:
        raise HTTPException(
            403, "Only the person sets or ends a standing rule, on the app's own page (D306c)."
        )


def _where(request: Request) -> tuple[str | None, str]:
    investigation = _investigation(request)
    info = investigation.info()
    return (info.uuid if info else None), str(investigation.folder)


def _limits() -> dict:
    return {
        "choices": list(standing_rules.CHOICES),
        "default_choice": standing_rules.DEFAULT_CHOICE,
        "default_hours": standing_rules.DEFAULT_HOURS,
        "max_hours": standing_rules.MAX_HOURS,
        "default_uses": standing_rules.DEFAULT_USES,
        "max_uses": standing_rules.MAX_USES,
    }


@router.get("")
def list_saga_standing_rules(request: Request) -> dict:
    """The open investigation's standing rules, newest first: each with its choice, when it
    was set and ends, its uses and its state (active, ended, expired or used_up). Reads only."""
    _check(request, page_only=False)
    investigation_id, folder = _where(request)
    found = standing_rules.rules(investigation_id, folder) if investigation_id else []
    return {"rules": found, "limits": _limits()}


@router.post("/create", status_code=201)
def create_saga_standing_rule(body: RuleIn, request: Request) -> dict:
    """D306: the person sets a rule that approves taking the top of a running scan past a
    clear top, in this investigation only, for `hours` or `uses`, whichever ends first."""
    _person_only(request)
    investigation_id, folder = _where(request)
    try:
        return standing_rules.create(
            investigation_id, folder, choice=body.choice, hours=body.hours, uses=body.uses
        )
    except standing_rules.RuleError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/{rule_id}/end")
def end_saga_standing_rule(rule_id: str, request: Request) -> dict:
    """D306e: the person ends a rule at any time."""
    _person_only(request)
    investigation_id, folder = _where(request)
    if not investigation_id:
        raise HTTPException(404, "No such standing rule.")
    try:
        return standing_rules.end(investigation_id, folder, rule_id)
    except KeyError:
        raise HTTPException(404, "No such standing rule.") from None
