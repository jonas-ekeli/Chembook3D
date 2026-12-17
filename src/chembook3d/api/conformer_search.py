"""A CREST conformer search of a node (D318d, A233, FR-LOC-26, FR-CLOUD-16): the plan the
dialog shows (levels with the reason one is unavailable, the solvent, charge, multiplicity and
window it will use, and where it can run) and the start, on this computer as a local job or in
a Claude Code cloud session as a D93 job. The rules are in `services/conformer_search.py`; the
ensemble comes back through the CREST import (FR-IMP-10)."""

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from chembook3d import claude_panel, cloud_jobs, local_jobs, local_tools, sync
from chembook3d.api.jobs import _local_page_only, launcher, started_by
from chembook3d.api.local import _claude_limit, _refused
from chembook3d.api.routes import DbSession, _investigation
from chembook3d.models import Node
from chembook3d.services import conformer_search
from chembook3d.services import nodes as node_service
from chembook3d.services.records import RecordError, get

router = APIRouter(prefix="/api/conformer-search")


class LevelOut(BaseModel):
    value: str
    label: str
    solvent: str | None  # xTB's ALPB name it would run with (GFN2-xTB), else None: gas phase
    solvent_note: str
    local_available: bool  # on this computer
    local_reason: str | None
    cloud_available: bool = True


class WhereOut(BaseModel):
    value: Literal["local", "cloud"]
    label: str
    available: bool
    reason: str | None  # why it is not, or what a start will need


class PlanOut(BaseModel):
    node_id: str
    node_label: str
    atoms: int
    charge: int
    multiplicity: int
    window: float  # kcal/mol, the default
    max_window: float
    levels: list[LevelOut]
    where: list[WhereOut]
    crest_version: str


def _cloud_needs(request: Request) -> str | None:
    """What a cloud start will lack, named as starting a cloud job names it (D93, A233-5)."""
    if claude_panel.find_claude() is None:
        return (
            "Claude Code (the `claude` command) is not installed on this computer, so no cloud "
            "session can be started. Install it and sign in."
        )
    folder = _investigation(request).folder
    if not sync.is_linked(folder):
        return (
            "This investigation is not linked to a GitHub repository (Sync, then Link to "
            "GitHub): the cloud session clones the job from there. The Claude GitHub App must "
            "be installed on that repository for the session to push its result."
        )
    return None


@router.get("/plan")
def plan(request: Request, session: DbSession, node_id: str) -> PlanOut:
    """What a conformer search of this node would use and where it can run (D318d): per level
    the solvent (the node's level's, when xTB's ALPB knows it), charge and multiplicity from the
    node, the default energy window, and for each place whether it is available and why not.
    Changes nothing; start_conformer_search starts it."""
    node = get(session, Node, node_id, "Node")
    try:
        choices = {level: conformer_search.check(node, level) for level in conformer_search.LEVELS}
    except RecordError as exc:
        raise _refused(local_jobs.LocalJobError(str(exc))) from exc
    status = local_tools.crest_status()
    here = {item["value"]: item for item in status["levels"]}
    needs = _cloud_needs(request)
    first = choices[conformer_search.DEFAULT_LEVEL]
    return PlanOut(
        node_id=node.id,
        node_label=node.label,
        atoms=len(node_service.atoms_of(node)),
        charge=first.charge,
        multiplicity=first.multiplicity,
        window=conformer_search.DEFAULT_WINDOW,
        max_window=conformer_search.MAX_WINDOW,
        levels=[
            LevelOut(
                value=level,
                label=conformer_search.LEVELS[level],
                solvent=choices[level].solvent,
                solvent_note=choices[level].solvent_note,
                local_available=here[level]["available"],
                local_reason=here[level]["reason"],
            )
            for level in conformer_search.LEVELS
        ],
        where=[
            WhereOut(
                value="local",
                label=conformer_search.WHERE["local"],
                available=status["available"],
                reason=status["reason"],
            ),
            WhereOut(
                value="cloud",
                label=conformer_search.WHERE["cloud"],
                available=needs is None,
                reason=needs,
            ),
        ],
        crest_version=local_tools.CREST_VERSION,
    )


class StartIn(BaseModel):
    node_id: str = Field(description="A node with coordinates")
    level: Literal["gfn2", "gxtb"] = Field(
        "gfn2",
        description="gfn2: GFN2-xTB, with the ALPB solvent of the node's level when xTB's ALPB "
        "knows it, else gas phase; gxtb: g-xTB, gas phase (needs the g-xTB build installed). "
        "plan_conformer_search says which are available and why not",
    )
    window: float = Field(
        conformer_search.DEFAULT_WINDOW,
        gt=0,
        le=conformer_search.MAX_WINDOW,
        description="Energy window in kcal/mol; conformers above the lowest by more are dropped",
    )
    where: Literal["local", "cloud"] = Field(
        "local",
        description="local: on this computer as a local job (Linux, with CREST in the tools; "
        "not native Windows); cloud: in a Claude Code cloud session as a job in jobs/",
    )
    start: bool = Field(
        True,
        description="cloud only: false writes the job as a draft that start_cloud_job starts",
    )


class StartOut(BaseModel):
    where: Literal["local", "cloud"]
    job: dict[str, Any]
    start_error: str | None = None  # cloud: why the session did not start; the job is a draft


@router.post("")
def start(body: StartIn, request: Request, session: DbSession) -> StartOut:
    """D318d: start a CREST conformer search of the node's structure with the choices of the
    Conformer search dialog, on this computer or in a cloud session. Nothing is imported by
    itself: the ensemble is opened in the CREST import preview (Local jobs, Cloud jobs, or
    import_file on `ensemble_path`)."""
    _local_page_only(request)
    investigation = _investigation(request)
    folder = investigation.folder
    node = get(session, Node, body.node_id, "Node")
    if body.where == "local":
        if _claude_limit(request, folder) is not None:
            raise _refused(
                local_jobs.LocalJobError(
                    "A conformer search takes minutes to hours and has no time estimate, more "
                    "than the user allows for a job you start on your own. Tell the user, who "
                    "can start it from Conformer search (CREST)… or raise the limit."
                )
            )
        try:
            job = local_jobs.create_conformer_search(folder, node, body.level, body.window)
        except local_jobs.LocalJobError as exc:
            raise _refused(exc) from exc
        return StartOut(where="local", job=job)
    try:
        choices = conformer_search.check(node, body.level, body.window)
        record = conformer_search.create_cloud_job(folder, investigation.name, choices)
    except (RecordError, cloud_jobs.CloudJobError) as exc:
        raise _refused(local_jobs.LocalJobError(str(exc))) from exc
    start_error = None
    if body.start:
        try:
            cloud_jobs.start_job(folder, record["id"], launcher(request), started_by=started_by())
        except cloud_jobs.CloudJobError as exc:
            start_error = str(exc)
    job = cloud_jobs.job_status(folder, record["id"], launcher(request), fetch=False)
    return StartOut(where="cloud", job=job, start_error=start_error)
