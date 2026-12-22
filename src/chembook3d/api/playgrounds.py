"""D235, FR-INV-04…07, D236, FR-INV-09: making a playground of an investigation, the playgrounds
the start page lists under their originals, discarding one, merging one into its original,
undoing that merge, and making one its own investigation. None is an MCP tool: Claude makes a
playground only through the Work on its own switch, and never merges, discards or moves one out,
nor undoes a merge (Q69, A171)."""

import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from chembook3d import autonomy, local_jobs, playgrounds, sync
from chembook3d import settings as app_settings
from chembook3d.api.claude import _panel, _refusal
from chembook3d.api.routes import (
    _SWITCHING,
    ChangeTurn,
    InvestigationOut,
    UtcDatetime,
    _begin_switch,
    _investigation,
    _investigation_out,
    _set_open,
    _staging,
    close_and_push,
    folder_path,
    open_pulled,
)
from chembook3d.investigation import (
    Investigation,
    InvestigationError,
    InvestigationLocked,
    acquire_ownership,
    open_investigation,
)
from chembook3d.services import playground_merge, playground_merge_undo

router = APIRouter(prefix="/api")


class AloneIn(BaseModel):
    """D235i: "Make a playground first" on the Work on its own warning: the switch's choices."""

    job_limit: int = Field(autonomy.DEFAULT_JOB_LIMIT, ge=60, le=14 * 24 * 3600)
    cloud: bool = False
    saga_jobs: bool = False  # D272b


class PlaygroundIn(BaseModel):
    folder: str  # the original's folder
    name: str | None = None  # None: the first "Playground N" not taken (A165)
    force: bool = False
    upgrade: bool = False
    # D235i: turn Work on its own on in the new playground, as the switch does
    alone: AloneIn | None = None


class DiscardIn(BaseModel):
    folder: str


class SagaJobOut(BaseModel):
    """D311: one Saga node attempt of the playground, and what its move hangs on."""

    attempt: str
    name: str  # "parent", "TS child retry", "single point", "relaxed scan"
    node_id: str
    node_label: str | None = None
    state: str  # prepared | submitted | queued | running | ended | imported
    unfinished: bool  # submitted, queued or running
    # None: its node is in the original, so it moves (Q143). Else the review change it hangs
    # on: it moves when that is ticked or brought, or with moves_unless_ticked (a node the
    # merge would remove) when it is not. A node no change adds has an id no change has: the
    # job stays whatever is ticked (Q144).
    change_id: str | None = None
    moves_unless_ticked: bool = False


class DiscardPreviewOut(BaseModel):
    folder: str
    name: str
    original_name: str
    files: int
    size: int  # bytes in the folder
    frees: int  # bytes discarding frees: files not hard-linked with the original's
    # D311d (Q146): its Saga jobs still submitted, queued or running, which refuse Discard
    saga_running: list[SagaJobOut] = []
    refused: str | None = None  # why Discard is refused now


class PlaygroundMadeOut(InvestigationOut):
    # what the app says once the playground is open (files copied, jobs left in the original)
    notice: str | None = None


class PlaygroundRowOut(BaseModel):
    folder: str
    name: str
    created_at: UtcDatetime | None = None
    merged_at: UtcDatetime | None = None
    changed: int | None = None
    foreign: bool = False


@router.get("/playgrounds", response_model=dict[str, list[PlaygroundRowOut]])
def list_playgrounds():
    """The playgrounds of each folder on the recent list, by that folder as the list holds it.
    Found by looking in its playgrounds/ folder; nothing is opened (D235)."""
    found = {}
    for folder in app_settings.load().recent:
        listed = playgrounds.rows(Path(folder))
        if listed:
            found[folder] = listed
    return found


def _notice(made: playgrounds.Made, busy: bool) -> str | None:
    said = []
    if made.copied:
        said.append(
            f"{made.copied} file{'s' if made.copied != 1 else ''} could not be hard-linked on "
            "this disk and were copied."
        )
    if busy:
        said.append("Local jobs are running in the original; their results will arrive there only.")
    return " ".join(said) or None


def _from_the_page(request: Request, what: str) -> None:
    """As the Work on its own switch (api/claude.py set_autonomy): the app's own page only, never
    Claude, which reaches the app without an origin (Q69)."""
    if _refusal(request.scope, request.headers) is not None or not request.headers.get("origin"):
        raise HTTPException(403, f"Only the app's own page can {what}")


@router.post("/playgrounds", response_model=PlaygroundMadeOut)
def make_playground(body: PlaygroundIn, request: Request):
    """New playground…: open the original as Open does (a linked one is pulled first), copy it
    into playgrounds/<name>/, close it again (pushing a linked one) and open the playground."""
    if body.alone is not None:
        _from_the_page(request, "change how Claude works")  # as the switch itself
    folder = folder_path(body.folder)
    switch = _begin_switch(request)
    name = body.name if body.name is not None else playgrounds.next_name(folder)
    current = getattr(request.app.state, "investigation", None)
    try:
        if current is not None and folder.resolve() == current.folder.resolve():
            made = playgrounds.make(current, name)
            busy = local_jobs.busy(current.folder)
        else:
            original, _status = open_pulled(folder, body.force, body.upgrade)
            try:
                made = playgrounds.make(original, name)
                busy = local_jobs.busy(original.folder)
                if sync.is_linked(original.folder):
                    sync.write_config_files(original.folder)  # playgrounds/ in .gitignore
            finally:
                close_and_push(original)
        investigation = open_investigation(made.folder)
    except InvestigationError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:  # a full disk, a folder the user may not write to
        raise HTTPException(422, f"The playground could not be made: {exc}") from exc
    state: autonomy.Autonomy = request.app.state.live.autonomy
    if body.alone is not None:
        # D235i: on in the playground, with no backup (its base and its original are the copy).
        # Turned on before the playground becomes the open investigation: the page's live link
        # can show it (and its Claude panel read the switch) before this request answers.
        alone = body.alone
        state.turn_on(
            investigation.folder,
            alone.job_limit,
            alone.cloud,
            backup=False,
            saga_jobs=alone.saga_jobs,
        )
    try:
        out = _set_open(request, investigation, switch)
    except HTTPException:
        if body.alone is not None and state.on_for(investigation.folder):
            state.turn_off()  # superseded: the playground was never shown
        raise
    if body.alone is not None:
        _panel(request.app).close_all()  # every panel terminal restarts, as when the switch changes
    return PlaygroundMadeOut(**out.model_dump(), notice=_notice(made, busy))


@router.get("/playgrounds/discard-preview", response_model=DiscardPreviewOut)
def discard_preview(folder: str):
    """What Discard's confirmation names: the playground, its original and its size."""
    try:
        return playgrounds.discard_preview(folder_path(folder))
    except InvestigationError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/playgrounds/discard", status_code=204)
def discard_playground(body: DiscardIn, request: Request):
    """Discard…: the playground's folder goes to the recycle bin (D235g, Q68). Closed first when
    it is the open investigation; refused while another app has it open."""
    _from_the_page(request, "discard a playground")
    folder = folder_path(body.folder)
    try:
        # a playground with no Saga job still running (D311d), before anything is closed
        playgrounds.refuse_saga_running(folder)
    except InvestigationError as exc:
        raise HTTPException(422, str(exc)) from exc
    with _SWITCHING:
        current = getattr(request.app.state, "investigation", None)
        closing = current is not None and folder.resolve() == current.folder.resolve()
        if closing:
            _begin_switch(request)
            request.app.state.investigation = None
    if closing:
        close_and_push(current)
        _staging(request).clear()
        state: autonomy.Autonomy = request.app.state.live.autonomy
        if state.on_for(current.folder):
            state.turn_off()
    try:
        playgrounds.discard(folder)
    except InvestigationLocked as exc:
        raise HTTPException(409, {"locked": exc.lock, "message": str(exc)}) from exc
    except InvestigationError as exc:
        raise HTTPException(422, str(exc)) from exc


# ---------- making a playground its own investigation (D236, FR-INV-09) ----------


class DetachPreviewOut(BaseModel):
    folder: str
    name: str  # the playground's
    original_name: str
    new_name: str  # the dialog's default: "Original (Playground)"
    place: str  # the dialog's default: the folder the original is in
    merged: bool
    saga_jobs: int = 0  # D311c: the Saga jobs that move with it


class DetachIn(BaseModel):
    folder: str  # the playground's folder
    target: str  # the new investigation's folder, not there yet
    name: str


class DetachedOut(InvestigationOut):
    notice: str | None = None


@router.get("/playgrounds/detach-preview", response_model=DetachPreviewOut)
def detach_preview(folder: str):
    """What Make its own investigation… starts from: the name and the place (A171)."""
    try:
        return playgrounds.detach_preview(folder_path(folder))
    except InvestigationError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/playgrounds/detach", response_model=DetachedOut)
def detach_playground(body: DetachIn, request: Request):
    """Make its own investigation…: the playground's folder moves out of its original to the
    chosen place and opens as an investigation of its own (D236, Q72, Q73). Closed first when it
    is the open investigation (Work on its own turned off, A171); refused before anything is
    closed while another app has it open, a local job runs in it, or the place is taken."""
    _from_the_page(request, "turn a playground into its own investigation")
    folder = folder_path(body.folder)
    try:
        playgrounds.check(folder)  # a playground, before anything is closed
        if "\0" in body.target:
            folder_path(body.target)  # refused; a relative one detach_target refuses itself
        playgrounds.detach_target(folder, Path(body.target))
        if local_jobs.busy(folder):
            raise playgrounds.PlaygroundError(
                "A local job is still running in the playground; its results would be lost. "
                "Wait for it to finish or cancel it first."
            )
    except InvestigationError as exc:
        raise HTTPException(422, str(exc)) from exc
    switch = _begin_switch(request)
    with _SWITCHING:
        current = getattr(request.app.state, "investigation", None)
        closing = current is not None and folder.resolve() == current.folder.resolve()
        if closing:
            request.app.state.investigation = None
    if closing:
        close_and_push(current)
        _staging(request).clear()
        state: autonomy.Autonomy = request.app.state.live.autonomy
        if state.on_for(current.folder):
            state.turn_off()
    try:
        done = playgrounds.detach(folder, Path(body.target), body.name)
        investigation = open_investigation(done.folder)
    except InvestigationError as exc:
        if closing:
            _reopen(request, folder, switch)
        if isinstance(exc, InvestigationLocked):
            raise HTTPException(409, {"locked": exc.lock, "message": str(exc)}) from exc
        raise HTTPException(422, str(exc)) from exc
    out = _set_open(request, investigation, switch)
    return DetachedOut(**out.model_dump(), notice=done.notice)


def _reopen(request: Request, folder: Path, switch: int) -> None:
    """The playground open again after a refused move, as it was before; if even that fails,
    none is open and the page goes to the start page."""
    try:
        _set_open(request, open_investigation(folder), switch)
    except (InvestigationError, HTTPException, OSError):
        pass


# ---------- merge (D235h, FR-INV-06) ----------


class MergeStartIn(BaseModel):
    folder: str  # the playground's folder
    force: bool = False  # as Open: open the original although its lock file says it is open
    upgrade: bool = False


class MergeIn(BaseModel):
    folder: str  # the playground's folder
    ticked: list[str] = Field(default_factory=list)  # change ids; what they need comes along


class MergeFieldOut(BaseModel):
    field: str
    base: Any = None
    playground: Any = None
    original: Any = None
    conflict: bool = False  # changed to different values on both sides


class MergeChangeOut(BaseModel):
    id: str  # "<record_type>:<record_id>"
    record_type: str
    record_id: str
    kind: str  # added | changed | removed | conflict
    label: str
    summary: str
    fields: list[MergeFieldOut]
    conflict: str | None = None  # why it is a conflict; ticking takes the playground's side
    ticked: bool  # the default
    requires: list[str]  # change ids it brings
    blocked: str | None = None  # why it cannot be merged


class MergeSectionOut(BaseModel):
    key: str
    title: str
    changes: list[MergeChangeOut]


class MergePlaygroundOut(BaseModel):
    name: str
    folder: str
    created_at: UtcDatetime | None = None


class MergeSagaOut(BaseModel):
    carried: list[SagaJobOut]  # moved to the original (the preview: would move)
    left: list[SagaJobOut]  # stay with the playground
    notice: str | None = None  # Q147; the preview's is what the merge would say


class MergeReviewOut(BaseModel):
    playground: MergePlaygroundOut
    original_name: str
    changed_since: int  # the original's history entries since the playground was made
    sections: list[MergeSectionOut]
    warnings: list[str] = []  # D264b: proposed edges still open; never a blocker
    saga_jobs: list[SagaJobOut] = []  # D311: every Saga attempt of the playground, oldest first


class MergeStartOut(InvestigationOut):
    review: MergeReviewOut


class MergeResultOut(BaseModel):
    counts: dict[str, int]  # added, changed, removed
    warnings: list[str] = []  # as the review's (D264b)
    brought: list[str]  # changes not ticked but needed by a ticked one
    blockers: list[str]
    backup: str | None = None  # the original's copy in backups/, once merged
    history_id: int | None = None  # the merge's entry in the original's history
    saga_jobs: MergeSagaOut | None = None  # D311: the Saga jobs that move and stay


def _merge_errors(exc: InvestigationError) -> HTTPException:
    if isinstance(exc, InvestigationLocked):
        return HTTPException(409, {"locked": exc.lock, "message": str(exc)})
    return HTTPException(422, str(exc))


def _playground_folder(folder: str, originals: list[Path], refusal: str) -> Path:
    """The playground folder the page names, accepted only as a folder directly inside the
    playgrounds/ folder of one of `originals`; anything else is refused before it is read."""
    candidate = os.path.realpath(folder_path(folder))
    for original in originals:
        inside = os.path.join(os.path.realpath(original), playgrounds.PLAYGROUNDS_DIR) + os.sep
        name = candidate[len(inside) :]
        if os.path.normcase(candidate).startswith(os.path.normcase(inside)) and name:
            if os.sep not in name and (os.altsep is None or os.altsep not in name):
                return Path(candidate)
    raise HTTPException(422, refusal)


def _started_playground(folder: str, request: Request) -> Path:
    """Merge… starts from the start page's row of a playground of a recent investigation, or from
    the band of the open playground (whose original is two folders up)."""
    originals = [Path(recent) for recent in app_settings.load().recent]
    current = getattr(request.app.state, "investigation", None)
    if current is not None:
        originals += [current.folder, current.folder.parent.parent]
    return _playground_folder(
        folder, originals, "Not a playground of an investigation on the recent list."
    )


def _open_original_playground(investigation: Investigation, folder: str) -> Path:
    return _playground_folder(
        folder, [investigation.folder], "Not a playground of the open investigation."
    )


def _review(investigation: Investigation, folder: Path) -> dict[str, Any]:
    try:
        return playground_merge.review(investigation, folder)
    except InvestigationError as exc:
        raise _merge_errors(exc) from exc


@router.post("/playgrounds/merge/start", response_model=MergeStartOut)
def start_merge(body: MergeStartIn, request: Request):
    """Merge…: close what is open, open the playground's original as Open does (a linked one is
    pulled first; lock and upgrade answers as Open's) and review the playground's changes."""
    _from_the_page(request, "merge a playground")
    try:
        found = playground_merge.playground(_started_playground(body.folder, request))
    except InvestigationError as exc:
        raise _merge_errors(exc) from exc
    current = getattr(request.app.state, "investigation", None)
    open_here = current is not None and current.folder.resolve() == found.folder
    if not open_here:
        try:  # refused before anything is closed while another app has the playground open
            acquire_ownership(found.folder).release()
        except InvestigationError as exc:
            raise _merge_errors(exc) from exc
    switch = _begin_switch(request)
    if current is not None and current.folder.resolve() == found.original:
        original = current
        out = _investigation_out(current)
    else:
        original, status = open_pulled(found.original, body.force, body.upgrade)
        out = _set_open(request, original, switch, status)  # closes the playground if open
    if open_here:
        state: autonomy.Autonomy = request.app.state.live.autonomy
        if state.on_for(current.folder):
            state.turn_off()
    # The original just opened, not the tab's notebook: the tab still names the playground
    # until the answer arrives, so the identity check of _investigation does not apply here.
    return MergeStartOut(**out.model_dump(), review=_review(original, found.folder))


@router.get("/playgrounds/merge/review", response_model=MergeReviewOut)
def merge_review(folder: str, request: Request):
    """The review again; the open investigation must be the playground's original."""
    investigation = _investigation(request)
    return _review(investigation, _open_original_playground(investigation, folder))


@router.post("/playgrounds/merge/preview", response_model=MergeResultOut)
def merge_preview(body: MergeIn, request: Request):
    """The merge of the ticked changes, run in a transaction that is rolled back: its counts,
    what it brings and what blocks it. Nothing is written."""
    _from_the_page(request, "merge a playground")
    try:
        investigation = _investigation(request)
        found = _open_original_playground(investigation, body.folder)
        return playground_merge.merge(investigation, found, body.ticked, dry_run=True)
    except InvestigationError as exc:
        raise _merge_errors(exc) from exc


@router.post("/playgrounds/merge", response_model=MergeResultOut)
def merge_playground(body: MergeIn, request: Request, _turn: ChangeTurn):
    """Merge the ticked changes into the open original: backed up first, one transaction, every
    merged change in its history; the playground is read-only afterwards (D235h, Q64). Refused
    with the blockers, changing nothing, when anything blocks it."""
    _from_the_page(request, "merge a playground")
    try:
        investigation = _investigation(request)
        found = _open_original_playground(investigation, body.folder)
        result = playground_merge.merge(investigation, found, body.ticked)
    except playground_merge.MergeBlocked as exc:
        raise HTTPException(409, {"blockers": exc.result["blockers"], "message": str(exc)}) from exc
    except InvestigationError as exc:
        raise _merge_errors(exc) from exc
    saga = result.get("saga_jobs") or {}
    state: autonomy.Autonomy = request.app.state.live.autonomy
    if saga.get("notice") and state.on_for(investigation.folder):
        # Q147 assumes Work on its own is off; where it is on here already, the watcher follows
        # the carried jobs from now on (D311)
        going = sum(1 for job in saga["carried"] if job["unfinished"])
        if going:
            jobs = "1 Saga job is" if going == 1 else f"{going} Saga jobs are"
            saga["notice"] = f"{jobs} now followed here, with Work on its own on."
    return result


# ---------- undoing a merge (D235j, FR-INV-07) ----------


class MergeUndoFieldsOut(BaseModel):
    label: str
    fields: list[str]


class MergeUndoKeptOut(BaseModel):
    label: str
    field: str


class MergeUndoOut(BaseModel):
    name: str  # the playground's
    blockers: list[str]
    removed: list[str]  # what the merge added, as its review named it
    restored: list[str]  # what the merge removed, brought back
    put_back: list[MergeUndoFieldsOut]  # fields going back to their value before the merge
    kept: list[MergeUndoKeptOut]  # fields changed again since, which keep their later value
    counts: dict[str, int]  # removed, restored, put_back, kept
    backup: str | None = None  # the original's copy in backups/, once undone
    playground_back: bool  # the playground is there and can be merged again
    history_id: int | None = None  # the undo's entry in the original's history
    saga_back: int = 0  # D311: Saga attempts moved back to the playground (preview: would move)


def _undo_errors(exc: InvestigationError) -> HTTPException:
    if isinstance(exc, playground_merge_undo.UndoMergeBlocked):
        return HTTPException(409, {"blockers": exc.result["blockers"], "message": str(exc)})
    return HTTPException(422, str(exc))


@router.get("/playgrounds/merge/{entry_id}/undo", response_model=MergeUndoOut)
def preview_merge_undo(entry_id: int, request: Request):
    """What undoing a merge would remove, bring back, put back and keep, and what blocks it,
    run in a transaction that is rolled back. Nothing is written."""
    try:
        return playground_merge_undo.undo(_investigation(request), entry_id, dry_run=True)
    except InvestigationError as exc:
        raise _undo_errors(exc) from exc


@router.post("/playgrounds/merge/{entry_id}/undo", response_model=MergeUndoOut)
def undo_merge(entry_id: int, request: Request, _turn: ChangeTurn):
    """Undo a merge as one new change (D235j): the original is backed up first; refused with the
    blockers, changing nothing, while later work builds on what the merge wrote. The playground
    is writable again and can be merged again."""
    _from_the_page(request, "undo a merge")
    try:
        return playground_merge_undo.undo(_investigation(request), entry_id)
    except InvestigationError as exc:
        raise _undo_errors(exc) from exc
