"""D320c-d: the Saga lease of the open investigation, and the person's Take over and Hand over.

Page-only and the person's (`_persons_own` refuses the agent's requests); none is an MCP tool
(`tests/test_mcp.py` NOT_OFFERED: the person's choice, D320c). The agent can neither take nor
release a lease: these routes are the only way the app sends `take_lease` or `release_lease`.
"""

import asyncio

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from chembook3d import saga_handover, saga_lease, saga_records, saga_watch, sync
from chembook3d.api.hpc_jobs import _no_arguments, _persons_own, _target
from chembook3d.api.routes import _investigation
from chembook3d.remote import client

router = APIRouter(prefix="/api/hpc-jobs")
_REFUSAL = "Only the person takes over or hands over Saga jobs, from the app's own page (D320c)."


def _open(request: Request):
    """The open investigation and its info; a playground's Saga work stays here (D320f)."""
    investigation = _investigation(request)
    info = investigation.info()
    if info is None or not info.uuid:
        raise HTTPException(409, "The current investigation has no ID.")
    return investigation, info


def _record(investigation, info) -> dict:
    return {"investigation_id": info.uuid, "folder": str(investigation.folder)}


@router.get("/{server_id}/lease")
async def saga_lease_state(server_id: str, request: Request):
    """D320c, D320f: who acts on the open investigation's Saga jobs, for the Saga section's band.
    Answers `{"computer": name, "lease": lease | null, "handed_over": bool, "playgrounds":
    [lease], "lapse_hours": 2, "error": str | null}`; a lease is `{"name", "mine", "playground",
    "taken", "renewed", "released", "lapsed"}` (times in UTC, ISO 8601); `playgrounds` are the
    leases of playgrounds made from it, whose Saga work stays on their computer. `error` says
    why Saga could not be asked (no login). Quiet (D312d); the person's only."""
    _persons_own(request, _REFUSAL, page_only=False)
    investigation, info = _open(request)
    me = saga_lease.computer()
    answer = {
        "computer": me["name"],
        "lease": None,
        "handed_over": saga_lease.handed_over(info.uuid),
        "playgrounds": [],
        "lapse_hours": None,
        "error": None,
    }
    quiet = client.QUIET.set(True)
    try:
        found = await saga_lease.call(
            server_id, _target(server_id), {"operation": "lease_status", "investigation": info.uuid}
        )
    except HTTPException as exc:
        return {**answer, "error": str(exc.detail)}
    finally:
        client.QUIET.reset(quiet)
    for lease in found["leases"]:
        if lease["investigation"] == info.uuid:
            answer["lease"] = saga_lease.shown(lease)
        else:
            answer["playgrounds"].append(saga_lease.shown(lease))
    answer["lapse_hours"] = found["lapse"] / 3600
    return answer


class TakeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # the person confirmed the warning that another computer's lease has not lapsed
    force: bool = False


@router.post("/{server_id}/lease/take")
async def take_saga_lease(server_id: str, body: TakeIn, request: Request):
    """D320c-d: the person's Take over. Without `force` it is refused while another computer
    holds an unlapsed lease (the page warns, then sends `force`). Then the attempts Saga knows
    of this investigation that the folder lacks are rebuilt from their receipts and marked
    recovered; nothing is submitted. Answers `{"lease", "previous", "recovered": [attempt],
    "skipped": [{"attempt", "reason"}]}`. Page-only; not an MCP tool."""
    _persons_own(request, _REFUSAL)
    investigation, info = _open(request)
    if info.playground_of:
        raise HTTPException(409, saga_lease.PLAYGROUND)
    target = _target(server_id)
    by = saga_lease.acting(_record(investigation, info), taking=True)
    taken = await saga_lease.call(
        server_id, target, {"operation": "take_lease", "by": by, "force": body.force}
    )
    saga_records.mark(info.uuid, investigation.folder, "handed_over", None)
    saga_watch.lease_changed(investigation.folder)
    try:
        found = await saga_lease.recover(server_id, target, investigation)
    except HTTPException as exc:
        found = {"recovered": [], "skipped": [], "error": str(exc.detail)}
    await asyncio.to_thread(saga_handover.refresh, investigation.folder)  # D320b, D320e
    if found["recovered"]:
        request.app.state.live.changed("page")  # open tabs list the recovered jobs
    return {
        "lease": saga_lease.shown(taken["lease"]),
        "previous": saga_lease.shown(taken["previous"]),
        **found,
    }


@router.post("/{server_id}/lease/hand-over")
async def hand_over_saga_lease(server_id: str, request: Request):
    """D320c: the person's Hand over: this computer's watcher stops following the
    investigation's jobs, a linked investigation is synced, and the lease is released, so the
    next computer to act takes it. A sync that does not finish keeps the lease here (the watcher
    goes on). Answers `{"released": true, "sync": state | null}`. Page-only; not an MCP tool."""
    _persons_own(request, _REFUSAL)
    await _no_arguments(request, "Only the server ID is accepted.")
    investigation, info = _open(request)
    if info.playground_of:
        raise HTTPException(409, saga_lease.PLAYGROUND)
    target = _target(server_id)
    by = saga_lease.acting(_record(investigation, info))
    found = await saga_lease.call(
        server_id, target, {"operation": "lease_status", "investigation": info.uuid}
    )
    held = [x for x in found["leases"] if x["investigation"] == info.uuid]
    if not held or held[0]["computer"] != by["computer"] or held[0]["released"] is not None:
        raise HTTPException(
            409, "This computer does not hold the Saga lease of this investigation."
        )
    saga_records.mark(info.uuid, investigation.folder, "handed_over", True)  # the watcher stops
    saga_watch.lease_changed(investigation.folder)
    # D320b: the notes say what this computer holds now, before the sync carries them
    await asyncio.to_thread(saga_handover.refresh, investigation.folder, push=False)
    state = None
    if sync.is_linked(investigation.folder):
        try:
            synced = await asyncio.to_thread(
                sync.push, investigation.folder, True, ownership=investigation.ownership
            )
        except sync.SyncError as exc:
            synced = sync.SyncStatus("error", str(exc))
        state = synced.state
        if state != "up_to_date":
            saga_records.mark(info.uuid, investigation.folder, "handed_over", None)
            await asyncio.to_thread(saga_handover.refresh, investigation.folder)
            raise HTTPException(
                409,
                f"Sync did not finish ({synced.message}), so the Saga jobs stay with this "
                "computer. Sync, then hand over again.",
            )
    try:
        await saga_lease.call(server_id, target, {"operation": "release_lease", "by": by})
    except HTTPException as exc:
        raise HTTPException(
            409,
            f"{exc.detail} This computer no longer follows these jobs; the lease lapses 2 hours "
            "after its last look, or Take over on the other computer at once with a warning.",
        ) from exc
    return {"released": True, "sync": state}
