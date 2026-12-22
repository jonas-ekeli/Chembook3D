"""D311 (Q143-Q147), D320a: a playground's Saga node jobs carried over to its original when it
is merged, and back when the merge is undone; and the records an earlier build kept in the
config folder moved into the investigation's folder at its first open.

A Saga node attempt is bound to an investigation by its file in the investigation's `saga/`
folder (`saga_records`: `saga/<attempt>.json`, requests in `saga/requests/<id>.json`), which
names the investigation by `investigation_id`. The carry is therefore a move of files from the
playground's `saga/` to the original's: each file is written whole into the target (a
temporary file in the same folder, then a rename), then removed from the source, and gets the
target's `investigation_id` and `carried_from` (`{investigation_id, entry}`, the merge's
history entry). Running a carry again finishes one cut short and changes nothing after a whole
one: a file already in the target is only removed from the source.

Q143: every attempt (parent, TS child, single point, scan, retries; ended and imported too)
whose node is in the original after the merge moves, with its node's requests, so their
start counts go on. Q144: the others stay with the playground. The operator's test jobs
(`saga_minimum`, `saga_ts`) belong to no node, are not in `saga/` and stay too.

Q145 (D311c): Make its own investigation... renames the playground's folder whole, so its
`saga/` goes with it and its uuid stays: nothing is carried. Records an earlier merge carried
to the original are in the original's `saga/` and stay. Q146 (D311d): Discard is refused
while one of the playground's Saga jobs is unfinished (`unfinished`).

D320a: `migrate` moves what this computer's config folder (`servers.folder()`) held under the
older `prepared-jobs/`, `saga-watch/`, `saga-node-requests/`, `saga-node-salvage/` and
`saga-node-imports/` for the opened investigation (matched by `folder` and `investigation_id`)
into its `saga/` folder at its first open, and then removes them (`finish`). An import marker
only gives its verification; whether an attempt is imported is read from the database.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

from chembook3d import saga_records, saga_watch

log = logging.getLogger(__name__)

HEX32 = re.compile(r"[0-9a-f]{32}")
UNFINISHED = saga_watch.ACTIVE  # submitted, queued, running
SAGA_NODE = "saga_node"  # hpc_jobs._SAGA_NODE: the pilot of a node attempt's record
SAGA_PILOTS = {"saga_minimum", "saga_ts", SAGA_NODE}
_lock = threading.Lock()  # one carry at a time


# ---------- reading ----------


def _same(a: Any, b: Any) -> bool:
    """Two folders the same, however each was written."""
    if not isinstance(a, str | Path) or not isinstance(b, str | Path) or not a or not b:
        return False
    try:
        return os.path.normcase(Path(a).resolve()) == os.path.normcase(Path(b).resolve())
    except (OSError, ValueError, RuntimeError):
        return False


def place(folder: Path | str, uuid: str) -> dict:
    return {"folder": str(folder), "investigation_id": uuid}


def name(record: dict) -> str:
    """As `saga_watch.name` without the node: "parent", "TS child retry", "single point"."""
    what = saga_watch.KINDS.get(record.get("kind"), "parent")
    return what + (" retry" if record.get("retry_of") else "")


def attempts(folder: Path | str, uuid: str) -> list[dict]:
    """The Saga node attempts of one investigation, oldest first, as the merge review lists
    them (SagaJobOut), with their state as the watcher left it."""
    found = []
    for attempt, data in saga_records.attempts(folder):
        record = data.get("prepared")
        if (
            not isinstance(record, dict)
            or data.get("investigation_id") != uuid
            or record.get("pilot") not in SAGA_PILOTS
            or not isinstance(record.get("node_id"), str)
        ):
            continue
        watched = data.get("watch") if isinstance(data.get("watch"), dict) else None
        if watched is None:
            state = "prepared"
        elif watched.get("imported"):
            state = "imported"
        else:
            state = str(watched.get("state") or "submitted")
        found.append(
            (
                saga_records.prepared_at(folder, attempt, data),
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
    found = []
    for request_id, record in saga_records.requests(folder):
        if record.get("investigation_id") == uuid:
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


def _valid(found: dict) -> bool:
    """A plan of a merge or its undo: between two investigations."""
    try:
        ends = (found["from"], found["to"])
        return (
            all(isinstance(p["folder"], str) and p["folder"] for p in ends)
            and all(isinstance(p["investigation_id"], str) and p["investigation_id"] for p in ends)
            and ends[0]["investigation_id"] != ends[1]["investigation_id"]
            and all(isinstance(a, str) and HEX32.fullmatch(a) for a in found["attempts"])
            and all(isinstance(r, str) and HEX32.fullmatch(r) for r in found["requests"])
        )
    except (KeyError, TypeError):
        return False


# ---------- writing ----------


def _files(found: dict) -> list[tuple[bool, str]]:
    """(is a request, ID) of each file a plan names."""
    return [(False, a) for a in found["attempts"]] + [(True, r) for r in found["requests"]]


def _load(folder: Path | str, request: bool, identifier: str) -> dict | None:
    return (
        saga_records.load_request(folder, identifier)
        if request
        else saga_records.load(folder, identifier)
    )


def _put(folder: Path | str, request: bool, identifier: str, data: dict) -> None:
    if request:
        saga_records.remove_request(folder, identifier)  # store_request writes once
        saga_records.store_request(folder, identifier, data)
    else:
        saga_records.put(folder, identifier, data)


def _drop(folder: Path | str, request: bool, identifier: str) -> None:
    if request:
        saga_records.remove_request(folder, identifier)
    else:
        saga_records.remove(folder, identifier)


def _move(request: bool, identifier: str, source: dict, target: dict, entry: Any) -> bool:
    """One file from the `source` investigation's folder to the `target`'s, only while it still
    names `source`. A copy already in the target (a carry cut short) is not written again."""
    record = _load(source["folder"], request, identifier)
    there = _load(target["folder"], request, identifier)
    if record is None:
        return False
    if there is not None:
        if (there.get("carried_from") or {}).get("entry") == entry:
            _drop(source["folder"], request, identifier)
        return False
    if record.get("investigation_id") != source["investigation_id"]:
        return False
    moved = {
        **record,
        "investigation_id": target["investigation_id"],
        "carried_from": {"investigation_id": source["investigation_id"], "entry": entry},
    }
    _put(target["folder"], request, identifier, moved)
    _drop(source["folder"], request, identifier)
    return True


def _move_back(request: bool, identifier: str, source: dict, target: dict, entry: Any) -> bool:
    """One file carried by `entry` back from `target` to where it came from (`source`), only
    while it still names `target`, as it was, without `carried_from`."""
    record = _load(target["folder"], request, identifier)
    came = (record or {}).get("carried_from")
    if (
        record is None
        or not isinstance(came, dict)
        or came.get("entry") != entry
        or came.get("investigation_id") != source["investigation_id"]
        or record.get("investigation_id") != target["investigation_id"]
    ):
        return False
    if _load(source["folder"], request, identifier) is None:
        back = {k: v for k, v in record.items() if k != "carried_from"}
        back["investigation_id"] = came["investigation_id"]
        _put(source["folder"], request, identifier, back)
        moved = True
    else:
        moved = False  # a undo cut short: it is back already
    _drop(target["folder"], request, identifier)
    return moved


def _run(found: dict, entry: Any, step) -> int:
    if not _valid(found):
        raise ValueError("Not a plan of Saga jobs to move")
    moved = 0
    with _lock:
        for request, identifier in _files(found):
            if step(request, identifier, found["from"], found["to"], entry) and not request:
                moved += 1
    return moved


def carry(found: dict, entry: Any) -> int:
    """Move the plan's files from its playground to its original, tagged with `entry` (the
    merge's history entry). Returns the attempts moved now; 0 when it was done already."""
    return _run(found, entry, _move)


def carry_back(found: dict, entry: Any) -> int:
    """Undo merge (D235j): move back exactly the plan's files that still name the original
    and were carried by `entry`, as they were, without `carried_from`. Returns the attempts
    moved now; 0 when it was done already."""
    return _run(found, entry, _move_back)


def count_back(found: dict, entry: Any) -> int:
    """The attempts `carry_back` would move now (the undo's preview); nothing is written."""
    if not _valid(found):
        return 0
    count = 0
    for attempt in found["attempts"]:
        record = saga_records.load(found["to"]["folder"], attempt)
        came = (record or {}).get("carried_from")
        if (
            record is not None
            and isinstance(came, dict)
            and came.get("entry") == entry
            and record.get("investigation_id") == found["to"]["investigation_id"]
        ):
            count += 1
    return count


# ---------- Make its own investigation... (Q145) and Discard (Q146) ----------


def everything(folder: Path | str, uuid: str) -> dict:
    """Q145: every Saga record of the playground in `folder`: all its Saga attempts (node jobs
    in any state, each with its watch part) and its node requests; what the detach dialog
    counts. The folder is renamed whole, so they go with it."""
    here = place(folder, uuid)
    found = [
        attempt
        for attempt, data in saga_records.attempts(folder)
        if data.get("investigation_id") == uuid
        and (data.get("prepared") or {}).get("pilot") in SAGA_PILOTS
    ]
    return {
        "from": here,
        "attempts": found,
        "requests": sorted(r["request_id"] for r in requests(folder, uuid)),
    }


def unfinished(folder: Path | str, uuid: str) -> list[dict]:
    """Q146: the investigation's Saga jobs still submitted, queued or running, as `attempts`
    lists them, each with `gives_up`, when the watcher gives it up (`saga_watch.gives_up`; None
    when not known). Not one the person stopped (Stop has run scancel; only the watcher's next
    look records the end), nor one past that time: a merged playground's job left behind is never
    looked at, nor can it be stopped there (read-only), so it bounds how long Discard is
    refused."""
    now = saga_watch._now()
    found = []
    for job in attempts(folder, uuid):
        data = saga_records.load(folder, job["attempt"]) or {}
        watch = data.get("watch") or {}
        if not job["unfinished"] or watch.get("stopped"):
            continue
        limit = saga_watch.gives_up(watch, data.get("prepared"))
        if limit is None or now <= limit:
            found.append({**job, "gives_up": limit})
    return found


def unfinished_text(name: str, jobs: list[dict], merged: bool = False) -> str | None:
    """Q146: why Discard is refused, naming each job; None when nothing runs. A merged
    playground is read-only, so its jobs can be neither followed nor stopped there; Discard is
    possible again once the last of them would have been given up."""
    if not jobs:
        return None
    listed = ", ".join(
        f"{job['name']} of {job['node_label'] or job['node_id']} ({job['state']})" for job in jobs
    )
    jobs_are, them = ("A Saga job is", "it") if len(jobs) == 1 else ("Saga jobs are", "them")
    if merged:
        how = (
            f"The merge left {them} here, where {them} can no longer be followed or stopped: "
            f"undo the merge to follow or Stop {them}"
        )
        limits = [job["gives_up"] for job in jobs]
        if None not in limits:
            days = f"{saga_watch.STALE / 86400:g}"
            how += (
                f", or Discard after {max(limits):%Y-%m-%d %H:%M} UTC, {days} days after "
                f"{'its' if len(jobs) == 1 else 'their'} wall time could have passed"
            )
        how += "."
    else:
        how = f"Wait for {them} to end, or Stop {them} first."
    return f"{jobs_are} still running in {name}: {listed}. {how}"


# ---------- a carry cut short, and the move at first open (D320a) ----------


def finish(folder: Path, sessions) -> int:
    """At each open (`investigation.open_investigation`): move this computer's older records
    of the investigation into its folder (`migrate`), and finish a move cut short by a merge
    of one of its playgrounds, or that merge's undo (`_finish_merges`). Returns the attempts
    moved."""
    moved = migrate(folder, sessions) + _finish_merges(folder, sessions)
    if moved:
        log.info("moved %d Saga job(s) into %s", moved, folder)
    return moved


def _uuid(sessions) -> str | None:
    from chembook3d.models import InvestigationInfo

    with sessions() as session:
        info = session.get(InvestigationInfo, 1)
        return info.uuid if info and info.uuid else None


def _detached_from(sessions, uuid: str) -> list[str]:
    """Q145, from before D320a: the folders this investigation was a playground in, which are
    gone, when a detach was cut short before it moved the records named for them."""
    from sqlalchemy import func, select

    from chembook3d.models import HistoryEntry

    with sessions() as session:
        plans = (
            session.execute(
                select(func.json_extract(HistoryEntry.new_value, "$.saga_jobs")).where(
                    HistoryEntry.record_id == uuid,
                    HistoryEntry.record_type == "playground",
                    HistoryEntry.action == "detach",
                )
            )
            .scalars()
            .all()
        )
    found = []
    for raw in plans:
        try:
            source = json.loads(raw)["from"]
            old = source["folder"]
        except (TypeError, ValueError, KeyError):
            continue
        if source.get("investigation_id") == uuid and isinstance(old, str) and old:
            if not Path(old).exists():
                found.append(old)
    return found


def _legacy(name: str, attempt: str) -> Path:
    from chembook3d.remote import servers

    return servers.folder() / name / f"{int(attempt, 16):032x}.json"


def _read(path: Path) -> dict | None:
    return saga_records._read(path)


def migrate(folder: Path, sessions) -> int:
    """D320a: the attempts and requests this computer kept in its config folder for this
    investigation (their `folder` is this one, or the folder a cut-short detach left, and their
    `investigation_id` its uuid) written into `<folder>/saga/`, then removed there. Filling
    only what the folder's file lacks, so a run cut short is finished by the next and never
    undoes a later change. An attempt whose folder is gone stays where it is. The import
    marker gives the verification and the calculations it made; the other fields go as they
    are, without the local `folder` and `server_id`. Returns the attempts moved."""
    from chembook3d.remote import servers

    uuid = _uuid(sessions)
    config = servers.folder()
    if not uuid or not config.is_dir():
        return 0
    places = [str(folder)] + _detached_from(sessions, uuid)

    def mine(record: dict | None) -> bool:
        return (
            record is not None
            and record.get("investigation_id") == uuid
            and any(_same(record.get("folder"), p) for p in places)
        )

    moved = 0
    prepared = config / "prepared-jobs"
    with _lock:
        for path in sorted(prepared.glob("*.json")) if prepared.is_dir() else []:
            record = _read(path)
            if (
                not mine(record)
                or record.get("pilot") != SAGA_NODE
                or not HEX32.fullmatch(path.stem)
            ):
                continue
            moved += _migrate_attempt(folder, uuid, path.stem, path, record)
        requests_dir = config / "saga-node-requests"
        for path in sorted(requests_dir.glob("*.json")) if requests_dir.is_dir() else []:
            record = _read(path)
            if mine(record) and HEX32.fullmatch(path.stem):
                _migrate_request(folder, path.stem, path, record)
    saga_records.remember(uuid, folder)
    return moved


def _mtime(path: Path) -> str:
    import time

    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(path.stat().st_mtime))
    except OSError:
        return ""


def _migrate_attempt(folder: Path, uuid: str, attempt: str, path: Path, record: dict) -> int:
    watch_path = _legacy("saga-watch", attempt)
    salvage_path = _legacy("saga-node-salvage", attempt)
    marker_path = _legacy("saga-node-imports", attempt)
    watch, salvage, marker = _read(watch_path), _read(salvage_path), _read(marker_path)
    kept = {k: v for k, v in record.items() if k not in saga_records.LOCAL_FIELDS}
    saga = saga_records.saga_of(record["target"]) if record.get("target") else None
    if saga is None:
        return 0
    came = (watch or {}).get("carried_from") or record.get("carried_from")
    fresh: list[bool] = []

    def edit(data: dict | None) -> dict | None:
        data = dict(data or {})
        fresh.append(not data)
        data.setdefault("saga", saga)
        data.setdefault("investigation_id", uuid)
        data.setdefault("prepared_at", _mtime(path))
        data.setdefault("prepared", kept)
        if isinstance(came, dict) and "carried_from" not in data:
            data["carried_from"] = {k: came.get(k) for k in ("investigation_id", "entry")}
        if watch is not None and "watch" not in data:
            data["watch"] = {k: v for k, v in watch.items() if k not in saga_watch.LOCAL}
        if salvage is not None and "salvage" not in data:
            data["salvage"] = salvage
        if marker and marker.get("verification") and "verification" not in data:
            data["verification"] = marker["verification"]
        if marker and marker.get("calculation_ids") and "imported_ids" not in data:
            data["imported_ids"] = list(marker["calculation_ids"])  # hpc_jobs._imported
        return data

    saga_records.change(folder, attempt, edit)
    if watch and watch.get("checked"):
        saga_records.look(uuid, folder, attempt, watch["checked"])
    for old in (path, watch_path, salvage_path, marker_path):
        old.unlink(missing_ok=True)
    return 1


def _migrate_request(folder: Path, request_id: str, path: Path, record: dict) -> None:
    if not record.get("target"):
        return
    data = {
        **{k: v for k, v in record.items() if k not in ("folder", "server_id", "target")},
        "saga": saga_records.saga_of(record["target"]),
        "created": _mtime(path),
    }
    saga_records.store_request(folder, request_id, data)  # an existing file is the newer
    path.unlink(missing_ok=True)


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
        found["to"] = place(folder, uuid)
        if row.id in undone:
            moved += carry_back(found, row.id)
        else:
            moved += carry(found, row.id)
    return moved
