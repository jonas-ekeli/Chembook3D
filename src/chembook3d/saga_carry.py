"""D311 (Q143–Q147): a playground's Saga node jobs carried over to its original when it is
merged, and back when the merge is undone.

A Saga node job is bound to an investigation only in this computer's config folder
(`servers.folder()`), by the `folder` and `investigation_id` of three kinds of record:
`prepared-jobs/<attempt>.json` (`api/hpc_jobs._record` refuses another folder or uuid),
`saga-watch/<attempt>.json` (`saga_watch.entries` by folder) and
`saga-node-requests/<id>.json` (`_open_node_request`, `_request_with_room`). The import
markers (`saga-node-imports/`, calculation ids, which a merge keeps) and the salvage records
(`saga-node-salvage/`) name neither, and the helper on Saga, the keeper and
`remote/saga_access.py` never see them: moving a job is app-local.

`_store_record` is write-once, so a repeat can never take over another investigation's job;
the carry is its own deliberate rewrite, called only from the merge and its undo with
folders they validated (the playground in `<original>/playgrounds/<name>/` and its own
original). It changes only `folder` and `investigation_id` and adds `carried_from`
(`{folder, investigation_id, entry}`, the merge's history entry), each record replaced whole
(a temporary file in the same folder, then a rename) with its times kept: `_node_attempts`
dates an attempt, and `_request_with_room` orders requests, by the file's time. A record is
rewritten only while it still names the place it is moved from, so running a carry again
finishes one cut short and changes nothing after a whole one.

Q143: every attempt (parent, TS child, single point, scan, retries; ended and imported too)
whose node is in the original after the merge moves, with its node's requests, so their
start counts go on. Q144: the others stay with the playground. The operator's test jobs
(`saga_minimum`, `saga_ts`) belong to no node and stay too.

Q145 (D311c): Make its own investigation… takes every Saga record of the playground along (all
its Saga attempts, test jobs too, and its node requests), right after the folder's last rename,
so a record never names a folder that is not a whole investigation; its uuid stays. Records an
earlier merge carried to the original name the original and stay. Q146 (D311d): Discard is
refused while one of the playground's Saga jobs is unfinished (`unfinished`).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from chembook3d import saga_watch

log = logging.getLogger(__name__)

HEX32 = re.compile(r"[0-9a-f]{32}")
UNFINISHED = saga_watch.ACTIVE  # submitted, queued, running
_lock = threading.Lock()  # one carry at a time


# ---------- reading ----------


def _read(path: Path) -> dict | None:
    try:
        found = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def _same(a: Any, b: Any) -> bool:
    """Two folders the same, however each was written."""
    if not isinstance(a, str | Path) or not isinstance(b, str | Path) or not a or not b:
        return False
    try:
        return os.path.normcase(Path(a).resolve()) == os.path.normcase(Path(b).resolve())
    except (OSError, ValueError, RuntimeError):
        return False


def _at(record: dict, place: dict) -> bool:
    """Whether a record names this investigation: its uuid and its folder."""
    return record.get("investigation_id") == place["investigation_id"] and _same(
        record.get("folder"), place["folder"]
    )


def place(folder: Path | str, uuid: str) -> dict:
    return {"folder": str(folder), "investigation_id": uuid}


def name(record: dict) -> str:
    """As `saga_watch.name` without the node: "parent", "TS child retry", "single point"."""
    what = saga_watch.KINDS.get(record.get("kind"), "parent")
    return what + (" retry" if record.get("retry_of") else "")


def attempts(folder: Path | str, uuid: str) -> list[dict]:
    """The Saga node attempts of one investigation, oldest first, as the merge review lists
    them (SagaJobOut), with their state as `_node_attempts` reads it."""
    from chembook3d.api import hpc_jobs
    from chembook3d.remote import servers

    here = place(folder, uuid)
    directory = servers.folder() / "prepared-jobs"
    found = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        record = _read(path)
        if (
            record is None
            or record.get("investigation_id") != uuid
            or record.get("pilot") not in hpc_jobs._SAGA_PILOTS
            or not isinstance(record.get("node_id"), str)
            or not _at(record, here)
        ):
            continue
        try:
            attempt = f"{int(path.stem, 16):032x}"
            prepared = path.stat().st_mtime
        except (OSError, ValueError):
            continue
        watched = _read(saga_watch._path(attempt))
        try:
            marker = hpc_jobs._marker(attempt)
        except (OSError, ValueError):
            marker = None
        if marker or (watched or {}).get("imported"):
            state = "imported"
        elif watched is None:
            state = "prepared"
        else:
            state = str(watched.get("state") or "submitted")
        found.append(
            (
                prepared,
                attempt,
                {
                    "attempt": attempt,
                    "name": name(record),
                    "node_id": record["node_id"],
                    "node_label": record.get("node_label"),
                    "state": state,
                    "unfinished": state in UNFINISHED,
                    "change_id": None,
                    "moves_unless_ticked": False,
                },
            )
        )
    return [job for _t, _a, job in sorted(found, key=lambda f: (f[0], f[1]))]


def requests(folder: Path | str, uuid: str) -> list[dict]:
    """The Saga node requests of one investigation: {request_id, node_id}."""
    from chembook3d.remote import servers

    here = place(folder, uuid)
    directory = servers.folder() / "saga-node-requests"
    found = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        record = _read(path)
        if record is None or record.get("investigation_id") != uuid or not _at(record, here):
            continue
        request_id = record.get("request_id")
        if isinstance(request_id, str) and HEX32.fullmatch(request_id):
            found.append({"request_id": request_id, "node_id": record.get("node_id")})
    return found


# ---------- planning ----------


def plan(
    source: dict, target: dict, jobs: list[dict], node_requests: list[dict], node_ids: set[str]
) -> dict:
    """Q143/Q144: the attempts and requests that move (their node is among `node_ids`, the
    nodes the target has once the merge is done), and the jobs that stay. A request moves
    with its node, whether or not an attempt of it is still stored."""
    carried = [j for j in jobs if j["node_id"] in node_ids]
    return {
        "from": dict(source),
        "to": dict(target),
        "attempts": [j["attempt"] for j in carried],
        "requests": sorted(r["request_id"] for r in node_requests if r["node_id"] in node_ids),
        "carried": carried,
        "left": [j for j in jobs if j["node_id"] not in node_ids],
    }


def stored(found: dict) -> dict:
    """The plan as the merge's history entry keeps it, for its undo and a carry cut short."""
    return {k: found[k] for k in ("from", "to", "attempts", "requests")}


def merge_places(found, folder: Path, uuid: str | None) -> tuple[dict, dict]:
    """From a playground (`playground_merge.Playground`, validated) to its own original only:
    the open investigation `folder` with `uuid` must be the one it was made from."""
    from chembook3d import playgrounds

    original = Path(folder).resolve()
    if (
        original != found.original
        or found.folder.parent != original / playgrounds.PLAYGROUNDS_DIR
        or not uuid
        or uuid != found.of
        or not found.uuid
    ):
        raise ValueError("Saga jobs move only from a playground to its own original")
    return place(found.folder, found.uuid), place(folder, uuid)


def _valid(found: dict, detached: bool = False) -> bool:
    """A plan of a merge or its undo: between two investigations. `detached` (Q145): one
    investigation, its uuid kept, from its folder in its original's playgrounds/ to another."""
    try:
        ends = (found["from"], found["to"])
        same = ends[0]["investigation_id"] == ends[1]["investigation_id"]
        return (
            all(isinstance(p["folder"], str) and p["folder"] for p in ends)
            and all(isinstance(p["investigation_id"], str) and p["investigation_id"] for p in ends)
            and same == detached
            and (not detached or _playground_folder(ends[0]["folder"]))
            and (not detached or not _same(ends[0]["folder"], ends[1]["folder"]))
            and all(isinstance(a, str) and HEX32.fullmatch(a) for a in found["attempts"])
            and all(isinstance(r, str) and HEX32.fullmatch(r) for r in found["requests"])
        )
    except (KeyError, TypeError):
        return False


# ---------- writing ----------


def _replace(source: str, target: Path) -> None:
    """os.replace; on Windows a reader holding the target briefly refuses it, so try again."""
    for delay in (0.02, 0.05, 0.1, 0.2, 0.4):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if os.name != "nt":
                raise
            time.sleep(delay)
    os.replace(source, target)


def _publish(path: Path, record: dict) -> None:
    """Replace a record whole, keeping its times (the new file has them before it is in place)."""
    stat = path.stat()
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".carry-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.utime(temporary, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        _replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def _move(path: Path, source: dict, target: dict, entry: Any) -> bool:
    """One record from `source` to `target`, only while it still names `source`."""
    record = _read(path)
    if record is None or not _at(record, source):
        return False
    came = {"folder": record["folder"], "investigation_id": record["investigation_id"]}
    moved = {
        **record,
        "folder": target["folder"],
        "investigation_id": target["investigation_id"],
        "carried_from": {**came, "entry": entry},
    }
    _publish(path, moved)
    return True


def _move_back(path: Path, source: dict, target: dict, entry: Any) -> bool:
    """One record carried by `entry` back from `target` to where it came from (`source`),
    only while it still names `target`."""
    record = _read(path)
    came = (record or {}).get("carried_from")
    if (
        record is None
        or not isinstance(came, dict)
        or came.get("entry") != entry
        or came.get("investigation_id") != source["investigation_id"]
        or not _same(came.get("folder"), source["folder"])
        or not _at(record, target)
    ):
        return False
    back = {k: v for k, v in record.items() if k != "carried_from"}
    back.update(folder=came["folder"], investigation_id=came["investigation_id"])
    _publish(path, back)
    return True


def _files(found: dict) -> list[tuple[str, Path, bool]]:
    """(kind, path, is a watch entry) of each record a plan names."""
    from chembook3d.api import hpc_jobs

    files = []
    for attempt in found["attempts"]:
        files.append(("attempt", hpc_jobs._record_path(attempt), False))
        files.append(("watch", saga_watch._path(attempt), True))
    files += [("request", hpc_jobs._node_request_path(r), False) for r in found["requests"]]
    return files


def _run(found: dict, entry: Any, step, detached: bool = False) -> int:
    if not _valid(found, detached):
        raise ValueError("Not a plan of Saga jobs to move")
    moved = 0
    with _lock:
        for kind, path, watched in _files(found):
            with saga_watch._lock if watched else contextlib.nullcontext():
                if step(path, found["from"], found["to"], entry) and kind == "attempt":
                    moved += 1
    return moved


def carry(found: dict, entry: Any) -> int:
    """Move the plan's records from its playground to its original, tagged with `entry` (the
    merge's history entry). Returns the attempts moved now; 0 when it was done already."""
    return _run(found, entry, _move)


def carry_back(found: dict, entry: Any) -> int:
    """Undo merge (D235j): move back exactly the plan's records that still name the original
    and were carried by `entry`, as they were, without `carried_from`. Returns the attempts
    moved now; 0 when it was done already."""
    return _run(found, entry, _move_back)


def count_back(found: dict, entry: Any) -> int:
    """The attempts `carry_back` would move now (the undo's preview); nothing is written."""
    if not _valid(found):
        return 0
    from chembook3d.api import hpc_jobs

    count = 0
    for attempt in found["attempts"]:
        record = _read(hpc_jobs._record_path(attempt))
        came = (record or {}).get("carried_from")
        if (
            record is not None
            and isinstance(came, dict)
            and came.get("entry") == entry
            and _at(record, found["to"])
        ):
            count += 1
    return count


# ---------- Make its own investigation… (Q145) and Discard (Q146) ----------

DETACH = "detach"  # `carried_from.entry` of a record moved with its playground


def _playground_folder(folder: str) -> bool:
    """A folder in an original's playgrounds/, the only place a detach moves records from."""
    from chembook3d import playgrounds

    return Path(folder).parent.name == playgrounds.PLAYGROUNDS_DIR


def everything(folder: Path | str, uuid: str) -> dict:
    """Q145: every Saga record of the playground in `folder`: all its Saga attempts (node jobs
    in any state and the operator's test jobs, each with its watch entry) and its node
    requests. Taken before the folder moves; the detach's history entry keeps it, without a
    `to`, which is wherever the investigation is opened."""
    from chembook3d.api import hpc_jobs
    from chembook3d.remote import servers

    here = place(folder, uuid)
    directory = servers.folder() / "prepared-jobs"
    found = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        record = _read(path)
        if (
            record is None
            or record.get("investigation_id") != uuid
            or record.get("pilot") not in hpc_jobs._SAGA_PILOTS
            or not _at(record, here)
        ):
            continue
        with contextlib.suppress(ValueError):
            found.append(f"{int(path.stem, 16):032x}")
    return {
        "from": here,
        "attempts": found,
        "requests": sorted(r["request_id"] for r in requests(folder, uuid)),
    }


def carry_detached(found: dict, folder: Path | str) -> int:
    """Q145: the playground's records (`everything`) moved to the investigation it became, in
    `folder` now: its uuid kept, `carried_from` naming the playground's folder and DETACH.
    Only a record still naming the playground's folder moves, so the records an earlier merge
    carried to the original (they name the original) stay, and a repeat moves nothing.
    Returns the attempts moved now."""
    try:
        uuid = found["from"]["investigation_id"]
    except (KeyError, TypeError) as exc:
        raise ValueError("Not a plan of Saga jobs to move") from exc
    return _run({**found, "to": place(folder, uuid)}, DETACH, _move, detached=True)


def _still_going(attempt: str, now: datetime) -> bool:
    """Not stopped by the person (Stop has run scancel; only the watcher's next look records
    the end) and submitted less than `saga_watch.STALE` ago: the watcher gives a job up after
    that, and a merged playground's job left behind is never looked at, nor can it be stopped
    there (read-only), so this bounds how long it keeps Discard refused."""
    entry = _read(saga_watch._path(attempt)) or {}
    if entry.get("stopped"):
        return False
    submitted = saga_watch._when(entry.get("submitted"))
    return submitted is None or (now - submitted).total_seconds() <= saga_watch.STALE


def unfinished(folder: Path | str, uuid: str) -> list[dict]:
    """Q146: the investigation's Saga jobs still submitted, queued or running, as `attempts`
    lists them, but for one the person stopped or the watcher would have given up on."""
    now = saga_watch._now()
    return [
        job
        for job in attempts(folder, uuid)
        if job["unfinished"] and _still_going(job["attempt"], now)
    ]


def unfinished_text(name: str, jobs: list[dict], merged: bool = False) -> str | None:
    """Q146: why Discard is refused, naming each job; None when nothing runs. A merged
    playground is read-only, so its jobs can be neither followed nor stopped there."""
    if not jobs:
        return None
    listed = ", ".join(
        f"{job['name']} of {job['node_label'] or job['node_id']} ({job['state']})" for job in jobs
    )
    jobs_are, them = ("A Saga job is", "it") if len(jobs) == 1 else ("Saga jobs are", "them")
    days = f"{saga_watch.STALE / 86400:g}"
    if merged:
        how = (
            f"The merge left {them} here, where {them} can no longer be followed or stopped: "
            f"undo the merge to follow or Stop {them}, or Discard once {them} "
            f"{'is' if len(jobs) == 1 else 'are'} {days} days old."
        )
    else:
        how = f"Wait for {them} to end, or Stop {them} first."
    return f"{jobs_are} still running in {name}: {listed}. {how}"


# ---------- a carry cut short ----------


def finish(folder: Path, sessions) -> int:
    """At each open (`investigation.open_investigation`): finish a move cut short, by the
    detach that made this investigation (`_finish_detach`) or by a merge of one of its
    playgrounds, or that merge's undo (`_finish_merges`). Returns the attempts moved."""
    moved = _finish_detach(folder, sessions) + _finish_merges(folder, sessions)
    if moved:
        log.info("moved %d Saga job(s) a move cut short left behind, to %s", moved, folder)
    return moved


def _finish_detach(folder: Path, sessions) -> int:
    """Q145: Make its own investigation… cut short between the folder's last rename and the
    records' move (the app stopped): they still name the playground's folder, which is gone.
    Cheap: one history query by this investigation's uuid (an indexed column) for its detach
    entry, which keeps the records' list, then one read per record named. Never from a folder
    that still exists: a copy of an investigation's folder shares its uuid, and the records
    are then the other folder's."""
    from sqlalchemy import func, select

    from chembook3d.models import HistoryEntry, InvestigationInfo

    with sessions() as session:
        info = session.get(InvestigationInfo, 1)
        uuid = info.uuid if info else None
        if not uuid:
            return 0
        plans = (
            session.execute(
                select(func.json_extract(HistoryEntry.new_value, "$.saga_jobs")).where(
                    HistoryEntry.record_id == uuid,
                    HistoryEntry.record_type == "playground",
                    HistoryEntry.action == DETACH,
                )
            )
            .scalars()
            .all()
        )
    moved = 0
    for raw in plans:
        try:
            found = json.loads(raw) if raw else None
            source = found["from"]
        except (TypeError, ValueError, KeyError):
            continue
        if (
            not isinstance(source, dict)
            or source.get("investigation_id") != uuid
            or not isinstance(source.get("folder"), str)
            or not source["folder"]
            or Path(source["folder"]).exists()
        ):
            continue
        with contextlib.suppress(ValueError):
            moved += carry_detached(found, folder)
    return moved


def _finish_merges(folder: Path, sessions) -> int:
    """What a merge (or its undo) did not finish moving, e.g. when the app stopped between the
    merge's commit and the move. Cheap: nothing without a playgrounds/ folder, else one history
    query by the playgrounds' uuids (an indexed column) and one read per record named."""
    from sqlalchemy import func, select

    from chembook3d import playgrounds
    from chembook3d.investigation import DB_NAME
    from chembook3d.models import HistoryEntry, InvestigationInfo

    parent = Path(folder) / playgrounds.PLAYGROUNDS_DIR
    if not parent.is_dir():
        return 0
    here = {}
    for child in parent.iterdir():
        if child.is_dir() and not child.name.startswith("."):
            got = playgrounds._read(child / DB_NAME, "SELECT uuid FROM investigation_info")
            if got and got[0][0]:
                here[got[0][0]] = child
    if not here:
        return 0
    with sessions() as session:
        info = session.get(InvestigationInfo, 1)
        uuid = info.uuid if info else None
        # only the plan and the undone entry's id, not the merge's whole undo data
        rows = session.execute(
            select(
                HistoryEntry.id,
                HistoryEntry.action,
                HistoryEntry.record_id,
                HistoryEntry.merge_entry_id,
                func.json_extract(HistoryEntry.old_value, "$.saga_jobs").label("saga_jobs"),
                func.json_extract(HistoryEntry.new_value, "$.entry_id").label("entry_id"),
            ).where(
                HistoryEntry.record_id.in_(list(here)), HistoryEntry.record_type == "playground"
            )
        ).all()
    undone = {r.entry_id for r in rows if r.action == "undo_merge"}
    moved = 0
    for row in rows:
        if row.action != "merge" or row.merge_entry_id is not None or not row.saga_jobs:
            continue
        try:
            found = json.loads(row.saga_jobs)
        except (TypeError, ValueError):
            continue
        if not isinstance(found, dict) or not _valid(found):
            continue
        source, target = found["from"], found["to"]
        if (
            target["investigation_id"] != uuid
            or not _same(target["folder"], folder)
            or source["investigation_id"] != row.record_id
            or not _same(source["folder"], here[row.record_id])
        ):
            continue
        # as this open names the folder, which the watcher and `_record` compare with
        found["to"] = place(folder, uuid)
        if row.id in undone:
            moved += carry_back(found, row.id)
        else:
            moved += carry(found, row.id)
    return moved
