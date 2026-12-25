"""D320a (Q169): the records of Saga node attempts live in the investigation folder.

Each attempt is one file, `saga/<attempt>.json`, and each node request one file,
`saga/requests/<request_id>.json`; git sync carries them with the rest of the folder. An
attempt file holds, under one top-level `attempt`, `investigation_id`, `prepared_at`,
`updated` and (after a playground merge, D311) `carried_from`:

- `saga`: the Saga host and user, which each computer matches to its own server entry
  (`server_for`; the port is that entry's);
- `prepared`: the reviewed job (the record `api/hpc_jobs._store_record` made, without the
  local `folder`, `server_id`, `target` and `investigation_id`);
- `watch`: the followed job (`saga_watch`: Slurm ID, state, ending, import result), once it
  was submitted;
- `salvage`: an approved stop and salvage (D303e), written once;
- `submission` (D338): the state and the wrapper's message of a submission that got no Slurm
  receipt, or `submitting` while it may still be under way (D345); with `place`, the attempt's
  place among those of its node request;
- `verification`: the app's check of what was imported (D272d-e), which used to be in the
  import marker. Whether an attempt is imported is read from the database
  (`api/hpc_jobs._imported`), never from a file.

Nothing here names a local path (NFR-PORT-01). What stays on one computer is in the config
folder, `remote/saga-local.json`: the computer's last look at each attempt, the folder an
investigation was last opened from, which Stop all uses to reach every investigation here, and
whether this computer handed the investigation's jobs over (`mark`, D320c). An attempt rebuilt
from Saga's receipt after a Take over has a top-level `"recovered": "Saga"` (D320d).

One process-wide lock covers every read-modify-write: the watcher thread and the HTTP routes
may write the same attempt file. Files are replaced whole (a temporary file in the same
folder, then `os.replace`, tried again on Windows where a reader briefly holds the target,
PR #295). Two computers never write one file at once: git carries it between them, and a
conflict keeps one copy (`further`, `union`).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chembook3d.remote import saga_prepare

DIR = "saga"
REQUESTS = "requests"
LOCAL = "saga-local.json"
HEX32 = re.compile(r"[a-f0-9]{32}")
LOCK = threading.RLock()
PARTS = ("prepared", "watch", "salvage", "verification")
# How far an attempt got, for `further`: the watcher's states, an import after the last
_RANK = {"submitted": 1, "queued": 2, "running": 3, "ended": 4}


def _stamp() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def directory(folder: Path | str) -> Path:
    return Path(folder) / DIR


def _name(identifier: str) -> str:
    if not isinstance(identifier, str) or not HEX32.fullmatch(identifier):
        raise ValueError("Invalid Saga attempt or request ID.")
    return f"{int(identifier, 16):032x}.json"


def path(folder: Path | str, attempt: str) -> Path:
    return directory(folder) / _name(attempt)


def request_path(folder: Path | str, request_id: str) -> Path:
    return directory(folder) / REQUESTS / _name(request_id)


# ---------- files ----------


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


def _read(file: Path) -> dict | None:
    for delay in (0.02, 0.05, 0.1, 0.2, 0.3, 0.4):
        try:
            found = json.loads(file.read_text("utf-8"))
            break
        except PermissionError:
            if os.name != "nt":
                return None
            time.sleep(delay)
        except (OSError, ValueError):
            return None
    else:
        return None
    return found if isinstance(found, dict) else None


def _publish(file: Path, data: dict) -> None:
    """Replace the file whole: written and flushed beside it, then renamed over it."""
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=file.parent, prefix=".saga-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=1, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        _replace(temporary, file)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def load(folder: Path | str, attempt: str) -> dict | None:
    with LOCK:
        return _read(path(folder, attempt))


def change(
    folder: Path | str, attempt: str, edit: Callable[[dict | None], dict | None]
) -> dict | None:
    """Read-modify-write one attempt file under the lock. `edit` gets the file's content (None
    when there is none) and returns the content to write, or None to leave it. Returns what is
    in the file after."""
    file = path(folder, attempt)
    with LOCK:
        current = _read(file)
        new = edit(None if current is None else json.loads(json.dumps(current)))
        if new is None or new == current:
            return current
        new["attempt"] = attempt
        new["updated"] = _stamp()
        _publish(file, new)
        _notify(folder, attempt, new)
        return new


def put(folder: Path | str, attempt: str, data: dict) -> None:
    """Write an attempt file whole (a carry, a move, a union); `updated` is kept as it is."""
    with LOCK:
        _publish(path(folder, attempt), {**data, "attempt": attempt})
        _notify(folder, attempt, data)


def remove(folder: Path | str, attempt: str) -> None:
    with LOCK, contextlib.suppress(FileNotFoundError):
        before = _read(path(folder, attempt))
        path(folder, attempt).unlink()
        _notify(folder, attempt, before)


def _notify(folder: Path | str, attempt: str, data: dict | None) -> None:
    """D320b, D320e: the node's handover note gets its facts and a linked investigation its
    push (`saga_handover.attempt_changed`; never raises)."""
    from chembook3d import saga_handover

    saga_handover.attempt_changed(folder, attempt, data)


def attempts(folder: Path | str) -> list[tuple[str, dict]]:
    """Every attempt file of the folder, by attempt ID."""
    found = []
    with LOCK:
        files = sorted(directory(folder).glob("*.json")) if directory(folder).is_dir() else []
        for file in files:
            if not HEX32.fullmatch(file.stem):
                continue
            data = _read(file)
            if data is not None:
                found.append((file.stem, data))
    return found


def prepared_at(folder: Path | str, attempt: str, data: dict) -> str:
    """When the attempt was prepared, for ordering: stored, else the file's own time."""
    if isinstance(data.get("prepared_at"), str):
        return data["prepared_at"]
    try:
        stamp = path(folder, attempt).stat().st_mtime
    except OSError:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


def next_place(folder: Path | str, request_id: str | None) -> int:
    """The place a new attempt takes among those of its node request, from 1."""
    return 1 + sum(
        (data.get("prepared") or {}).get("request_id") == request_id
        for _attempt, data in attempts(folder)
    )


def prepared_order(folder: Path | str, attempt: str, data: dict) -> tuple[str, int, str]:
    """The sort key of attempts, oldest first: the time (whole seconds), then the place in the
    request; the ID keeps records without a place in a stable order."""
    return prepared_at(folder, attempt, data), data.get("place") or 0, attempt


# D338: the states of a submission that got no Slurm receipt, and what is left to do with one
NO_RECEIPT = ("uncertain", "rejected")
NO_RECEIPT_NEXT = "report it; never submit it again or prepare another in its place."
# D345: one claimed so short a time ago that it may still be under way; it is asked about again
SUBMITTING = "submitting"
SUBMITTING_NEXT = (
    "the submission may still be under way: ask get_prepared_job about the same attempt again in "
    "a few minutes; never submit it again or prepare another in its place."
)


def submission_next(state: str) -> str:
    return SUBMITTING_NEXT if state == SUBMITTING else NO_RECEIPT_NEXT


def submission_of(result: dict) -> dict:
    """What an attempt's file keeps of a submission with no receipt: the helper's state and
    words, or `submitting`, which is not final (D345)."""
    under_way = result.get("detail") == saga_prepare.UNDER_WAY
    return {
        "state": SUBMITTING if under_way else result["state"],
        "detail": result.get("detail"),
    }


def keep_submission(folder: Path | str, attempt: str, result: dict) -> dict:
    """D338: keep in the attempt's file that its submission got no receipt, and why; gives what
    is kept. What the submission itself answered, perhaps with a Slurm job ID, stays when a later
    look finds the bare claim (D345)."""
    found = submission_of(result)
    bare = (saga_prepare.UNDER_WAY, saga_prepare.CLAIMED)

    def edit(data: dict | None) -> dict | None:
        if data is None:
            return None
        before = data.get("submission")
        if before and found["detail"] in bare and before.get("detail") not in bare:
            return None
        return {**data, "submission": found}

    return (change(folder, attempt, edit) or {}).get("submission", found)


def load_request(folder: Path | str, request_id: str) -> dict | None:
    with LOCK:
        return _read(request_path(folder, request_id))


def store_request(folder: Path | str, request_id: str, data: dict) -> bool:
    """Written once (a later preparation of the node's request leaves it). False if there was
    one."""
    file = request_path(folder, request_id)
    with LOCK:
        if file.exists():
            return False
        _publish(
            file, {**data, "request_id": request_id, "created": data.get("created") or _stamp()}
        )
    return True


def requests(folder: Path | str) -> list[tuple[str, dict]]:
    found = []
    with LOCK:
        base = directory(folder) / REQUESTS
        for file in sorted(base.glob("*.json")) if base.is_dir() else []:
            if not HEX32.fullmatch(file.stem):
                continue
            data = _read(file)
            if data is not None:
                found.append((file.stem, data))
    return found


def request_time(folder: Path | str, request_id: str, data: dict) -> str:
    if isinstance(data.get("created"), str):
        return data["created"]
    try:
        stamp = request_path(folder, request_id).stat().st_mtime
    except OSError:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


def remove_request(folder: Path | str, request_id: str) -> None:
    with LOCK, contextlib.suppress(FileNotFoundError):
        request_path(folder, request_id).unlink()


# ---------- this computer's server entry ----------


def saga_of(target: list | tuple) -> dict:
    """The part of a target `[host, port, user]` that goes in a file: host and user."""
    return {"host": str(target[0]), "user": str(target[2])}


def server_for(saga: Any, prefer: str | None = None, known: list | None = None):
    """This computer's server entry for a file's Saga host and user: the preferred one if it
    matches, else the first that does; None when there is none (the person logs in to Saga as
    that user first)."""
    from chembook3d.remote import servers

    if not isinstance(saga, dict) or not saga.get("host") or not saga.get("user"):
        return None
    found = None
    for server in known if known is not None else servers.load():
        if (
            server.host.lower() == str(saga["host"]).lower()
            and server.username == saga["user"]
            and server.username
        ):
            if server.id == prefer:
                return server
            found = found or server
    return found


def login_needed(saga: Any) -> str:
    user = saga.get("user") if isinstance(saga, dict) else None
    return f"Log in to Saga as {user or 'the user who prepared them'} to follow these jobs."


def target_for(saga: dict, server) -> list:
    return [saga["host"], server.port if server is not None else 22, saga["user"]]


def unknowns(record: dict) -> dict:
    """D320d: what the app knew when it prepared an attempt and Saga's receipt does not hold,
    each as an explicit None for a record rebuilt from that receipt. An absent key means "none"
    in an ordinary record (no further bonds, no salvage stop); None means "not known", which the
    review, the notes and the verdict say (`api/hpc_jobs`, `saga_verify`)."""
    kind = record.get("kind", "parent")
    fields = ["seed", "limits"]
    if kind == "child":
        fields.append("bonds")
        if record.get("structure"):
            fields.append("named_bonds")
        elif not record.get("scan_attempt"):
            fields.append("mode_evidence")
    elif kind == "sp":
        fields += ["source_kind", "verdict"]
    if record.get("snapshot"):
        fields.append("salvaged")
    return {k: None for k in fields if k not in record}


def prepared(folder: Path | str, data: dict, prefer: str | None = None, known=None) -> dict | None:
    """The prepared record of an attempt file as the app reads it: with the `folder` it was
    read from, its `investigation_id`, and this computer's `server_id` and `target` (None
    `server_id` when no server entry matches). None when the file has no prepared record. A
    recovered one names what is not known (`unknowns`), also when its file was written without."""
    record = data.get("prepared")
    if not isinstance(record, dict) or not isinstance(data.get("saga"), dict):
        return None
    server = server_for(data["saga"], prefer, known)
    return {
        **record,
        **(unknowns(record) if data.get("recovered") else {}),
        "folder": str(folder),
        "investigation_id": data.get("investigation_id"),
        "server_id": server.id if server is not None else None,
        "target": target_for(data["saga"], server),
    }


def request_record(folder: Path | str, data: dict, prefer: str | None = None) -> dict:
    """A node request as `api/hpc_jobs` reads it, as `prepared` does for an attempt."""
    server = server_for(data.get("saga"), prefer)
    saga = data.get("saga") if isinstance(data.get("saga"), dict) else {"host": "", "user": ""}
    return {
        **{k: v for k, v in data.items() if k not in ("saga", "created")},
        "folder": str(folder),
        "server_id": server.id if server is not None else None,
        "target": target_for(saga, server) if saga.get("host") else None,
    }


LOCAL_FIELDS = ("folder", "server_id", "target", "investigation_id")


def file_record(record: dict) -> tuple[dict, dict]:
    """A prepared record split for its file: (`saga`, the record without what is local)."""
    return saga_of(record["target"]), {k: v for k, v in record.items() if k not in LOCAL_FIELDS}


def file_request(opened: dict, request_id: str) -> dict:
    """A node request for its file: the `opened` state without the local `folder`,
    `server_id` and `target`, and the Saga host and user instead."""
    keep = {k: v for k, v in opened.items() if k not in ("folder", "server_id", "target")}
    return {"request_id": request_id, "saga": saga_of(opened["target"]), **keep}


# ---------- conflicts (D320a): what the kept copy gets back ----------


def progress(data: dict) -> tuple[int, str]:
    """How far an attempt got: the watcher's state (an ended job that was imported is one
    further), then the file's last change."""
    watch = data.get("watch") if isinstance(data.get("watch"), dict) else {}
    rank = _RANK.get(watch.get("state"), 0)
    if rank == _RANK["ended"] and watch.get("imported"):
        rank += 1
    return rank, str(data.get("updated") or "")


def further(mine: dict, other: dict) -> bool:
    """D320a: whether the other copy of an attempt is further along than this one: a later
    watch state first, then the later `updated` time; on a tie this copy stays."""
    return progress(other) > progress(mine)


def union(folder: Path | str, others: dict[str, bytes]) -> dict[str, int]:
    """At a sync conflict: add to the kept copy in `folder` the other copy's files it lacks
    and, for an attempt in both, the other's when it is `further` along. `others` maps a file
    name relative to `saga/` (`<attempt>.json`, `requests/<id>.json`) to its bytes. Returns
    the counts `{"added": n, "replaced": n}` (attempts and requests)."""
    counts = {"added": 0, "replaced": 0}
    for name, raw in sorted(others.items()):
        request = name.startswith(REQUESTS + "/")
        stem = Path(name).stem
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError):
            continue
        if not isinstance(data, dict) or not HEX32.fullmatch(stem):
            continue
        with LOCK:
            file = request_path(folder, stem) if request else path(folder, stem)
            mine = _read(file)
            if mine is None:
                _publish(file, data)
                counts["added"] += 1
            elif not request and further(mine, data):
                _publish(file, data)
                counts["replaced"] += 1
            else:
                continue
            if not request:
                _notify(folder, stem, data)
    return counts


# ---------- this computer's own: last looks and the folders it knows ----------


def _local_file() -> Path:
    from chembook3d.remote import servers

    return servers.folder() / LOCAL


def _local() -> dict:
    data = _read(_local_file())
    return data if data is not None else {}


def looked(investigation_id: str | None, attempt: str) -> str | None:
    """When this computer last looked at the attempt (D272g), if it did."""
    if not investigation_id:
        return None
    with LOCK:
        mine = _local().get(investigation_id)
    found = ((mine or {}).get("attempts") or {}).get(attempt) if isinstance(mine, dict) else None
    return found.get("checked") if isinstance(found, dict) else None


def _edit_local(investigation_id: str, folder: Path | str, edit: Callable[[dict], None]) -> None:
    with LOCK:
        data = _local()
        before = json.dumps(data, sort_keys=True)
        mine = data.get(investigation_id)
        if not isinstance(mine, dict):
            mine = data[investigation_id] = {}
        mine["folder"] = str(folder)
        edit(mine)
        if json.dumps(data, sort_keys=True) != before or not _local_file().exists():
            _publish(_local_file(), data)


def look(investigation_id: str | None, folder: Path | str, attempt: str, when: str) -> None:
    """Record this computer's last look at an attempt."""
    if investigation_id:
        _edit_local(
            investigation_id,
            folder,
            lambda mine: mine.setdefault("attempts", {}).__setitem__(attempt, {"checked": when}),
        )


def remember(investigation_id: str | None, folder: Path | str) -> None:
    """This computer knows an investigation, by the folder it was opened from, so Stop all
    reaches its jobs (D312e)."""
    if investigation_id:
        _edit_local(investigation_id, folder, lambda mine: None)


def known_folders() -> list[Path]:
    """The folders of the investigations this computer knows Saga jobs of, that still exist."""
    with LOCK:
        data = _local()
    found = []
    for mine in data.values():
        if isinstance(mine, dict) and isinstance(mine.get("folder"), str):
            folder = Path(mine["folder"])
            if folder not in found and directory(folder).is_dir():
                found.append(folder)
    return found


def mark(investigation_id: str, folder: Path | str, key: str, value: Any) -> None:
    """Set (or, with None, clear) one of this computer's own marks on an investigation, such
    as `handed_over` (D320c)."""
    _edit_local(
        investigation_id,
        folder,
        lambda mine: mine.__setitem__(key, value) if value is not None else mine.pop(key, None),
    )


def marked(investigation_id: str | None, key: str) -> Any:
    if not investigation_id:
        return None
    with LOCK:
        mine = _local().get(investigation_id)
    return mine.get(key) if isinstance(mine, dict) else None
