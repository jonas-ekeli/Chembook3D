"""HTTP API of archiving to long-term storage (D315, A229). The rules are in
`services/archive.py` and the script in `services/archive_script.py`; these handlers list the
outputs' folders, create files and read the report through the keeper, and nothing else.

On the cluster the app only lists, reads and creates new files: the keeper's `list` on the
folders of the investigation's own outputs (never a path the caller names), `download` of the
run's own report, and new files by exclusive create. Who creates them decides how (D126,
D301): the person's page (with its Origin) through `upload` (the script, with the next free
name when its name is taken) and `place` (outputs of this computer, D315g); the panel agent
(`X-Chembook-Client: claude`, no Origin) only through the keeper's `write`, so only while the
person lets it add new files on that server and only in the terminal's current directory and
below. When the agent's file cannot go that way, the answer says to press the button in the
Archive window. No command is run on a cluster: the person runs the script.
"""

import asyncio
import posixpath
import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from chembook3d.api.live import AGENT, CLIENT_HEADER
from chembook3d.api.remote import _check, _saved
from chembook3d.api.routes import _investigation
from chembook3d.models import ArchiveRecord, ArchiveRun, InvestigationInfo, SourceFile
from chembook3d.remote import client, keeper, servers
from chembook3d.services import archive, archive_script

router = APIRouter(prefix="/api/archive")

ARCHIVE_PROTOCOL = 21  # the keeper that lists links, places files and passes the report on


# ---------- who asks, and the keeper ----------


def _reader(request: Request) -> None:
    """A read (GET): the page or the panel agent. Browsers may leave Origin out of a
    same-origin GET, so it is not asked for; `_refusal` still holds the request to this
    computer and the app's own origin."""
    _check(request, page_only=False)


def _agent(request: Request) -> bool:
    """For a POST: True for the panel agent, False for the app's own page (its fetch always
    sends Origin); anyone else is refused."""
    _check(request, page_only=False)
    if request.headers.get(CLIENT_HEADER) == AGENT:
        return True
    if request.headers.get("origin") is None:
        raise HTTPException(403, "Only the app's own page or its panel agent can archive.")
    return False


async def _keeper(server: servers.Server, op: str, **fields) -> dict:
    try:
        return await client.call(op, server=server.id, **fields)
    except client.KeeperError as exc:
        message = str(exc)
        if message == "Not logged in.":
            message = f"Not logged in to {server.name}. Log in in the app's {server.name} tab."
        raise HTTPException(409, message) from exc


async def _ready(server: servers.Server) -> None:
    try:
        ping = await client.call("ping")
    except client.KeeperError as exc:
        raise HTTPException(409, f"Not logged in to {server.name}.") from exc
    if ping.get("protocol", 1) < ARCHIVE_PROTOCOL:
        raise HTTPException(
            409,
            f"The connection to {server.name} was opened by an older version of Chembook3D, "
            "which cannot archive. Log out and log in again after the old keeper exits (at "
            "least a minute).",
        )


def _refused(exc: archive.ArchiveError) -> HTTPException:
    return HTTPException(422, str(exc))


# ---------- listing the outputs' folders ----------


def _listed(folder: str, entries: list[dict]) -> list[archive.Listed]:
    return [
        archive.Listed(posixpath.join(folder, e["name"]), e.get("size"), e.get("link") is True)
        for e in entries
        if e.get("kind") == "file" or (e.get("kind") == "directory" and e.get("link"))
    ]


async def _list(server: servers.Server, folder: str) -> list[dict] | str:
    try:
        answer = await client.call("list", server=server.id, path=folder)
    except client.KeeperError as exc:
        if str(exc) == "Not logged in.":
            raise HTTPException(409, f"Not logged in to {server.name}.") from exc
        return str(exc)
    if answer.get("path") != folder:
        return f"it resolves to {answer.get('path')}, which is not the folder imported from"
    return answer["entries"]


async def _tree(server: servers.Server, folder: str) -> list[archive.Listed] | str:
    """D315e: a Saga helper attempt folder, every file below it (links not followed)."""
    found: list[archive.Listed] = []
    waiting = [(folder, 0)]
    while waiting:
        path, depth = waiting.pop()
        entries = await _list(server, path)
        if isinstance(entries, str):
            return entries
        for entry in entries:
            full = posixpath.join(path, entry["name"])
            if entry.get("kind") == "directory" and not entry.get("link"):
                if depth >= archive.TREE_DEPTH:
                    return f"it is more than {archive.TREE_DEPTH} folders deep"
                waiting.append((full, depth + 1))
            elif entry.get("kind") == "file" or entry.get("link"):
                found.append(archive.Listed(full, entry.get("size"), entry.get("link") is True))
        if len(found) > archive.TREE_LIMIT:
            return f"it holds more than {archive.TREE_LIMIT} files"
    return found


async def _listings(server: servers.Server, collected: archive.Collected) -> archive.Listings:
    flat, whole = collected.folders()
    listings: archive.Listings = {}
    for folder in sorted(flat):
        entries = await _list(server, folder)
        listings[folder] = entries if isinstance(entries, str) else _listed(folder, entries)
    for folder in sorted(whole):
        listings[folder] = await _tree(server, folder)
    return listings


class PlanIn(BaseModel):
    server_id: str = Field(description="The work cluster the outputs were imported from")
    location: str | None = Field(
        None,
        description="The archive folder: a full path the work cluster can write "
        "(/nird/datapeak/NS1234K) or host:/path on another host; left out, the one remembered",
    )
    include: list[str] = Field(
        default_factory=list, description="Full paths of the plan's choices to add (ticks)"
    )
    exclude: list[str] = Field(
        default_factory=list,
        description="Full paths of planned files to leave out; an output's path leaves out its job",
    )
    levels: list[str] = Field(
        default_factory=list,
        description="D316: composite level keys (levelId~geometryLevelId, from "
        "get_energy_options): plan only the calculations behind the energies at them; none: "
        "every output not archived yet",
    )


async def _plan(request: Request, body: PlanIn, agent: bool) -> tuple[archive.Plan, servers.Server]:
    investigation = _investigation(request)
    server = _saved(body.server_id)

    def gather() -> archive.Collected:
        with investigation.sessions() as session:
            archive.refuse_playground(session)
            text = body.location or archive.remembered(session).get(server.id)
            if not text:
                raise archive.ArchiveError("Give the archive folder (location).")
            location = archive.parse_location(text)
            found = archive.collect(session, investigation.folder, server, servers.load(), location)
            archive.narrow(session, found, body.levels)  # D316
            return found

    try:
        collected = await asyncio.to_thread(gather)
    except archive.ArchiveError as exc:
        raise _refused(exc) from exc
    if collected.remote:
        await _ready(server)
    listings = await _listings(server, collected)

    def build() -> archive.Plan:
        with investigation.sessions() as session:
            return archive.plan(session, collected, listings, body.include, body.exclude)

    found = await asyncio.to_thread(build)
    # The page is told when the archive folder is not there; the agent's listings stay on the
    # investigation's own folders (the location is its argument), so it is not listed for it.
    if collected.remote and collected.location.mounted and not agent:
        there = await _list(server, collected.location.path)
        if isinstance(there, str):
            found.warnings.append(
                f"The archive folder {collected.location.path} could not be listed ({there}); "
                "the script stops if it is not there."
            )
    return found, server


@router.post("/plan")
async def plan_archive(body: PlanIn, request: Request) -> dict[str, Any]:
    """D315a, e, f: what an archive run would copy and where, with warnings; changes nothing."""
    found, _ = await _plan(request, body, _agent(request))
    return found.as_dict()


# ---------- runs ----------


def _run_out(run: ArchiveRun, applied: int = 0) -> dict[str, Any]:
    jobs = run.plan.get("jobs", [])
    files = [f for j in jobs for f in j["files"]]
    name = posixpath.basename(run.script_path)
    return {
        "id": run.id,
        "server_id": run.server_id,
        "location": run.location,
        "mounted": run.plan.get("host") is None,
        "created_at": run.created_at.isoformat() + "Z",
        "state": run.state,
        "script_path": run.script_path,
        "command": f"bash '{name}'" if name else "",
        "report_path": run.report_path,
        "jobs": len(jobs),
        "files": len(files),
        "from_this_computer": sum(1 for f in files if f["src"] == archive_script.PC),
        "applied_outputs": applied,
        "levels": [lv["label"] for lv in run.plan.get("levels", [])],
    }


@router.get("")
def archive_state(request: Request) -> dict[str, Any]:
    """The remembered archive folders and the runs of this investigation, newest first."""
    _reader(request)
    investigation = _investigation(request)
    with investigation.sessions() as session:
        counts: dict[int, int] = {}
        for record in session.query(ArchiveRecord):
            counts[record.run_id] = counts.get(record.run_id, 0) + 1
        runs = session.query(ArchiveRun).order_by(ArchiveRun.id.desc()).all()
        return {
            "locations": archive.remembered(session),
            "runs": [_run_out(r, counts.get(r.id, 0)) for r in runs if r.script_path],
            "archived_outputs": sum(counts.values()),
        }


def _not_written(server: servers.Server, why: str) -> HTTPException:
    return HTTPException(
        409,
        f"{why} The person can press Write script in the Archive window instead, which "
        f"creates it in the {server.name} terminal's current folder.",
    )


async def _create_script(
    server: servers.Server, name: str, text: str, agent: bool
) -> dict[str, Any]:
    """The script as a new file in the terminal's current directory; never over a file."""
    if not agent:
        answer = await _keeper(server, "upload", name=name, text=text, free=True)
        return {"path": answer["path"]}
    if len(text.encode("utf-8")) > keeper.MAX_WRITE:
        raise _not_written(server, "The script is larger than Claude may write.")
    try:
        answer = await client.call("write", server=server.id, path=name, text=text)
        if not answer.get("written") and answer.get("free"):
            answer = await client.call(
                "write", server=server.id, path=posixpath.basename(answer["free"]), text=text
            )
    except client.KeeperError as exc:
        raise _not_written(server, str(exc)) from exc
    if not answer.get("written"):
        raise _not_written(server, f"{answer.get('path')} is there already.")
    return {"path": answer["path"]}


@router.post("/runs")
async def write_archive_script(body: PlanIn, request: Request) -> dict[str, Any]:
    """D315a: plan again and write the plan as one bash script, created as a new file in the
    terminal's current folder, for the person to run there."""
    agent = _agent(request)
    found, server = await _plan(request, body, agent)
    if not found.planned:
        raise HTTPException(422, "Nothing to archive: no job of the plan can be copied.")
    await _ready(server)  # the script goes to the server's terminal
    investigation = _investigation(request)

    def create_run() -> tuple[int, str, str]:
        with investigation.sessions.begin() as session:
            run = ArchiveRun(
                token=secrets.token_hex(16),
                server_id=server.id,
                location=found.location.text,
                plan=found.stored(),
                state="new",
            )
            session.add(run)
            session.flush()
            info = session.get(InvestigationInfo, 1)
            name = info.name if info is not None else investigation.folder.name
            try:
                text = archive_script.script(archive.spec(session, run, name))
            except ValueError as exc:
                raise HTTPException(422, f"The script could not be written safely: {exc}") from exc
            return run.id, archive.script_name(found.top, run.id, run.created_at), text

    run_id, name, text = await asyncio.to_thread(create_run)
    try:
        written = await _create_script(server, name, text, agent)
    except BaseException:
        with investigation.sessions.begin() as session:
            session.delete(session.get(ArchiveRun, run_id))
        raise
    with investigation.sessions.begin() as session:
        run = session.get(ArchiveRun, run_id)
        run.script_path = written["path"]
        run.state = "written"
        archive.remember(session, server.id, found.location)
        out = _run_out(run)
    files = out["from_this_computer"]
    steps = [f"In the {server.name} terminal, run: {out['command']}"]
    if files:
        steps.insert(
            0,
            f"First send the {files} output(s) from this computer (Send outputs, or "
            "send_archive_outputs).",
        )
    return {**out, "plan": found.as_dict()["counts"], "next": steps}


def _run(session, run_id: int, discarded: bool = False) -> ArchiveRun:
    archive.refuse_playground(session)
    run = session.get(ArchiveRun, run_id)
    if run is None or not run.script_path:
        raise HTTPException(404, "No such archive run.")
    if run.state == "discarded" and not discarded:
        raise HTTPException(409, f"Run {run.id} was discarded.")  # D317b
    return run


def _pc_targets(run: ArchiveRun) -> tuple[str, str]:
    """Where outputs of this computer go: the archive folder (mounted), or a new folder beside
    the script that the script copies on (another host, A229-2)."""
    if run.plan.get("host") is None:
        return run.plan["archive"], ""
    stem = posixpath.basename(run.script_path).removesuffix(".sh")
    return posixpath.dirname(run.script_path), f"{stem}-pc/"


def _as_text(path: Path) -> str | None:
    """A file's text as the keeper's `write` would store it byte for byte, else None."""
    if path.stat().st_size > keeper.MAX_WRITE:
        return None
    data = path.read_bytes()
    if b"\x00" in data or b"\r\n" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


@router.post("/runs/{run_id}/outputs")
async def send_archive_outputs(run_id: int, request: Request) -> dict[str, Any]:
    """D315g, A229-2: the run's outputs from this computer (the investigation's stored copies)
    created as new files where the script expects them. A file already there is left alone:
    the script compares it with the stored copy's SHA-256."""
    agent = _agent(request)
    investigation = _investigation(request)
    with investigation.sessions() as session:
        run = _run(session, run_id)
        server = _saved(run.server_id)
        root, prefix = _pc_targets(run)
        wanted = []
        for job in run.plan["jobs"]:
            for f in job["files"]:
                if f["src"] == archive_script.PC:
                    source = session.get(SourceFile, f["outputs"][0])
                    if source is None:
                        continue
                    local = investigation.folder.joinpath(*source.stored_path.split("/"))
                    wanted.append((prefix + f["dst"], local))
    if not wanted:
        return {"sent": [], "there": [], "refused": [], "note": "No outputs of this computer."}
    if not agent:
        await _ready(server)
    sent, there, refused = [], [], []
    for path, local in wanted:
        if not agent:
            try:
                answer = await client.call(
                    "place",
                    timeout=keeper.COPY_WAIT,
                    server=server.id,
                    root=root,
                    path=path,
                    local=str(local),
                )
            except client.KeeperError as exc:
                if str(exc) == "Not logged in.":
                    raise HTTPException(409, f"Not logged in to {server.name}.") from exc
                refused.append({"path": f"{root}/{path}", "why": str(exc)})
                continue
            (sent if answer["sent"] else there).append(answer["path"])
            continue
        text = await asyncio.to_thread(_as_text, local)
        if text is None:
            refused.append({"path": f"{root}/{path}", "why": "not plain text Claude may write"})
            continue
        try:
            answer = await client.call("write", server=server.id, path=f"{root}/{path}", text=text)
        except client.KeeperError as exc:
            refused.append({"path": f"{root}/{path}", "why": str(exc)})
            continue
        (sent if answer.get("written") else there).append(answer["path"])
    note = "Nothing on the server was replaced."
    if refused:
        note += (
            " Some files could not be written by Claude: the person presses Send outputs in "
            "the Archive window for them."
        )
    return {"sent": sent, "there": there, "refused": refused, "note": note}


# ---------- the report ----------


async def _read_report(server: servers.Server, run: ArchiveRun) -> tuple[str, str]:
    """The newest report of the run's script, read from beside the script (the path comes from
    the run, never from the caller)."""
    folder = posixpath.dirname(run.script_path)
    stem = posixpath.basename(run.script_path).removesuffix(".sh")
    answer = await _keeper(server, "list", path=folder)
    found = [
        (number, entry)
        for entry in answer["entries"]
        if entry.get("kind") == "file"
        and not entry.get("link")
        and (number := archive.report_number(stem, entry["name"])) is not None
    ]
    if not found:
        raise HTTPException(
            409,
            f"No report of run {run.id} beside {run.script_path} yet. Run the script in the "
            f"{server.name} terminal first.",
        )
    _, entry = max(found, key=lambda item: item[0])
    if (entry.get("size") or 0) > archive.REPORT_LIMIT:
        raise HTTPException(422, "The report is too large to be an archive report.")
    path = posixpath.join(folder, entry["name"])
    temporary = Path(tempfile.mkdtemp(prefix="chembook3d-archive-"))
    try:
        answer = await _keeper(
            server, "download", timeout=keeper.COPY_WAIT, paths=[path], folder=str(temporary)
        )
        if answer["failed"] or not answer["files"]:
            raise HTTPException(409, f"Could not read {path}.")
        text = Path(answer["files"][0]["local"]).read_text(encoding="utf-8", errors="replace")
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    return path, text


def _counts(checked: list[archive.Checked]) -> dict[str, int]:
    return {
        "ready": sum(c.state == "ready" for c in checked),
        "skipped": sum(c.state == "skipped" for c in checked),
        "applied": sum(c.state == "applied" for c in checked),
        "flagged": sum(bool(c.flagged) for c in checked),
    }


async def _checked(request: Request, run_id: int):
    investigation = _investigation(request)
    with investigation.sessions() as session:
        run = _run(session, run_id)
        server = _saved(run.server_id)
        session.expunge(run)
    path, text = await _read_report(server, run)
    return investigation, server, path, text


@router.get("/runs/{run_id}/report")
async def read_archive_report(run_id: int, request: Request) -> dict[str, Any]:
    """D315b, c: the run's newest report, checked: which jobs it lets apply and why the others
    not. Changes nothing."""
    _reader(request)
    investigation, _, path, text = await _checked(request, run_id)
    with investigation.sessions() as session:
        run = _run(session, run_id)
        try:
            lines = archive.parse_report(text, run)
        except archive.ArchiveError as exc:
            raise _refused(exc) from exc
        checked = archive.check(session, run, lines)
    statuses: dict[str, int] = {}
    for line in lines:
        statuses[line.status] = statuses.get(line.status, 0) + 1
    return {
        "run_id": run_id,
        "report_path": path,
        "statuses": statuses,
        "counts": _counts(checked),
        "jobs": [c.as_dict() for c in checked],
    }


@router.post("/runs/{run_id}/apply")
async def apply_archive_report(run_id: int, request: Request) -> dict[str, Any]:
    """D315c, A229-3, A229-4: the jobs the report shows fully copied with equal SHA-256 sums
    take the archive as their outputs' origin, the old one kept in an archive record; one
    history entry, undone by Undo in the history."""
    _agent(request)
    investigation, server, path, text = await _checked(request, run_id)
    with investigation.sessions.begin() as session:
        run = _run(session, run_id)
        try:
            checked = archive.check(session, run, archive.parse_report(text, run))
        except archive.ArchiveError as exc:
            raise _refused(exc) from exc
        entry = archive.apply(session, run, server, checked)
        run.report_path = path
    return {
        "run_id": run_id,
        "report_path": path,
        "entry_id": entry.id if entry is not None else None,
        "counts": _counts(checked),
        "applied": [c.as_dict() for c in checked if c.state == "ready"],
        "skipped": [c.as_dict() for c in checked if c.state == "skipped"],
        "already": [c.folder for c in checked if c.state == "applied"],
        "note": "Nothing on the server was changed; only the outputs' origins in the "
        "investigation. Undo it from the history."
        if entry is not None
        else "No job could be applied.",
    }


@router.post("/runs/{run_id}/discard")
def discard_archive_run(run_id: int, request: Request) -> dict[str, Any]:
    """D317: give up a run that has no standing archive record, so its outputs are planned
    again by a new run. Its report can then never be checked or applied. The script stays where
    it is (the app never deletes on a server), and so do files Send outputs placed."""
    _agent(request)
    investigation = _investigation(request)
    with investigation.sessions.begin() as session:
        run = _run(session, run_id, discarded=True)
        try:
            archive.discard(session, run)
        except archive.ArchiveError as exc:
            raise HTTPException(409, str(exc)) from exc
        server = servers.find(run.server_id)
        out = _run_out(run)
    where = server.name if server else out["server_id"]
    note = (
        f"Run {run_id} was discarded: its report can no longer be applied. The script "
        f"{out['script_path']} is still on {where}; the app does not delete it there."
    )
    if out["from_this_computer"]:
        note += (
            " Files Send outputs may already have placed in the archive stay there too; a "
            "new run finds them present and leaves them alone."
        )
    return {**out, "note": note}


# ---------- undo (D315c) ----------


@router.get("/applies/{entry_id}/undo")
def preview_archive_undo(entry_id: int, request: Request) -> dict[str, Any]:
    """What undoing an apply would put back, and what blocks it (the page's, as Undo merge)."""
    _reader(request)
    with _investigation(request).sessions() as session:
        try:
            return archive.undo_plan(session, entry_id).as_dict()
        except archive.ArchiveError as exc:
            raise _refused(exc) from exc


@router.post("/applies/{entry_id}/undo")
def undo_archive(entry_id: int, request: Request) -> dict[str, Any]:
    """The outputs of one apply get their old origins back; their records go, so a later run
    takes the files again. Nothing on the server changes. The page's only (its POST carries
    Origin): Undo in the history, never a panel tool. 409 with the blockers when an output's
    origin changed since."""
    _check(request)
    with _investigation(request).sessions.begin() as session:
        try:
            archive.refuse_playground(session)
            found = archive.undo_plan(session, entry_id)
        except archive.ArchiveError as exc:
            raise _refused(exc) from exc
        if found.blockers:
            message = " ".join(found.blockers)
            raise HTTPException(409, {"blockers": found.blockers, "message": message})
        entry = archive.undo(session, entry_id)
        session.flush()
        return {**found.as_dict(), "undo_entry_id": entry.id}
