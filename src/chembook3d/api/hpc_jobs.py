"""D266 Gaussian jobs. Bind each app confirmation to the prepared input and destination."""

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select

from chembook3d import saga_lease, saga_records, saga_slip, saga_starts
from chembook3d.api import routes
from chembook3d.api.remote import _check, _saved
from chembook3d.api.routes import _investigation
from chembook3d.models import (
    Calculation,
    CalculationType,
    InvestigationInfo,
    LevelOfTheory,
    Node,
    Role,
)
from chembook3d.parsers import gaussian
from chembook3d.remote import (
    checkpoint_ts,
    client,
    job_pilot,
    preopt_modes,
    saga_access,
    saga_prepare,
    saga_verify,
    servers,
)
from chembook3d.services import history, imports, irc_ends, thermo_settings, trajectory

router = APIRouter(prefix="/api/hpc-jobs")
_TS_PILOT = "local_ts"
_SAGA_TS = "saga_ts"
_SAGA_NODE = "saga_node"
_SAGA_PILOTS = {"saga_minimum", _SAGA_TS, _SAGA_NODE}
_HEX32 = r"^[a-f0-9]{32}$"
# What a job prepared from another one keeps of that one's record
_NODE_KEPT = (
    "server_id",
    "target",
    "investigation_id",
    "folder",
    "node_id",
    "node_label",
    "charge",
    "multiplicity",
    "key_id",
    "request_id",
    "limits",
    "seed",
)


async def _no_arguments(request: Request, detail: str):
    if request.query_params or (await request.body()).strip() not in {b"", b"null", b"{}"}:
        raise HTTPException(422, detail)


def _target(server_id: str) -> list:
    server = _saved(server_id)
    return [server.host, server.port, server.username]


@router.post("/{server_id}/prepare-minimum")
async def prepare_saga_minimum(server_id: str, request: Request):
    """Prepare the minimum enrolled by the operator in a Saga login (D266)."""
    return await _prepare_saga(server_id, request, ts=False)


@router.post("/{server_id}/prepare-ts")
async def prepare_saga_ts(server_id: str, request: Request):
    """Prepare the archived TS input and checkpoint enrolled on the connected Saga account."""
    return await _prepare_saga(server_id, request, ts=True)


async def _prepare_saga(server_id: str, request: Request, *, ts: bool):
    _check(request, page_only=False)
    investigation = _investigation(request)
    info = investigation.info()
    target = _target(server_id)
    await _no_arguments(request, "Only the saved server ID is accepted.")
    if ts and (info is None or not info.uuid):
        raise HTTPException(409, "The current investigation has no ID for this preparation.")
    try:
        if ts:
            reply = await client.call(
                "saga_prepare_ts", server=server_id, target=target, timeout=115
            )
        else:
            reply = await client.call("saga_prepare_minimum", server=server_id, timeout=115)
    except client.KeeperError as exc:
        if "Unknown operation" in str(exc):
            raise HTTPException(
                409, "The open HPC login uses an older keeper. See the Saga test procedure."
            ) from exc
        # D290: this is the operator's test job, which an agent reaches for a node by mistake
        raise HTTPException(
            409,
            f"{exc} This prepares only the operator's enrolled test job (D266); for a node of "
            "the notebook use prepare_saga_node_parent.",
        ) from exc
    if not isinstance(reply.get("result"), dict):
        raise HTTPException(409, "The keeper returned an invalid Saga preparation.")
    result = dict(reply["result"])
    key_id = result.pop("key_id", None)
    if ts:
        try:
            if (
                result.keys()
                != saga_access.TS_PREVIEW_FIELDS | {"submission_enabled", *saga_access.RESOURCES}
                or result["submission_enabled"] is not True
                or not isinstance(result["attempt"], str)
                or not job_pilot.ATTEMPT.fullmatch(result["attempt"])
                or not isinstance(result["directory"], str)
                or not re.fullmatch(
                    rf"/cluster/projects/[A-Za-z0-9_-]+/{re.escape(target[2])}/{saga_access.WORKSPACE}/"
                    rf"ts-{result['attempt']}",
                    result["directory"],
                )
            ):
                raise ValueError
            saga_access.validate_ts_preview(result)
        except ValueError as exc:
            raise HTTPException(409, "The keeper returned an invalid Saga TS preparation.") from exc
    if result.get("submission_enabled") is True:
        attempt = result["attempt"]
        revision = hashlib.sha256(result["input"].encode()).hexdigest()
        if info is None or not info.uuid:
            raise HTTPException(409, "The current investigation has no ID for this preparation.")
        if (
            reply.get("target") != target
            or not isinstance(key_id, str)
            or not re.fullmatch(r"[a-f0-9]{64}", key_id)
            or revision != result["revision"]
            or any(
                type(result.get(k)) is not int or result[k] != n
                for k, n in saga_access.RESOURCES.items()
            )
            or not result["directory"].endswith(("/ts-" if ts else "/prepare-") + attempt)
        ):
            raise HTTPException(
                409, "The enrolled preparation does not match the saved target or input."
            )
        record = {
            "pilot": _SAGA_TS if ts else "saga_minimum",
            "server_id": server_id,
            "target": target,
            "key_id": key_id,
            "folder": str(investigation.folder),
            "investigation_id": info.uuid,
            "directory": result["directory"] + "/submission",
            **{
                k: result[k] for k in ("input_name", "revision", "input", "nodes", "cores", "hours")
            },
        }
        if ts:
            record.update({k: result[k] for k in ("review", "review_sha256", "checkpoint_sha256")})
        _store_record(attempt, record)
    return result


class SeedIn(BaseModel):
    """D271f: the frame or calculation the agent started from, or how it built the guess."""

    model_config = ConfigDict(extra="forbid", strict=True)
    source: str = Field(min_length=1, max_length=300)
    reason: str = Field(min_length=1, max_length=1000)
    calculation_id: str | None = Field(default=None, min_length=1, max_length=32)
    neighbour_ids: list[Annotated[str, Field(min_length=1, max_length=32)]] = Field(
        default_factory=list, max_length=8
    )
    atom_mapping: list[Annotated[int, Field(ge=1)]] | None = Field(
        default=None, min_length=1, max_length=5000
    )

    @field_validator("atom_mapping")
    @classmethod
    def _permutation(cls, mapping: list[int] | None) -> list[int] | None:
        if mapping is not None and sorted(mapping) != list(range(1, len(mapping) + 1)):
            raise ValueError("The atom mapping must number each atom once, from 1.")
        return mapping


# D302a: a frozen bond, angle or dihedral by 2, 3 or 4 atom numbers of the XYZ
_Coordinate = Annotated[list[Annotated[int, Field(ge=1)]], Field(min_length=2, max_length=4)]


class PrepareNodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    node_id: str = Field(min_length=1, max_length=32)
    geometry: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.xyz$")
    freeze: list[_Coordinate] | None = Field(
        default=None, min_length=1, max_length=saga_prepare.FREEZE_LIMIT
    )
    request_id: str | None = Field(default=None, pattern=_HEX32)
    seed: SeedIn

    @field_validator("freeze")
    @classmethod
    def _coordinates(cls, freeze: list[list[int]] | None) -> list[list[int]] | None:
        """D302a, A215: distinct atoms in each coordinate, and none named twice in any order."""
        if freeze is None:
            return None
        if any(len(set(atoms)) != len(atoms) for atoms in freeze):
            raise ValueError("Name each frozen coordinate by distinct atom numbers.")
        if len({tuple(sorted(atoms)) for atoms in freeze}) != len(freeze):
            raise ValueError("Name each frozen coordinate once: the same atoms in any order are "
                             "the same coordinate (D302).")  # fmt: skip
        return freeze


def _check_request_id(request_id: str) -> None:
    if not re.fullmatch(_HEX32, request_id):
        raise HTTPException(422, "Invalid node request ID.")


def _open_node_request(body: PrepareNodeIn, opened: dict) -> str:
    """D271: one request per node and electronic state, the frame for the helper's limits."""
    if body.request_id is None:
        return secrets.token_hex(16)
    _check_request_id(body.request_id)
    found = saga_records.load_request(opened["folder"], body.request_id)
    if found is None:
        raise HTTPException(404, "Unknown node request. Leave request_id out to open one.")
    record = saga_records.request_record(opened["folder"], found, opened["server_id"])
    if any(record.get(k) != opened[k] for k in ("server_id", "target", "investigation_id")):
        raise HTTPException(409, "Open the investigation and server of this node request.")
    if record["node_id"] != opened["node_id"]:
        raise HTTPException(409, "This node request belongs to another node.")
    if (record["charge"], record["multiplicity"]) != (opened["charge"], opened["multiplicity"]):
        raise HTTPException(
            409,
            "The node's charge or multiplicity changed since this request was opened. "
            "Leave request_id out to open a new request.",
        )
    return body.request_id


_REQUEST_STATE = ("server_id", "target", "investigation_id", "node_id", "charge", "multiplicity")


def _request_with_room(opened: dict, kind: str) -> str | None:
    """D289: the node's latest request for this electronic state that has started fewer than
    the helper's limit of this kind of job (D271c), by the investigation's records (D320a: in
    its folder, so every computer counts the same starts); None when there is none. Each
    preparation counts as a start, as on Saga."""
    folder = opened["folder"]
    requests = []
    for request_id, found in saga_records.requests(folder):
        record = saga_records.request_record(folder, found, opened["server_id"])
        if all(record.get(k) == opened.get(k) for k in _REQUEST_STATE):
            requests.append((saga_records.request_time(folder, request_id, found), request_id))
    if not requests:
        return None
    started: dict[str, int] = {}
    for _attempt, data in saga_records.attempts(folder):
        record = data.get("prepared")
        if (
            isinstance(record, dict)
            and record.get("pilot") == _SAGA_NODE
            and record.get("kind", "parent") == kind
        ):
            request_id = str(record.get("request_id"))
            started[request_id] = started.get(request_id, 0) + 1
    for _, request_id in sorted(requests, reverse=True):
        if re.fullmatch(_HEX32, request_id) and started.get(
            request_id, 0
        ) < saga_prepare.START_LIMITS.get(kind, 0):
            return request_id
    return None


def _store_node_request(request_id: str, opened: dict) -> None:
    _check_request_id(request_id)
    # An earlier parent opened it when there is a file already; _open_node_request checked it.
    saga_records.store_request(
        opened["folder"], request_id, saga_records.file_request(opened, request_id)
    )


def _seed(db, node: Node, seed: SeedIn) -> dict:
    """D271f: the seed as the review and the imported calculations name it."""
    if seed.calculation_id is not None and db.get(Calculation, seed.calculation_id) is None:
        raise HTTPException(404, "Unknown seed calculation.")
    if len(set(seed.neighbour_ids)) != len(seed.neighbour_ids) or node.id in seed.neighbour_ids:
        raise HTTPException(422, "Name each adjacent node once, and not the node itself.")
    neighbours = []
    for neighbour_id in seed.neighbour_ids:
        neighbour = db.get(Node, neighbour_id)
        if neighbour is None:
            raise HTTPException(404, "Unknown adjacent node.")
        neighbours.append({"id": neighbour.id, "label": neighbour.label})
    return {
        "source": seed.source,
        "reason": seed.reason,
        "calculation_id": seed.calculation_id,
        "neighbours": neighbours,
        "atom_mapping": seed.atom_mapping,
    }


# D320d: said of what a record rebuilt from Saga's receipt cannot know (`saga_records.unknowns`)
UNKNOWN = "not known (recovered from Saga)"


def _seed_text(seed: dict | None, lead: str = "Seed") -> str:
    if seed is None:
        return f"{lead} {UNKNOWN}"
    text = f"{lead}: {seed['source']}. Why: {seed['reason']}"
    if seed["calculation_id"]:
        text += f". Seed calculation {seed['calculation_id']}"
    if seed["neighbours"]:
        text += ". Adjacent nodes " + ", ".join(n["label"] or n["id"] for n in seed["neighbours"])
    if seed["atom_mapping"]:
        text += f". Atom mapping for {len(seed['atom_mapping'])} atoms"
    return text


def _node_state(investigation, server_id: str, info) -> dict:
    return {
        "server_id": server_id,
        "target": _target(server_id),
        "investigation_id": info.uuid,
        "folder": str(investigation.folder),
    }


@router.post("/{server_id}/prepare-node")
async def prepare_saga_node(server_id: str, body: PrepareNodeIn, request: Request):
    """D271: prepare a parent for node X from the agent's XYZ with the enrolled minimum job;
    with `freeze`, the constrained pre-optimization holding one to four coordinates (D302)."""
    extra = {} if body.freeze is None else {"freeze": body.freeze}
    return await _prepare_node_job(
        server_id,
        request,
        body,
        extra,
        saga_access.NODE_PREVIEW_FIELDS,
        {},
        lambda node: _parent_fits_role(node, body.freeze),
    )


def _parent_fits_role(node: Node, freeze: list[list[int]] | None) -> None:
    """D288: a parent's kind follows the node's role, so a transition state is never
    optimized to a minimum (its starting geometry replaced by the result, D286): a node with no
    role is refused until its role is set, and a transition state's parent is the constrained
    pre-optimization, with at least one frozen coordinate (D302e)."""
    if node.role == Role.UNSPECIFIED:
        raise HTTPException(
            409,
            f"“{node.label}” has no role. Set it first with update_node (minimum or "
            "transition_state): a minimum's parent is a plain optimization, a transition "
            "state's a constrained pre-optimization with freeze (D288, D302). Its label and "
            "its neighbours (get_neighbours) usually tell; ask the person only when they do "
            "not, and say which you chose.",
        )
    if node.role == Role.TRANSITION_STATE and not freeze:
        raise HTTPException(
            409,
            f"“{node.label}” is a transition state: its parent is a constrained "
            "pre-optimization. Pass freeze with the bond that forms or breaks, or every one "
            "for a concerted step, as atom pairs (up to four coordinates; D288, D302); "
            "measure_nodes on it and its neighbours shows which.",
        )


class ScanIn(BaseModel):
    """D277a: the scanned coordinate by its atoms, the number of steps and the signed step."""

    model_config = ConfigDict(extra="forbid", strict=True)
    atoms: list[Annotated[int, Field(ge=1)]] = Field(min_length=2, max_length=4)
    steps: int = Field(ge=1, le=saga_prepare.SCAN_STEPS)
    step: float

    @field_validator("atoms")
    @classmethod
    def _distinct(cls, atoms: list[int]) -> list[int]:
        if len(set(atoms)) != len(atoms):
            raise ValueError("Name distinct atoms.")
        return atoms


class PrepareScanIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    node_id: str = Field(min_length=1, max_length=32)
    geometry: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.xyz$")
    scan: ScanIn
    hold: list[Annotated[list[Annotated[int, Field(ge=1)]], Field(min_length=2, max_length=4)]] = (
        Field(default_factory=list, max_length=saga_prepare.HELD)
    )
    request_id: str | None = Field(default=None, pattern=_HEX32)
    seed: SeedIn


@router.post("/{server_id}/prepare-scan")
async def prepare_saga_node_scan(server_id: str, body: PrepareScanIn, request: Request):
    """D277: prepare a relaxed scan for node X from the agent's XYZ with the enrolled minimum
    job description: the helper writes the scan and held coordinates and drops the frequency
    step."""
    extra = {"scan": body.scan.model_dump(), "hold": body.hold}
    return await _prepare_node_job(
        server_id,
        request,
        body,
        extra,
        saga_access.NODE_SCAN_FIELDS,
        {"kind": "scan", "coordinate": None, "constraints": None, **extra},
    )


_CONTINUED_NOTE = (
    "Continued this node's request, which had room for this job (D289); pass "
    "request_id to name another."
)


def _node_request(body: PrepareNodeIn, opened: dict, kind: str) -> tuple[str, bool]:
    """The node request a preparation goes into, and whether it is a continued one. D289:
    without request_id, the node's request with room for this job is continued, so its starts
    stay counted together (D271c); a new one opens only when none has room."""
    request_id = _open_node_request(body, opened)
    if body.request_id is None:
        found = _request_with_room(opened, kind)
        if found is not None:
            return found, True
    return request_id, False


async def _prepare_in_request(
    server_id: str, opened: dict, wire: dict, continued: bool
) -> tuple[dict, bool]:
    """Have the helper prepare `wire`; give its reply and whether the job still went into the
    continued request. When the helper finds that one full (D271c), it is asked once more
    under a new request, whose ID is put in wire["request"]."""
    try:
        try:
            reply = await _saga_prepare_node(server_id, opened, wire)
        except client.KeeperError as exc:
            if not continued or "(D271c)" not in str(exc):
                raise
            # Saga counted a start this computer has no record of: open a new request.
            wire["request"] = secrets.token_hex(16)
            continued = False
            reply = await _saga_prepare_node(server_id, opened, wire)
    except client.KeeperError as exc:
        if "Unknown operation" in str(exc):
            raise HTTPException(
                409, "The open HPC login uses an older keeper. See the Saga test procedure."
            ) from exc
        raise HTTPException(409, str(exc)) from exc
    return reply, continued


async def _prepare_node_job(
    server_id: str,
    request: Request,
    body,
    extra: dict,
    fields: set,
    kept: dict,
    fits: Callable[[Node], None] | None = None,
) -> dict:
    """A parent (D271) or a relaxed scan (D277) of node X: open or continue its node request,
    have the helper prepare it and store the preview for the review. `kept` names what the
    record keeps beyond a parent's fields, with the helper's value where it is None."""
    _check(request, page_only=False)
    investigation = _investigation(request)
    info = investigation.info()
    if info is None or not info.uuid:
        raise HTTPException(409, "The current investigation has no ID for this preparation.")
    opened = _node_state(investigation, server_id, info)
    target = opened["target"]
    with investigation.sessions.begin() as db:
        node = db.get(Node, body.node_id)
        if node is None:
            raise HTTPException(404, "Unknown node.")
        if node.charge is None or node.multiplicity is None:
            raise HTTPException(
                409, "Set the node's charge and multiplicity first: the helper checks them (D271a)."
            )
        if fits is not None:
            fits(node)
        opened.update(
            node_id=node.id,
            node_label=node.label,
            charge=node.charge,
            multiplicity=node.multiplicity,
        )
        seed = _seed(db, node, body.seed)
    request_id, continued = _node_request(body, opened, kept.get("kind") or "parent")
    attempt = secrets.token_hex(16)
    wire = {
        "request": request_id,
        "attempt": attempt,
        "geometry": body.geometry,
        "charge": opened["charge"],
        "multiplicity": opened["multiplicity"],
        **extra,
    }
    reply, continued = await _prepare_in_request(server_id, opened, wire, continued)
    request_id = wire["request"]
    try:
        result = dict(reply["result"])
        key_id = result.pop("key_id")
        contents = result["input"]
        if (
            result.keys() != fields | {"submission_enabled", *saga_access.RESOURCES}
            or result["submission_enabled"] is not True
            or reply.get("target") != target
            or not isinstance(key_id, str)
            or not re.fullmatch(r"[a-f0-9]{64}", key_id)
            or any(result[k] != v for k, v in wire.items())
            or result["freeze"] != extra.get("freeze")
            or hashlib.sha256(contents.encode()).hexdigest() != result["revision"]
            or not saga_access.resources_within(result)  # D278: the operator's job settings
            or not re.fullmatch(
                rf"/cluster/projects/[A-Za-z0-9_-]+/{re.escape(target[2])}/{saga_access.WORKSPACE}/"
                rf"node-{attempt}",
                result["directory"],
            )
            or set(saga_access.electrons_in_steps(contents))
            != {(opened["charge"], opened["multiplicity"])}
        ):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, "The keeper returned an invalid Saga node preparation.") from exc
    _store_node_request(request_id, opened)
    record = {
        **opened,
        "pilot": _SAGA_NODE,
        "key_id": key_id,
        "request_id": request_id,
        "directory": result["directory"] + "/submission",
        "seed": seed,
        **{
            k: result[k]
            for k in (
                "input_name",
                "revision",
                "input",
                "geometry",
                "freeze",  # D302
                "job_file",
                "job_sha256",
                "generator_sha256",  # D279b: the input builder, shown in the review
                "builder",
                "limits",
                *saga_access.RESOURCES,
            )
        },
        **{k: result[k] if v is None else v for k, v in kept.items()},
    }
    _store_record(attempt, record)
    answer = {**result, "node_id": opened["node_id"]}
    if continued:
        answer["request_note"] = _CONTINUED_NOTE
    if freeze := extra.get("freeze"):
        frozen = _frozen_values(contents, freeze)
        if frozen is not None:
            answer["frozen"] = frozen
    return answer


def _first_step_atoms(contents: str) -> list[tuple[str, list[float]]]:
    """The element and coordinates of each atom in an input's first step. Raises AttributeError,
    IndexError or ValueError when the input cannot be read so."""
    step = saga_prepare.linked_steps(contents)[0]
    sections = re.split(r"\n(?:[ \t]*\n)+", step.strip())
    atoms = []
    for line in sections[2].splitlines()[1:]:
        parts = line.split()
        if len(parts) < 4:
            break
        element = re.match(r"[A-Za-z]+", parts[0])
        atoms.append((element.group(0).capitalize(), [float(v) for v in parts[-3:]]))
    return atoms


def _frozen_values(contents: str, freeze: list[list[int]]) -> list[dict] | None:
    """D292, D302f: each frozen coordinate as the input's first step holds it, so the agent
    sees what it freezes: a bond in Å, an angle or a dihedral in degrees. A bond already
    formed there, or far apart, is named, since a TS guess keeps the forming or breaking bond
    stretched. None when the input cannot be read so."""
    try:
        atoms = _first_step_atoms(contents)
        found = []
        for coordinate in freeze:
            elements = [atoms[n - 1][0] for n in coordinate]
            value = saga_prepare.coordinate_value([a[1] for a in atoms], coordinate)
            letter = saga_prepare.SCAN_LETTERS[len(coordinate)]
            item = {
                "atoms": list(coordinate),
                "elements": elements,
                "type": saga_prepare.SCAN_NAMES[letter],
                "value": round(value, 3 if letter == "B" else 1),
                "unit": "Å" if letter == "B" else "°",
            }
            if letter == "B" and (note := _bond_note(coordinate, elements, value)):
                item["note"] = note
            found.append(item)
    except (AttributeError, IndexError, ValueError):
        return None
    return found


def _bond_note(pair: list[int], elements: list[str], distance: float) -> str | None:
    """D292: a frozen pair already bonded in the geometry, or far apart, for a TS guess."""
    from chembook3d.services import atom_matching

    ea, eb = elements
    ra = atom_matching.RADII.get(ea, atom_matching.DEFAULT_RADIUS)
    rb = atom_matching.RADII.get(eb, atom_matching.DEFAULT_RADIUS)
    bond = atom_matching.BOND_SCALE * (ra + rb)
    if distance < bond:
        return (
            f"Atoms {pair[0]} and {pair[1]} are bonded in this geometry ({distance:.2f} Å), "
            "and the pre-optimization keeps that distance. A TS guess usually has the forming "
            "or breaking bond stretched (about 1.8 to 2.5 Å): check the pair, or write a "
            "geometry with it stretched, before submitting; tell the person if unsure."
        )
    if distance > 3.5:
        return (
            f"Atoms {pair[0]} and {pair[1]} are {distance:.2f} Å apart in this geometry, far "
            "for a forming or breaking bond: check the pair before submitting."
        )
    return None


class PrepareIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    geometry: str = Field(max_length=84)
    job_file: str = Field(max_length=83)
    cores: int = Field(ge=1)
    hours: int = Field(ge=1)
    freeze_distance: list[Annotated[int, Field(ge=1)]] | None = Field(
        default=None, min_length=2, max_length=2
    )

    @field_validator("freeze_distance")
    @classmethod
    def _distinct_atoms(cls, pair: list[int] | None) -> list[int] | None:
        if pair is not None and pair[0] == pair[1]:
            raise ValueError("Specify two distinct atom indices.")
        return pair


_Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class BondIn(BaseModel):
    """D272d: a bond the step changes, checked on the TS child's imaginary mode."""

    model_config = ConfigDict(extra="forbid", strict=True)
    atoms: list[Annotated[int, Field(ge=1)]] = Field(min_length=2, max_length=2)
    change: Literal["forms", "breaks"] | None = None

    @field_validator("atoms")
    @classmethod
    def _distinct(cls, pair: list[int]) -> list[int]:
        if pair[0] == pair[1]:
            raise ValueError("Specify two distinct atom indices.")
        return pair


def _check_further_bonds(bonds: list[BondIn], contents: str | None) -> None:
    """D272d: refuse a further bond to check on a TS child when it names an atom the molecule
    of the job it comes from (`contents`, its input) does not have. An input that cannot be
    read is let through: the check of the child's output refuses the bond then."""
    if not bonds:
        return
    try:
        count = len(_first_step_atoms(contents))
    except (AttributeError, IndexError, TypeError, ValueError):
        return
    highest = max(atom for bond in bonds for atom in bond.atoms)
    if count and highest > count:
        raise HTTPException(
            422,
            f"Atom {highest} of a further bond is not in the molecule, which has {count} atoms.",
        )


class PrepareTSIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    # for the local HPC pilot, which needs both; a Saga node's child has the operator's (D278)
    cores: int | None = Field(default=None, ge=1)
    hours: int | None = Field(default=None, ge=1)
    mode_index: int = Field(ge=1)
    output_sha256: _Sha256
    # D272d: further bonds of the step, for a Saga node's TS child (the frozen one is always
    # checked)
    bonds: list[BondIn] = Field(default_factory=list, max_length=8)


_JOB_ID_PATTERN = r"^[1-9][0-9]{0,19}$"
_JobId = Annotated[str, Field(pattern=_JOB_ID_PATTERN)]
_AtomPair = Annotated[list[Annotated[int, Field(ge=1)]], Field(min_length=2, max_length=2)]


class _ModeEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    mode_index: int = Field(ge=1)
    frequency_cm1: float = Field(lt=0)
    bond_projection: float
    relative_displacement: float = Field(ge=0)
    alignment: float = Field(ge=0, le=1)
    bond_share: float | None = Field(default=None, ge=0)  # D269; absent in older records
    resolved: bool | None = None  # D273; absent in older records
    eligible: bool


class _SelectedMode(_ModeEvidence):
    freeze_distance: _AtomPair
    output_sha256: _Sha256


class _InspectedModes(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    attempt: str
    parent_job_id: _JobId
    freeze_distance: _AtomPair
    output_sha256: _Sha256
    modes: list[_ModeEvidence]


class _FrozenBondEvidence(BaseModel):
    """D269 evidence of one frozen bond on one imaginary mode of a Saga node parent (D302c)."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    atoms: _AtomPair
    bond_projection: float
    relative_displacement: float = Field(ge=0)
    alignment: float = Field(ge=0, le=1)
    bond_share: float = Field(ge=0)
    resolved: bool
    eligible: bool  # this bond meets the D269 floor


class _FrozenChange(BaseModel):
    """A202: how one frozen angle or dihedral changes along an imaginary mode (D302c)."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    atoms: _Coordinate
    type: Literal["angle", "dihedral"]
    change: float
    rounding: float = Field(ge=0)
    resolved: bool


class _NodeModeEvidence(BaseModel):
    """D302c, A215: an imaginary mode of a Saga node parent with the evidence of every frozen
    coordinate; `met_by` names those that make it eligible."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    mode_index: int = Field(ge=1)
    frequency_cm1: float = Field(lt=0)
    bonds: list[_FrozenBondEvidence] = Field(max_length=saga_prepare.FREEZE_LIMIT)
    coordinates: list[_FrozenChange] = Field(max_length=saga_prepare.FREEZE_LIMIT)
    eligible: bool
    met_by: list[_Coordinate]


class _SelectedNodeMode(_NodeModeEvidence):
    freeze: list[_Coordinate]
    output_sha256: _Sha256


class _NodeModes(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    attempt: str
    parent_job_id: _JobId
    freeze: list[_Coordinate]
    output_sha256: _Sha256
    modes: list[_NodeModeEvidence]


class _TSDetails(BaseModel):
    model_config = ConfigDict(strict=True)
    parent_attempt: str
    parent_job_id: _JobId
    checkpoint_name: str
    checkpoint_sha256: _Sha256
    mode_index: int = Field(ge=1)
    mode_evidence: _SelectedMode
    directory: str
    revision: _Sha256
    cores: int = Field(ge=1)
    hours: int = Field(ge=1)


def _ts_details(result: dict) -> dict:
    try:
        return _TSDetails.model_validate(result).model_dump()
    except ValidationError as exc:
        raise HTTPException(409, "The helper returned invalid TS preparation metadata.") from exc


def _local_key(server_id: str, target: list) -> bytes:
    try:
        profile = json.loads((servers.folder() / "local-job-pilot.json").read_text("utf-8"))
        key = bytes.fromhex(profile["key"])
        if (
            target[0] in {"127.0.0.1", "::1"}
            and profile["server_id"] == server_id
            and profile["target"] == target
            and len(key) == 32
        ):
            return key
    except (OSError, ValueError, TypeError, KeyError):
        pass
    raise HTTPException(409, "Configure the loopback job pilot for this server first.")


def _record_path(attempt: str) -> Path:
    """The per-computer record of a job that is not a Saga node's (the operator's test jobs
    and the local pilot's); a Saga node attempt's is in its investigation (D320a)."""
    if not job_pilot.ATTEMPT.fullmatch(attempt):
        raise HTTPException(422, "Invalid prepared attempt ID.")
    # Generate the filename from the 128-bit ID, preserving existing zero-padded names.
    return servers.folder() / "prepared-jobs" / f"{int(attempt, 16):032x}.json"


def _read_published(path: Path) -> dict:
    """Read a record another request has just published.

    On Windows a concurrent rename briefly holds the destination open, so an immediate
    read can fail with a sharing violation (PermissionError). Retry for about a second.
    """
    for delay in (0.02, 0.05, 0.1, 0.2, 0.3, 0.4):
        try:
            return json.loads(path.read_text("utf-8"))
        except PermissionError:
            if os.name != "nt":
                raise
            time.sleep(delay)
    return json.loads(path.read_text("utf-8"))


def _store_record(attempt: str, record: dict) -> None:
    """Publish the entire preview once. A repeat cannot replace another investigation's claim.
    A Saga node attempt goes into its investigation's `saga/` folder (D320a), as one file with
    no local path or server entry; the other jobs stay in this computer's config folder."""
    if record.get("pilot") == _SAGA_NODE:
        _store_node_record(attempt, record)
        return
    path = _record_path(attempt)
    path.parent.mkdir(exist_ok=True, parents=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            if os.name == "nt":
                os.rename(temporary, path)  # Windows rename refuses an existing destination.
            else:
                os.link(temporary, path)
        except FileExistsError:
            if _read_published(path) != record:
                raise HTTPException(
                    409, "This attempt already belongs to another investigation or preparation."
                ) from None
    finally:
        temporary.unlink(missing_ok=True)


def _store_node_record(attempt: str, record: dict) -> None:
    saga, kept = saga_records.file_record(record)
    kept = json.loads(json.dumps(kept))
    if not job_pilot.ATTEMPT.fullmatch(attempt):
        raise HTTPException(422, "Invalid prepared attempt ID.")
    clash = []

    def edit(data: dict | None) -> dict | None:
        if data is not None and data.get("prepared") is not None:
            if (
                data["prepared"] != kept
                or data.get("saga") != saga
                or data.get("investigation_id") != record.get("investigation_id")
            ):
                clash.append(True)
            return None
        return {
            **(data or {}),
            "saga": saga,
            "investigation_id": record.get("investigation_id"),
            "prepared_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            # D282: tells apart two preparations of one request within a second
            "place": saga_records.next_place(record["folder"], kept.get("request_id")),
            "prepared": kept,
        }

    saga_records.change(record["folder"], attempt, edit)
    if clash:
        raise HTTPException(
            409, "This attempt already belongs to another investigation or preparation."
        )


def _load_record(attempt: str, folder: Path) -> dict | None:
    """The stored record of an attempt, with the local fields a Saga node's lacks in its file
    (`saga_records.prepared`); None when there is none. `server_id` is None when no server
    entry of this computer matches the file's Saga host and user."""
    if not job_pilot.ATTEMPT.fullmatch(attempt):
        raise HTTPException(422, "Invalid prepared attempt ID.")
    data = saga_records.load(folder, attempt)
    if data is not None and (record := saga_records.prepared(folder, data)) is not None:
        return record
    try:
        return json.loads(_record_path(attempt).read_text("utf-8"))
    except FileNotFoundError:
        return None


def _record(
    server_id: str,
    attempt: str,
    folder: Path,
    investigation_id: str | None,
    *,
    require_identity: bool = False,
) -> tuple[dict, bytes | None]:
    record = None
    data = saga_records.load(folder, attempt)
    if data is not None and isinstance(data.get("prepared"), dict):
        # D320a: matched to this computer's server entry by the Saga host and user
        record = saga_records.prepared(folder, data, server_id)
        if record is not None and record["server_id"] is None:
            raise HTTPException(409, saga_records.login_needed(data.get("saga")))
    if record is None:
        try:
            record = json.loads(_record_path(attempt).read_text("utf-8"))
        except FileNotFoundError as exc:
            raise HTTPException(404, "Unknown prepared job.") from exc
    target = _target(server_id)
    if record["server_id"] != server_id or record["target"] != target:
        raise HTTPException(409, "The pilot configuration has changed since preparation.")
    owner = record.get("investigation_id")
    if folder != Path(record["folder"]) or (owner and owner != investigation_id):
        raise HTTPException(409, "Open the investigation that prepared this job.")
    pilot = record.get("pilot")
    if not owner and (require_identity or pilot in {*_SAGA_PILOTS, _TS_PILOT}):
        raise HTTPException(409, "This prepared job has no recorded investigation ID.")
    if hashlib.sha256(record["input"].encode()).hexdigest() != record["revision"]:
        raise HTTPException(409, "Prepared input no longer matches its recorded revision.")
    if pilot == _SAGA_TS:
        try:
            saga_access.validate_ts_preview({**record, "state": "prepared"})
        except ValueError as exc:
            raise HTTPException(409, "The TS review no longer matches its preparation.") from exc
    if pilot in _SAGA_PILOTS:
        return record, None
    key = _local_key(server_id, target)
    if record["key_id"] != hashlib.sha256(key).hexdigest():
        raise HTTPException(409, "The pilot configuration has changed since preparation.")
    return record, key


def _node_summary(record: dict) -> str:
    host, port, username = record["target"]
    if record.get("kind") == "child" and record.get("scan_attempt"):
        kind = saga_prepare.SCAN_NAMES[saga_prepare.SCAN_LETTERS[len(record["coordinate_atoms"])]]
        return (
            f"Submit the TS optimization and frequency {record['input_name']} from the top of a "
            f"relaxed scan, for node {record['node_label'] or record['node_id']} (charge "
            f"{record['charge']}, multiplicity {record['multiplicity']}) on "
            f"{record['server_id']} ({username}@{host}, port {port}), {_nodes(record)}, "
            f"{record['cores']} cores, {record['hours']} h. Scan attempt "
            f"{record['scan_attempt']} (Slurm job {record['scan_job_id']}) along the {kind} of "
            f"atoms {_atoms_text(record['coordinate_atoms'])}; top at point "
            f"{record['top']['point']}, SCF energy {record['top']['energy']:.6f} Eh, its "
            f"coordinates read from the scan's output by the helper. {_curve_text(record)} "
            f"Scan output SHA-256 {record['output_sha256']}. Job description "
            f"{record['job_file']} SHA-256 {record['job_sha256']}, all its steps (D277b). Node "
            f"request {record['request_id']}: {_limits_text(record, 'child')}. "
            f"{_seed_text(record['seed'], 'Scan seed')}. {_bonds_text(record)}"
            f"Directory {record['directory']}. Prepared input SHA-256 {record['revision']}"
        )
    if record.get("kind") == "child" and record.get("structure"):  # D303b
        found = record["structure"]
        named = record.get("named_bonds") or [
            {"atoms": a, "elements": ["?", "?"], "length": float("nan")} for a in record["freeze"]
        ]
        return (
            f"Submit the TS optimization and frequency {record['input_name']} from a structure "
            f"Claude chose, for node {record['node_label'] or record['node_id']} (charge "
            f"{record['charge']}, multiplicity {record['multiplicity']}) on "
            f"{record['server_id']} ({username}@{host}, port {port}), {_nodes(record)}, "
            f"{record['cores']} cores, {record['hours']} h. Structure {found['xyz']} from the "
            f"pilot's geometries/ (SHA-256 {found['sha256']}), from: {found['source']}. Named "
            f"bonds, checked on the imaginary mode as frozen bonds (D302d), with nothing "
            f"constrained in the input: {_named_text(named)}. Job description "
            f"{record['job_file']} SHA-256 {record['job_sha256']}, all its steps (D303b). Node "
            f"request {record['request_id']}: {_limits_text(record, 'child')}. "
            f"{_seed_text(record['seed'])}. {_bonds_text(record)}"
            f"Directory {record['directory']}. Prepared input SHA-256 {record['revision']}"
        )
    if record.get("kind") == "child":
        mode = record["mode_evidence"]
        return (
            f"Submit the unconstrained TS optimization and frequency {record['input_name']} "
            f"for node {record['node_label'] or record['node_id']} (charge {record['charge']}, "
            f"multiplicity {record['multiplicity']}) on {record['server_id']} "
            f"({username}@{host}, port {port}), {_nodes(record)}, {record['cores']} "
            f"cores, {record['hours']} h. Parent attempt {record['parent_attempt']} (Slurm job "
            f"{record['parent_job_id']}). Mode {record['mode_index']} "
            f"{_frequency_text(mode)}{', ' + _mode_text(mode) if mode else ''}. Parent output "
            "SHA-256 "
            f"{record['output_sha256']}. "
            + (
                f"Checkpoint {record['checkpoint_name']} SHA-256 {record['checkpoint_sha256']}. "
                f"Job description {record['job_file']} SHA-256 {record['job_sha256']}, from its "
                "optimization step on. "
                if record.get("checkpoint_name")
                else f"Parent checkpoint SHA-256 {record['checkpoint_sha256']}: all of the TS "
                f"input starts from its geometry, nothing staged (D279d). Job description "
                f"{record['job_file']} SHA-256 {record['job_sha256']}, all its steps. "
            )
            + f"Node request {record['request_id']}: {_limits_text(record, 'child')}. "
            f"{_seed_text(record['seed'], 'Parent seed')}. "
            f"{_bonds_text(record)}Directory "
            f"{record['directory']}. Prepared input SHA-256 {record['revision']}"
        )
    if record.get("kind") == "sp":
        return (
            f"Submit the single point {record['input_name']} for node "
            f"{record['node_label'] or record['node_id']} (charge {record['charge']}, "
            f"multiplicity {record['multiplicity']}) on {record['server_id']} "
            f"({username}@{host}, port {port}), {_nodes(record)}, {record['cores']} "
            f"cores, {record['hours']} h. On the verified {_source_text(record)}: "
            f"{'its verdict ' + UNKNOWN if record['verdict'] is None else record['verdict']}. "
            f"Its output SHA-256 {record['output_sha256']}; geometry from its checkpoint SHA-256 "
            f"{record['checkpoint_sha256']}"
            + (
                f", staged beside the input as {record['checkpoint_name']} (D274)"
                if record.get("checkpoint_name")
                else ""
            )
            + f". Job description {record['job_file']} SHA-256 "
            f"{record['job_sha256']}. Node request {record['request_id']}: at most 2 single "
            f"points are started. Directory {record['directory']}. Prepared input SHA-256 "
            f"{record['revision']}"
        )
    if record.get("kind") == "scan":
        return (
            f"Submit the relaxed scan {record['input_name']} for node "
            f"{record['node_label'] or record['node_id']} (charge {record['charge']}, "
            f"multiplicity {record['multiplicity']}) on {record['server_id']} "
            f"({username}@{host}, port {port}), {_nodes(record)}, {record['cores']} "
            f"cores, {record['hours']} h. {_scan_text(record)} Job description "
            f"{record['job_file']} SHA-256 {record['job_sha256']}, without its frequency "
            f"(D277a). Node request {record['request_id']}: at most "
            f"{saga_prepare.START_LIMITS['scan']} relaxed scans are started (D277c). "
            f"{_seed_text(record['seed'])}. Directory {record['directory']}. Prepared input "
            f"SHA-256 {record['revision']}"
        )
    if freeze := saga_prepare.frozen_coordinates(record):
        what = (
            f"Constrained parent from {record['geometry']}: freeze {_freeze_text(freeze)} at "
            + ("its starting value" if len(freeze) == 1 else "their starting values")
            + " (D302)"
        )
    else:
        what = f"Unconstrained project minimum from {record['geometry']}"
    return (
        f"Submit {record['input_name']} for node {record['node_label'] or record['node_id']} "
        f"(charge {record['charge']}, multiplicity {record['multiplicity']}) on "
        f"{record['server_id']} ({username}@{host}, port {port}), {_nodes(record)}, "
        f"{record['cores']} cores, {record['hours']} h. {what}. Job description "
        f"{record['job_file']} SHA-256 {record['job_sha256']}. Node request "
        f"{record['request_id']}: {_limits_text(record, 'parent', 'child')}. "
        f"{_seed_text(record['seed'])}. Directory {record['directory']}. "
        f"Prepared input SHA-256 {record['revision']}"
    )


def _limits_text(record: dict, *kinds: str) -> str:
    """D271c: how many jobs of these kinds the node request starts."""
    limits = record["limits"]
    if limits is None:
        return f"its start limits {UNKNOWN}"
    names = {"parent": "parents", "child": "TS children"}
    return "at most " + " and ".join(f"{limits[k]} {names[k]}" for k in kinds) + " are started"


def _source_text(record: dict) -> str:
    """D272f: what a single point runs on."""
    kind = record["source_kind"] or f"TS or minimum, which of them {UNKNOWN}, that is the output"
    return f"{kind} of attempt {record['source_attempt']} (Slurm job {record['source_job_id']})"


def _atoms_text(atoms: list[int]) -> str:
    return ", ".join(str(a) for a in atoms[:-1]) + f" and {atoms[-1]}"


def _freeze_text(freeze: list[list[int]]) -> str:
    """D302: frozen coordinates as their ModRedundant lines name them, `B(3,7), D(1,2,3,4)`."""
    return ", ".join(
        f"{saga_prepare.SCAN_LETTERS[len(atoms)]}({','.join(map(str, atoms))})" for atoms in freeze
    )


def _frequency_text(mode: dict | None) -> str:
    return (
        f"(its frequency and evidence {UNKNOWN})"
        if mode is None
        else f"({mode['frequency_cm1']:g} cm⁻¹)"
    )


def _mode_text(mode: dict) -> str:
    """The TS child's mode as its review shows it: the one frozen pair's evidence for a child
    prepared before D302; since, every frozen coordinate's and those it is eligible on (A215)."""
    if "freeze_distance" in mode:
        first, second = mode["freeze_distance"]
        return (
            f"atoms {first} and {second}, bond projection {mode['bond_projection']:g}, "
            f"alignment {mode['alignment']:g}, bond share {mode['bond_share']:g}"
        )
    parts = [f"frozen {_freeze_text(mode['freeze'])}"]
    parts += [
        f"atoms {_atoms_text(b['atoms'])}, bond projection {b['bond_projection']:g}, alignment "
        f"{b['alignment']:g}, bond share {b['bond_share']:g}, "
        + ("meets the D269 floor" if b["eligible"] else "below the D269 floor")
        for b in mode["bonds"]
    ]
    parts += [
        f"the {c['type']} of atoms {_atoms_text(c['atoms'])} changes {c['change']:.2f}° per unit "
        f"of the mode, rounding {c['rounding']:.2f}°"
        for c in mode["coordinates"]
    ]
    return "; ".join(parts) + f"; eligible on {_freeze_text(mode['met_by'])}"


def _mode_brief(mode: dict) -> str:
    """The TS child's mode in one phrase, for the imported calculations' notes."""
    if "freeze_distance" in mode:
        first, second = mode["freeze_distance"]
        return f"along atoms {first} and {second}"
    return (
        f"with frozen {_freeze_text(mode['freeze'])}, eligible on "
        f"{_freeze_text(mode['met_by'])} (D302)"
    )


def _scan_text(record: dict) -> str:
    """D277: what a relaxed scan drives and holds, and the lines the helper wrote."""
    scan, coordinate = record["scan"], record["coordinate"]
    unit = " Å" if coordinate["type"] == "bond" else "°"
    text = ""
    if record.get("direction"):  # D277b: it continues or reverses another scan
        point = record["from_point"]
        text = (
            ("Continues" if record["direction"] == "continue" else "Reverses")
            + f" scan attempt {record['scan_attempt']} (Slurm job {record['scan_job_id']}) "
            + (
                "outward from its last converged point"
                if record["direction"] == "continue"
                else "back toward its start from the first point after its last drop"
            )
            + f", point {point['point']} (SCF energy {point['energy']:.6f} Eh), read from its "
            f"output by the helper. {_curve_text(record)} "
        )
    text += (
        f"From {record['geometry']}, scan the {coordinate['type']} of atoms "
        f"{_atoms_text(scan['atoms'])} from {coordinate['start']:.3f} to "
        f"{coordinate['end']:.3f}{unit} in {scan['steps']} steps of {scan['step']:+g}{unit}"
    )
    for atoms in record["hold"]:
        kind = saga_prepare.SCAN_NAMES[saga_prepare.SCAN_LETTERS[len(atoms)]]
        text += f", holding the {kind} of atoms {_atoms_text(atoms)} at its starting value"
    return text + ". ModRedundant lines in step 4: " + "; ".join(record["constraints"]) + "."


def _bonds_text(record: dict) -> str:
    """D272d: the further bonds the TS child's mode is checked on, for its review."""
    if "bonds" in record and record["bonds"] is None:
        return f"Whether further bonds were named to check on the imaginary mode is {UNKNOWN}. "
    if not record.get("bonds"):
        return ""
    named = "; ".join(
        f"atoms {b['atoms'][0]} and {b['atoms'][1]}" + (f" {b['change']}" if b["change"] else "")
        for b in record["bonds"]
    )
    return f"Also checked on the imaginary mode when it ends: {named}. "


def _builder_text(record: dict) -> str:
    """D279b: the input builder that wrote a node job's input; none before D279."""
    if "builder" not in record:
        return ""
    return f". Input builder {record['builder']} SHA-256 {record['generator_sha256']}"


def _summary(record: dict) -> str:
    if record.get("pilot") == _SAGA_NODE:
        return (
            _exception_text(record)  # D303f: an approved exception comes first
            + _retry_text(record)
            + _node_summary(record)
            + _builder_text(record)
        )
    if record.get("pilot") in _SAGA_PILOTS:
        host, port, username = record["target"]
        summary = (
            f"Submit {record['input_name']} on {record['server_id']} ({username}@{host}, "
            f"port {port}), {_nodes(record)}, {record['cores']} cores, {record['hours']} h. "
            f"Directory {record['directory']}. Prepared input SHA-256 {record['revision']}"
        )
        if record["pilot"] == _SAGA_TS:
            review = record["review"]
            first, second = review["freeze_distance"]
            summary += (
                f". Checkpoint {review['checkpoint_name']} SHA-256 {record['checkpoint_sha256']}. "
                f"Parent {review['parent_stem']} (Slurm job {review['parent_job_id']}). "
                f"Mode {review['mode_index']} ({review['frequency_cm1']:g} cm⁻¹), "
                f"atoms {first} and {second}, bond projection {review['bond_projection']:g}, "
                f"alignment {review['alignment']:g}. "
                f"Parent output SHA-256 {review['output_sha256']}. "
                f"Review SHA-256 {record['review_sha256']}"
            )
        return summary
    if record.get("pilot") == _TS_PILOT:
        host, port, username = record["target"]
        mode = record["mode_evidence"]
        first, second = mode["freeze_distance"]
        return (
            f"Submit the TS optimization on {record['server_id']} ({username}@{host}, "
            f"port {port}), 1 node, {record['cores']} cores, {record['hours']} h. "
            f"Directory {record['directory']}. Parent attempt {record['parent_attempt']} "
            f"(Slurm job {record['parent_job_id']}). Mode {record['mode_index']} "
            f"({mode['frequency_cm1']:g} cm⁻¹), atoms {first} and {second}, "
            f"bond projection {mode['bond_projection']:g}"
            + (
                f", alignment {mode['alignment']:g}, bond share {mode['bond_share']:g}"
                if mode.get("bond_share") is not None
                else ""
            )
            + ". Parent output SHA-256 "
            f"{mode['output_sha256']}. "
            f"Checkpoint {record['checkpoint_name']} SHA-256 {record['checkpoint_sha256']}. "
            f"Prepared input SHA-256 {record['revision']}"
        )
    freeze = ""
    if pair := record.get("freeze_distance"):
        first, second = pair
        freeze = f"Freeze the distance between atoms {first} and {second} at its starting value. "
    return (
        f"Submit {record['geometry']} using {record['job_file']} on {record['server_id']} "
        f"(local pilot), 1 node, {record['cores']} cores, {record['hours']} h. "
        f"{freeze}Directory {record['directory']}. Prepared input SHA-256 {record['revision']}"
    )


def describe_submission(session, params: dict) -> tuple[str, str]:
    if params.keys() != {"server_id", "attempt"}:
        raise HTTPException(422, "Only the server ID and prepared attempt are accepted.")
    folder = Path(session.get_bind().url.database).parent
    info = session.get(InvestigationInfo, 1)
    record, _key = _record(
        params["server_id"], params["attempt"], folder, info.uuid if info else None
    )
    return _summary(record), record["input"]


# D342: no usable reply to a submission came, so the job may run all the same. The status tells
# it apart from a refusal (`api/live.py`).
LOST_SUBMISSION = 504
CHECK_ATTEMPT = (
    "The job may have been submitted all the same: check the same prepared attempt after "
    "reconnecting (get_prepared_job), before submitting anything for it."
)


async def _call(
    server_id: str,
    request: dict,
    target: list,
    key: bytes | None,
    key_id=None,
    directory=None,
    lease: dict | None = None,
) -> dict:
    """`lease` (D320c): for a node job, the acting computer and investigation."""
    try:
        if key is None:
            ts = request["operation"] in {"submit_ts", "ts_status"}
            node = request["operation"] in {"submit_node", "node_status"}
            op = "saga_node_job" if node else "saga_ts_job" if ts else "saga_minimum_job"
            response = await client.call(
                op,
                server=server_id,
                target=target,
                key_id=key_id,
                request=request,
                **({"directory": directory} if ts or node else {}),
                **({"lease": lease} if node else {}),
                timeout=115,
            )
        else:
            envelope = {"request": request, "signature": job_pilot.signature(key, request)}
            response = await client.call(
                "job_pilot", server=server_id, target=target, envelope=envelope, timeout=100
            )
    except client.KeeperError as exc:
        if request["operation"].startswith("submit") and exc.lost:
            raise HTTPException(LOST_SUBMISSION, f"{exc} {CHECK_ATTEMPT}") from exc
        raise HTTPException(409, str(exc)) from exc  # a refusal submitted nothing and stands
    result = response.get("result")
    if not isinstance(result, dict):
        raise HTTPException(409, "The helper did not return a job result.")
    if result.get("attempt") != request["attempt"]:
        raise HTTPException(409, "The helper returned a different attempt.")
    if job_id := result.get("job_id"):
        if (
            not isinstance(job_id, str)
            or not re.fullmatch(_JOB_ID_PATTERN, job_id)
            or not isinstance(result.get("directory"), str)
        ):
            raise HTTPException(409, "The helper returned an invalid submission receipt.")
        result["follow_up"] = {
            "server_id": server_id,
            "job_id": job_id,
            "path": result["directory"],
        }
    return result


async def _node_call(server_id: str, record: dict, request: dict):
    """One `saga_node_job` request about a recorded node attempt; gives the helper's result."""
    try:
        response = await client.call(
            "saga_node_job",
            server=server_id,
            target=record["target"],
            key_id=record["key_id"],
            request=request,
            directory=record["directory"],
            lease=saga_lease.acting(record),  # D320c
            timeout=115,
        )
    except client.KeeperError as exc:
        raise HTTPException(409, str(exc)) from exc
    return response.get("result")


async def _node_answer(server_id: str, attempt: str, record: dict, request: dict) -> dict:
    """`_node_call` for a result that must name the attempt asked about."""
    result = await _node_call(server_id, record, request)
    if not isinstance(result, dict) or result.get("attempt") != attempt:
        raise HTTPException(409, "The helper returned a different attempt.")
    return result


async def _node_status(server_id: str, attempt: str, record: dict, *, slurm: bool = False) -> dict:
    """The helper's status of a recorded node attempt, with its Slurm receipt; with `slurm`,
    also Slurm's own state of the job now, as `slurm_state` (D337)."""
    asked = {"slurm": True} if slurm else {}
    return await _call(
        server_id,
        {"operation": "node_status", "attempt": attempt, "revision": record["revision"], **asked},
        record["target"],
        None,
        record["key_id"],
        record["directory"],
        saga_lease.acting(record),  # D320c
    )


def _saga_prepare_node(server_id: str, record: dict, wire: dict):
    """The keeper call of one node preparation, to await; raises `client.KeeperError`."""
    return client.call(
        "saga_prepare_node",
        server=server_id,
        target=record["target"],
        request=wire,
        lease=saga_lease.acting(record),  # D320c
        timeout=115,
    )


async def _prepare_call(server_id: str, record: dict, wire: dict) -> dict:
    """`_saga_prepare_node`, a keeper error refused (409); gives the reply."""
    try:
        return await _saga_prepare_node(server_id, record, wire)
    except client.KeeperError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/{server_id}/prepare")
async def prepare(server_id: str, body: PrepareIn, request: Request):
    _check(request, page_only=False)
    investigation = _investigation(request)
    info = investigation.info()
    if info is None or not info.uuid:
        raise HTTPException(409, "The current investigation has no ID for this preparation.")
    target = _target(server_id)
    key = _local_key(server_id, target)
    attempt = secrets.token_hex(16)
    options = body.model_dump(exclude_none=True)
    result = await _call(
        server_id, {"operation": "prepare", "attempt": attempt, **options}, target, key
    )
    revision = hashlib.sha256(result["input"].encode()).hexdigest()
    if (
        revision != result["revision"]
        or result["state"] != "prepared"
        or result.get("freeze_distance") != body.freeze_distance
    ):
        raise HTTPException(409, "Helper did not return a verified prepared input.")
    record = {
        **options,
        "input": result["input"],
        "revision": revision,
        "directory": result["directory"],
        "folder": str(investigation.folder),
        "investigation_id": info.uuid,
        "server_id": server_id,
        "target": target,
        "key_id": hashlib.sha256(key).hexdigest(),
    }
    _store_record(attempt, record)
    return result


def _preoptimization(request: Request, server_id: str, parent_attempt: str) -> tuple[dict, bytes]:
    _check(request, page_only=False)
    investigation = _investigation(request)
    info = investigation.info()
    parent, key = _record(
        server_id,
        parent_attempt,
        investigation.folder,
        info.uuid if info else None,
        require_identity=True,
    )
    saga = parent.get("pilot") == _SAGA_NODE and parent.get("kind", "parent") == "parent"
    # D302: a Saga node parent freezes one to four coordinates; the local pilot one pair
    frozen = saga_prepare.frozen_coordinates(parent) if saga else parent.get("freeze_distance")
    if not frozen or not (saga or (key is not None and parent.get("pilot") is None)):
        raise HTTPException(
            409, "Choose a constrained pre-optimization on the local pilot or a Saga node parent."
        )
    return parent, key


async def _saga_parent_evidence(
    server_id: str, attempt: str, parent: dict, folder: Path
) -> tuple[dict, str]:
    """D271b: copy the Saga parent's results through the scoped helper reads and inspect them
    as the local pilot does."""
    status = await _node_status(server_id, attempt, parent)
    job_id = status.get("job_id")
    if status.get("state") != "submitted" or not job_id:
        raise HTTPException(409, "Choose a submitted Saga parent with a recorded Slurm receipt.")
    stem = parent["input_name"][:-4]
    await _attempt_files(server_id, parent, folder, (".log", ".out", ".fchk.gz"))
    try:
        # D279d: a node parent laid out by the layout rule; D302c: every frozen coordinate
        inspection = preopt_modes.inspect_node_parent(
            folder / "submission",
            stem,
            job_id,
            saga_prepare.frozen_coordinates(parent),
            submitted_input=parent["input"].encode(),
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return inspection, job_id


@router.get("/{server_id}/attempts/{parent_attempt}/modes")
async def inspect_preoptimization_modes(server_id: str, parent_attempt: str, request: Request):
    parent, key = _preoptimization(request, server_id, parent_attempt)
    await _no_arguments(request, "Only the server ID and parent attempt are accepted.")
    if parent.get("pilot") == _SAGA_NODE:
        with tempfile.TemporaryDirectory(prefix="chembook3d-parent-") as folder:
            inspection, job_id = await _saga_parent_evidence(
                server_id, parent_attempt, parent, Path(folder)
            )
        return _NodeModes.model_validate(
            {
                "attempt": parent_attempt,
                "parent_job_id": job_id,
                **{k: inspection[k] for k in ("freeze", "output_sha256", "modes")},
            }
        ).model_dump()
    result = await _call(
        server_id, {"operation": "inspect_modes", "attempt": parent_attempt}, parent["target"], key
    )
    try:
        inspection = _InspectedModes.model_validate(result)
    except ValidationError as exc:
        raise HTTPException(
            409, "The helper returned invalid pre-optimization mode evidence."
        ) from exc
    if inspection.freeze_distance != parent["freeze_distance"] or len(
        {mode.mode_index for mode in inspection.modes}
    ) != len(inspection.modes):
        raise HTTPException(409, "The mode evidence does not match the prepared pre-optimization.")
    return inspection.model_dump()


@router.post("/{server_id}/attempts/{parent_attempt}/prepare-ts")
async def prepare_ts_from_preoptimization(
    server_id: str, parent_attempt: str, body: PrepareTSIn, request: Request
):
    parent, key = _preoptimization(request, server_id, parent_attempt)
    if request.query_params:
        raise HTTPException(422, "Pass the mode index and output digest in the request body.")
    if parent.get("pilot") == _SAGA_NODE:
        return await _prepare_saga_child(server_id, parent_attempt, parent, body)
    if body.bonds:
        raise HTTPException(422, "Bonds are checked only for a Saga node's TS child (D272d).")
    if body.cores is None or body.hours is None:
        raise HTTPException(
            422,
            "Give cores and hours: the local HPC pilot runs the TS job with them. Only a Saga "
            "node parent needs neither (the operator set them on Saga, D278).",
        )
    attempt = secrets.token_hex(16)
    result = await _call(
        server_id,
        {
            "operation": "prepare_ts",
            "attempt": attempt,
            "parent_attempt": parent_attempt,
            **body.model_dump(exclude={"bonds"}),
        },
        parent["target"],
        key,
    )
    details = _ts_details(result)
    evidence = details["mode_evidence"]
    contents = result.get("input")
    if (
        result.get("state") != "prepared"
        or result.get("job_id") is not None
        or not isinstance(contents, str)
        or not contents
        or hashlib.sha256(contents.encode()).hexdigest() != details["revision"]
        or details["directory"] != f"{job_pilot.LOCAL_WORK}/{attempt}/submission"
        or details["parent_attempt"] != parent_attempt
        or details["checkpoint_name"] != job_pilot.ts_stem(parent["geometry"]) + ".fchk.gz"
        or any(details[field] != getattr(body, field) for field in ("cores", "hours", "mode_index"))
        or evidence["mode_index"] != body.mode_index
        or evidence["eligible"] is not True
        or evidence["freeze_distance"] != parent["freeze_distance"]
        or evidence["output_sha256"] != body.output_sha256
    ):
        raise HTTPException(409, "The helper did not return a verified TS preparation.")
    record = {
        **{k: parent[k] for k in ("folder", "investigation_id", "server_id", "target", "key_id")},
        **details,
        "pilot": _TS_PILOT,
        "input": contents,
    }
    _store_record(attempt, record)
    return result


async def _action(request: Request, server_id: str, attempt: str, operation: str, approval=None):
    _check(request, page_only=False)
    await _no_arguments(request, "Only the server ID and prepared attempt are accepted.")
    investigation = _investigation(request)
    info = investigation.info()
    record, key = _record(server_id, attempt, investigation.folder, info.uuid if info else None)
    payload = {"operation": operation, "attempt": attempt}
    if operation == "submit":
        if (
            approval is None
            or approval.summary != _summary(record)
            or approval.preview != record["input"]
        ):
            raise HTTPException(409, "The prepared job no longer matches the confirmation.")
        payload.update({k: record[k] for k in ("revision", "cores", "hours")})
        if record.get("pilot") == _TS_PILOT:
            payload["checkpoint_sha256"] = record["checkpoint_sha256"]
    if record.get("pilot") == _SAGA_NODE:
        payload["revision"] = record["revision"]
        if operation == "submit":
            # D278: the job settings its preparation pinned, which the helper checks again
            payload.update(operation="submit_node", **{k: record[k] for k in saga_access.RESOURCES})
        else:
            payload["operation"] = "node_status"
    elif record.get("pilot") in _SAGA_PILOTS:
        ts = record["pilot"] == _SAGA_TS
        if operation == "submit":
            payload.update(operation="submit_ts" if ts else "submit_minimum", nodes=record["nodes"])
        else:
            payload.update(
                operation="ts_status" if ts else "minimum_status", revision=record["revision"]
            )
        if ts:
            payload.update({k: record[k] for k in ("review_sha256", "checkpoint_sha256")})
    result = await _call(
        server_id,
        payload,
        record["target"],
        key,
        record["key_id"],
        record["directory"],
        saga_lease.acting(record) if record.get("pilot") == _SAGA_NODE else None,
    )
    if record.get("pilot") == _SAGA_TS and any(
        result.get(k) != record[k]
        for k in (
            "directory",
            "revision",
            "review_sha256",
            "checkpoint_sha256",
            *saga_access.RESOURCES,
        )
    ):
        raise HTTPException(409, "The returned Saga TS attempt no longer matches its preparation.")
    if record.get("pilot") == _SAGA_NODE and (
        result.get("request") != record["request_id"]
        or any(
            result.get(k) != record[k] for k in ("directory", "revision", *saga_access.RESOURCES)
        )
    ):
        raise HTTPException(
            409, "The returned Saga node attempt no longer matches its preparation."
        )
    if record.get("pilot") == _TS_PILOT and any(
        record[k] != v for k, v in _ts_details(result).items()
    ):
        raise HTTPException(409, "The returned TS attempt no longer matches its preparation.")
    if record.get("pilot") == _SAGA_NODE:
        if "freeze" in record or "freeze_distance" in record:  # D302, A215
            result["freeze"] = saga_prepare.frozen_coordinates(record)
    elif "freeze_distance" in record:
        result["freeze_distance"] = record["freeze_distance"]
    if record.get("pilot") == _SAGA_NODE and result.get("state") in saga_records.NO_RECEIPT:
        result.update(saga_records.keep_submission(record["folder"], attempt, result))
        result["next"] = saga_records.submission_next(result["state"])
    if record.get("pilot") == _SAGA_NODE and result.get("state") == "submitted":
        from chembook3d import saga_watch

        # D272g: the app follows each submitted node attempt (also one found by a status read);
        # D272b: one Claude submitted without the dialog is listed with a Stop in the panel
        unattended = approval is not None and getattr(approval, "unasked", False)
        saga_watch.follow(attempt, record, result["job_id"], unattended=unattended)
    return result


@router.get("/{server_id}/attempts/{attempt}")
async def status(server_id: str, attempt: str, request: Request):
    return await _action(request, server_id, attempt, "status")


@router.post("/{server_id}/attempts/{attempt}/submit")
async def submit(server_id: str, attempt: str, request: Request):
    from chembook3d.api.live import confirmed_action

    approval = confirmed_action.get()
    if (
        approval is None
        or approval.action != "submit_prepared_job"
        or approval.params.get("server_id") != server_id
        or approval.params.get("attempt") != attempt
    ):
        raise HTTPException(403, "Confirm this prepared revision in the app to submit it.")
    return await _action(request, server_id, attempt, "submit", approval)


async def _prepare_saga_child(server_id: str, parent_attempt: str, parent: dict, body):
    """D271b: the unconstrained TS child of a Saga node parent, from a mode the agent chose."""
    _check_further_bonds(body.bonds, parent["input"])
    # D278: the operator's set-resources values on Saga, not the request's cores and hours
    with tempfile.TemporaryDirectory(prefix="chembook3d-parent-") as folder:
        inspection, job_id = await _saga_parent_evidence(
            server_id, parent_attempt, parent, Path(folder)
        )
        if body.output_sha256 != inspection["output_sha256"]:
            raise HTTPException(409, "The parent output changed. Inspect the modes again.")
        mode = next((m for m in inspection["modes"] if m["mode_index"] == body.mode_index), None)
        if not mode or not mode["eligible"]:
            raise HTTPException(
                409,
                "Select an imaginary mode along a frozen bond: alignment at least 0.5 and bond "
                "share at least 0.25 on at least one (D269, D302c); with no frozen bond, one that "
                "changes a frozen angle or dihedral above the printed rounding.",
            )
        stem = parent["input_name"][:-4]
        _atoms, _frozen, charge_spin, settings = checkpoint_ts.node_parent_geometry(
            parent["input"], stem
        )
        try:
            checkpoint = checkpoint_ts.checkpoint_bytes(
                Path(folder) / "submission" / (stem + ".fchk.gz"), inspection, charge_spin
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    evidence = {**mode, "output_sha256": inspection["output_sha256"]}
    evidence["freeze"] = inspection["freeze"]
    attempt = secrets.token_hex(16)
    wire = {
        "request": parent["request_id"],
        "attempt": attempt,
        "parent_attempt": parent_attempt,
        "charge": parent["charge"],
        "multiplicity": parent["multiplicity"],
        "mode_index": body.mode_index,
        "output_sha256": body.output_sha256,
        "checkpoint_sha256": hashlib.sha256(checkpoint).hexdigest(),
    }
    reply = await _prepare_call(server_id, parent, wire)
    child_stem = stem[:77] + "-ts"
    try:
        result = dict(reply["result"])
        key_id = result.pop("key_id")
        contents = result["input"]
        if (
            result.keys()
            != saga_access.NODE_CHILD_FIELDS | {"submission_enabled", *saga_access.RESOURCES}
            or result["submission_enabled"] is not True
            or not saga_access.resources_within(result)  # D278
            or reply.get("target") != parent["target"]
            or key_id != parent["key_id"]
            or any(result[k] != v for k, v in wire.items())
            or result["freeze"] != inspection["freeze"]  # D302: the parent's, kept
            or result["parent_job_id"] != job_id
            or result["input_name"] != child_stem + ".inp"
            # D279d: None when the whole TS input runs on the parent's last geometry
            or result["checkpoint_name"] not in (None, child_stem + ".fchk.gz")
            or result["directory"]
            != parent["directory"].removesuffix(f"node-{parent_attempt}/submission")
            + f"node-{attempt}"
            or hashlib.sha256(contents.encode()).hexdigest() != result["revision"]
        ):
            raise ValueError
        if result["checkpoint_name"] and settings is not None:
            # Jonas's five steps: the child's two steps run the parent's own method
            checkpoint_ts.verify_ts_input(contents, child_stem, charge_spin, settings)
    except ValueError as exc:
        raise HTTPException(409, f"The keeper returned an invalid Saga TS child: {exc}") from exc
    except (AttributeError, KeyError, TypeError) as exc:
        raise HTTPException(409, "The keeper returned an invalid Saga TS child.") from exc
    record = {
        **{k: parent[k] for k in _NODE_KEPT},
        "pilot": _SAGA_NODE,
        "kind": "child",
        "directory": result["directory"] + "/submission",
        "parent_attempt": parent_attempt,
        "parent_job_id": job_id,
        "mode_index": body.mode_index,
        "freeze": inspection["freeze"],  # D302: the parent's frozen coordinates
        "mode_evidence": _SelectedNodeMode.model_validate(evidence).model_dump(),
        "bonds": [bond.model_dump() for bond in body.bonds],  # D272d
        **{
            k: result[k]
            for k in (
                "input_name",
                "revision",
                "input",
                "job_file",
                "job_sha256",
                "generator_sha256",  # D279b: the input builder, shown in the review
                "builder",
                "checkpoint_name",
                "checkpoint_sha256",
                "output_sha256",
                *saga_access.RESOURCES,
            )
        },
    }
    _store_record(attempt, record)
    return {**result, "mode_evidence": record["mode_evidence"], "node_id": parent["node_id"]}


class DropIn(BaseModel):
    """A202: a step the agent sees as a sudden drop, by the converged point after it."""

    model_config = ConfigDict(extra="forbid", strict=True)
    point: int = Field(ge=2, le=saga_prepare.SCAN_STEPS + 1)
    reason: str = Field(min_length=1, max_length=1000)


class ScanTopIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    drops: list[DropIn] = Field(default_factory=list, max_length=saga_prepare.SCAN_STEPS)
    # D272d: further bonds checked on the child's imaginary mode when it ends
    bonds: list[BondIn] = Field(default_factory=list, max_length=8)
    # D303d: from the scan while it still runs; only with the person's approval in the app,
    # which the MCP tool asks for (saga_exception). This route itself refuses it.
    while_running: bool = False
    reason: str = Field(default="", max_length=1000)
    # D303d: with while_running, the way Claude suggests; the person picks in the dialog
    choice: Literal["keep_running", "stop"] | None = None
    # D303e: from the salvage snapshot of a scan stopped to salvage (a name, or 'latest')
    snapshot: str | None = Field(default=None, max_length=100)


@router.post("/{server_id}/attempts/{scan_attempt}/prepare-top")
async def prepare_saga_scan_top(
    server_id: str, scan_attempt: str, body: ScanTopIn, request: Request
):
    """D277b: the TS child from the top of a finished Saga scan. The helper reads the scan's
    own output, splits it at sudden drops (A202) and starts all steps of the enrolled TS
    job description from the top's coordinates."""
    _check(request, page_only=False)
    if body.while_running:
        raise HTTPException(
            403,
            "A TS child from a scan that still runs sets aside D277b, so only the person "
            "approves it, in the app (D303a): ask with saga_exception (exception "
            "'scan_top_running') and your reason.",
        )
    if body.choice is not None:
        raise HTTPException(422, "A choice goes only with while_running (D303d).")
    investigation = _investigation(request)
    info = investigation.info()
    scan, _ = _record(
        server_id, scan_attempt, investigation.folder, info.uuid if info else None,
        require_identity=True,
    )  # fmt: skip
    if scan.get("pilot") != _SAGA_NODE or scan.get("kind") != "scan":
        raise HTTPException(409, "Choose a relaxed scan of a Saga node request (D277).")
    if len({d.point for d in body.drops}) != len(body.drops):
        raise HTTPException(422, "Name each drop once.")
    if body.snapshot is not None and salvage_record(investigation.folder, scan_attempt) is None:
        # A220: a scan stopped at its wall time, from the time-limit copy the helper took
        taken = await _time_limit_copy(server_id, scan_attempt, scan, body.snapshot)
        return await _prepare_top(
            server_id, scan_attempt, scan, body, taken["job_id"], taken["sha256"], taken
        )
    if body.snapshot is not None:  # D303e: a scan stopped to salvage, from its snapshot
        salvaged, taken = _salvage_snapshot(investigation.folder, scan_attempt, body.snapshot)
        return await _prepare_top(
            server_id, scan_attempt, scan, body, taken["job_id"], taken["sha256"], taken,
            salvaged=salvaged,
        )  # fmt: skip
    job_id, output = await _scan_output_digest(server_id, scan_attempt, scan)
    return await _prepare_top(server_id, scan_attempt, scan, body, job_id, output)


async def _time_limit_copy(server_id: str, scan_attempt: str, scan: dict, wanted: str) -> dict:
    """A220: the time-limit copy of a scan stopped at its wall time, as the helper's class of
    its ending names it; read without the person's approval, since the job has ended."""
    copy = (await _node_failure(server_id, scan_attempt, scan)).get("copy")
    if copy is None:
        raise HTTPException(
            409,
            "Only a scan stopped to salvage, or one stopped at its wall time with a time-limit "
            "copy, is read from a snapshot without the person's approval (D303e, A220). For a "
            "scan that still runs, ask with saga_exception ('scan_top_running').",
        )
    if wanted not in ("latest", copy["name"]):
        raise HTTPException(409, f"Name its time-limit copy ({copy['name']}) or 'latest'.")
    return copy


async def _prepare_top(
    server_id: str,
    scan_attempt: str,
    scan: dict,
    body,
    job_id: str,
    output: str,
    snapshot: dict | None = None,
    exception: dict | None = None,
    salvaged: dict | None = None,
    expect_top: int | None = None,
    stop: Callable[[], Awaitable[dict | None]] | None = None,
) -> dict:
    """Have the helper prepare the TS child from a scan's top, from its copied-back output or,
    D303d, from a snapshot of it running with the person's approval, or, D303e, from the
    salvage snapshot of a scan stopped to salvage, and store its review. D306: on a standing
    rule, the helper's top must be the clear top the app checked (`expect_top`), and only then
    is the scan stopped to salvage (`stop`), before the review is stored."""
    _check_further_bonds(body.bonds, scan["input"])
    attempt = secrets.token_hex(16)
    drops = [d.model_dump() for d in body.drops]
    wire = {
        "request": scan["request_id"],
        "attempt": attempt,
        "scan_attempt": scan_attempt,
        "charge": scan["charge"],
        "multiplicity": scan["multiplicity"],
        "output_sha256": output,
        "drops": drops,
    }
    fields = saga_access.NODE_TOP_FIELDS
    if snapshot is not None:
        wire["snapshot"] = snapshot["name"]
        fields = fields | {"snapshot"}
    if exception is not None:
        wire["exception"] = wire_exception(exception)
        fields = fields | {"exception"}
    reply = await _prepare_call(server_id, scan, wire)
    try:
        result = dict(reply["result"])
        key_id = result.pop("key_id")
        contents = result["input"]
        if (
            result.keys() != fields | {"submission_enabled", *saga_access.RESOURCES}
            or result["submission_enabled"] is not True
            or not saga_access.resources_within(result)  # D278
            or reply.get("target") != scan["target"]
            or key_id != scan["key_id"]
            or any(result[k] != v for k, v in wire.items() if k != "snapshot")
            or (snapshot is not None and result["snapshot"] != snapshot)
            or result["scan_job_id"] != job_id
            or result["coordinate_atoms"] != scan["scan"]["atoms"]
            or result["directory"]
            != scan["directory"].removesuffix(f"node-{scan_attempt}/submission") + f"node-{attempt}"
            or hashlib.sha256(contents.encode()).hexdigest() != result["revision"]
            or set(saga_access.electrons_in_steps(contents))
            != {(scan["charge"], scan["multiplicity"])}
        ):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, "The keeper returned an invalid TS child from a scan.") from exc
    if expect_top is not None and result["top"]["point"] != expect_top:
        raise HTTPException(
            409,
            f"The helper's top is point {result['top']['point']}, not the clear top at point "
            f"{expect_top} the standing rule checked (D306); nothing was stopped or recorded. "
            "Ask the person.",
        )
    if stop is not None:
        salvaged = await stop()
    record = {
        **{k: scan[k] for k in _NODE_KEPT},
        "pilot": _SAGA_NODE,
        "kind": "child",
        "directory": result["directory"] + "/submission",
        "scan": scan["scan"],
        "bonds": [bond.model_dump() for bond in body.bonds],  # D272d
        **{
            k: result[k]
            for k in (
                "scan_attempt",
                "scan_job_id",
                "coordinate_atoms",
                "freeze",  # a scanned bond, checked as a frozen one (A202, D302)
                "drops",
                "top",
                "shape",
                "geometry",
                "input_name",
                "revision",
                "input",
                "job_file",
                "job_sha256",
                "generator_sha256",  # D279b: the input builder, shown in the review
                "builder",
                "output_sha256",
                *saga_access.RESOURCES,
            )
        },
    }
    if exception is not None:  # D303f, A216: the exception
        record["exception"] = exception
    if snapshot is not None:  # A216: the file it read
        record["snapshot"] = snapshot
    if salvaged is not None:  # D303e: the scan's stop to salvage, which the person approved
        record["salvaged"] = salvaged
    _store_record(attempt, record)
    return {**result, "node_id": scan["node_id"]}


# ---------- D303: exceptions the person approves (05 §9) ----------
# Each sets aside one rule for one job, only after the person's Confirm in the app: its
# action has no automatic approval (api/live.py ACTIONS, own=None), so "Work on its own" never
# grants it, and the route does nothing without that confirmation. A scan's top while it runs,
# kept running or stopped to salvage as the person picks in the dialog (D303d-e, Q133 c), a
# stop to salvage of any running node job (D303e), and a TS child from a structure Claude chose
# (D303b), which names the node, not a job, and goes to its own route.
# D306: a running scan's top past a clear top may instead go on the person's standing rule
# (standing_rules.py), which the app checks itself from the scan's output (`_top_on_rule`).

EXCEPTION_RULES = {
    "scan_top_running": (
        "A TS child from a scan's top needs the finished scan's own copied-back output "
        "(D277b); this one reads a snapshot of the scan while it runs, or after it is stopped "
        "to salvage (D303d)"
    ),
    "stop_salvage": (
        "A node job that is stopped ends cancelled, is never retried and stops its node "
        "(D272c); this one is stopped to salvage what it has done, and its node goes on (D303e)"
    ),
    "ts_from_structure": (
        "A TS child needs a finished constrained parent (D271b, D302) or a finished scan "
        "(D277b); this one starts from a structure Claude chose (D303b)"
    ),
}
REASON_LIMIT = 1000  # characters of an exception's reason the helper takes (A216)
# D303d (Q133 c): for a running scan the person picks one of both ways, each time
SCAN_TOP_CHOICES = (
    {
        "value": "keep_running",
        "label": "Keep the scan running",
        "consequence": "The helper copies the scan's output so far into a new snapshot file "
        "and the scan goes on; the TS child comes from the snapshot's top, and both the scan "
        "and the child are charged to the budget.",
    },
    {
        "value": "stop",
        "label": "Stop the scan and salvage it",
        "consequence": "The helper snapshots the scan's output, stops the scan (stopped to "
        "salvage: never retried, the node goes on) and snapshots again if the output grew; "
        "the TS child comes from the last salvage snapshot's top.",
    },
)


class ExceptionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    exception: Literal["scan_top_running", "stop_salvage", "ts_from_structure"]
    # D303d: the way the person picked in the dialog (Claude's own is only a suggestion)
    choice: Literal["keep_running", "stop"] | None = None
    drops: list[DropIn] = Field(default_factory=list, max_length=saga_prepare.SCAN_STEPS)
    # D272d: further bonds checked on the TS child's imaginary mode when it ends
    bonds: list[BondIn] = Field(default_factory=list, max_length=8)
    # D303b, ts_from_structure only (the node in the path): continue this node request, as a
    # parent's request_id; the XYZ Claude wrote in the pilot's geometries/ by name and its
    # text as written, so the dialog shows its bonds and the helper uses only that file; where
    # the structure came from; the seed (D271f); and the 1 to 4 bonds that change in the TS,
    # recorded as the job's frozen coordinates for the verdict (D302d)
    request_id: str | None = Field(default=None, pattern=_HEX32)
    xyz: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.xyz$")
    xyz_text: str | None = Field(default=None, min_length=1, max_length=saga_prepare.FILE_LIMIT)
    source: str | None = Field(default=None, min_length=1, max_length=saga_prepare.SOURCE_LIMIT)
    seed: SeedIn | None = None
    ts_bonds: list[_AtomPair] | None = Field(
        default=None, min_length=1, max_length=saga_prepare.FREEZE_LIMIT
    )


_STRUCTURE_FIELDS = ("request_id", "xyz", "xyz_text", "source", "seed", "ts_bonds")


def _exception_params(params: dict) -> tuple[ExceptionIn, dict]:
    structure = params.get("exception") == "ts_from_structure"
    where, other = ("node_id", "attempt") if structure else ("attempt", "node_id")
    if not {"server_id", where, "exception"} <= params.keys() or other in params:
        raise HTTPException(
            422,
            "Name the server, the exception and the attempt (for ts_from_structure, the node "
            "instead).",
        )
    try:
        body = ExceptionIn.model_validate(
            {k: v for k, v in params.items() if k not in ("server_id", "attempt", "node_id")}
        )
    except ValidationError as exc:
        raise HTTPException(422, f"Invalid exception request: {exc.errors()[0]['msg']}") from exc
    if len({d.point for d in body.drops}) != len(body.drops):
        raise HTTPException(422, "Name each drop once.")
    if body.exception == "stop_salvage" and (body.choice or body.drops or body.bonds):
        raise HTTPException(422, "A stop to salvage takes only Claude's reason (D303e).")
    if structure:
        if (
            body.choice
            or body.drops
            or any(getattr(body, k) is None for k in _STRUCTURE_FIELDS if k != "request_id")
        ):
            raise HTTPException(
                422,
                "A TS from a chosen structure takes xyz, xyz_text, source, seed and ts_bonds "
                "(1 to 4 atom pairs), and may take request_id and bonds; no choice or drops "
                "(D303b).",
            )
        pairs = body.ts_bonds or []
        if any(a == b for a, b in pairs):
            raise HTTPException(422, "Name each bond by two distinct atoms.")
        if len({tuple(sorted(p)) for p in pairs}) != len(pairs):
            raise HTTPException(422, "Name each bond once: the same atoms in any order are the "
                                "same bond (D302).")  # fmt: skip
    elif any(getattr(body, k) is not None for k in _STRUCTURE_FIELDS):
        raise HTTPException(
            422, ", ".join(_STRUCTURE_FIELDS) + " go only with ts_from_structure (D303b)."
        )
    return body, body.model_dump()


def exception_choices(params: dict) -> list[dict[str, str]] | None:
    """D303d (Q133 c): the ways the person picks one of in the dialog, or None."""
    if params.get("exception") == "scan_top_running":
        return [dict(c) for c in SCAN_TOP_CHOICES]
    return None


def _exception_job(
    server_id: str, attempt: str, folder: Path, investigation_id, exception: str
) -> dict:
    record, _ = _record(server_id, attempt, folder, investigation_id, require_identity=True)
    if record.get("pilot") != _SAGA_NODE:
        raise HTTPException(409, "Choose a node job of a Saga node request (D303).")
    if exception == "scan_top_running" and record.get("kind") != "scan":
        raise HTTPException(409, "Choose a relaxed scan of a Saga node request (D277).")
    return record


def _exception_summary(record: dict, attempt: str, body: ExceptionIn) -> str:
    """D303a: the rule it sets aside and what the job will do, for the person's dialog; for a
    running scan both ways, which the person picks between (D303d)."""
    node = f"node {record['node_label'] or record['node_id']} on {record['server_id']}"
    start = (
        f"Allow one exception for {node} (D303). Rule set aside: "
        f"{EXCEPTION_RULES[body.exception]}. "
    )
    if body.exception == "stop_salvage":
        what = _kind_name(record)
        return start + (
            f"{what} attempt {attempt} ({record['input_name']}) is running. On your approval "
            "the helper copies its output so far into a new salvage snapshot file in the "
            f"attempt's folder on Saga ({saga_prepare.SNAPSHOT_DIR}/, at most "
            f"{saga_prepare.SNAPSHOTS} per attempt) and, only once that copy is made, stops "
            "the job with the signed stop and copies the output again if it grew. The job "
            "ends stopped to salvage, with Claude's reason: it is never retried, but the node "
            "goes on from what it salvaged"
            + (
                " (a scan top or a scan continuation from the salvage snapshot)"
                if record.get("kind") == "scan"
                else ""
            )
            + ". The budget charges the time it used. Nothing on Saga is edited or deleted"
        )
    drops = "".join(
        f" You named a sudden drop into point {d.point}: {d.reason.strip()}." for d in body.drops
    )
    return start + (
        f"Relaxed scan attempt {attempt} ({record['input_name']}) is still running. Pick one "
        "of two ways. Keep it running: the helper copies its output so far into a new "
        "snapshot file in the scan's folder on Saga, and the scan goes on. Or stop it: the "
        "helper copies its output into a new salvage snapshot, stops the scan with the signed "
        "stop (stopped to salvage: never retried, but the node goes on) and copies it again "
        f"if it grew. Snapshots go in {saga_prepare.SNAPSHOT_DIR}/, at most "
        f"{saga_prepare.SNAPSHOTS} per attempt. Either way the helper then prepares the TS "
        "child from the snapshot's top with the same rules as for a finished scan: only "
        "converged points count, split at sudden drops (A202), the top between two lower "
        f"converged points, all steps of the enrolled TS job description.{drops} The child "
        "is one of the node request's 2 TS children; its submission follows the usual rule "
        "(D272b), and the scan's time and the child are charged to the budget. Nothing on "
        "Saga is edited or deleted"
    )


def _kind_name(record: dict) -> str:
    from chembook3d.saga_watch import KINDS

    what = KINDS.get(record.get("kind"), "parent")
    return what[0].upper() + what[1:]


def describe_exception(session, params: dict) -> tuple[str, str | None]:
    """The dialog of a saga_exception request (D303a)."""
    body, _ = _exception_params(params)
    if body.exception == "ts_from_structure":
        node = session.get(Node, params["node_id"])
        return _structure_summary(params["server_id"], node, body), None
    folder = Path(session.get_bind().url.database).parent
    info = session.get(InvestigationInfo, 1)
    record = _exception_job(
        params["server_id"], params["attempt"], folder, info.uuid if info else None,
        body.exception,
    )  # fmt: skip
    _check_further_bonds(body.bonds, record.get("input"))  # before the person is asked
    return _exception_summary(record, params["attempt"], body), None


def _exception_text(record: dict) -> str:
    """D303f: what the review and the imported calculations' notes say first."""
    text = ""
    exception = record.get("exception")
    if exception:
        rule = EXCEPTION_RULES.get(exception["rule"], exception["rule"])
        text += f"{_approved_by(exception)}: {rule}. Claude's reason: {exception['reason']}. "
    if (found := record.get("structure")) and exception:  # D303b: the structure and its bonds
        text += (
            f"The TS child starts from {found['xyz']} (SHA-256 {found['sha256']}), which "
            f"Claude chose from: {found['source']}; its named bonds "
            f"{_freeze_text(record['freeze'])} are checked on the imaginary mode as frozen bonds "
            "(D302d), and its input constrains nothing. "
        )
    if salvaged := record.get("salvaged"):
        text += salvage_text(salvaged) + " "
    if taken := record.get("snapshot"):
        if taken.get("purpose") == saga_prepare.TIME_LIMIT:  # A220
            text += (
                f"Read from time-limit copy {taken['name']} of the scan stopped at its wall "
                f"time (Slurm job {taken['job_id']}), which the helper copied from its run "
                f"directory at {taken['at']}, {taken['size']} bytes, SHA-256 {taken['sha256']}. "
            )
        elif taken.get("purpose") == "salvage":
            text += (
                f"Read from salvage snapshot {taken['name']} of the scan stopped to salvage "
                f"(Slurm job {taken['job_id']}, state {taken['slurm_state']}), taken "
                f"{taken['at']}, {taken['size']} bytes, SHA-256 {taken['sha256']}. "
            )
        else:
            after = (  # D306: on a standing rule the scan is stopped after the top is prepared
                "the scan was then stopped to salvage"
                if salvaged
                else f"whether the scan was then stopped to salvage is {UNKNOWN}"
                if "salvaged" in record
                else "the scan kept running"
            )
            text += (
                f"Read from snapshot {taken['name']} of the running scan (Slurm job "
                f"{taken['job_id']}, state {taken['slurm_state']}), taken {taken['at']}, "
                f"{taken['size']} bytes, SHA-256 {taken['sha256']}; {after}. "
            )
    return text


def _approved_by(exception: dict) -> str:
    """D303f: who approved an exception; D306f: a standing rule names itself instead."""
    standing = exception.get("standing_rule")
    if standing:
        return (
            f"Exception approved on standing rule {standing['id']} (D306), set by "
            f"{standing['created_by']} at {standing['created_at']}, use {standing['use']} of "
            f"{standing['uses_allowed']}, at {exception['at']}"
        )
    return (
        f"Exception approved by the person (D303) at {exception['at']}, confirmation "
        f"{exception['confirmation']}"
    )


def wire_exception(exception: dict) -> dict:
    """The exception as the Saga helper takes it (A216: rule, reason, confirmation, at). D306:
    on a standing rule the confirmation is the rule's ID, and the reason the helper records in
    its receipt names the rule, who set it and when, and the use, before Claude's reason."""
    standing = exception.get("standing_rule")
    wire = {k: exception[k] for k in ("rule", "reason", "confirmation", "at")}
    if standing:
        lead = (
            f"Standing rule {standing['id']} (D306), set by {standing['created_by']} at "
            f"{standing['created_at']}, use {standing['use']} of {standing['uses_allowed']}. "
            "Claude's reason: "
        )
        reason = lead + exception["reason"].strip()
        if len(reason) > REASON_LIMIT:
            reason = reason[: REASON_LIMIT - 1] + "…"
        wire["reason"] = reason
    return wire


def salvage_text(salvaged: dict) -> str:
    """D303e: a job stopped to salvage, as the review and notes of what follows from it say."""
    exception = salvaged["exception"]
    rule = EXCEPTION_RULES.get(exception["rule"], exception["rule"])
    names = ", ".join(s["name"] for s in salvaged["snapshots"])
    if exception.get("standing_rule"):  # D306f
        how = "on " + _approved_by(exception).removeprefix("Exception approved on ")
    else:
        how = (
            f"at the person's approval (D303e) at {exception['at']}, confirmation "
            f"{exception['confirmation']}"
        )
    return (
        f"Attempt {salvaged['attempt']} (Slurm job {salvaged['job_id']}) was stopped to "
        f"salvage {how}: {rule}. Claude's reason: {exception['reason']}. "
        f"Salvage snapshots: {names}."
        + (" Slurm had not confirmed that stop." if salvaged.get("stop_unconfirmed") else "")
    )


def salvage_record(folder: Path | str, attempt: str) -> dict | None:
    """D303e: the app's record of an attempt stopped to salvage, or None (the `salvage` part
    of the attempt's file in the investigation folder, D320a)."""
    if not job_pilot.ATTEMPT.fullmatch(attempt):
        raise HTTPException(422, "Invalid prepared attempt ID.")
    found = (saga_records.load(folder, attempt) or {}).get("salvage")
    return found if isinstance(found, dict) else None


def _store_salvage(folder: Path | str, attempt: str, salvaged: dict) -> None:
    """Written once: a job is stopped to salvage once."""
    done = []

    def edit(data: dict | None) -> dict | None:
        if data is None or data.get("salvage") is not None:
            done.append(data is not None)
            return None
        return {**data, "salvage": json.loads(json.dumps(salvaged))}

    saga_records.change(folder, attempt, edit)
    if done:
        raise FileExistsError(attempt)


def _salvage_snapshot(folder: Path | str, scan_attempt: str, wanted: str) -> tuple[dict, dict]:
    """D303e: a salvage snapshot of a scan stopped to salvage, by name or the latest, read
    without a second approval: the helper reads a file it wrote itself (Q134 c)."""
    salvaged = salvage_record(folder, scan_attempt)
    if salvaged is None:
        raise HTTPException(
            409,
            "Only a scan stopped to salvage is read from a snapshot without the person's "
            "approval (D303e). For a scan that still runs, ask with saga_exception "
            "('scan_top_running').",
        )
    snapshots = salvaged["snapshots"]
    if wanted == "latest":
        return salvaged, snapshots[-1]
    for taken in snapshots:
        if taken["name"] == wanted:
            return salvaged, taken
    names = ", ".join(t["name"] for t in snapshots)
    raise HTTPException(409, f"Name one of the scan's salvage snapshots ({names}) or 'latest'.")


async def _snapshot(server_id: str, attempt: str, record: dict, purpose: str) -> dict:
    """D303d: the helper's signed copy of a running node job's output into a new file."""
    wire = {"operation": "snapshot_node_output", "attempt": attempt,
            "revision": record["revision"], "purpose": purpose}  # fmt: skip
    result = await _node_call(server_id, record, wire)
    try:
        saga_access.check_snapshot(result, attempt, purpose, record["input_name"][:-4])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return result


# What the helper's scancel says when Slurm took the stop, or when the job is over already: Slurm
# has forgotten an "invalid" job ID, since the ID comes from the job's receipt.
_SCANCEL_DONE = "scancel exited with 0"
_JOB_OVER = re.compile(
    r"(scancel: )?(error: )?(Kill job error on job id \d+: )?"
    r"(Job/step already completing or completed|Invalid job id specified)\.?",
    re.IGNORECASE,
)


def _stop_confirmed(detail) -> bool:
    """D272b: whether the helper's `detail` says that Slurm accepted the stop, or that the job
    is over already. Any other text (Slurm not reached, "scancel did not run") is no stop."""
    if not isinstance(detail, str):
        return False
    lines = [line.strip() for line in detail.splitlines() if line.strip()]
    return lines == [_SCANCEL_DONE] or (
        bool(lines) and all(_JOB_OVER.fullmatch(line) for line in lines)
    )


def _not_stopped(job_id: str, detail) -> str:
    """What the person and Claude are told when a stop was not confirmed."""
    return (
        f"The stop of Slurm job {job_id} was not confirmed ({str(detail).strip()[:500]}): the "
        "job may still be running."
    )


async def _salvage(server_id: str, attempt: str, record: dict, exception: dict) -> dict:
    """D303e: the helper's signed stop to salvage: snapshot, stop marker, scancel, and a
    second snapshot when the output grew. Recorded in the app once, and followed by the
    watcher as stopped to salvage. The snapshots are kept when Slurm did not confirm the stop
    (the helper salvages a job once); `stop_unconfirmed` then says so, for the person's Stop."""
    from chembook3d import saga_watch

    wire = {"operation": "salvage_node", "attempt": attempt, "revision": record["revision"],
            "exception": wire_exception(exception)}  # fmt: skip
    result = await _node_call(server_id, record, wire)
    try:
        saga_access.check_salvage(result, wire)
        for taken in result["snapshots"]:
            saga_access.check_snapshot(taken, attempt, "salvage", record["input_name"][:-4])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    salvaged = {
        "attempt": attempt,
        "job_id": result["job_id"],
        "kind": record.get("kind", "parent"),
        "exception": exception,
        "snapshots": result["snapshots"],
        "again": result["again"],
        "detail": result["detail"],
    }
    if not _stop_confirmed(result["detail"]):
        salvaged["stop_unconfirmed"] = (
            _not_stopped(result["job_id"], result["detail"])
            + " The person should press Stop for it in the Claude panel, or Stop all in the Saga "
            "section."
        )
    try:
        _store_salvage(record["folder"], attempt, salvaged)
    except FileExistsError:
        raise HTTPException(409, "This attempt was stopped to salvage already.") from None
    saga_watch.mark_salvaged(
        record["folder"], attempt, result["job_id"], exception, salvaged.get("stop_unconfirmed")
    )
    return salvaged


def salvage_follow_up(salvaged: dict | None, kind: str | None) -> str:
    """D303e: what may follow a job stopped to salvage."""
    if unconfirmed := (salvaged or {}).get("stop_unconfirmed"):
        return f"{unconfirmed} Tell the person. " + salvage_follow_up(None, kind)
    if kind == "scan":
        return (
            "It was stopped to salvage at the person's approval: it is not retried, but the "
            "node goes on (D303e). From its salvage snapshot prepare the TS child from the top "
            "with prepare_saga_scan_top (snapshot 'latest'), or, with no top, continue it with "
            "prepare_saga_scan_next (snapshot 'latest'); read the curve first with "
            "get_saga_node_failure or the review."
        )
    return (
        "It was stopped to salvage at the person's approval: it is not retried, but the node "
        "goes on (D303e). A TS from a structure you choose from what it salvaged may follow: "
        "write it as a new XYZ and ask with saga_exception ('ts_from_structure', D303b). "
        "Report it to the person."
    )


@router.post("/{server_id}/attempts/{attempt}/exception")
async def saga_exception(server_id: str, attempt: str, body: ExceptionIn, request: Request):
    """D303: the exception the person approved in the app, for one job. Without that
    confirmation (a direct call, or Claude working on its own) it does nothing. A scan's top
    while it runs (scan_top_running) goes the way the person picked: keep it running, or stop
    and salvage it (D303d); a stop to salvage (stop_salvage) stops any running node job of
    Claude's to use what it has done (D303e)."""
    from chembook3d.api.live import confirmed_action

    approval = confirmed_action.get()
    if (
        approval is None
        or approval.action != "saga_exception"
        or getattr(approval, "unasked", False)
        or approval.params.get("server_id") != server_id
        or approval.params.get("attempt") != attempt
    ):
        raise HTTPException(403, "Only the person approves an exception, in the app (D303a).")
    approved, wanted = _exception_params(approval.params)
    if body.model_dump() != wanted:
        raise HTTPException(409, "The request no longer matches the person's approval.")
    standing = getattr(approval, "standing_rule", None)
    if standing is not None and (
        approved.exception != "scan_top_running"
        or approved.drops
        or approval.choice != standing["choice"]
    ):  # D306a-b: only a running scan's top, the way the rule says
        raise HTTPException(403, "A standing rule approves only a running scan's top (D306).")
    offered = {c["value"] for c in (approval.choices or [])}
    if approved.exception == "scan_top_running" and (
        offered != {c["value"] for c in SCAN_TOP_CHOICES}
        or approved.choice not in offered
        or approval.choice != approved.choice
    ):  # D303d: both ways offered, and the person picked one
        raise HTTPException(403, "Only the person picks how the scan goes on, in the app.")
    reason = approval.reason.strip()
    if not reason:
        raise HTTPException(422, "Give Claude's reason for the exception (D303a).")
    _check(request, page_only=False)
    investigation = _investigation(request)
    info = investigation.info()
    record = _exception_job(
        server_id, attempt, investigation.folder, info.uuid if info else None, approved.exception
    )
    if approval.summary != _exception_summary(record, attempt, approved):
        raise HTTPException(409, "The job no longer matches the person's approval.")
    if standing is not None:
        return await _top_on_rule(
            server_id, attempt, record, approved, reason, standing, approval.id, investigation
        )
    exception = {
        "rule": approved.exception,
        "reason": reason,
        "confirmation": approval.id,
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    entry: dict = {**exception, "attempt": attempt, "choice": approved.choice}
    salvaged = None
    try:
        if approved.exception == "stop_salvage":
            salvaged = await _salvage(server_id, attempt, record, exception)
            entry["salvaged"] = salvaged
            out = {
                "attempt": attempt,
                "exception": exception,
                "salvaged": salvaged,
                "follow_up": salvage_follow_up(salvaged, record.get("kind")),
            }
            _say_unconfirmed(out, salvaged)
            return out
        if approved.choice == "stop":  # D303d-e: stopped to salvage, the top from its snapshot
            salvaged = await _salvage(server_id, attempt, record, exception)
            entry["salvaged"] = salvaged
            taken = salvaged["snapshots"][-1]
        else:
            taken = await _snapshot(server_id, attempt, record, "scan_top")
        entry["snapshot"] = taken
        result = await _prepare_top(
            server_id, attempt, record, approved, taken["job_id"], taken["sha256"], taken,
            exception,
        )  # fmt: skip
        entry["prepared"] = result["attempt"]
    except HTTPException as exc:
        entry["error"] = str(exc.detail)
        if unconfirmed := (salvaged or {}).get("stop_unconfirmed"):  # the job may go on
            raise HTTPException(exc.status_code, f"{exc.detail} {unconfirmed}") from exc
        raise
    finally:
        _exception_history(investigation, record["node_id"], entry)
    out = {**result, "exception": exception, "snapshot": taken}
    if salvaged is not None:
        out["salvaged"] = salvaged
        _say_unconfirmed(out, salvaged)
    return out


def _say_unconfirmed(out: dict, salvaged: dict) -> None:
    """An approved exception's answer says at its top that the stop was not confirmed: Claude
    reads it there, and the page shows it to the person who confirmed."""
    if unconfirmed := salvaged.get("stop_unconfirmed"):
        out["stop_unconfirmed"] = unconfirmed


NOT_CLEAR = (
    "Rule {rule}: the scan has not clearly passed its top (needs two falling points after the "
    "highest); ask the person or wait."
)


async def _read_running(
    server_id: str, attempt: str, record: dict, size: int | None = None
) -> tuple[dict, bytes]:
    """A running node job's output from its start, through the helper's reads (D303c): up to
    `size` bytes, or all of it up to PROGRESS_TOTAL."""
    first = await node_progress(server_id, attempt, record, 0, PROGRESS_CHUNK)
    data = first["data"]
    limit = min(first["size"] if size is None else size, PROGRESS_TOTAL)
    while len(data) < limit:
        found = await node_progress(
            server_id, attempt, record, len(data), min(PROGRESS_CHUNK, limit - len(data))
        )
        if found["job_id"] != first["job_id"] or not found["data"]:
            break
        data += found["data"]
    return first, data[:limit]


async def _top_on_rule(
    server_id: str,
    attempt: str,
    record: dict,
    approved: ExceptionIn,
    reason: str,
    standing: dict,
    confirmation: str,
    investigation,
) -> dict:
    """D306: a running scan's top on the person's standing rule, in place of the dialog. The
    app checks the clear top itself, never from Claude's word (A223): (1) it reads the running
    output, which writes nothing on Saga, and stops here when there is no clear top; (2) the
    helper snapshots the output and the scan keeps running; (3) the app reads the same bytes
    again, requires the snapshot's SHA-256 of them and checks the clear top on exactly them;
    (4) the helper prepares the TS child from that snapshot, bound to the digest, and its top
    must be the point checked; (5) only then, for a rule that stops the scan, the signed stop
    to salvage. A use is counted only when (4) prepared a child; before that, nothing is
    stopped or prepared and `api/live.py` gives the use back."""
    from chembook3d import standing_rules

    info = investigation.info()
    uuid, folder = (info.uuid if info else None), str(investigation.folder)
    rule_id = standing["id"]
    try:
        standing_rules.held(uuid, folder, rule_id, confirmation)
    except standing_rules.RuleError as exc:
        raise HTTPException(403, str(exc)) from exc
    not_clear = HTTPException(409, NOT_CLEAR.format(rule=rule_id))
    first, data = await _read_running(server_id, attempt, record)
    if first["size"] > PROGRESS_TOTAL:
        raise not_clear
    if standing_rules.clear_top(standing_rules.scan_points(data)) is None:
        raise not_clear
    exception = {
        "rule": "scan_top_running",
        "reason": reason,
        "confirmation": rule_id,  # D306f: the rule in place of a confirmation
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "standing_rule": standing,
    }
    entry: dict = {**exception, "attempt": attempt, "choice": standing["choice"]}
    stopped: dict = {}

    async def stop() -> dict | None:
        try:
            salvaged = await _salvage(server_id, attempt, record, exception)
        except HTTPException as exc:  # the child is prepared; the scan goes on
            entry["stop_error"] = str(exc.detail)
            return None
        entry["salvaged"] = stopped["salvaged"] = salvaged
        return salvaged

    result = None
    try:
        taken = await _snapshot(server_id, attempt, record, "scan_top")
        entry["snapshot"] = taken
        if taken["job_id"] != first["job_id"]:
            raise HTTPException(409, "The snapshot is of another Slurm job; ask the person.")
        if len(data) < taken["size"]:
            _, data = await _read_running(server_id, attempt, record, taken["size"])
        data = data[: taken["size"]]
        if len(data) != taken["size"] or hashlib.sha256(data).hexdigest() != taken["sha256"]:
            raise HTTPException(
                409,
                f"Rule {rule_id}: the snapshot is not what the app read of the running output, "
                "so nothing was stopped or prepared; ask the person.",
            )
        top = standing_rules.clear_top(standing_rules.scan_points(data))
        if top is None:
            raise not_clear
        entry["top"] = top
        result = await _prepare_top(
            server_id, attempt, record, approved, taken["job_id"], taken["sha256"], taken,
            exception, expect_top=top, stop=stop if standing["choice"] == "stop" else None,
        )  # fmt: skip
        entry["prepared"] = result["attempt"]
    except HTTPException as exc:
        entry["error"] = str(exc.detail)
        raise
    finally:
        if result is not None or stopped:
            if stopped and stopped["salvaged"].get("stop_unconfirmed"):
                done = "the scan's stop to salvage was not confirmed, so it may still be running"
            elif stopped:
                done = "the scan was stopped to salvage"
            elif standing["choice"] == "stop":
                done = "the scan could not be stopped and keeps running"
            else:
                done = "the scan keeps running"
            if result is not None:
                done = f"TS child {result['attempt']} prepared from point {entry['top']}; " + done
            standing_rules.record_use(
                uuid, folder, rule_id, confirmation, node_id=record["node_id"],
                node_label=record.get("node_label"), done=done,
                prepared=result["attempt"] if result else None,
                snapshot=entry["snapshot"]["name"],
            )  # fmt: skip
        if "snapshot" in entry:  # D303f: something was done on Saga
            _exception_history(investigation, record["node_id"], entry)
    out = {**result, "exception": exception, "snapshot": entry["snapshot"]}
    if stopped:
        out["salvaged"] = stopped["salvaged"]
        _say_unconfirmed(out, stopped["salvaged"])
    elif "stop_error" in entry:
        out["stop_error"] = entry["stop_error"]
    return out


def _exception_history(investigation, node_id: str, entry: dict) -> None:
    """D303f: the node's history gets an entry when the person approves an exception."""
    with investigation.sessions.begin() as db:
        if db.get(Node, node_id) is not None:
            history.record(db, "node", node_id, "saga_exception", new=entry)


# ---------- D303b: a TS child from a structure Claude chose ----------


def _structure_bytes(body: ExceptionIn) -> bytes:
    """The XYZ as the helper's create_xyz writes it, so its digest is the file's on Saga."""
    return (body.xyz_text or "").replace("\r\n", "\n").encode("utf-8")


def _named_bonds(body: ExceptionIn) -> list[dict]:
    """Each bond Claude named on its structure, with its elements and length in Å, read from
    the XYZ text it passed: what the person sees before approving (D303b)."""
    try:
        atoms = saga_prepare.parse_xyz(_structure_bytes(body))
    except ValueError as exc:
        raise HTTPException(422, f"xyz_text: {exc}") from exc
    found = []
    for pair in body.ts_bonds or []:
        if max(pair) > len(atoms):
            raise HTTPException(
                422, f"Atom {max(pair)} is not in {body.xyz}, which has {len(atoms)} atoms."
            )
        length = saga_prepare.coordinate_value([a[1] for a in atoms], pair)
        if length < 0.1:
            raise HTTPException(422, f"Atoms {pair[0]} and {pair[1]} coincide in {body.xyz}.")
        elements = [atoms[n - 1][0] for n in pair]
        found.append({"atoms": list(pair), "elements": elements, "length": round(length, 3)})
    for bond in body.bonds:
        if max(bond.atoms) > len(atoms):
            raise HTTPException(422, f"Atom {max(bond.atoms)} of a further bond is not in "
                                f"{body.xyz}.")  # fmt: skip
    return found


def _named_text(named: list[dict]) -> str:
    return "; ".join(
        f"atoms {b['atoms'][0]} ({b['elements'][0]}) and {b['atoms'][1]} ({b['elements'][1]}), "
        f"{b['length']:.3f} Å"
        for b in named
    )


def _structure_summary(server_id: str, node: Node | None, body: ExceptionIn) -> str:
    """D303a-b: the dialog of a TS child from a chosen structure: the rule it sets aside, the
    structure, where it came from, the named bonds with their lengths in it, and what the job
    will do. The digest shown is the one the helper requires of the file."""
    if node is None:
        raise HTTPException(404, "Unknown node.")
    if node.charge is None or node.multiplicity is None:
        raise HTTPException(
            409, "Set the node's charge and multiplicity first: the helper checks them (D271a)."
        )
    if node.role != Role.TRANSITION_STATE:
        raise HTTPException(
            409,
            f"“{node.label}” is not a transition state: a TS child from a chosen structure is "
            "for a transition-state node (D288). Set its role first with update_node.",
        )
    named = _named_bonds(body)
    data = _structure_bytes(body)
    seed = body.seed
    further = (
        "; further named bonds, checked as for any TS child (D273): "
        + "; ".join(
            f"atoms {b.atoms[0]} and {b.atoms[1]}" + (f" {b.change}" if b.change else "")
            for b in body.bonds
        )
        if body.bonds
        else ""
    )
    request = (
        f"in node request {body.request_id}"
        if body.request_id
        else "in the node's request with room for a TS child, or a new one"
    )
    return (
        f"Allow one exception for node {node.label or node.id} on {server_id} (D303). Rule set "
        f"aside: {EXCEPTION_RULES['ts_from_structure']}. Structure: {body.xyz} in the pilot's "
        f"geometries/ on Saga ({len(saga_prepare.parse_xyz(data))} atoms, SHA-256 "
        f"{hashlib.sha256(data).hexdigest()}), which Claude chose from: {body.source.strip()}. "
        f"Seed: {seed.source}. Why: {seed.reason}. Named bonds, recorded as the job's frozen "
        f"coordinates for the verdict only, so the input constrains nothing: "
        f"{_named_text(named)}. On your approval the helper uses that file only if it still "
        f"has this SHA-256, checks it and the node's charge {node.charge} and multiplicity "
        f"{node.multiplicity} as for a parent, and prepares all steps of the enrolled TS job "
        f"description from it, {request}. When it ends, it is verified as a TS only with one "
        "imaginary frequency whose mode meets the D269 floor on at least one named bond "
        f"(D272d, D302d){further}. It is one of the node request's "
        f"{saga_prepare.START_LIMITS['child']} TS children (D271c); its submission follows the "
        "usual rule (D272b) and the standing budget applies. Nothing on Saga is edited or "
        "deleted"
    )


@router.post("/{server_id}/nodes/{node_id}/ts-from-structure")
async def saga_ts_from_structure(server_id: str, node_id: str, body: ExceptionIn, request: Request):
    """D303b: the TS child of node X from a structure Claude chose, only as the person approved
    it in the app (a saga_exception confirmation, never "Work on its own"); a direct call does
    nothing. The helper prepares all steps of the enrolled TS job description from the XYZ in
    geometries/ whose digest the person saw, and records the named bonds as its `freeze`."""
    from chembook3d.api.live import confirmed_action

    approval = confirmed_action.get()
    if (
        approval is None
        or approval.action != "saga_exception"
        or getattr(approval, "unasked", False)
        or approval.params.get("server_id") != server_id
        or approval.params.get("node_id") != node_id
        or approval.params.get("exception") != "ts_from_structure"
    ):
        raise HTTPException(403, "Only the person approves an exception, in the app (D303a).")
    approved, wanted = _exception_params(approval.params)
    if body.model_dump() != wanted:
        raise HTTPException(409, "The request no longer matches the person's approval.")
    reason = approval.reason.strip()
    if not reason:
        raise HTTPException(422, "Give Claude's reason for the exception (D303a).")
    _check(request, page_only=False)
    investigation = _investigation(request)
    info = investigation.info()
    if info is None or not info.uuid:
        raise HTTPException(409, "The current investigation has no ID for this preparation.")
    opened = _node_state(investigation, server_id, info)
    with investigation.sessions.begin() as db:
        node = db.get(Node, node_id)
        summary = _structure_summary(server_id, node, approved)
        opened.update(node_id=node.id, node_label=node.label, charge=node.charge,
                      multiplicity=node.multiplicity)  # fmt: skip
        seed = _seed(db, node, approved.seed)
    if approval.summary != summary:
        raise HTTPException(409, "The node no longer matches the person's approval.")
    exception = {
        "rule": approved.exception,
        "reason": reason,
        "confirmation": approval.id,
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    entry: dict = {**exception, "xyz": approved.xyz, "source": approved.source,
                   "ts_bonds": approved.ts_bonds}  # fmt: skip
    try:
        result = await _prepare_structure(server_id, opened, approved, seed, exception)
        entry["prepared"] = result["attempt"]
    except HTTPException as exc:
        entry["error"] = str(exc.detail)
        raise
    finally:
        _exception_history(investigation, node_id, entry)
    return {**result, "exception": exception}


async def _prepare_structure(
    server_id: str, opened: dict, body: ExceptionIn, seed: dict, exception: dict
) -> dict:
    """Have the helper prepare the TS child from the chosen structure in the node's request
    with room for a TS child (D289, as a parent), and store its review."""
    target = opened["target"]
    named = _named_bonds(body)
    request_id, continued = _node_request(body, opened, "child")
    attempt = secrets.token_hex(16)
    wire = {
        "request": request_id,
        "attempt": attempt,
        "geometry": body.xyz,
        "charge": opened["charge"],
        "multiplicity": opened["multiplicity"],
        "bonds": body.ts_bonds,
        "source": body.source,
        "xyz_sha256": hashlib.sha256(_structure_bytes(body)).hexdigest(),
        "exception": exception,
    }
    reply, continued = await _prepare_in_request(server_id, opened, wire, continued)
    request_id = wire["request"]
    structure = {"xyz": body.xyz, "sha256": wire["xyz_sha256"], "source": body.source}
    try:
        result = dict(reply["result"])
        key_id = result.pop("key_id")
        contents = result["input"]
        if (
            result.keys()
            != saga_access.NODE_STRUCTURE_FIELDS | {"submission_enabled", *saga_access.RESOURCES}
            or result["submission_enabled"] is not True
            or reply.get("target") != target
            or not isinstance(key_id, str)
            or not re.fullmatch(r"[a-f0-9]{64}", key_id)
            or result["kind"] != "child"
            or any(
                result[k] != wire[k]
                for k in ("request", "attempt", "geometry", "charge", "multiplicity", "exception")
            )
            or result["freeze"] != body.ts_bonds
            or result["structure"] != structure
            or hashlib.sha256(contents.encode()).hexdigest() != result["revision"]
            or not saga_access.resources_within(result)  # D278: the operator's job settings
            or not re.fullmatch(
                rf"/cluster/projects/[A-Za-z0-9_-]+/{re.escape(target[2])}/{saga_access.WORKSPACE}/"
                rf"node-{attempt}",
                result["directory"],
            )
            or set(saga_access.electrons_in_steps(contents))
            != {(opened["charge"], opened["multiplicity"])}
            or saga_access.constraint_lines(contents)
        ):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            409, "The keeper returned an invalid TS child from a chosen structure."
        ) from exc
    _store_node_request(request_id, opened)
    record = {
        **opened,
        "pilot": _SAGA_NODE,
        "kind": "child",
        "key_id": key_id,
        "request_id": request_id,
        "directory": result["directory"] + "/submission",
        "seed": seed,
        "named_bonds": named,  # D303b: with their lengths in the structure, for the review
        "bonds": [bond.model_dump() for bond in body.bonds],  # D272d
        **{
            k: result[k]
            for k in (
                "input_name",
                "revision",
                "input",
                "geometry",
                "freeze",  # D302d: the named bonds, read by the verdict
                "structure",
                "exception",  # D303f, A216
                "xyz_sha256",
                "job_file",
                "job_sha256",
                "generator_sha256",  # D279b: the input builder, shown in the review
                "builder",
                "limits",
                *saga_access.RESOURCES,
            )
        },
    }
    _store_record(attempt, record)
    answer = {**result, "node_id": opened["node_id"], "named_bonds": named}
    if continued:
        answer["request_note"] = _CONTINUED_NOTE
    return answer


class ScanNextIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    direction: Literal["continue", "reverse"]
    steps: int = Field(ge=1, le=saga_prepare.SCAN_STEPS)
    drops: list[DropIn] = Field(default_factory=list, max_length=saga_prepare.SCAN_STEPS)
    # D303e: from the salvage snapshot of a scan stopped to salvage (a name, or 'latest')
    snapshot: str | None = Field(default=None, max_length=100)


@router.post("/{server_id}/attempts/{scan_attempt}/prepare-next")
async def prepare_saga_scan_next(
    server_id: str, scan_attempt: str, body: ScanNextIn, request: Request
):
    """D277b: a relaxed scan that continues a finished Saga scan outward from its last
    converged point, or reverses it from the first point after its last drop. The helper reads
    the point from the scan's own output and keeps its coordinate, step size and held
    coordinates; it is one of the request's 2 scans."""
    _check(request, page_only=False)
    investigation = _investigation(request)
    info = investigation.info()
    scan, _ = _record(
        server_id, scan_attempt, investigation.folder, info.uuid if info else None,
        require_identity=True,
    )  # fmt: skip
    if scan.get("pilot") != _SAGA_NODE or scan.get("kind") != "scan":
        raise HTTPException(409, "Choose a relaxed scan of a Saga node request (D277).")
    if len({d.point for d in body.drops}) != len(body.drops):
        raise HTTPException(422, "Name each drop once.")
    salvaged = taken = None
    if body.snapshot is not None:  # D303e: a scan stopped to salvage, from its snapshot
        salvaged, taken = _salvage_snapshot(investigation.folder, scan_attempt, body.snapshot)
        job_id, output = taken["job_id"], taken["sha256"]
    else:
        job_id, output = await _scan_output_digest(server_id, scan_attempt, scan)
    attempt = secrets.token_hex(16)
    wire = {
        "request": scan["request_id"],
        "attempt": attempt,
        "scan_attempt": scan_attempt,
        "direction": body.direction,
        "steps": body.steps,
        "charge": scan["charge"],
        "multiplicity": scan["multiplicity"],
        "output_sha256": output,
        "drops": [d.model_dump() for d in body.drops],
    }
    fields = saga_access.NODE_NEXT_FIELDS
    if taken is not None:
        wire["snapshot"] = taken["name"]
        fields = fields | {"snapshot"}
    reply = await _prepare_call(server_id, scan, wire)
    step = scan["scan"]["step"] if body.direction == "continue" else -scan["scan"]["step"]
    try:
        result = dict(reply["result"])
        key_id = result.pop("key_id")
        contents = result["input"]
        if (
            result.keys() != fields | {"submission_enabled", *saga_access.RESOURCES}
            or result["submission_enabled"] is not True
            or not saga_access.resources_within(result)  # D278
            or reply.get("target") != scan["target"]
            or key_id != scan["key_id"]
            or any(result[k] != v for k, v in wire.items() if k not in ("steps", "snapshot"))
            or (taken is not None and result["snapshot"] != taken)
            or result["scan"] != {**scan["scan"], "steps": body.steps, "step": step}
            or result["hold"] != scan["hold"]
            or result["scan_job_id"] != job_id
            or result["directory"]
            != scan["directory"].removesuffix(f"node-{scan_attempt}/submission") + f"node-{attempt}"
            or hashlib.sha256(contents.encode()).hexdigest() != result["revision"]
            or set(saga_access.electrons_in_steps(contents))
            != {(scan["charge"], scan["multiplicity"])}
        ):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            409, "The keeper returned an invalid continued or reversed scan."
        ) from exc
    record = {
        **{k: scan[k] for k in _NODE_KEPT},
        "pilot": _SAGA_NODE,
        "kind": "scan",
        "directory": result["directory"] + "/submission",
        **{
            k: result[k]
            for k in (
                "scan_attempt",
                "direction",
                "scan_job_id",
                "scan",
                "hold",
                "coordinate",
                "constraints",
                "drops",
                "from_point",
                "shape",
                "geometry",
                "input_name",
                "revision",
                "input",
                "job_file",
                "job_sha256",
                "generator_sha256",  # D279b: the input builder, shown in the review
                "builder",
                "output_sha256",
                *saga_access.RESOURCES,
            )
        },
    }
    if taken is not None:  # D303e, A216: the salvage snapshot it read, and the stop
        record.update(snapshot=taken, salvaged=salvaged)
    _store_record(attempt, record)
    return {**result, "node_id": scan["node_id"]}


async def _scan_output_digest(server_id: str, scan_attempt: str, scan: dict) -> tuple[str, str]:
    """A submitted scan's Slurm job ID and the digest of its copied-back output, which the
    helper checks it reads the same."""
    status = await _node_status(server_id, scan_attempt, scan)
    if status.get("state") != "submitted" or not status.get("job_id"):
        raise HTTPException(409, "Choose a submitted scan with a recorded Slurm receipt.")
    with tempfile.TemporaryDirectory(prefix="chembook3d-scan-") as folder:
        files = await _attempt_files(server_id, scan, Path(folder), (".out",))
        return status["job_id"], hashlib.sha256(files[".out"].read_bytes()).hexdigest()


def _curve_text(record: dict) -> str:
    """D277b: the scan's converged points relative to its first, its drops and its top."""
    shape = record["shape"]
    first = shape["points"][0]["energy"]
    points = ", ".join(
        f"{p['point']}: {(p['energy'] - first) * saga_prepare.HARTREE:+.1f}"
        for p in shape["points"]
    )
    drops = [s for s in shape["steps"] if s["drop"]]
    text = f"Scan curve, kcal/mol from point 1: {points}."
    for step in drops:
        why = (
            f"named by the agent: {step['named']}"
            if step["named"]
            else f"found by the helper: RMSD at least {saga_prepare.DROP_FACTOR:g} times the "
            "median of the other steps"
        )
        median = step["median_others"]
        text += (
            f" Drop into point {step['to']}: {step['energy_change']:+.1f} kcal/mol, RMSD "
            f"{step['rmsd']:.3f} Å against a median of "
            + ("none" if median is None else f"{median:.3f} Å")
            + f" for the other steps ({why})."
        )
    return text


class SagaImportIn(BaseModel):
    """D271e: the ordinary import choices for a Saga node output; the node is the request's."""

    model_config = ConfigDict(extra="forbid", strict=True)
    preview: bool = False
    step: int | None = Field(default=None, ge=1)
    # D271e: into node X, so the TS child continues the parent's geometry there by default.
    create_derived: bool = False
    beside: bool | None = None
    duplicate_action: Literal["attach", "new"] | None = None
    duplicate_node_id: str | None = Field(default=None, max_length=32)
    basis_names: dict[str, str] = Field(default_factory=dict)
    dispersion_names: dict[str, str] = Field(default_factory=dict)


_importing = threading.Lock()  # two calls for one attempt import it once


def _verification(folder: Path | str, attempt: str) -> dict | None:
    """The app's check of what an attempt imported (D272d-e), kept in the attempt's file."""
    found = (saga_records.load(folder, attempt) or {}).get("verification")
    return found if isinstance(found, dict) else None


def _keep_verification(
    folder: Path | str, attempt: str, verdict: dict | None, imported: list[str] | None = None
) -> None:
    def edit(data: dict | None) -> dict | None:
        if data is None:
            return None
        kept = {**data, "verification": json.loads(json.dumps(verdict))}
        if imported is not None:  # which calculations the import made (`_imported`)
            kept["imported_ids"] = list(imported)
        return kept

    saga_records.change(folder, attempt, edit)


def _shown(verdict: dict | None) -> dict | None:
    """A verdict as Claude reads it: without the frequency geometry the app keeps for the
    single point's check."""
    return (
        None if verdict is None else {k: v for k, v in verdict.items() if k != "frequency_geometry"}
    )


def _node_basis(investigation, record: dict) -> dict:
    """A221: what a single point's verdict compares with, the node's geometry and the
    investigation's geometry tolerance; nothing for any other job."""
    if record.get("kind") != "sp":
        return {}
    with investigation.sessions.begin() as db:
        node = db.get(Node, record["node_id"])
        return {
            "node_geometry": node.geometry if node is not None else None,
            "tolerance": thermo_settings.tolerance(db),
        }


def _verdict_on(investigation, attempt: str, record: dict, data: bytes, bonds) -> dict | None:
    """The app's check of a finished job's output (D272d–f), with the bonds a minimum changed
    (D342) and what is left to do; None for a TS guess. `bonds`: those named to be checked."""
    basis = _node_basis(investigation, record)
    verdict = saga_verify.verify(record, data, bonds, **basis)
    if verdict is not None:
        saga_slip.say_bonds(record["folder"], record, verdict)
        verdict["follow_up"] = _verdict_follow_up(attempt, record, verdict)
    return verdict


def _verdict_follow_up(attempt: str, record: dict, verdict: dict) -> str:
    """What the verdict leaves to do; a minimum whose bonds changed may not be the node, so the
    usual step is only one of the ways on (D342)."""
    usual = _usual_follow_up(attempt, record, verdict)
    if not verdict.get("changed_bonds"):
        return usual
    return saga_slip.follow_up(record["request_id"], _starts_left(record), usual)


def _usual_follow_up(attempt: str, record: dict, verdict: dict) -> str:
    """D272e–f: what the checks alone leave to do."""
    if verdict["kind"] == "single point":  # A221: reported, never retried
        return (
            "Nothing more to prepare for this node."
            if verdict["verified"]
            else "Tell the person in one sentence; do not resubmit it."
        )
    if verdict["verified"]:
        return "Prepare its single point with prepare_saga_node_sp (D272f)."
    if verdict.get("bonds_unknown"):  # D320d: only what was named for it is missing
        return (
            "Check it again with verify_saga_node_result, naming in `bonds` the further bonds "
            "the step forms or breaks ([] when there are none)."
        )
    if verdict["kind"] == "minimum" and verdict.get("displaced_xyz"):
        # D272e: one more minimum, once; a second imaginary in the request is reported
        for other_attempt, data in saga_records.attempts(record["folder"]):
            earlier = data.get("verification") or {}
            if (
                (data.get("prepared") or {}).get("request_id") == record["request_id"]
                and other_attempt != attempt
                and earlier.get("kind") == "minimum"
                and earlier.get("displaced_xyz")
            ):
                return (
                    "This was already the minimum rerun from a displaced geometry, and an "
                    "imaginary frequency remains: report it to the person and stop this node."
                )
        return (
            "Write displaced_xyz (from verify_saga_node_result) as a new XYZ in the pilot's "
            "geometries directory and run one more minimum with prepare_saga_node_parent, "
            "without freeze, naming this attempt as the seed."
        )
    if verdict["kind"] == "TS":
        return _ts_follow_up(record)
    return "Report the reason to the person; do not resubmit it."


def _starts_left(record: dict) -> dict[str, int]:
    """D271c: how many jobs of each kind the node request may still start, counted from the
    investigation's records: every submitted attempt but a retry has used one."""
    used: dict[str, int] = {}
    for _attempt, data in saga_records.attempts(record["folder"]):
        other = data.get("prepared") or {}
        if (
            other.get("request_id") == record["request_id"]
            and not other.get("retry_of")
            and (data.get("watch") or data.get("submission"))
        ):
            kind = other.get("kind", "parent")
            used[kind] = used.get(kind, 0) + 1
    return {k: max(0, n - used.get(k, 0)) for k, n in saga_prepare.START_LIMITS.items()}


def _ts_follow_up(record: dict) -> str:
    """D338: what a request still allows after a TS child that is not a verified TS."""
    left = _starts_left(record)
    report = "report the reason to the person and stop this node."
    if not left["child"]:
        return f"The request has no TS child left: never submit this input again; {report}"
    ways = []
    parent, mode = record.get("parent_attempt"), record.get("mode_index")
    if parent and mode is not None:  # not a child from a chosen structure or a scan's top
        ways.append(
            f"another eligible mode of parent attempt {parent} than mode {mode}, "
            "if inspect_preoptimization_modes shows one (prepare_ts_from_preoptimization)"
        )
    if left["parent"]:
        ways.append(
            "a second constrained parent from a changed guess (prepare_saga_node_parent with "
            "freeze and this request_id), then the TS child from its mode"
        )
    if left["scan"]:
        ways.append(
            "a relaxed scan of the bond that changes (prepare_saga_node_scan with this "
            "request_id), then the TS child from its top (prepare_saga_scan_top)"
        )
    if not ways:
        return f"Never submit this input again; nothing else is left: {report}"
    numbered = "; ".join(f"({n}) {way}" for n, way in enumerate(ways, 1))
    return (
        f"Never submit this input again. Request {record['request_id']} still allows, of its "
        f"starts: {left['child']} TS child, {left['parent']} constrained parent and "
        f"{left['scan']} relaxed scan. In this order: {numbered}. When none gives a verified "
        f"TS, {report}"
    )


def _parent_basis(db, record: dict) -> str | None:
    """A199 (D104, as A76 for IRC jobs): a TS child reads its basis set from the parent's
    checkpoint (ChkBasis), so its output names none; it takes the basis set of the parent's own
    import, as that level stands now."""
    if record.get("kind") != "child" or not record.get("parent_attempt"):
        return None
    found = [db.get(Calculation, c) for c in _imported(db, record["parent_attempt"])]
    # The parent's optimization first: the child continues its geometry and checkpoint
    found.sort(key=lambda c: c is None or c.type != CalculationType.OPTIMIZATION)
    for calculation in found:
        level = calculation and calculation.level_id and db.get(LevelOfTheory, calculation.level_id)
        if level and (level.basis or "").strip():
            return level.basis
    return None


def _scan_start_rows(db, folder: Path, record: dict) -> dict | None:
    """D277b, A203: for a TS child from a scan's top, that scan's own imported calculation on
    the node and the rows of its converged points, read from the scan's file, so the TS
    optimization continues the scan there; None for any other job or when the scan was not
    imported."""
    if record.get("kind") != "child" or not record.get("scan_attempt"):
        return None
    for calculation_id in _imported(db, record["scan_attempt"]):
        calculation = db.get(Calculation, calculation_id)
        if calculation is None or not trajectory.is_held_scan(calculation):
            continue
        try:
            frames = trajectory.read_steps(folder, calculation).frames
        except trajectory.StepsUnavailable:
            return None
        rows = [
            [[e, float(x), float(y), float(z)] for e, x, y, z in f.rows]
            for f in frames
            if f.converged
        ]
        return {"calculation_id": calculation.id, "frames": rows} if rows else None
    return None


def _parent_end_rows(db, record: dict) -> dict | None:
    """D305: for a TS child of a constrained parent, the parent's constrained optimization held
    on the node beside its geometry and its end, which the TS optimization starts from (the
    parent's checkpoint), so it continues it there; None for any other job, or when the parent
    was not imported."""
    if record.get("kind") != "child" or not record.get("parent_attempt"):
        return None
    for calculation_id in _imported(db, record["parent_attempt"]):
        calculation = db.get(Calculation, calculation_id)
        if (
            calculation is not None
            and calculation.node_id == record["node_id"]
            and calculation.type in imports.OPTIMIZATION_TYPES
            and calculation.constraints
            and calculation.geometry
        ):
            return {"calculation_id": calculation.id, "frames": [calculation.geometry]}
    return None


def _imported(db, attempt: str) -> list[str]:
    """D320a: the calculations an import of this attempt made that are still in the database,
    read from the provenance every one of them carries in its notes (`_origin`: the attempt's
    own line, never another attempt's reference to it), so it always matches the copy in use."""
    if not job_pilot.ATTEMPT.fullmatch(attempt):
        return []
    own = re.compile(
        r"Saga (?:node calculation \(D271\)|single point \(D272f\)|relaxed scan \(D277\))\. "
        rf"(?:Parent attempt|TS child attempt|Attempt) {re.escape(attempt)} \(Slurm job"
    )
    rows = db.execute(
        select(Calculation.id, Calculation.notes)
        .where(Calculation.notes.contains(attempt))
        .order_by(Calculation.created_at, Calculation.id)
    ).all()
    found = [row.id for row in rows if own.search(row.notes or "")]
    # The person may edit a calculation's notes: the IDs the attempt file recorded at import
    # count too, when this database has them (a kept copy at a sync conflict may not).
    try:
        folder = Path(str(db.get_bind().url.database)).parent
        data = saga_records.load(folder, attempt) or {}
    except Exception:  # noqa: BLE001 - no folder (a bare test session): the notes decide
        data = {}
    recorded = [
        *(data.get("imported_ids") or []),
        *(((data.get("watch") or {}).get("imported") or {}).get("calculation_ids") or []),
    ]
    for calculation_id in recorded:
        if calculation_id not in found and db.get(Calculation, calculation_id) is not None:
            found.append(calculation_id)
    return found


async def _attempt_files(server_id: str, record: dict, folder: Path, suffixes) -> dict[str, Path]:
    """Copy an attempt's files home through the scoped helper reads. The copies keep the remote
    modification times, which tie the output and checkpoint to the wrapper log of the recorded
    Slurm job."""
    stem = record["input_name"][:-4]
    submission = folder / "submission"
    submission.mkdir()
    names = [stem + suffix for suffix in suffixes]
    try:
        reply = await client.call(
            "download",
            server=server_id,
            paths=[f"{record['directory']}/{name}" for name in names],
            folder=str(submission),
            within=True,
            timeout=600,
        )
    except client.KeeperError as exc:
        raise HTTPException(409, str(exc)) from exc
    if reply.get("failed"):
        failure = reply["failed"][0]
        raise HTTPException(409, f"Could not copy {failure['path']}: {failure['reason']}")
    copied = {Path(item["local"]).name: item for item in reply.get("files", [])}
    if set(copied) != set(names):
        raise HTTPException(409, "The attempt's files were not all copied.")
    for item in copied.values():
        local = Path(item["local"])
        if local.parent != submission or type(item.get("modified")) is not int:
            raise HTTPException(409, "The keeper returned an invalid copy of the attempt files.")
        os.utime(local, (item["modified"], item["modified"]))
    return {suffix: submission / (stem + suffix) for suffix in suffixes}


class NotCopiedYet(HTTPException):
    """The wrapper log calls the job normal, but the copied output does not have its end: a part
    is never imported or judged. The watcher looks again (`saga_watch.copy_changes`)."""

    def __init__(self, name: str):
        super().__init__(
            409,
            f"The output {name} is not copied back completely yet, although the wrapper log says "
            "that it terminated normally; try again later. Nothing was written, and the job is "
            "not to be resubmitted.",
        )


async def _saga_finished_output(
    server_id: str, attempt: str, record: dict, folder: Path
) -> tuple[str, Path]:
    """D271e: copy a finished attempt's wrapper log and output through the scoped helper
    reads. The log must name this Slurm job, report it completed with a normally terminated
    output copied home, and the output must date from the run and have its end."""
    status = await _node_status(server_id, attempt, record)
    job_id = status.get("job_id")
    if (
        status.get("state") != "submitted"
        or not job_id
        or status.get("request") != record["request_id"]
        or status.get("directory") != record["directory"]
    ):
        raise HTTPException(409, "Choose a submitted Saga attempt with a recorded Slurm receipt.")
    stem = record["input_name"][:-4]
    files = await _attempt_files(server_id, record, folder, (".log", ".out"))
    log_path, output = files[".log"], files[".out"]
    try:
        contents, log_meta = checkpoint_ts.read_snapshot(log_path, 1024**2)
        log = contents.decode("utf-8").replace("\r\n", "\n")
        start, _ = preopt_modes.completed_copyback(log, log_path, stem, job_id)
        copied, meta = checkpoint_ts.read_snapshot(output, 64 * 1024**2)
        if not start <= meta.st_mtime <= log_meta.st_mtime:
            raise ValueError("Cannot attribute the copied output's modification time to this job.")
    except (UnicodeError, OSError) as exc:
        raise HTTPException(409, "The wrapper log or output is missing or unreadable.") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not saga_starts.copied_whole(copied.decode("utf-8", errors="replace")):
        raise NotCopiedYet(output.name)
    return job_id, output


async def _retry_link(
    server_id: str, record: dict, output: str, folder: Path
) -> tuple[dict | None, str]:
    """D272c: for a retry that goes on from a stopped job's last point, the proved link to that
    job (`saga_starts.retry_start`), from that job's own output, or its time-limit copy (A220);
    None and the reason when it cannot be proved; None and "" for any other job."""
    if not saga_starts.goes_on(record):
        return None, ""
    data = saga_records.load(record["folder"], record["retry_of"])
    stopped = saga_records.prepared(record["folder"], data or {}, server_id)
    try:
        if stopped is None:
            raise ValueError("the stopped attempt is not in this investigation")
        source = stopped
        if ", read from its time-limit copy " in record["retry_from"]:
            name = record["retry_from"].rsplit(" ", 1)[1]
            if name not in saga_prepare.snapshot_names(stopped):
                raise ValueError("its time-limit copy is not one of the stopped attempt's")
            source = {
                **stopped,
                "input_name": name.removesuffix(".out") + ".inp",
                "directory": stopped["directory"].removesuffix("submission")
                + saga_prepare.SNAPSHOT_DIR,
            }
        folder.mkdir()
        copied = (await _attempt_files(server_id, source, folder, (".out",)))[".out"].read_bytes()
        # What the helper read, for a retry from the child's own checkpoint; any other retry's
        # `output_sha256` is the parent's or the scan's, kept from the stopped attempt's record.
        own = record["retry_from"].endswith("in its own checkpoint")
        if own and hashlib.sha256(copied).hexdigest() != record.get("output_sha256"):
            raise ValueError("the stopped attempt's output changed since the retry was prepared")
        text = copied.decode("utf-8", errors="replace")
        return saga_starts.retry_start(record, output, stopped, text), ""
    except (HTTPException, ValueError, LookupError) as exc:
        reason = getattr(exc, "detail", None) or str(exc)
        return None, (
            f"This is the retry of attempt {record['retry_of']}, but that it goes on from there "
            f"could not be shown: {reason}. Report it to the person; do not resubmit it."
        )


def _provenance(attempt: str, job_id: str, record: dict) -> str:
    """D271e: what the imported calculations record about where they came from; an approved
    exception says so first (D303f), then a retry (D272c)."""
    return _exception_text(record) + _retry_text(record) + _origin(attempt, job_id, record)


def _origin(attempt: str, job_id: str, record: dict) -> str:
    if record.get("kind") == "sp":
        stable = any(
            "STABLE" in {gaussian.keyword_of(w)[0] for w in gaussian.split_route_words(route)}
            for route in _routes(record["input"])
        )
        first = _routes(record["input"])[:1]
        read = bool(record.get("checkpoint_name")) and any(
            gaussian.keyword_of(w) == ("GUESS", ["READ"])
            for route in first
            for w in gaussian.split_route_words(route)
        )
        scf = (
            "Its job description has a stability step."
            if stable
            else "Its first step reads the verified wavefunction from the staged checkpoint "
            "(D274), as a guess at its own basis set; the job description has no stability step."
            if read
            else "Its SCF started afresh: no step reads the verified wavefunction and the job "
            "description has no stability step, so check that the solution is the same state."
        )
        return (
            f"Saga single point (D272f). Attempt {attempt} (Slurm job {job_id}) on the verified "
            f"{_source_text(record)}, geometry from its checkpoint. Node request "
            f"{record['request_id']}. Job description {record['job_file']} SHA-256 "
            f"{record['job_sha256']}. {scf}"
        )
    if record.get("kind") == "scan":
        return (
            f"Saga relaxed scan (D277). Attempt {attempt} (Slurm job {job_id}). "
            f"{_scan_text(record)} Node request {record['request_id']}. "
            f"{_seed_text(record['seed'])}. Job description {record['job_file']} SHA-256 "
            f"{record['job_sha256']}, without its frequency step. A relaxed scan is a TS guess: "
            "not checked as a TS or minimum."
        )
    if record.get("kind") == "child" and record.get("scan_attempt"):
        what = (
            f"TS child attempt {attempt} (Slurm job {job_id}) from the top of scan attempt "
            f"{record['scan_attempt']} (Slurm job {record['scan_job_id']}), point "
            f"{record['top']['point']}, all steps of the TS job description (D277b). "
            + _curve_text(record).rstrip(".")
        )
        seed = _seed_text(record["seed"], "Scan seed")
    elif record.get("kind") == "child" and record.get("structure"):  # D303b
        found = record["structure"]
        what = (
            f"TS child attempt {attempt} (Slurm job {job_id}) from a structure Claude chose, "
            f"{found['xyz']} (SHA-256 {found['sha256']}; from: {found['source']}), named bonds "
            f"{_freeze_text(record['freeze'])}, all steps of the TS job description (D303b)"
        )
        seed = _seed_text(record["seed"])
    elif record.get("kind") == "child":
        mode = record["mode_evidence"]
        what = (
            f"TS child attempt {attempt} (Slurm job {job_id}) of parent attempt "
            f"{record['parent_attempt']} (Slurm job {record['parent_job_id']}), mode "
            f"{record['mode_index']} {_frequency_text(mode)}"
            + (f" {_mode_brief(mode)}" if mode else "")
        )
        seed = _seed_text(record["seed"], "Parent seed")
    else:
        what = f"Parent attempt {attempt} (Slurm job {job_id})"
        if freeze := saga_prepare.frozen_coordinates(record):
            what += f", frozen {_freeze_text(freeze)}"
        seed = _seed_text(record["seed"])
    # D272d–e: a TS child or minimum gets the app's check as the next note; a guess gets none
    guess = (
        " A constrained parent is a TS guess: not checked as a TS or minimum."
        if record.get("kind", "parent") == "parent" and saga_prepare.frozen_coordinates(record)
        else ""
    )
    return (
        f"Saga node calculation (D271). {what}. Node request {record['request_id']}. {seed}. "
        f"Job description {record['job_file']} SHA-256 {record['job_sha256']}.{guess}"
    )


def _routes(text: str) -> list[str]:
    """The route of each linked step of an input."""
    routes = []
    for step in checkpoint_ts.LINK.split(text.replace("\r\n", "\n")):
        header = re.split(r"\n(?:[ \t]*\n)+", step.strip(), maxsplit=1)[0].splitlines()
        at = next((i for i, line in enumerate(header) if line.lstrip().startswith("#")), None)
        if at is not None:
            routes.append(" ".join(header[at:]))
    return routes


@router.post("/{server_id}/attempts/{attempt}/import")
async def import_saga_node_result(
    server_id: str, attempt: str, request: Request, body: SagaImportIn | None = None
):
    """D271e: import a finished Saga node parent or TS child into the request's node as an
    ordinary calculation, with its provenance in the calculations' notes. `preview` answers
    with the ordinary import plan and writes nothing."""
    from chembook3d.api.live import AGENT, CLIENT_HEADER

    _check(request, page_only=False)
    return await import_node_result(
        _investigation(request),
        server_id,
        attempt,
        body or SagaImportIn(),
        told=request.headers.get(CLIENT_HEADER) == AGENT,
    )


_MUST_BE_WRITTEN = ("optimization", "ts_optimization", "frequency")


def _geometry_reason(found: dict) -> str:
    return next(
        (w["message"] for w in found.get("warnings", []) if w.get("code") == "W-GEOM"),
        "its geometry is not the node's",
    )


def _whole_file(found: dict) -> tuple[list[str], list[dict]]:
    """D304: a Saga node import never writes part of a file. Returns the optimization, TS
    optimization or frequency steps that would not be written (they refuse the import) and the
    other steps left out (index, type, reason)."""
    refused, left_out = [], []
    if found.get("kind", "steps") != "steps":
        return refused, left_out
    for step in found.get("steps", []):
        if step["assignment"] != "preview":
            continue
        kind = str(step["type"])
        if step.get("already"):
            left_out.append(
                {"index": step["index"], "type": kind, "reason": "it is on the node already"}
            )
        elif step.get("prepares") is not None:
            left_out.append(
                {
                    "index": step["index"],
                    "type": kind,
                    "reason": f"it only prepares the optimization in step {step['prepares']} "
                    "(SCF guess, single point or stability check at its start geometry, D307)",
                }
            )
        elif kind in _MUST_BE_WRITTEN:
            refused.append(f"step {step['index']} ({kind})")
        else:
            left_out.append(
                {"index": step["index"], "type": kind, "reason": _geometry_reason(found)}
            )
    return refused, left_out


def _refusal(refused: list[str], found: dict, why: str = "") -> dict:
    """`why`: what kept a retry, a second parent or a second TS child from being taken onto the
    node; without it, what the plan says of that (D336)."""
    why = why or next(
        (w["message"] for w in found.get("warnings", []) if w.get("code") == "NOT-REPLACED"), ""
    )
    message = (
        f"The import is refused: {', '.join(refused)} would not be written "
        f"({_geometry_reason(found)}) and a Saga node import never writes part of a file "
        "(D304). Nothing was written."
    ) + (f" {why}" if why else "")
    return {"blockers": [message], "message": message}


def _node_options(
    db,
    folder: Path,
    attempt: str,
    record: dict,
    job_id: str,
    verdict: dict | None,
    options: imports.ImportOptions,
) -> tuple[imports.ImportOptions, str, str]:
    """The import options only a Saga node import sets, from the attempt's record and the check
    of its output: what the job continues, holds or replaces on its node. With the note about its
    basis set, and why an earlier parent's or TS child's geometry is not replaced (D336, D345)."""
    continued = _scan_start_rows(db, folder, record) or _parent_end_rows(db, record)  # D305
    if continued is not None:
        options = replace(options, continues_scan=continued)
    if record.get("kind") == "scan":  # D277, A203: kept on the node
        options = replace(options, scan_beside=True)
    if record.get("kind", "parent") == "parent" and saga_prepare.frozen_coordinates(record):
        # D305: a constrained parent is kept on the node too
        options = replace(options, constrained_beside=True)
    note, why = "", ""
    if not options.create_derived:
        earlier, why = saga_starts.earlier_job(db, folder, attempt, record, job_id, verdict)
        options = replace(options, replaces_earlier=earlier)
    if basis := _parent_basis(db, record):
        options = replace(options, missing_basis=basis)
        note = (
            "A step that reads its basis set from the parent's checkpoint "
            f"(ChkBasis) is taken as {basis}, the parent's basis set (A199)."
        )
    return options, note, why


def _say_replaced(verdict: dict | None, record: dict, replaced: str | None) -> None:
    """D336: the verdict names the earlier job of the same kind whose geometry on the node this
    one took."""
    if verdict is not None and replaced:
        verdict["replaced"] = replaced
        verdict["reason"] += (
            "; its end replaced the node's earlier geometry, the end of "
            f"{saga_starts.JOB[record.get('kind', 'parent')]} attempt {replaced}, "
            "whose calculations are kept beside it (D336)"
        )


async def import_node_result(
    investigation, server_id: str, attempt: str, body: SagaImportIn, *, told: bool = False
):
    """The import of `import_saga_node_result`, also made by the app's Saga watcher (D272g)
    when it sees an attempt completed. Either way the followed job is then ended and imported
    (`saga_watch.mark_imported`); `told`: Claude asked for it, so this answer is its report."""
    from chembook3d import saga_watch

    info = investigation.info()
    record, _ = _record(
        server_id,
        attempt,
        investigation.folder,
        info.uuid if info else None,
        require_identity=True,
    )
    if record.get("pilot") != _SAGA_NODE:
        raise HTTPException(409, "Only a Saga node parent or TS child imports here (D271e).")
    with investigation.sessions.begin() as db:
        if _imported(db, attempt):
            raise HTTPException(409, "This attempt's output is imported already.")
        if db.get(Node, record["node_id"]) is None:
            raise HTTPException(409, "The node of this request is gone.")
    server = _saved(server_id)
    with tempfile.TemporaryDirectory(prefix="chembook3d-saga-node-") as folder:
        job_id, output = await _saga_finished_output(server_id, attempt, record, Path(folder))
        provenance = _provenance(attempt, job_id, record)
        # D272d–e: checked on the bytes imported, and recorded with their digest
        data = output.read_bytes()
        text = data.decode("utf-8", errors="replace")
        retried, unproved = await _retry_link(server_id, record, text, Path(folder) / "retried")
        verdict = _verdict_on(investigation, attempt, record, data, record.get("bonds"))
        options = routes._options(
            routes.ImportOptionsIn(
                target_node_id=record["node_id"],
                **body.model_dump(exclude={"preview"}),
            )
        )

        def stage_and_import():
            staging = imports.Staging()
            try:
                staged = staging.add(
                    output.read_bytes(),
                    output.name,
                    servers.origin_path(server, f"{record['directory']}/{output.name}"),
                    beside=output.parent,
                    device=server.name,
                )
                linked = replace(options, retried=retried)
                if body.preview:
                    with investigation.sessions.begin() as db:
                        used, _, why = _node_options(
                            db, investigation.folder, attempt, record, job_id, verdict, linked
                        )
                        found = irc_ends.plan(db, investigation.folder, staged, used)
                    found.pop("token", None)  # this route stages again; commit_import is not used
                    refused, found["steps_left_out"] = _whole_file(found)
                    if refused:  # D304: the preview shows the refusal the commit would give
                        found["blockers"] = [
                            *found["blockers"],
                            _refusal(refused, found, f"{why} {unproved}".strip())["message"],
                        ]
                    return found
                with _importing:
                    with investigation.sessions.begin() as db:
                        if _imported(db, attempt):
                            raise HTTPException(409, "This attempt's output is imported already.")
                        # read in the transaction that writes: what rests on the node counts now
                        used, basis_note, why = _node_options(
                            db, investigation.folder, attempt, record, job_id, verdict, linked
                        )
                        routed, _ = irc_ends.routed(db, investigation.folder, staged, used)
                        found = imports.plan(db, staged, routed).as_dict()
                        refused, left_out = _whole_file(found)
                        if refused:  # D304
                            raise HTTPException(
                                422, _refusal(refused, found, f"{why} {unproved}".strip())
                            )
                        committed = imports.commit(db, investigation.folder, staged, routed)
                        replaced = found["replaces_earlier"]
                        if replaced:  # D336
                            _say_replaced(verdict, record, replaced["attempt"])
                            entry = {**replaced, "by": attempt}
                            history.record(
                                db, "node", committed.node_id, "saga_geometry_replaced", new=entry
                            )
                        checked = saga_verify.note(verdict) if verdict else ""
                        for calculation_id in committed.calculation_ids:
                            calculation = db.get(Calculation, calculation_id)
                            calculation.notes = "\n\n".join(
                                n for n in (calculation.notes, provenance, basis_note, checked) if n
                            )
                        db.flush()
                        _keep_verification(
                            record["folder"], attempt, verdict, list(committed.calculation_ids)
                        )
                    result = {
                        "attempt": attempt,
                        "job_id": job_id,
                        "node_id": committed.node_id,
                        "derived_node_id": committed.derived_node_id,
                        "calculation_ids": list(committed.calculation_ids),
                        "provenance": provenance,
                        "verification": _shown(verdict),
                        "steps_left_out": left_out,
                        "warnings": found["warnings"],
                    }
                    # once the import is committed, before another call may find it made
                    saga_watch.mark_imported(record["folder"], attempt, result, told=told)
                return result
            except imports.ImportBlocked as exc:
                raise HTTPException(422, {"blockers": exc.blockers, "message": str(exc)}) from exc
            except imports.ImportFailed as exc:
                raise HTTPException(422, str(exc)) from exc
            finally:
                staging.clear()

        return await asyncio.to_thread(stage_and_import)


# ---------- D272d–f: verification and the single point ----------


class VerifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    # Further bonds of the step; the frozen one, and those named at the TS child, stay checked.
    bonds: list[BondIn] = Field(default_factory=list, max_length=8)


def _refuse_unknown_atoms(bonds: list[BondIn], verdict: dict) -> None:
    """A bond named in this request with an atom the molecule lacks is a slip in the request:
    refuse it, rather than record the TS as not verified."""
    named = {atom for bond in bonds for atom in bond.atoms}
    if named.intersection(verdict.get("unknown_atoms", [])):
        raise HTTPException(422, f"Nothing was recorded: {verdict['reason']}.")


@router.post("/{server_id}/attempts/{attempt}/verify")
async def verify_saga_node_result(
    server_id: str, attempt: str, request: Request, body: VerifyIn | None = None
):
    """D272d–e: check a finished Saga node TS child or unconstrained minimum again, from the
    output copied home now, with any further bonds of the step; the verdict replaces the one
    recorded at its import, with the output's digest."""
    _check(request, page_only=False)
    body = body or VerifyIn()
    investigation = _investigation(request)
    info = investigation.info()
    record, _ = _record(
        server_id, attempt, investigation.folder, info.uuid if info else None, require_identity=True
    )
    if record.get("pilot") != _SAGA_NODE:
        raise HTTPException(409, "Only a Saga node TS child or minimum is verified here (D272).")
    with tempfile.TemporaryDirectory(prefix="chembook3d-saga-node-") as folder:
        job_id, output = await _saga_finished_output(server_id, attempt, record, Path(folder))
        data = output.read_bytes()
    bonds = [*(record.get("bonds") or []), *(b.model_dump() for b in body.bonds)]
    if "bonds" in body.model_fields_set:  # D320d: named here, an empty list too, so known now
        record = {**record, "bonds": bonds}
    verdict = _verdict_on(investigation, attempt, record, data, bonds)
    if verdict is None:
        raise HTTPException(
            409,
            "A constrained parent is a TS guess: it is not verified (D272d–e).",
        )
    _refuse_unknown_atoms(body.bonds, verdict)
    with investigation.sessions.begin() as db:
        if _imported(db, attempt):
            kept = _verification(record["folder"], attempt) or {}
            _say_replaced(verdict, record, kept.get("replaced"))
    line = saga_verify.note(verdict)

    def record_it() -> bool:
        with investigation.sessions.begin() as db:
            ids = _imported(db, attempt)
            for calculation_id in ids:
                calculation = db.get(Calculation, calculation_id)
                calculation.notes = "\n\n".join(n for n in (calculation.notes, line) if n)
        if ids:
            _keep_verification(record["folder"], attempt, verdict)
        return bool(ids)

    recorded = await asyncio.to_thread(record_it)
    return {"attempt": attempt, "job_id": job_id, "recorded": recorded, **_shown(verdict)}


@router.post("/{server_id}/attempts/{attempt}/prepare-sp")
async def prepare_saga_node_sp(server_id: str, attempt: str, request: Request):
    """D272f: the single point of a verified TS child or minimum of a Saga node, from the
    enrolled single-point job description on the geometry of the job's own checkpoint. The app
    checks the verdict, that the output is the one verified and that the checkpoint holds its
    frequency geometry in the node's state; the helper checks the digests and the input."""
    _check(request, page_only=False)
    await _no_arguments(request, "Only the server ID and the verified attempt are accepted.")
    investigation = _investigation(request)
    info = investigation.info()
    source, _ = _record(
        server_id, attempt, investigation.folder, info.uuid if info else None, require_identity=True
    )
    if source.get("pilot") != _SAGA_NODE or source.get("kind", "parent") == "sp":
        raise HTTPException(409, "Choose a Saga node TS child or minimum (D272f).")
    verdict = _verification(source["folder"], attempt)
    if not verdict or not verdict.get("verified") or not verdict.get("frequency_geometry"):
        raise HTTPException(
            409,
            "Import this attempt first; its single point follows a verified TS or minimum "
            "(D272f). Check it with verify_saga_node_result.",
        )
    with investigation.sessions.begin() as db:
        now = saga_starts.replaced_by(db, investigation.folder, attempt, source)
    if now is not None:
        raise HTTPException(
            409,
            f"The node's geometry is the end of attempt {now}, which replaced this attempt's "
            "(D336): its single point is prepared from that attempt, not from this one.",
        )
    status = await _node_status(server_id, attempt, source)
    job_id = status.get("job_id")
    if status.get("state") != "submitted" or not job_id:
        raise HTTPException(409, "Choose a submitted attempt with a recorded Slurm receipt.")
    stem = source["input_name"][:-4]
    charge_spin = [str(source["charge"]), str(source["multiplicity"])]
    with tempfile.TemporaryDirectory(prefix="chembook3d-saga-sp-") as folder:
        files = await _attempt_files(server_id, source, Path(folder), (".log", ".out", ".fchk.gz"))
        try:
            contents, log_meta = checkpoint_ts.read_snapshot(files[".log"], 1024**2)
            log = contents.decode("utf-8").replace("\r\n", "\n")
            start, copied = preopt_modes.completed_copyback(log, files[".log"], stem, job_id)
            output, out_meta = checkpoint_ts.read_snapshot(files[".out"], 64 * 1024**2)
            checkpoint, chk_meta = checkpoint_ts.read_snapshot(
                files[".fchk.gz"], checkpoint_ts.CHECKPOINT_LIMIT
            )
            if hashlib.sha256(output).hexdigest() != verdict["output_sha256"]:
                raise ValueError("The output changed since it was verified. Verify it again.")
            if not copied:
                raise ValueError("The wrapper did not confirm the checkpoint's copy-back.")
            if not all(start <= m.st_mtime <= log_meta.st_mtime for m in (out_meta, chk_meta)):
                raise ValueError("Cannot attribute the copied files' times to this job.")
            checkpoint_ts.validate_checkpoint(
                checkpoint, verdict["frequency_geometry"], charge_spin
            )
        except (UnicodeError, OSError) as exc:
            raise HTTPException(409, "The job's log, output or checkpoint is unreadable.") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    new = secrets.token_hex(16)
    wire = {
        "request": source["request_id"],
        "attempt": new,
        "source_attempt": attempt,
        "charge": source["charge"],
        "multiplicity": source["multiplicity"],
        "output_sha256": verdict["output_sha256"],
        "checkpoint_sha256": hashlib.sha256(checkpoint).hexdigest(),
    }
    reply = await _prepare_call(server_id, source, wire)
    try:
        result = dict(reply["result"])
        key_id = result.pop("key_id")
        contents = result["input"]
        if (
            result.keys()
            != saga_access.NODE_SP_FIELDS | {"submission_enabled", *saga_access.RESOURCES}
            or result["submission_enabled"] is not True
            or not saga_access.resources_within(result)  # D278
            or reply.get("target") != source["target"]
            or key_id != source["key_id"]
            or any(result[k] != v for k, v in wire.items())
            or result["source_job_id"] != job_id
            or result["input_name"] != stem[:77] + "-sp.inp"
            or result["directory"]
            != source["directory"].removesuffix(f"node-{attempt}/submission") + f"node-{new}"
            or hashlib.sha256(contents.encode()).hexdigest() != result["revision"]
            or set(saga_access.electrons_in_steps(contents))
            != {(source["charge"], source["multiplicity"])}
        ):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, "The keeper returned an invalid Saga single point.") from exc
    record = {
        **{k: source[k] for k in _NODE_KEPT},
        "pilot": _SAGA_NODE,
        "kind": "sp",
        "directory": result["directory"] + "/submission",
        "source_attempt": attempt,
        "source_job_id": job_id,
        "source_kind": verdict["kind"],
        "verdict": verdict["reason"],
        "freeze": None,
        **{
            k: result[k]
            for k in (
                "input_name",
                "revision",
                "input",
                "geometry",
                "job_file",
                "job_sha256",
                "generator_sha256",  # D279b: the input builder, shown in the review
                "builder",
                "output_sha256",
                "checkpoint_name",
                "checkpoint_sha256",
                *saga_access.RESOURCES,
            )
        },
    }
    _store_record(new, record)
    return {**result, "node_id": source["node_id"]}


# ---------- D272c: what ended a Saga node job, and its one retry ----------

_RETRY_CLASSES = {"wall_time": "a wall-time stop", "unconverged": "an unconverged optimization",
                  "wall_time_no_output": "a wall-time stop"}  # fmt: skip


async def _node_failure(server_id: str, attempt: str, record: dict) -> dict:
    """The helper's class of an ended node job, read from its wrapper log and output on Saga."""
    request = {"operation": "node_failure", "attempt": attempt, "revision": record["revision"]}
    result = await _node_answer(server_id, attempt, record, request)
    # A220: `copy`, the time-limit copy of a wall-time stop, and `top`, a scan's top in it
    kept = ("class", "evidence", "retry", "job_id", "copy", "top")
    return {k: result[k] for k in kept if k in result}


def _failure_follow_up(failure: dict, kind: str | None = None) -> str:
    if failure["class"] == "salvaged":  # D303e: never retried, but the node goes on
        return salvage_follow_up(None, kind)
    if failure.get("top"):  # A220: timed out past its top
        return (
            f"It timed out past its top (point {failure['top']['point']}): prepare the TS child "
            "with prepare_saga_scan_top, snapshot 'latest' (its time-limit copy); no retry."
        )
    if failure["retry"]:
        return (
            "Retry it once with retry_saga_node_job (D272c): the helper resubmits the same job "
            "description from the optimization's last point; the retry needs Submit job."
        )
    if failure["class"] in ("running", "completed"):
        return "Nothing to retry."
    if failure["class"] == "node_failure":  # D337
        return (
            "The computer it ran on failed; nobody cancelled it. Whether it may be run again is "
            "the person's call: report it and stop this node; do not resubmit it (D272c)."
        )
    return "Report it to the person and stop this node; do not resubmit it (D272c)."


# ---------- D303c: a running node job's output, read through the helper ----------

PROGRESS_CHUNK = saga_prepare.FILE_LIMIT  # bytes per helper read (A216)
PROGRESS_TOTAL = 64 * 1024**2  # bytes read at most for one answer
STEP_LINE = re.compile(
    r"^ Step number\s+(\d+) out of a maximum of\s+(\d+)"
    r"(?: on scan point\s+(\d+) out of\s+(\d+))?",
    re.M,
)
SCF_LINE = re.compile(r"^ SCF Done:\s+E\(\S+\)\s+=\s+(\S+)", re.M)


async def node_progress(
    server_id: str, attempt: str, record: dict, offset: int, length: int
) -> dict:
    """One helper read of a running node job's `.out` (D303c): at most 1 MiB."""
    wire = {"operation": "node_progress", "attempt": attempt, "offset": offset,
            "length": length}  # fmt: skip
    result = await _node_answer(server_id, attempt, record, wire)
    if result.get("name") != record["input_name"][:-4] + ".out":
        raise HTTPException(409, "The helper read another file than the job's output.")
    return {**result, "data": base64.b64decode(result["data"])}


def tail_progress(data: bytes) -> str:
    """A short line on a running Gaussian output from its last bytes (D303c, A216): where the
    optimization is, the last SCF energy and how many points converged in what was read."""
    text = data.decode("utf-8", errors="replace")
    parts = []
    steps = list(STEP_LINE.finditer(text))
    if steps:
        step, most, point, points = steps[-1].groups()
        if point:
            parts.append(f"scan point {point} of {points}, optimization step {step} of {most}")
        else:
            parts.append(f"optimization step {step} of {most}")
    energies = SCF_LINE.findall(text)
    if energies:
        try:
            parts.append(f"last SCF energy {float(energies[-1].replace('D', 'E')):.6f} Eh")
        except ValueError:
            pass
    converged = text.count("\n Optimization completed")  # also "... negligible forces."
    if converged:
        parts.append(f"{converged} optimization(s) converged in the last {len(data) // 1024} KiB")
    if "\n Normal termination of Gaussian" in text:
        parts.append("a step terminated normally")
    if "\n Error termination" in text:
        parts.append("an error termination")
    return "; ".join(parts) or "no optimization step or SCF energy printed yet"


def output_progress(text: str) -> str:
    """D303c: a running Gaussian output read with the app's own parser: each step's job,
    and for an optimization or scan its converged points, steps and energies so far."""
    try:
        parsed = gaussian.parse(text)
    except (ValueError, IndexError, KeyError):
        return f"Not readable as a Gaussian output yet. {tail_progress(text.encode())}."
    lines = []
    for step in parsed.steps:
        route = step.route.text if step.route else "(no route read)"
        what = f"Step {step.index}: {route}"
        done = "terminated normally" if step.termination == "normal" else "not ended"
        if step.scan:
            points = {}
            for index in step.converged_geometries:
                point = step.geometry_points[index] if index < len(step.geometry_points) else None
                energy = (
                    step.geometry_energies[index] if index < len(step.geometry_energies) else None
                )
                if point is not None and energy is not None:
                    points[point] = energy
            listed = ", ".join(f"point {p} {e:.6f} Eh" for p, e in sorted(points.items()))
            what += f"; {step.scan} scan, {len(points)} converged point(s) so far" + (
                f": {listed}" if listed else ""
            )
        elif step.optimization_converged is not None:
            what += f"; optimization, {len(step.geometries)} structure(s), " + (
                "converged" if step.optimization_converged else "not converged yet"
            )
        energies = [e for e in step.geometry_energies if e is not None]
        last = energies[-1] if energies else step.scf_energy
        if last is not None:
            what += f"; last SCF energy {last:.6f} Eh"
        lines.append(f"{what}; {done}.")
    return "\n".join(lines) or "No Gaussian job step printed yet."


@router.get("/{server_id}/attempts/{attempt}/progress")
async def read_saga_node_progress(server_id: str, attempt: str, request: Request):
    """D303c: the output of one of Claude's own running Saga node jobs so far, which the
    helper reads under the scratch root the operator enrolled (enroll-scratch), in 1 MiB
    reads up to 64 MiB, parsed as a Gaussian output. Reads only."""
    _check(request, page_only=False)
    investigation = _investigation(request)
    info = investigation.info()
    record, _ = _record(
        server_id, attempt, investigation.folder, info.uuid if info else None, require_identity=True
    )
    if record.get("pilot") != _SAGA_NODE:
        raise HTTPException(409, "Only a Saga node job's running output is read here (D303c).")
    first = await node_progress(server_id, attempt, record, 0, PROGRESS_CHUNK)
    data, size = first["data"], first["size"]
    while len(data) < min(size, PROGRESS_TOTAL):
        found = await node_progress(server_id, attempt, record, len(data), PROGRESS_CHUNK)
        if found["job_id"] != first["job_id"] or not found["data"]:
            break
        data += found["data"][: PROGRESS_TOTAL - len(data)]
        size = found["size"]
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    note = f" Only its first {len(data) // 1024**2} MiB were read." if size > len(data) else ""
    return {
        "attempt": attempt,
        "job_id": first["job_id"],
        "slurm_state": first["slurm_state"],
        "name": first["name"],
        "size": size,
        "read": len(data),
        "progress": (
            f"{first['name']} of Slurm job {first['job_id']} ({first['slurm_state']}), "
            f"{size} bytes.{note}\n" + output_progress(text)
        ),
    }


@router.get("/{server_id}/attempts/{attempt}/failure")
async def saga_node_failure(server_id: str, attempt: str, request: Request):
    """D272c: what ended a Saga node job, by the helper's markers on Saga, and whether its one
    retry is allowed. Status reads only, but for the time-limit copy of a wall-time stop with
    no output copied back, which the helper takes once (A220)."""
    _check(request, page_only=False)
    investigation = _investigation(request)
    info = investigation.info()
    record, _ = _record(
        server_id, attempt, investigation.folder, info.uuid if info else None, require_identity=True
    )
    if record.get("pilot") != _SAGA_NODE:
        raise HTTPException(409, "Only a Saga node attempt is classified here (D272c).")
    failure = await _node_failure(server_id, attempt, record)
    return {
        "attempt": attempt,
        **failure,
        "follow_up": _failure_follow_up(failure, record.get("kind")),
    }


@router.post("/{server_id}/attempts/{attempt}/retry")
async def retry_saga_node_job(server_id: str, attempt: str, request: Request):
    """D272c: prepare the one retry of a Saga node job that stopped at its wall time or whose
    optimization did not converge. The helper classifies the job itself, reads the last point
    from its own copied-back output and refuses anything else; the retry is reviewed with
    Submit job."""
    _check(request, page_only=False)
    await _no_arguments(request, "Only the server ID and the attempt to retry are accepted.")
    investigation = _investigation(request)
    info = investigation.info()
    source, _ = _record(
        server_id, attempt, investigation.folder, info.uuid if info else None, require_identity=True
    )
    if source.get("pilot") != _SAGA_NODE:
        raise HTTPException(409, "Only a Saga node attempt is retried here (D272c).")
    if source.get("retry_of"):
        raise HTTPException(409, "This attempt is the retry already; it is not retried again.")
    new = secrets.token_hex(16)
    wire = {"request": source["request_id"], "attempt": new, "retry_of": attempt}
    reply = await _prepare_call(server_id, source, wire)
    kind = source.get("kind", "parent")
    try:
        result = dict(reply["result"])
        key_id = result.pop("key_id")
        contents = result["input"]
        if (
            result["submission_enabled"] is not True
            or reply.get("target") != source["target"]
            or key_id != source["key_id"]
            or any(result[k] != v for k, v in wire.items())
            or result["kind"] != kind
            or result["retry_class"] not in _RETRY_CLASSES
            or result["job_sha256"] != source["job_sha256"]
            or (result["charge"], result["multiplicity"])
            != (source["charge"], source["multiplicity"])
            # D302b: the same frozen coordinates (one pair for a record from before, A215)
            or (
                ("freeze" in source or "freeze_distance" in source)
                and result["freeze"] != saga_prepare.frozen_coordinates(source)
            )
            or (
                kind == "scan"
                and (
                    result["scan"] != {**source["scan"], "steps": result["scan"]["steps"]}
                    or not 1 <= result["scan"]["steps"] <= source["scan"]["steps"]
                    or result["hold"] != source["hold"]
                )
            )
            or result["input_name"] != source["input_name"]
            or result["directory"]
            != source["directory"].removesuffix(f"node-{attempt}/submission") + f"node-{new}"
            or hashlib.sha256(contents.encode()).hexdigest() != result["revision"]
            # a parent, a scan, a TS child from a scan's top (D277b-c) and one from a chosen
            # structure (D303b) restart from coordinates
            or (
                kind not in ("parent", "scan")
                and not source.get("scan_attempt")
                and not source.get("structure")
                and contents != source["input"]
            )
            or set(saga_access.electrons_in_steps(contents))
            != {(source["charge"], source["multiplicity"])}
        ):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, "The keeper returned an invalid Saga retry.") from exc
    record = {
        **{
            k: v
            for k, v in source.items()
            if k not in ("revision", "input", "directory", "freeze_distance")
        },
        "freeze": result["freeze"],  # D302, A215: a retry of an older record stores `freeze`
        "directory": result["directory"] + "/submission",
        "input": contents,
        "revision": result["revision"],
        **{k: result[k] for k in saga_access.RETRY_FIELDS},
        **{
            k: result[k]
            for k in (
                "xyz_sha256",
                "output_sha256",
                "checkpoint_sha256",
                "generator_sha256",
                "builder",
                "scan",
                "coordinate",
                "constraints",
            )  # fmt: skip
            if k in result
        },
    }
    _store_record(new, record)
    return {**result, "node_id": source["node_id"]}


def _retry_text(record: dict) -> str:
    """D272c: what the review and the notes of a retry say first."""
    if not record.get("retry_of"):
        return ""
    return (
        f"Retry (D272c) of attempt {record['retry_of']} (Slurm job {record['retry_job_id']}), "
        f"which ended with {_RETRY_CLASSES.get(record['retry_class'], record['retry_class'])} "
        f"({record['retry_evidence']}); from {record['retry_from']}, with the same job "
        "description. Not counted toward the request's limits, and not retried again. "
    )


# ---------- D272a-b: the standing budget, unattended submissions and their Stop ----------


async def saga_budget(server_id: str, target: list) -> dict | None:
    """The standing budget as the helper keeps it on Saga, or None when the operator set none.
    The app keeps the last answer for the panel."""
    from chembook3d import saga_watch

    try:
        response = await client.call(
            "saga_node_budget", server=server_id, target=target, timeout=115
        )
    except client.KeeperError as exc:
        raise HTTPException(409, str(exc)) from exc
    result = response.get("result")
    if not isinstance(result, dict) or "budget" not in result:
        raise HTTPException(409, "The helper did not return the budget.")
    resources = result.get("resources")  # D278; a helper from before it sends none
    paused = result.get("paused")  # D312e; a helper from before it sends none
    saga_watch.keep_budget(server_id, result["budget"], resources, paused)
    _last_resources[server_id] = resources
    _last_paused[server_id] = paused
    return result["budget"]


# D278: the job settings in force per kind, as the last budget read found them, by server
_last_resources: dict[str, dict | None] = {}
# D312e: whether Saga jobs were paused at the last budget read, Pause or Resume, by server
_last_paused: dict[str, bool | None] = {}


def _nodes(values: dict) -> str:
    return "1 node" if values["nodes"] == 1 else f"{values['nodes']} nodes"


def resources_text(resources: dict | None) -> str:
    """D278: what each kind of node job asks for now, as the operator set it on Saga."""
    if not resources:
        return "Node jobs ask for 1 node, 40 cores and 24 h (the helper reports no settings)."

    def one(values: dict) -> str:
        return f"{_nodes(values)}, {values['cores']} cores per node and {values['hours']} h"

    kinds = {"parent": "parents", "child": "TS children", "sp": "single points",
             "scan": "relaxed scans"}  # fmt: skip
    if len({json.dumps(v, sort_keys=True) for v in resources.values()}) == 1:
        return f"Node jobs ask for {one(next(iter(resources.values())))}."
    return (
        "Node jobs ask for: "
        + "; ".join(f"{kinds.get(kind, kind)} {one(values)}" for kind, values in resources.items())
        + "."
    )


_SETTINGS_HOW = (
    " Only the operator changes them, on Saga: python3 ~/.local/lib/chembook3d/saga_prepare.py "
    "set-resources [KIND] NODES CORES HOURS; a change applies to new preparations only."
)


def _budget_text(budget: dict | None, resources: dict | None = None) -> str:
    settings = resources_text(resources) + _SETTINGS_HOW
    if budget is None:
        return (
            "No standing budget is set on Saga, so every node submission asks for the person's "
            "Confirm. The operator sets one on Saga with: python3 "
            "~/.local/lib/chembook3d/saga_prepare.py set-budget 4 4000. " + settings
        )
    return (
        f"{budget['left']} of {budget['core_hours']} core-hours left since {budget['renewed']} "
        f"({budget['spent']} used or held by jobs in flight; a node job holds nodes x cores x "
        f"hours of its own preparation while it runs, at most {budget['allocation']} with the "
        f"current settings), {budget['in_flight']} of {budget['jobs']} jobs at once in flight. "
        f"Chembook's own limit, not the project's quota. The operator renews it on Saga with: "
        f"{budget['renew']}. {settings}"
    )


@router.get("/{server_id}/budget")
async def get_saga_budget(server_id: str, request: Request):
    """D272a-b: the standing budget of node jobs Claude may submit without the dialog, as the
    helper counts it on Saga. A read: setting or renewing it is the operator's, on Saga."""
    _check(request, page_only=False)
    target = _target(server_id)
    budget = await saga_budget(server_id, target)
    resources = _last_resources.get(server_id)
    paused = _last_paused.get(server_id)
    text = (_PAUSED_TEXT if paused else "") + _budget_text(budget, resources)
    return {"budget": budget, "resources": resources, "paused": paused, "text": text}


_PAUSED_TEXT = (
    "Saga jobs are paused (D312e): the helper refuses every submission until the person "
    "resumes them in the app's Saga section; stop and report, never look for a way around it. "
)


# ---------- D282: a node's Saga attempts, so none is lost or prepared twice ----------

_ATTEMPT_FIELDS = ("request_id", "source_attempt", "parent_attempt", "retry_of", "input_name",
                   "job_file", "freeze")  # fmt: skip


def _node_attempts(investigation, server_id: str, node_id: str | None) -> list[dict]:
    """Every Saga node attempt recorded for the open investigation (or one of its nodes) for
    this server, oldest first: prepared only (never submitted), submitted, ended or imported,
    from the files in its folder (D320a: the attempts of every computer that worked on it, the
    Saga host and user matched to this computer's server entry), the watch parts and the
    database, which says what is imported."""
    info = investigation.info()
    if info is None or not info.uuid:
        return []
    folder = investigation.folder
    known = servers.load()
    found, order = [], {}
    with investigation.sessions.begin() as db:
        for attempt, data in saga_records.attempts(folder):
            record = saga_records.prepared(folder, data, server_id, known)
            if (
                record is None
                or record.get("pilot") != _SAGA_NODE
                or record["server_id"] != server_id
                or record.get("investigation_id") != info.uuid
                or (node_id is not None and record.get("node_id") != node_id)
            ):
                continue
            watched = data.get("watch") if isinstance(data.get("watch"), dict) else None
            imported = bool(_imported(db, attempt))
            order[attempt] = saga_records.prepared_order(folder, attempt, data)
            # D302, A215: an attempt from before lists its one pair as `freeze`
            listed = {**record, "freeze": saga_prepare.frozen_coordinates(record)}
            row = {
                "attempt": attempt,
                "kind": record.get("kind", "parent"),
                "node_id": record.get("node_id"),
                "node_label": record.get("node_label"),
                "prepared": saga_records.prepared_at(folder, attempt, data),
                **{k: listed[k] for k in _ATTEMPT_FIELDS if listed.get(k) is not None},
            }
            if watched is None and data.get("submission") and not imported:
                row.update(data["submission"])  # D338: no receipt, so never "prepared"
            elif watched is None:
                row["state"] = "imported" if imported else "prepared"
            else:
                row["job_id"] = watched.get("job_id")
                row["submitted"] = watched.get("submitted")
                row["state"] = (
                    "imported"
                    if imported
                    else watched.get("ending") or watched.get("state") or "submitted"
                )
            verification = data.get("verification") or (watched or {}).get("verification")
            if verification:
                row["verified"] = bool(verification.get("verified"))
                row["verdict"] = verification.get("reason")
            found.append(row)
    return sorted(found, key=lambda r: order[r["attempt"]])


@router.get("/{server_id}/node-attempts")
async def list_saga_node_attempts(
    server_id: str, request: Request, node_id: str | None = None, compact: bool = False
):
    """D282: the Saga node attempts prepared for this investigation (or one node), with their
    state: `prepared` ones were never submitted from this app; submit one with
    submit_prepared_job instead of preparing it again, which would use one more of the node
    request's starts. Read only, from the records in the investigation's folder (D320a);
    get_prepared_job asks Saga."""
    _check(request, page_only=False)
    _target(server_id)
    rows = await asyncio.to_thread(_node_attempts, _investigation(request), server_id, node_id)
    prepared = [r["attempt"] for r in rows if r["state"] == "prepared"]
    left = 0
    if compact and node_id is None:  # A222: attempts already imported are not listed
        left = sum(r["state"] == "imported" for r in rows)
        rows = [r for r in rows if r["state"] != "imported"]
    answer: dict = {"attempts": rows}
    if left:
        answer["left_out"] = f"{left} imported attempts; compact=false or a node_id lists them."
    if prepared:
        answer["next"] = (
            f"{len(prepared)} prepared and never submitted from this app: submit them with "
            "submit_prepared_job, or check one with get_prepared_job first, rather than "
            "preparing them again."
        )
    without = _no_receipt_text([r["state"] for r in rows])
    if without:
        answer["next"] = " ".join([*([answer["next"]] if prepared else []), *without])
    return answer


def _no_receipt_text(states: list[str]) -> list[str]:
    """What to do with the listed submissions that have no Slurm receipt (D338, D345)."""
    lost = sum(state in saga_records.NO_RECEIPT for state in states)
    waiting = states.count(saga_records.SUBMITTING)
    return [
        f"{count} with no Slurm receipt{more}: {following}"
        for count, more, following in (
            (lost, "", saga_records.NO_RECEIPT_NEXT),
            (waiting, " yet", saga_records.SUBMITTING_NEXT),
        )
        if count
    ]


def unattended_submission(session, params: dict, saga_jobs: bool) -> bool:
    """D272b: whether Claude's Submit job of this attempt goes without the dialog: the person
    ticked Saga node jobs, the attempt is a Saga node one and a standing budget is set (the
    helper enforces it at submission). Anything that cannot be told asks as before."""
    import anyio

    if not saga_jobs or params.keys() != {"server_id", "attempt"}:
        return False
    try:
        folder = Path(session.get_bind().url.database).parent
        info = session.get(InvestigationInfo, 1)
        record, _key = _record(
            params["server_id"], params["attempt"], folder, info.uuid if info else None
        )
        if record.get("pilot") != _SAGA_NODE:
            return False
        budget = anyio.from_thread.run(saga_budget, params["server_id"], record["target"])
    except (HTTPException, OSError, ValueError, KeyError, RuntimeError):
        return False
    return budget is not None


@router.post("/{server_id}/attempts/{attempt}/stop")
async def stop_saga_node_job(server_id: str, attempt: str, request: Request):
    """D272b: the person's Stop of a Saga node job, from the panel only: the helper runs
    scancel on that attempt's own Slurm job ID and marks it stopped, so it is never retried.
    Not an MCP tool (tests/test_mcp.py NOT_OFFERED)."""
    _persons_own(request, "Only the person stops a Saga job, from the app's own page.")
    await _no_arguments(request, "Only the server ID and the attempt are accepted.")
    investigation = _investigation(request)
    info = investigation.info()
    record, _ = _record(
        server_id, attempt, investigation.folder, info.uuid if info else None, require_identity=True
    )
    if record.get("pilot") != _SAGA_NODE:
        raise HTTPException(409, "Only a Saga node job is stopped here (D272b).")
    return await _cancel(server_id, attempt, record)


def _persons_own(request: Request, refusal: str, page_only: bool = True) -> None:
    """D272b, D312e: a route only the person uses, from the app's own page; the agent's
    requests (`x-chembook-client: claude`) are refused even with the page's Origin."""
    from chembook3d.api.live import AGENT, CLIENT_HEADER

    _check(request, page_only=page_only)
    if request.headers.get(CLIENT_HEADER) == AGENT:
        raise HTTPException(403, refusal)


async def _cancel(server_id: str, attempt: str, record: dict) -> dict:
    """The person's signed Stop of one node attempt: scancel on its receipt's job ID. Refused
    (409) when Slurm did not confirm it; pressing Stop again asks Slurm again."""
    from chembook3d import saga_watch

    wire = {"operation": "cancel_node", "attempt": attempt, "revision": record["revision"]}
    result = await _node_answer(server_id, attempt, record, wire)
    if not _stop_confirmed(result.get("detail")):  # not marked stopped, so Stop stays offered
        raise HTTPException(
            409, _not_stopped(result["job_id"], result.get("detail")) + " Press Stop again."
        )
    saga_watch.mark_stopped(record["folder"], attempt, result["job_id"])
    return {"attempt": attempt, "job_id": result["job_id"], "detail": result["detail"]}


# ---------- D312e: Pause, Resume and Stop all, the person's brakes on Saga ----------

_PAUSE_REFUSAL = "Only the person pauses, resumes or stops Saga jobs, from the app's own page."


def _unfinished(server_id: str, leases: dict | None = None) -> list[dict]:
    """A226 (5): the node jobs of this server the watcher follows that are still submitted,
    queued or running, in any investigation this computer knows (D320a: read from each one's
    folder) and acts on by its Saga lease (D320c, `_leased_here`), oldest first. The
    operator's test jobs (D266) are not followed, so never listed."""
    return [job for job, _folder in _unfinished_in(server_id, leases)]


async def _leases(server_id: str) -> dict | None:
    """D320c: every lease on this Saga account by investigation ID; None when Saga cannot be
    asked (then the helper still refuses another computer's jobs at the stop)."""
    try:
        found = await saga_lease.call(server_id, _target(server_id), {"operation": "lease_status"})
    except HTTPException:
        return None
    return {lease["investigation"]: lease for lease in found["leases"]}


def _leased_here(investigation_id: str | None, leases: dict | None) -> bool:
    """D320c: whether this computer acts on an investigation's jobs: not after it handed them
    over, and not while another computer holds the lease (lapsed or not; a free one is taken
    by the first act)."""
    if saga_lease.handed_over(investigation_id):
        return False
    lease = (leases or {}).get(investigation_id)
    return (
        lease is None
        or lease["released"] is not None
        or lease["computer"] == saga_lease.computer()["id"]
    )


def _unfinished_in(server_id: str, leases: dict | None = None) -> list[tuple[dict, Path]]:
    from chembook3d import saga_watch

    return [
        (
            {
                "attempt": e["attempt"],
                "job_id": e.get("job_id"),
                "name": saga_watch.name(e),
                "investigation": Path(str(e.get("folder") or "")).name,
                "state": e["state"],
                "submitted": e.get("submitted"),
                "stopped": e.get("stopped"),
            },
            Path(e["folder"]),
        )
        for e in saga_watch.unfinished(server_id)
        if _leased_here(e.get("investigation_id"), leases)
    ]


async def _pause(server_id: str, operation: str) -> bool:
    try:
        response = await client.call(
            "saga_node_pause",
            server=server_id,
            target=_target(server_id),
            request={"operation": operation},
            timeout=115,
        )
    except client.KeeperError as exc:
        raise HTTPException(409, str(exc)) from exc
    result = response.get("result")
    if not isinstance(result, dict) or type(result.get("paused")) is not bool:
        raise HTTPException(409, "The helper did not say whether Saga jobs are paused.")
    _last_paused[server_id] = result["paused"]
    return result["paused"]


@router.get("/{server_id}/pause")
async def saga_pause_state(server_id: str, request: Request):
    """D312e: for the Saga section's band and Stop all's confirmation (NFR-UX-01). Answers
    `{"paused": bool | null, "error": str | null, "jobs": [job]}`: `paused` as the helper
    reports it now (null, with `error` saying why, when Saga cannot be asked, e.g. no login);
    `jobs`, from the records of the investigations this computer knows and acts on by their
    Saga lease (D320c), what Stop all would stop, oldest first, each
    `{"attempt", "job_id", "name", "investigation", "state", "submitted", "stopped"}` (`name`
    such as "Saga TS child of node TS1", `investigation` its folder's name, `state` submitted,
    queued or running, `stopped` when the person stopped it before, or null). The person's
    only: refuses the agent; not an MCP tool. (A GET carries no Origin, so it is not
    page-only by Origin.)"""
    _persons_own(request, _PAUSE_REFUSAL, page_only=False)
    target = _target(server_id)
    paused, error, leases = None, None, None
    quiet = client.QUIET.set(True)  # D312d: a status read for the page is not use of the login
    try:
        await saga_budget(server_id, target)
        paused = _last_paused.get(server_id)
        leases = await _leases(server_id)  # D320c: what Stop all stops goes by the lease
    except HTTPException as exc:
        error = str(exc.detail)
    finally:
        client.QUIET.reset(quiet)
    jobs = await asyncio.to_thread(_unfinished, server_id, leases)
    return {"paused": paused, "error": error, "jobs": jobs}


@router.post("/{server_id}/pause")
async def pause_saga_jobs(server_id: str, request: Request):
    """D312e: the person's Pause: the helper refuses every submission on this Saga account
    (any investigation, the agent's and the person's) until Resume; jobs already queued or
    running go on. Answers `{"paused": true}`. Page-only; not an MCP tool."""
    _persons_own(request, _PAUSE_REFUSAL)
    await _no_arguments(request, "Only the server ID is accepted.")
    return {"paused": await _pause(server_id, "pause_node_jobs")}


@router.post("/{server_id}/resume")
async def resume_saga_jobs(server_id: str, request: Request):
    """D312e: the person's Resume, which clears a pause set here or by the operator's
    `saga_prepare.py pause`. Answers `{"paused": false}`. Page-only; not an MCP tool."""
    _persons_own(request, _PAUSE_REFUSAL)
    await _no_arguments(request, "Only the server ID is accepted.")
    return {"paused": await _pause(server_id, "resume_node_jobs")}


@router.post("/{server_id}/stop-all")
async def stop_all_saga_jobs(server_id: str, request: Request):
    """D312e: the person's Stop all: Pause first, then the person's signed Stop of every job
    `GET /pause` lists (A226 (5); by the lease, D320c), one after another. A failed Pause
    does not hold back the stops. Answers `{"paused": bool, "pause_error": str | null,
    "jobs": [job]}`, each job as `GET /pause` lists it plus `"outcome": "stopped" | "failed"`
    and `"detail"`: what scancel said, or why it was not stopped. Page-only; not an MCP tool."""
    _persons_own(request, _PAUSE_REFUSAL)
    await _no_arguments(request, "Only the server ID is accepted.")
    target = _target(server_id)
    paused, pause_error = False, None
    try:
        paused = await _pause(server_id, "pause_node_jobs")
    except HTTPException as exc:
        pause_error = str(exc.detail)
    jobs = []
    leases = await _leases(server_id)  # D320c: the jobs this computer acts on by the lease
    for job, folder in await asyncio.to_thread(_unfinished_in, server_id, leases):
        try:
            record = await asyncio.to_thread(
                _stop_record, server_id, target, job["attempt"], folder
            )
            done = await _cancel(server_id, job["attempt"], record)
            jobs.append({**job, "outcome": "stopped", "detail": done["detail"]})
        except HTTPException as exc:
            jobs.append({**job, "outcome": "failed", "detail": str(exc.detail)})
    return {"paused": paused, "pause_error": pause_error, "jobs": jobs}


def _stop_record(server_id: str, target: list, attempt: str, folder: Path) -> dict:
    """The prepared record of a followed attempt in the folder of its investigation, checked
    as far as a Stop needs: this server and target, a node job, its input unchanged."""
    try:
        record = _load_record(attempt, folder)
    except (OSError, ValueError) as exc:
        raise HTTPException(409, "This computer has no record of the attempt.") from exc
    if record is None:
        raise HTTPException(409, "This computer has no record of the attempt.")
    if (
        not isinstance(record, dict)
        or record.get("pilot") != _SAGA_NODE
        or record.get("server_id") != server_id
        or record.get("target") != target
        or not isinstance(record.get("input"), str)
        or hashlib.sha256(record["input"].encode()).hexdigest() != record.get("revision")
    ):
        raise HTTPException(409, "The attempt's record does not match this Saga login.")
    return record
