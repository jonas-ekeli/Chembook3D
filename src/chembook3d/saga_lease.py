"""D320c-d, A234: one computer at a time acts on an investigation's Saga node jobs.

Each computer has an ID made once in its config folder beside its name
(`remote/computer.json`, `computer`). Every keeper request that prepares, submits, retries,
stops or reads an investigation's node jobs names the computer and the investigation
(`acting`); the Saga helper keeps the lease in its control folder and refuses another
computer's request inside its submission lock (the helper is the safety boundary). A free lease
is taken by the first computer that acts; the holder's acts and the watcher's looks
(`renew`) renew it; it lapses 2 hours after the last renewal.

Take over and Hand over are the person's, from page-only routes (`api/saga_lease.py`); the
agent can neither take nor release a lease. After Hand over this computer marks the
investigation `handed_over` in its own `remote/saga-local.json`: its watcher stops and it acts
on those jobs again only after the person's Take over here. After a Take over, `recover`
rebuilds from Saga's receipts any attempt the folder lacks (D320d), marked recovered; nothing
is ever submitted by it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import HTTPException

from chembook3d import saga_records

COMPUTER_FILE = "computer.json"
HEX32 = re.compile(r"[0-9a-f]{32}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_LOCK = threading.Lock()
HANDED_OVER = (
    "This computer handed these Saga jobs over (D320c). To work on them here again, press Take "
    "over in the Saga section."
)
PLAYGROUND = (
    "Saga work in a playground stays on this computer (D320f). To continue it elsewhere, merge "
    "the playground or make it its own investigation first."
)
# What a rebuilt record never takes from Saga's receipt: the helper's own bookkeeping, and the
# app's local fields
_NOT_KEPT = {"attempt", "request", "state", "directory", "limits", *saga_records.LOCAL_FIELDS}


def _shown(text: str, limit: int) -> str:
    return _CONTROL.sub("", text).strip()[:limit]


def computer() -> dict:
    """This computer's ID and name (A234), made once: `{"id": 32 hex, "name": ...}`."""
    from chembook3d import sync
    from chembook3d.remote import servers

    path = servers.folder() / COMPUTER_FILE
    with _LOCK:
        try:
            data = json.loads(path.read_text("utf-8"))
            if (
                isinstance(data, dict)
                and isinstance(data.get("id"), str)
                and HEX32.fullmatch(data["id"])
                and isinstance(data.get("name"), str)
                and _shown(data["name"], 64)
            ):
                return {"id": data["id"], "name": _shown(data["name"], 64)}
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            pass  # damaged: made again; this computer then takes its leases over once
        data = {"id": uuid.uuid4().hex, "name": _shown(sync.host(), 64) or "this computer"}
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{COMPUTER_FILE}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(data), "utf-8")
        os.replace(temporary, path)
        return data


def _playground(folder: str | Path | None) -> tuple[str, str] | None:
    """(playground name, parent investigation ID) when `folder` is a playground (D320f)."""
    from chembook3d import playgrounds
    from chembook3d.investigation import DB_NAME

    if not folder:
        return None
    got = playgrounds._read(
        Path(folder) / DB_NAME,
        "SELECT playground_of, playground_name FROM investigation_info WHERE id = 1",
    )
    if not got or not got[0][0]:
        return None
    return _shown(got[0][1] or Path(folder).name, 80) or "playground", got[0][0]


def handed_over(investigation_id: str | None) -> bool:
    return bool(saga_records.marked(investigation_id, "handed_over"))


def acting(record: dict, *, taking: bool = False) -> dict:
    """The `lease` of a keeper request for an attempt's or node's record (with its
    `investigation_id`, `folder` and, where known, `node_id`): this computer, the investigation
    and, for a playground, its name and parent. Refused after this computer handed the
    investigation's jobs over, except for the person's Take over (`taking`)."""
    uuid_ = record.get("investigation_id")
    if not uuid_:
        raise HTTPException(409, "This Saga job has no recorded investigation ID.")
    if not taking and handed_over(uuid_):
        raise HTTPException(409, HANDED_OVER)
    me = computer()
    by = {"computer": me["id"], "name": me["name"], "investigation": uuid_}
    node = record.get("node_id")
    if isinstance(node, str) and HEX32.fullmatch(node):
        by["node"] = node
    found = _playground(record.get("folder"))
    if found is not None:
        by.update(playground=found[0], parent=found[1])
    return by


class Elsewhere(HTTPException):
    """This computer may not act on the investigation's Saga jobs: another holds or handed over
    the lease, or this one handed the jobs over. Any other failure of a lease operation (the
    connection, the keeper) says nothing about who holds it."""


async def call(server_id: str, target: list, request: dict) -> dict:
    """One lease operation through the keeper; its result, or 409 with the helper's words."""
    from chembook3d.remote import client

    try:
        response = await client.call(
            "saga_node_lease", server=server_id, target=target, request=request, timeout=115
        )
    except client.KeeperError as exc:
        raise HTTPException(409, str(exc)) from exc
    result = response.get("result")
    if not isinstance(result, dict):
        raise HTTPException(409, "The helper did not return a lease answer.")
    return result


async def renew(server_id: str, target: list, investigation) -> dict:
    """D320c: the watcher's renewal at a look (a free lease is taken as at any first act);
    `Elsewhere` when another computer holds it or this one handed it over. The keeper answers a
    refusal and a lost connection alike, so after a failed renewal the lease itself is read: only
    what it says tells the two apart, never the wording of the error."""
    info = investigation.info()
    record = {"investigation_id": info.uuid if info else None, "folder": investigation.folder}
    if handed_over(record["investigation_id"]):
        raise Elsewhere(409, HANDED_OVER)
    by = acting(record)
    try:
        result = await call(server_id, target, {"operation": "renew_lease", "by": by})
    except HTTPException:
        why = await _held_elsewhere(server_id, target, by)
        if why is None:
            raise
        raise Elsewhere(409, why) from None
    return result["lease"]


async def _held_elsewhere(server_id: str, target: list, by: dict) -> str | None:
    """Why this computer may not renew, from the lease Saga keeps, as the helper's own check
    decides it (`saga_prepare.check_lease`); None when it may, or when Saga cannot be asked."""
    from chembook3d.remote import saga_prepare

    try:
        found = await call(
            server_id, target, {"operation": "lease_status", "investigation": by["investigation"]}
        )
    except HTTPException:
        return None
    for lease in found["leases"]:
        if lease["investigation"] != by["investigation"] or lease["computer"] == by["computer"]:
            continue
        if lease["released"] is None:
            return saga_prepare.held_text(lease, found["now"])
        return (
            f"The Saga jobs of this investigation were handed over by {lease['name']}. The "
            "person continues them here with Take over in Chembook's Saga section, which also "
            "recovers jobs this copy lacks (D320c-d)."
        )
    return None


def _stamp(seconds: int | None) -> str | None:
    if seconds is None:
        return None
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds")


def shown(lease: dict | None) -> dict | None:
    """A lease as the page shows it: times as ISO strings (UTC)."""
    if lease is None:
        return None
    return {
        "name": lease["name"],
        "mine": lease["computer"] == computer()["id"],
        "playground": lease["playground"],
        "taken": _stamp(lease["taken"]),
        "renewed": _stamp(lease["renewed"]),
        "released": _stamp(lease["released"]),
        "lapsed": lease["lapsed"],
    }


# ---------- D320d: recovery after a Take over ----------


def _label(investigation, node_id: str | None) -> str | None:
    from chembook3d.models import Node

    if not node_id:
        return None
    with investigation.sessions.begin() as db:
        node = db.get(Node, node_id)
        return node.label if node is not None else None


async def _reviewed_input(server_id: str, found: dict, record: dict) -> str:
    """The reviewed input kept beside the receipt on Saga, read through the keeper's scoped
    read and checked against the receipt's revision."""
    from chembook3d.remote import client, saga_prepare

    name = record.get("input_name")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}", name):
        raise ValueError("its receipt names no input")
    reply = await client.call(
        "read",
        server=server_id,
        path=f"{found['directory']}/{name}",
        offset=0,
        length=saga_prepare.LIMIT,
        timeout=115,
    )
    data = base64.b64decode(reply["data"])
    if reply.get("size") != len(data) or hashlib.sha256(data).hexdigest() != record["revision"]:
        raise ValueError("the reviewed input on Saga does not match its receipt")
    return data.decode("utf-8")


def _rebuilt(found: dict, record: dict, text: str, key_id: str, label: str | None) -> dict:
    """The attempt file for one of Saga's receipts: what Saga knows, nothing guessed (the
    seed, when it was prepared and submitted, and whether it went unattended stay unknown, each an
    explicit None: `saga_records.unknowns`)."""
    kind = record.get("kind", "parent")
    prepared = {
        **{k: v for k, v in record.items() if k not in _NOT_KEPT},
        "pilot": "saga_node",
        "key_id": key_id,
        "request_id": record.get("request"),
        "node_id": found["node"],
        "node_label": label,
        "kind": kind,
        "directory": found["directory"] + "/submission",
        "input": text,
    }
    prepared.update(saga_records.unknowns(prepared))
    data = {"recovered": "Saga", "prepared": prepared}
    if found["state"] in saga_records.NO_RECEIPT:
        data["submission"] = {"state": found["state"], "detail": found["detail"]}
    if found["state"] == "submitted":
        data["watch"] = {
            "job_id": found["job_id"],
            "node_id": found["node"],
            "node_label": label,
            "kind": kind,
            "retry_of": record.get("retry_of"),
            "unattended": None,
            "stopped": None,
            "salvaged": None,
            "input_name": record["input_name"],
            "submitted": None,
            "started": None,
            "state": "submitted",
            "ending": None,
            "evidence": None,
            "imported": None,
            "import_error": None,
            "failure": None,
            "error": None,
            "reported": False,
        }
    return data


async def recover(server_id: str, target: list, investigation) -> dict:
    """D320d: after a Take over, rebuild from Saga's receipts each claimed attempt of this
    investigation the folder lacks (`saga/<attempt>.json` missing), with the reviewed input kept
    beside it, marked `"recovered": "Saga"`. A submitted one is followed by the watcher like
    any other. Nothing is submitted: Saga's claim answers any later submit with its receipt.
    Returns `{"recovered": [attempt], "skipped": [{"attempt", "reason"}]}`."""
    info = investigation.info()
    folder = investigation.folder
    result = await call(
        server_id, target, {"operation": "node_attempts", "investigation": info.uuid}
    )
    key_id = result.get("key_id")
    recovered, skipped = [], []
    for found in result.get("attempts", []):
        attempt = found["attempt"]
        if saga_records.load(folder, attempt) is not None:
            continue
        record = found["record"]
        try:
            if found["node"] is None:
                raise ValueError("its receipt names no node")
            if record is None:
                raise ValueError("Saga has no preparation receipt for it")
            if found["input"] != "kept":
                raise ValueError(f"the reviewed input on Saga is {found['input']}")
            if not isinstance(key_id, str) or not re.fullmatch(r"[0-9a-f]{64}", str(key_id)):
                raise ValueError("the keeper did not name the enrollment")
            if not isinstance(record.get("revision"), str):
                raise ValueError("its receipt names no revision")
            text = await _reviewed_input(server_id, found, record)
        except (ValueError, KeyError, TypeError, HTTPException) as exc:
            skipped.append({"attempt": attempt, "reason": str(getattr(exc, "detail", exc))})
            continue
        except Exception as exc:  # noqa: BLE001 - a keeper error: say why, go on
            skipped.append({"attempt": attempt, "reason": str(exc)})
            continue
        data = _rebuilt(found, record, text, key_id, _label(investigation, found["node"]))
        data.update(saga=saga_records.saga_of(target), investigation_id=info.uuid)
        made = []

        def edit(current: dict | None, data=data, made=made) -> dict | None:
            if current is not None:  # written meanwhile (a sync): left as it is
                return None
            made.append(True)
            return data

        saga_records.change(folder, attempt, edit)
        if made:
            recovered.append(attempt)
    if recovered:
        saga_records.remember(info.uuid, folder)
    return {"recovered": recovered, "skipped": skipped}
