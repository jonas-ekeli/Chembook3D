"""D272g: the app follows the agent's Saga jobs while Claude works on its own (Q115).

Each Saga node attempt (D271) the helper reports submitted is written down as followed, in the
`watch` part of `saga/<attempt>.json` in the investigation folder (`follow`, from
`api/hpc_jobs.py`; D320a, `saga_records`); this computer's own last look stays in its config
folder. While the app is open, "Work on its own" is on for the attempt's
investigation and the keeper's Saga login is live, the app looks at each followed attempt every
`EVERY` (30 minutes): the helper's status operation confirms the receipt, and the wrapper log in
the attempt's submission folder, read through the pilot's scoped reads, says whether the job has
started or ended (`parsers/saga_job.py`); while it says no end, Slurm is asked (D337). A job that
completed with a normally terminated output copied home is imported into its node through the
ordinary Saga import (D271e). Nothing is submitted, cancelled or changed on Saga: these are status
reads.

The keeper is told the reads are the watcher's (`client.QUIET`), so they do not count as use: the
login still ends after the idle time (A69), and with no login the watcher pauses until the person
logs in again; it never logs in itself. Claude's stop check (`api/claude.py`, D231) waits with
the followed jobs without waking Claude, and wakes it only when one ends (`keep_going`).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from chembook3d import saga_lease, saga_records, saga_starts
from chembook3d.remote import saga_prepare

EVERY = 30 * 60.0  # seconds between looks at one followed job (D272g, Q115)
TICK = 60.0  # seconds between the watcher's looks at whether a check is due
# A job not seen to end is given up on this long after its wall time could have passed, counted
# from its start, or from its submission while it was never seen running (`gives_up`), unless
# Slurm still has it waiting or running (`_by_slurm`, D337).
STALE = 7 * 24 * 3600.0
MAX_HOURS = float(saga_prepare.RESOURCE_BOUNDS["hours"][1])  # A205: a wall time not recorded
ACTIVE = ("submitted", "queued", "running")  # followed; "ended" is not
LOG_HEAD = 512 * 1024  # bytes of a long wrapper log read from each end
PROGRESS_TAIL = 1024 * 1024  # bytes of a running output read at each look, at most (A216)
COPY_LOOKS = 3  # looks at a completed job's output that is not copied back whole, then it ends
AGENT = "claude"

_paused: dict[str, list[str]] = {}  # investigation folder: servers with no live login
_checked: dict[str, str] = {}  # investigation folder: when the watcher last looked
_elsewhere: dict[str, str] = {}  # investigation folder: why this computer does not follow it
_refused: dict[tuple[str, str], float] = {}  # (folder, server): when the lease was refused


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(when: datetime) -> str:
    return when.isoformat(timespec="seconds")


def _when(stamp: str | None) -> datetime | None:
    if not stamp:
        return None
    try:
        when = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


# D311, D320a: which investigation an attempt belongs to is the attempt file's own
# `investigation_id` and `carried_from`, written only by the preparation and by `saga_carry`
# (a merged playground's jobs carried over to its original, and back); the watch part never
# holds them, nor the local `folder`, `server_id` and the computer's own last look.
LOCAL = ("folder", "server_id", "investigation_id", "carried_from", "checked", "attempt", "saga")


def _part(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k not in LOCAL}


def _entry(folder: Path | str, attempt: str, data: dict, known: list | None = None) -> dict:
    """A followed attempt as the app reads it: the file's watch part with the `folder` it was
    read from, this computer's `server_id` for the file's Saga host and user (None when it has
    none) and this computer's own last look as `checked`."""
    uuid = data.get("investigation_id")
    server = saga_records.server_for(data.get("saga"), known=known)
    return {
        **data["watch"],
        "attempt": attempt,
        "folder": str(folder),
        "investigation_id": uuid,
        "server_id": server.id if server is not None else None,
        "saga": data.get("saga"),
        "checked": saga_records.looked(uuid, attempt),
        **({"verification": data["verification"]} if data.get("verification") else {}),
    }


def follow(attempt: str, record: dict, job_id: str, *, unattended: bool = False) -> None:
    """D272g: follow a Saga node attempt the helper reports submitted with `job_id`. Repeating
    (a status read of the same attempt) leaves the entry as it is. `unattended` (D272b):
    Claude submitted it without the person's dialog."""
    watch = {
        "job_id": job_id,
        "node_id": record["node_id"],
        "node_label": record.get("node_label"),
        "kind": record.get("kind", "parent"),
        "retry_of": record.get("retry_of"),  # D272c
        "unattended": unattended,  # D272b: listed in the panel with a Stop
        "stopped": None,  # D272b: when the person stopped it
        "salvaged": None,  # D303e: when and why it was stopped to salvage
        "input_name": record["input_name"],
        "submitted": _stamp(_now()),
        "started": None,  # when it began to run, once a look saw it running (`_started`)
        "computer": saga_lease.computer()["name"],  # D320b: shown in the node's handover note
        "state": "submitted",
        # completed, timed_out, cancelled, node_failure, out_of_memory, abnormal or unknown
        "ending": None,
        "evidence": None,
        "slurm": None,  # D337: Slurm said it was over, and what its log then held
        "imported": None,  # the calculations the output became
        "import_error": None,
        "failure": None,  # D272c: the helper's class of an ending that did not import
        "error": None,  # why the last look could not finish
        "reported": False,  # Claude was told it ended
    }

    def edit(data: dict | None) -> dict | None:
        if data is not None and data.get("watch"):
            return None
        data = dict(data or {})
        if record.get("target"):
            data.setdefault("saga", saga_records.saga_of(record["target"]))
        data.setdefault("investigation_id", record.get("investigation_id"))
        return {**data, "watch": watch}

    saga_records.change(record["folder"], attempt, edit)
    saga_records.remember(record.get("investigation_id"), record["folder"])


def entries(folder: Path | str) -> list[dict]:
    """The followed attempts of one investigation, oldest first."""
    from chembook3d.remote import servers

    known = servers.load()
    found = [
        _entry(folder, attempt, data, known)
        for attempt, data in saga_records.attempts(folder)
        if isinstance(data.get("watch"), dict)
    ]
    return sorted(found, key=lambda e: e.get("submitted") or "")


def unfinished(server_id: str) -> list[dict]:
    """D312e, A226 (5): the followed attempts of one server still submitted, queued or
    running, in any investigation this computer knows (`saga_records.known_folders`), oldest
    first (what Stop all stops). Each carries its `folder`."""
    found = [
        e
        for folder in saga_records.known_folders()
        for e in entries(folder)
        if e["server_id"] == server_id and e.get("state") in ACTIVE
    ]
    return sorted(found, key=lambda e: e.get("submitted") or "")


def update(entry: dict, **changes: Any) -> dict:
    """Write the changes, and only them, into the attempt's watch part as the file has it now:
    `entry` may be older than a stop, a salvage or a report written since. Returns the entry with
    the file's values. Nothing is written when the attempt is no longer in the folder the entry
    was read from (a carry moved it, D311). `checked` is this computer's own look and goes to
    its config folder."""
    return _merge(entry, changes, lambda watch: changes)


def _looked(entry: dict, **changes: Any) -> dict:
    """`update` with what a look found. A result imported while the look ran stands: the look
    neither makes the attempt active again nor puts its own failed import over it."""

    def found(watch: dict) -> dict:
        if watch.get("state") == "ended" and watch.get("imported") and not changes.get("imported"):
            return {}
        return changes

    return _merge(entry, changes, found)


def _merge(entry: dict, changes: dict, pick: Callable[[dict], dict]) -> dict:
    """Write what `pick` takes of the changes, given the file's watch part, under the lock."""
    folder, attempt = entry["folder"], entry["attempt"]
    if changes.get("checked"):
        saga_records.look(entry.get("investigation_id"), folder, attempt, changes["checked"])

    def edit(data: dict | None) -> dict | None:
        if data is None or not isinstance(data.get("watch"), dict):
            return None
        return {**data, "watch": {**data["watch"], **_part(pick(data["watch"]))}}

    after = saga_records.change(folder, attempt, edit)
    if after is None or not isinstance(after.get("watch"), dict):
        return {**entry, **changes}
    return {
        **entry,
        **after["watch"],
        "checked": changes.get("checked", entry.get("checked")),
        **({"verification": after["verification"]} if after.get("verification") else {}),
    }


def _imported_changes(calculation_ids: list[str], node_id: str, verdict: dict | None) -> dict:
    """What an import writes into the watch part, whoever made it: the job ended, completed."""
    return {
        "state": "ended",
        "ending": "completed",
        "imported": {"calculation_ids": list(calculation_ids), "node_id": node_id},
        "verification": verdict,
        "import_error": None,
        "failure": None,
        "error": None,
    }


def _read(folder: Path | str, attempt: str) -> dict | None:
    data = saga_records.load(folder, attempt)
    if data is None or not isinstance(data.get("watch"), dict):
        return None
    return _entry(folder, attempt, data)


def mark_reported(folder: Path | str, attempts: list[str]) -> None:
    for attempt in attempts:
        if entry := _read(folder, attempt):
            update(entry, reported=True)


def mark_stopped(folder: Path | str, attempt: str, job_id: str) -> None:
    """D272b: the person stopped this job from the panel; the watcher still sees it end."""
    entry = _read(folder, attempt)
    if entry and entry.get("job_id") == job_id:
        update(entry, stopped=_stamp(_now()))


def mark_salvaged(
    folder: Path | str, attempt: str, job_id: str, exception: dict, unconfirmed: str | None = None
) -> None:
    """D303e: the job was stopped to salvage at the person's approval; the watcher still sees
    it end, and says the node goes on. `unconfirmed`: why the job may still be running."""
    entry = _read(folder, attempt)
    if entry and entry.get("job_id") == job_id:
        salvaged = {"at": _stamp(_now()), "reason": exception["reason"]}
        if unconfirmed:
            salvaged["stop_unconfirmed"] = unconfirmed
        update(entry, salvaged=salvaged)


def mark_imported(folder: Path | str, attempt: str, result: dict, *, told: bool = False) -> None:
    """The attempt's output was imported (`hpc_jobs.import_node_result`, `result` its answer), so
    it is not under way any more, whether or not the watcher runs. `told`: Claude made the
    import itself and has its answer, so it is not told again that the job ended. Nothing for an
    attempt that is not followed."""
    if entry := _read(folder, attempt):
        made = _imported_changes(
            result["calculation_ids"], result["node_id"], result["verification"]
        )
        update(entry, **made, **({"reported": True} if told else {}))


# ---------- when a job is given up on ----------


def _hours(record: dict | None) -> float | None:
    hours = (record or {}).get("hours")
    return float(hours) if isinstance(hours, int | float) and hours > 0 else None


def gives_up(watch: dict, record: dict | None) -> datetime | None:
    """When a followed job not seen to end is given up on, if Slurm does not say that it still
    waits or runs (D337): its start, or its submission while it was never seen running, plus the
    wall time of its prepared record, plus `STALE`. None while neither time is known (recovered
    from Saga and not seen running yet)."""
    since = _when(watch.get("started")) or _when(watch.get("submitted"))
    if since is None:
        return None
    return since + timedelta(hours=_hours(record) or MAX_HOURS, seconds=STALE)


def _gave_up_text(watch: dict, record: dict) -> str:
    started = _when(watch.get("started"))
    since = f"started {watch['started']}" if started else f"was submitted {watch['submitted']}"
    hours = _hours(record)
    wall = f"its {hours:g} h wall time" if hours else f"the longest wall time ({MAX_HOURS:g} h)"
    return f"No end of this job was seen: it {since}, and {wall} and {STALE / 86400:g} days passed."


def _started(entry: dict, report, now: datetime) -> str:
    """When a job seen running started: the wrapper log's own start line, unless it does not fit
    (another zone, or before the submission or after now by this computer's clock), else now."""
    stamp = report.start_timestamp()
    if stamp is not None:
        when = datetime.fromtimestamp(stamp, UTC)
        submitted = _when(entry.get("submitted"))
        if when <= now and (submitted is None or when >= submitted):
            return _stamp(when)
    return _stamp(now)


# D272b: the standing budget as the app last read it from Saga, by server
_budgets: dict[str, dict] = {}


def keep_budget(
    server_id: str, budget: dict | None, resources: dict | None = None, paused: bool | None = None
) -> None:
    """D278: with the job settings in force per kind, which the panel shows beside it, and
    whether Saga jobs are paused (D312e, `jobs_paused`; null from an older helper)."""
    _budgets[server_id] = {"server": _server_name(server_id), "read": _stamp(_now()),
                           "budget": budget, "resources": resources,
                           "jobs_paused": paused}  # fmt: skip


def unreported(folder: Path | str) -> list[dict]:
    return [e for e in entries(folder) if e["state"] == "ended" and not e.get("reported")]


KINDS = {"child": "TS child", "sp": "single point", "scan": "relaxed scan"}


def name(entry: dict) -> str:
    what = KINDS.get(entry.get("kind"), "parent") + (" retry" if entry.get("retry_of") else "")
    return f"Saga {what} of node {entry.get('node_label') or entry['node_id']}"


def _verdict_text(entry: dict) -> str:
    """D272d–f: the app's check of what it imported, and what it leaves to do (A222: short;
    the guide says what each next step means)."""
    verdict = entry.get("verification")
    if verdict:
        return f"; check: {verdict['reason']}. Next: {verdict['follow_up']}"
    if entry.get("kind") == "sp":
        return "; SCF start in its notes (D272f)"
    if entry.get("kind") == "scan":
        return "; TS guess, no verdict (D277); next prepare_saga_scan_top or prepare_saga_scan_next"
    return "; constrained parent: a TS guess, unchecked"


def ended_text(entry: dict) -> str:
    """One line about a followed job that ended (D272g, A222): what changed and the next tool;
    the rules (retries, salvage, a stop) are in the guide."""
    job = f"{name(entry)} (Slurm {entry['job_id']})"
    ending = entry.get("ending")
    if ending == "completed" and entry.get("imported"):
        ids = ", ".join(entry["imported"]["calculation_ids"])
        return f"{job} ended: imported (calculations {ids}){_verdict_text(entry)}"
    if ending == "completed" and (looks := entry.get("copy_looks", 0)) >= COPY_LOOKS:
        return (
            f"{job} completed, not imported after {looks} looks: {entry.get('import_error')} "
            "Use import_saga_node_result once later; if it says the same, report it"
        )
    if ending == "completed" and saga_starts.NOT_REPLACED in str(entry.get("import_error")):
        return f"{job} completed, not imported: {entry['import_error']}"
    if ending == "completed":
        return (
            f"{job} completed, import failed: {entry.get('import_error')} "
            "Use import_saga_node_result with the choices it asks for"
        )
    failure = entry.get("failure")
    salvaged = entry.get("salvaged")
    # a Stop pressed after a salvage replaces the helper's salvage marker: the node stops then
    if (salvaged and not entry.get("stopped")) or (failure and failure.get("class") == "salvaged"):
        when = f" at {salvaged['at']}" if salvaged else ""
        why = f" ({salvaged['reason']})" if salvaged else ""
        if entry.get("kind") == "scan":
            follows = "prepare_saga_scan_top or prepare_saga_scan_next, snapshot 'latest'"
        else:
            follows = "saga_exception 'ts_from_structure' (D303b)"
        return (
            f"{job} stopped to salvage{when}{why}; not retried (D303e), never resubmit. "
            f"Node goes on: {follows}"
        )
    if entry.get("stopped"):
        return (
            f"{job} stopped by the person at {entry['stopped']}; not retried (D272b), "
            "never resubmit. Stop this node"
        )
    what = {
        "timed_out": "hit its wall-time limit",
        "cancelled": "was cancelled",
        "abnormal": "ended without a normally terminated output",
        "node_failure": "was lost when its node failed; nobody cancelled it",
        "out_of_memory": "ran out of memory",
    }.get(str(ending), "ended, cause unknown")
    found = str(entry.get("evidence") or "")
    source = "" if found.startswith("Slurm says") else "wrapper log: "
    evidence = f" ({source}{found})" if found else ""
    if failure and failure.get("top"):  # A220: its output came back by the time-limit copy
        return (
            f"{job} {what}; the helper copied its output from the run directory "
            f"({failure['copy']['name']}). It timed out past its top (point "
            f"{failure['top']['point']}): take the scan top from the time-limit copy "
            "(prepare_saga_scan_top, snapshot 'latest'); do not retry it"
        )
    if failure and failure.get("retry"):
        return (
            f"{job} {what}{evidence}; class {failure['class'].replace('_', ' ')} "
            f"({failure['evidence']}). Retry once: retry_saga_node_job on this attempt"
        )
    if failure:
        lost = failure["class"] == "node_failure"  # D337
        whose = "Whether to run it again is the person's call. " if lost else ""
        return (
            f"{job} {what}{evidence}; class {failure['class'].replace('_', ' ')} "
            f"({failure['evidence']}), not retried (D272c), never resubmit. "
            f"{whose}Report it and stop this node"
        )
    return f"{job} {what}{evidence}. Read it with check_server_job; never resubmit"


def jobs(folder: Path | str) -> list[dict]:
    """The followed jobs as `keep_going` reads jobs: active ones by their state, ended ones not
    yet told to Claude by what it is told."""
    out = []
    for entry in entries(folder):
        progress = None
        if entry["state"] in ACTIVE:
            # the state alone, which `keep_going` tells running jobs by; a running job's line
            # from its output (D303c) goes beside it, never into it
            status = entry["state"]
            if entry["state"] == "running":
                progress = entry.get("progress")
        elif not entry.get("reported"):
            status = ended_text(entry)
        else:
            continue
        out.append(
            {
                "id": entry["attempt"],
                "name": name(entry),
                "status": status,
                "progress": progress,
                "started_by": AGENT,
                "job_id": entry["job_id"],
            }
        )
    return out


def summary(folder: Path | str) -> dict:
    """For the Claude panel: how many jobs are followed, when the next look is, and which
    servers have no login (the watcher waits for the person to log in again)."""
    active = [e for e in entries(folder) if e["state"] in ACTIVE]
    nexts = [
        when.timestamp() + EVERY
        for e in active
        if (when := _when(e.get("checked") or e.get("submitted"))) is not None
    ]
    found = entries(folder)
    servers = {e["server_id"] for e in found if e["server_id"]} or set(_budgets)
    budgets = [_budgets[s] for s in sorted(servers) if s in _budgets]
    return {
        "unattended": [
            {
                k: e.get(k)
                for k in ("attempt", "server_id", "job_id", "kind", "submitted", "state", "stopped")
            }  # fmt: skip
            | {"name": name(e)}
            for e in active
            if e.get("unattended")
        ],
        "budget": budgets[0] if budgets else None,
        "following": len(active),
        "running": sum(1 for e in active if e["state"] == "running"),
        "paused": [_server_name(s) for s in _paused.get(str(folder), [])] if active else [],
        "checked": _checked.get(str(folder)),
        # D320c: why this computer does not follow them (another holds the lease, or handed over)
        "elsewhere": _elsewhere.get(str(folder)) if active else None,
        "login_needed": sorted(  # D320a: followed here by no server entry of this computer
            {saga_records.login_needed(e.get("saga")) for e in active if e["server_id"] is None}
        ),
        "next_check": _stamp(datetime.fromtimestamp(min(nexts), UTC)) if nexts else None,
    }


def _server_name(server_id: str) -> str:
    from chembook3d.remote import servers

    server = servers.find(server_id)
    return server.name if server is not None else server_id


# ---------- the watcher ----------


def _to_import_again(investigation, found: list[dict]) -> list[dict]:
    """D320a: ended and completed attempts whose import the database no longer shows, but for one
    that would be refused for its changed bonds (D345)."""
    from chembook3d.api import hpc_jobs

    candidates = [
        e
        for e in found
        if e["state"] == "ended"
        and e.get("ending") == "completed"
        and e.get("imported")
        and e["server_id"]
    ]
    if not candidates:
        return []
    with investigation.sessions.begin() as db:
        return [
            e
            for e in candidates
            if not hpc_jobs._imported(db, e["attempt"])
            and not saga_starts.stays_refused(db, investigation.folder, e["attempt"])
        ]


def _due(entry: dict, now: datetime) -> bool:
    last = _when(entry.get("checked") or entry.get("submitted"))
    return last is None or (now - last).total_seconds() >= EVERY


async def _logged_in() -> set[str]:
    """The servers the keeper holds a login for; none when there is no keeper."""
    from chembook3d.remote import client

    try:
        answer = await client.call("status", timeout=10)
    except client.KeeperError:
        return set()
    return {
        str(s["server"].get("id"))
        for s in answer.get("sessions", [])
        if isinstance(s, dict) and isinstance(s.get("server"), dict)
    }


async def _wrapper_log(server_id: str, directory: str, stem: str) -> tuple[str, str] | None:
    """The attempt's wrapper log as text with its path; None while there is none (queued)."""
    from chembook3d.remote import client

    listing = await client.call("list", server=server_id, path=directory, within=True)
    if not any(e.get("name") == stem + ".log" for e in listing.get("entries", [])):
        return None
    path = f"{directory}/{stem}.log"
    head = await client.call("read", server=server_id, path=path, offset=0, length=2 * LOG_HEAD)
    data = base64.b64decode(head["data"])
    if head["size"] > len(data):
        # A long log: its start names the job, its end says how it ended.
        tail = await client.call("read", server=server_id, path=path, offset=-LOG_HEAD)
        data = data[:LOG_HEAD] + b"\n" + base64.b64decode(tail["data"])
    return data.decode("utf-8", errors="replace"), head["path"]


async def _progress(entry: dict, record: dict) -> str | None:
    """D303c, A216: a short line on a running job from at most the last 1 MiB of its output,
    which the helper reads once the operator enrolled the scratch root; None when it cannot
    (none enrolled, no output yet, the login gone). A failed read never stops the look."""
    from chembook3d.api import hpc_jobs

    try:
        found = await hpc_jobs.node_progress(
            entry["server_id"], entry["attempt"], record, -PROGRESS_TAIL, PROGRESS_TAIL
        )
        if found.get("job_id") != entry["job_id"]:
            return None
        return hpc_jobs.tail_progress(found["data"])
    except Exception:  # noqa: BLE001 - whatever goes wrong, the watcher carries on
        return None


def copy_changes(entry: dict, reason: str) -> dict:
    """A completed job whose output is not home whole: it is followed on, as running, until
    `COPY_LOOKS` looks found it so; then it ended, with the reason, and nothing was imported."""
    looks = entry.get("copy_looks", 0) + 1
    if looks < COPY_LOOKS and entry["state"] in ACTIVE:
        waiting = f"ended; its output is not copied back completely (look {looks} of {COPY_LOOKS})"
        return {"state": "running", "ending": None, "copy_looks": looks, "progress": waiting}
    return {"import_error": reason, "copy_looks": looks}


async def _import(investigation, entry: dict) -> dict:
    from fastapi import HTTPException

    from chembook3d.api import hpc_jobs

    with investigation.sessions.begin() as db:
        done = hpc_jobs._imported(db, entry["attempt"])
    if done:  # Claude imported it already
        kept = saga_records.load(entry["folder"], entry["attempt"]) or {}
        verdict = hpc_jobs._shown(kept.get("verification"))
        return _imported_changes(done, entry["node_id"], verdict)
    try:
        result = await hpc_jobs.import_node_result(
            investigation, entry["server_id"], entry["attempt"], hpc_jobs.SagaImportIn()
        )
    except hpc_jobs.NotCopiedYet as exc:
        return copy_changes(entry, exc.detail)
    except HTTPException as exc:
        detail = exc.detail
        if isinstance(detail, dict):
            detail = detail.get("message") or json.dumps(detail)
        return {"import_error": str(detail)}
    return _imported_changes(
        result["calculation_ids"], result["node_id"], result.get("verification")
    )


# D337: what a wrapper log says of the end, as the helper's `ending_by_slurm` takes it
_LOG_ENDINGS = {
    None: "running",
    "cancelled": "cancelled",
    "node_failure": "node_failure",
    "out_of_memory": "crash",
}
_WAITING = {"PENDING", "REQUEUED", "REQUEUE_HOLD", "REQUEUE_FED", "CONFIGURING"}


def _slurm_ending(said: str | None, state: str) -> str:
    """The `ending` of a job Slurm says is over, whose log says `said` (None: no end)."""
    found = saga_prepare.ending_by_slurm(_LOG_ENDINGS[said], state)
    if found in ("cancelled", "node_failure"):
        return found
    if found == "crash" and "out_of_memory" in (said, state.lower()):
        return "out_of_memory"
    return "timed_out" if state == "TIMEOUT" else "unknown"


async def _by_slurm(entry: dict, record: dict, log, changes: dict) -> tuple[dict, bool]:
    """D337: what a look found (`changes`, from the wrapper log), put right by Slurm's own state
    when the log is not there, has no end, or ends in a line Slurm also writes before it starts
    the job again. A job Slurm has waiting or running is followed on; one it says is over ends
    once the log has said nothing more for one further look, since the log may lag. Also gives
    whether the job is followed whatever its age. When Slurm cannot answer, the log stands."""
    from fastapi import HTTPException

    from chembook3d.api import hpc_jobs
    from chembook3d.remote import client

    said = changes.get("ending")
    # the log confirms the person's own Stop or stop to salvage: nothing to ask
    stopped = said == "cancelled" and (entry.get("stopped") or entry.get("salvaged"))
    copying = "copy_looks" in changes  # the log has its end; only the output is awaited
    if said not in _LOG_ENDINGS or stopped or copying:
        return changes, False
    try:
        status = await hpc_jobs._node_status(
            entry["server_id"], entry["attempt"], record, slurm=True
        )
    except (HTTPException, client.KeeperError, KeyError, ValueError):
        return changes, False
    state = status.get("slurm_state") or "UNKNOWN"
    over = state in saga_prepare.SLURM_ENDED
    if not over and state not in saga_prepare.IN_FLIGHT:
        return changes, False
    going = {k: v for k, v in changes.items() if k not in ("ending", "evidence")}
    if not over:
        if saga_prepare.ending_by_slurm(_LOG_ENDINGS[said], state) != "running":
            return changes, False
        if said:
            going["state"] = "queued" if state in _WAITING else "running"
        return {**going, "slurm": None}, True
    ending = _slurm_ending(said, state)
    if said == ending == "cancelled":
        return changes, False
    text = "" if log is None else log[0]
    seen = {"state": state, "log": hashlib.sha256(text.encode()).hexdigest()[:16]}
    if (entry.get("slurm") or {}).get("log") != seen["log"]:
        going["state"] = "queued" if log is None else "running"
        return {**going, "slurm": seen}, True
    line = changes.get("evidence") if said else None
    if line is None:
        line = "it wrote no wrapper log" if log is None else "its wrapper log has no end"
    ended = {"state": "ended", "ending": ending, "evidence": f"Slurm says {state}; {line}"}
    return {**going, **ended}, False


def _started_again(entry: dict, report, now: datetime) -> bool:
    """Whether the log's last start is later than the one known: Slurm started the job again
    after its node failed (D337), so its wall time counts from there."""
    known, stamp = _when(entry.get("started")), report.start_timestamp()
    return known is not None and stamp is not None and known.timestamp() < stamp <= now.timestamp()


async def check_one(investigation, entry: dict, now: datetime | None = None) -> dict:
    """One look at a followed attempt: its receipt, then its wrapper log, then Slurm when the log
    does not say how the job ended (D337). Returns the entry as it is now. An error leaves the
    state as it was and is tried again at the next look."""
    from fastapi import HTTPException

    from chembook3d.api import hpc_jobs
    from chembook3d.parsers import saga_job
    from chembook3d.remote import client

    now = now or _now()
    info = investigation.info()
    try:
        record, _ = hpc_jobs._record(
            entry["server_id"],
            entry["attempt"],
            investigation.folder,
            info.uuid if info else None,
            require_identity=True,
        )
        status = await hpc_jobs._call(
            entry["server_id"],
            {
                "operation": "node_status",
                "attempt": entry["attempt"],
                "revision": record["revision"],
            },
            record["target"],
            None,
            record["key_id"],
            record["directory"],
            saga_lease.acting(record),  # D320c
        )
        if status.get("state") != "submitted" or status.get("job_id") != entry["job_id"]:
            return _looked(
                entry,
                checked=_stamp(now),
                state="ended",
                ending="unknown",
                evidence="The helper no longer reports this attempt's Slurm receipt.",
                error=None,
            )
        stem = record["input_name"][:-4]
        log = await _wrapper_log(entry["server_id"], record["directory"], stem)
    except (HTTPException, client.KeeperError, KeyError, ValueError) as exc:
        detail = getattr(exc, "detail", None) or str(exc)
        return _looked(entry, error=str(detail))
    if log is None:
        changes: dict[str, Any] = {"state": "queued"}
    else:
        report = saga_job.parse(log[0], entry["job_id"], log[1])
        if report.state == "started":
            changes = {"state": "running", "progress": await _progress(entry, record)}
            if not entry.get("started") or _started_again(entry, report, now):
                changes["started"] = _started(entry, report, now)
        elif report.state in {"completed", "ended"}:
            if report.wrapper_termination == "normal" and report.copy_announced:
                changes = {"state": "ended", "ending": "completed", "evidence": report.evidence}
                changes.update(await _import(investigation, entry))
            else:
                changes = {"state": "ended", "ending": "abnormal", "evidence": report.evidence}
        elif report.state in {"timed_out", "cancelled", "node_failure", "out_of_memory"}:
            changes = {"state": "ended", "ending": report.state, "evidence": report.evidence}
        else:
            changes = {"state": "ended", "ending": "unknown", "evidence": report.evidence}
    changes, under_way = await _by_slurm(entry, record, log, changes)
    watch = {**entry, **changes}
    limit = None if under_way else gives_up(watch, record)
    if changes["state"] in ACTIVE and limit is not None and now > limit:
        changes = {
            "state": "ended",
            "ending": "unknown",
            "evidence": _gave_up_text(watch, record),
        }
    if changes["state"] == "ended" and (
        changes.get("ending") != "completed" or changes.get("import_error")
    ):
        # D272c: the helper's class of the ending, and whether its one retry is allowed
        try:
            changes["failure"] = await hpc_jobs._node_failure(
                entry["server_id"], entry["attempt"], record
            )
        except (HTTPException, client.KeeperError, KeyError, ValueError) as exc:
            changes["failure"] = {"class": "unknown", "evidence": str(getattr(exc, "detail", exc)),
                                  "retry": False}  # fmt: skip
    return _looked(entry, **{"error": None, **changes}, checked=_stamp(now))


def _failed(entry: dict, exc: Exception, **changes: Any) -> dict:
    """An error nobody foresaw in one entry: kept as its `error`, so the others are still looked
    at and the panel and the node's note say it."""
    print(f"Chembook3D Saga watcher, {name(entry)}: {exc!r}", file=sys.stderr, flush=True)
    # an ended entry is here to be imported again: its error is not a look overtaken by an import
    write = update if entry["state"] == "ended" else _looked
    try:
        return write(entry, error=f"{type(exc).__name__}: {exc}", **changes)
    except Exception as again:  # noqa: BLE001 - its file cannot be written either
        print(f"Chembook3D Saga watcher: {again!r}", file=sys.stderr, flush=True)
        return entry


async def check(app, now: datetime | None = None, force: bool = False) -> list[dict]:
    """One pass: look at every followed job of the open investigation that is due, while Claude
    works on its own there and the job's server has a live login. Returns the entries looked at.
    `force`: look at every followed job, due or not (tests)."""
    from chembook3d.remote import client
    from chembook3d.services import history

    investigation = getattr(app.state, "investigation", None)
    live = app.state.live
    if investigation is None or not live.autonomy.on_for(investigation.folder):
        return []
    folder = str(investigation.folder)
    now = now or _now()
    found = entries(folder)
    active = [e for e in found if e["state"] in ACTIVE and e["server_id"]]
    # D320a: an attempt a computer that imported it lost with a database kept at a sync
    # conflict: the kept database lacks its calculations, so it is imported again
    again = await asyncio.to_thread(_to_import_again, investigation, found)
    if not active and not again:
        _paused.pop(folder, None)
        return []
    logged_in = await _logged_in()
    _paused[folder] = sorted({e["server_id"] for e in active} - logged_in)
    due = [e for e in active if e["server_id"] in logged_in and (force or _due(e, now))]
    # one refused (its import was undone, and the node has another geometry now) is tried again
    # at the next look, not every minute
    again = [
        e
        for e in again
        if e["server_id"] in logged_in and (not e.get("import_error") or _due(e, now))
    ]
    looked = []
    quiet = client.QUIET.set(True)  # A69: the watcher's reads are not use of the login
    source = history.SOURCE.set(AGENT)  # an import it makes is Claude's, as if Claude made it
    made = history.MADE.set(live.autonomy)
    try:
        # D320c: only the holder of the investigation's Saga lease follows, imports and renews;
        # each look renews it, once per server, before anything else
        refused = await _renew(investigation, {e["server_id"] for e in due + again})
        due = [e for e in due if e["server_id"] not in refused]
        again = [e for e in again if e["server_id"] not in refused]
        for entry in due:
            current = getattr(app.state, "investigation", None)
            if current is not investigation or not live.autonomy.on_for(folder):
                break
            try:
                after = await check_one(investigation, entry, now)
            except Exception as exc:  # noqa: BLE001 - one bad entry must not stop the others
                after = _failed(entry, exc, checked=_stamp(now))  # again at its next look
            looked.append(after)
            if after.get("imported") and not entry.get("imported"):
                live.changed(AGENT)  # open tabs show the new calculations
        for entry in again:
            current = getattr(app.state, "investigation", None)
            if current is not investigation or not live.autonomy.on_for(folder):
                break
            try:
                changes = await _import(investigation, entry)
                if not changes.get("imported"):
                    update(entry, **changes, checked=_stamp(now))
                    continue
                # Claude is told again that it ended and was imported
                looked.append(update(entry, reported=False, **changes))
                live.changed(AGENT)
            except Exception as exc:  # noqa: BLE001
                looked.append(_failed(entry, exc))
    finally:
        history.MADE.reset(made)
        history.SOURCE.reset(source)
        client.QUIET.reset(quiet)
    if due or again:
        _checked[folder] = _stamp(now)
    return looked


async def _renew(investigation, server_ids: set[str]) -> set[str]:
    """D320c: renew the investigation's lease on each server (or take it if free); the servers
    where nothing is followed or imported in this pass. One that refused, since another computer
    acts there, is asked again after `EVERY`, with why kept for the panel (`summary`); one that
    could not be asked is asked again at the next tick."""
    from fastapi import HTTPException

    from chembook3d.api import hpc_jobs

    folder = str(investigation.folder)
    refused, elsewhere, why = set(), False, _elsewhere.get(folder)
    for server_id in sorted(server_ids):
        last = _refused.get((folder, server_id))
        if last is not None and _now().timestamp() - last < EVERY:
            refused.add(server_id)  # asked again at the next look, not every minute
            elsewhere = True
            continue
        try:
            await saga_lease.renew(server_id, hpc_jobs._target(server_id), investigation)
            _refused.pop((folder, server_id), None)
        except saga_lease.Elsewhere as exc:
            refused.add(server_id)
            _refused[(folder, server_id)] = _now().timestamp()
            elsewhere, why = True, str(exc.detail)
        except HTTPException as exc:
            refused.add(server_id)
            print(
                f"Chembook3D Saga watcher, lease on {_server_name(server_id)}: {exc.detail}",
                file=sys.stderr,
                flush=True,
            )
    if not elsewhere:
        _elsewhere.pop(folder, None)
    elif why:
        _elsewhere[folder] = why
    return refused


def lease_changed(folder: Path | str) -> None:
    """After the person's Take over or Hand over: the next look asks Saga again."""
    _elsewhere.pop(str(folder), None)
    for key in [k for k in _refused if k[0] == str(folder)]:
        _refused.pop(key, None)


async def run(app) -> None:
    """The watcher, for as long as the app runs (started by `app._lifespan`)."""
    while True:
        await asyncio.sleep(TICK)
        try:
            await check(app)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the watcher must outlive one bad look
            print(f"Chembook3D Saga watcher: {exc!r}", file=sys.stderr, flush=True)
