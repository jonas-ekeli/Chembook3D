"""Trusted keeper side of the enrolled Saga workflow (D266)."""

import base64
import hashlib
import json
import math
import posixpath
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

import asyncssh

from chembook3d.remote import job_pilot, saga_prepare


def is_saga(host: str) -> bool:
    host = host.lower()
    return host in {"127.0.0.1", "::1", "saga.sigma2.no"} or host.endswith(".saga.sigma2.no")


# The local package pins exactly the standalone code the operator installs on Saga.
# No request data participates in building the executable, its arguments or its path.
_sha = hashlib.sha256(Path(saga_prepare.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
LAUNCHER = f"""\
import hashlib
import sys
from pathlib import Path
path = Path.home() / ".local/lib/chembook3d/saga_prepare.py"
try:
    with path.open("rb") as stream:
        source = stream.read({saga_prepare.FILE_LIMIT + 1}).replace(b"\\r\\n", b"\\n")
except OSError:
    sys.exit(3)
if hashlib.sha256(source).hexdigest() != "{_sha}":
    sys.exit(4)
exec(compile(source, str(path), "exec"), {{"__name__": "__main__"}})
"""
COMMAND = "python3 -I -S -c " + shlex.quote(LAUNCHER)
CONTROL = ".local/lib/chembook3d/"
SUBMISSION_MARKER = saga_prepare.SUBMIT_MARKER
TS_SUBMISSION_MARKER = saga_prepare.TS_MARKER
NODE_SUBMISSION_MARKER = saga_prepare.NODE_MARKER
WORKSPACE = saga_prepare.WORKSPACE_NAME.pattern  # D281: the work folder the operator named
TS_PREVIEW_FIELDS = {
    *saga_prepare.TS_IDENTITY,
    "state",
    "directory",
    "input_name",
    "input",
    "review",
}


async def _policy(sftp, name: str, private: bool = False) -> dict | None:
    marker = CONTROL + name
    try:
        attrs = await sftp.lstat(marker)
    except asyncssh.SFTPNoSuchFile:
        return None
    if attrs.type != asyncssh.FILEXFER_TYPE_REGULAR or attrs.size is None or attrs.size > 4096:
        raise ValueError("Invalid Saga enrollment file.")
    if (private or name in (SUBMISSION_MARKER, TS_SUBMISSION_MARKER, NODE_SUBMISSION_MARKER)) and (
        attrs.permissions is None or attrs.permissions & 0o077
    ):
        raise ValueError("The Saga submission policy must be private to its owner.")
    async with sftp.open(marker, "rb") as stream:
        data = await stream.read(4097)
    try:
        policy = json.loads(data)
        if len(data) > 4096 or not isinstance(policy, dict):
            raise ValueError
        return policy
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid Saga enrollment file.") from exc


async def enrolled_root(sftp, username: str) -> str | None:
    policy = await _policy(sftp, saga_prepare.MARKER)
    if policy is None:
        # A surviving signing key still needs protection when a preparation
        # enrollment is missing, including on a new login or saved host alias.
        for marker in (SUBMISSION_MARKER, TS_SUBMISSION_MARKER, NODE_SUBMISSION_MARKER):
            try:
                await sftp.lstat(CONTROL + marker)
            except asyncssh.SFTPNoSuchFile:
                continue
            raise ValueError("Missing preparation enrollment for this Saga submission policy.")
        return None
    try:
        root = policy["work_root"]
        pattern = r"/cluster/projects/[a-zA-Z0-9_-]+/" + re.escape(username) + "/" + WORKSPACE
        if not re.fullmatch(pattern, root) or await sftp.realpath(root) != root:
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Invalid Saga preparation enrollment.") from exc
    return root


@dataclass(frozen=True)
class SubmissionPolicy:
    attempt: str
    revision: str
    key: bytes = field(repr=False)

    @property
    def key_id(self) -> str:
        return hashlib.sha256(self.key).hexdigest()

    def pins(self) -> dict:
        return {"attempt": self.attempt, "revision": self.revision}


@dataclass(frozen=True)
class TSSubmissionPolicy(SubmissionPolicy):
    checkpoint_sha256: str
    review_sha256: str

    def pins(self) -> dict:
        return {
            **super().pins(),
            "checkpoint_sha256": self.checkpoint_sha256,
            "review_sha256": self.review_sha256,
        }


@dataclass(frozen=True)
class RetiredTSPolicy:
    """A TS enrollment the operator replaced (D270): its pins and key digest, never a key.
    It identifies the attempt for status and cannot sign a submission."""

    attempt: str
    revision: str
    checkpoint_sha256: str
    review_sha256: str
    key_id: str

    def pins(self) -> dict:
        return {
            "attempt": self.attempt,
            "revision": self.revision,
            "checkpoint_sha256": self.checkpoint_sha256,
            "review_sha256": self.review_sha256,
        }


RESOURCES = saga_prepare.RESOURCES


def _resources_match(data: dict) -> bool:
    """The D266 pilot's fixed 1 node, 40 cores and 24 h."""
    return all(type(data.get(k)) is int and data[k] == v for k, v in RESOURCES.items())


def resources_within(data: dict) -> bool:
    """D278: a node job's nodes, cores and hours inside the helper's bounds (A205), in place of
    the fixed values; the helper pins and signs the operator's choice."""
    return saga_prepare.resources_within({k: data.get(k) for k in RESOURCES})


async def submission_policy(sftp, *, ts: bool = False) -> SubmissionPolicy | None:
    policy = await _policy(sftp, TS_SUBMISSION_MARKER if ts else SUBMISSION_MARKER)
    if policy is None:
        return None
    digest_fields = (
        ("revision", "checkpoint_sha256", "review_sha256", "key") if ts else ("revision", "key")
    )
    try:
        if (
            not job_pilot.ATTEMPT.fullmatch(policy["attempt"])
            or any(not re.fullmatch(r"[0-9a-f]{64}", policy[k]) for k in digest_fields)
            or not _resources_match(policy)
        ):
            raise ValueError
        args = policy["attempt"], policy["revision"], bytes.fromhex(policy["key"])
        if ts:
            return TSSubmissionPolicy(*args, policy["checkpoint_sha256"], policy["review_sha256"])
        return SubmissionPolicy(*args)
    except (KeyError, ValueError, TypeError):
        raise ValueError("Invalid Saga submission enrollment.") from None


async def retired_ts_policy(sftp, attempt: str) -> RetiredTSPolicy | None:
    """Read the operator's record of a replaced TS attempt, as private as the live policy."""
    if not isinstance(attempt, str) or not job_pilot.ATTEMPT.fullmatch(attempt):
        raise ValueError("Invalid Saga TS attempt.")
    policy = await _policy(sftp, "ts-" + attempt + ".retired.json", private=True)
    if policy is None:
        return None
    try:
        if (
            policy.keys() != {*saga_prepare.TS_RETIRED_FIELDS, "key_id", "retired"}
            or policy["retired"] is not True
            or policy["attempt"] != attempt
            or any(
                not re.fullmatch(r"[0-9a-f]{64}", policy[k])
                for k in ("revision", "checkpoint_sha256", "review_sha256", "key_id")
            )
            or not _resources_match(policy)
        ):
            raise ValueError
        return RetiredTSPolicy(
            attempt,
            policy["revision"],
            policy["checkpoint_sha256"],
            policy["review_sha256"],
            policy["key_id"],
        )
    except (KeyError, ValueError, TypeError):
        raise ValueError("Invalid retired Saga TS enrollment.") from None


def _lost(error: str) -> dict:
    """D342: the reply that no usable answer arrived, so what became of the request (perhaps a
    submission) is not known; any other refusal submitted nothing."""
    return {"ok": False, "error": error, "lost": True}


async def _request(connection, request: dict, by: dict | None = None) -> dict:
    """`by` (D320c): the acting computer and investigation, added after any signature."""
    if by is not None:
        request = {**request, "by": by}
    try:
        reply = await connection.run(
            COMMAND,
            input=json.dumps(request, separators=(",", ":")) + "\n",
            encoding="utf-8",
            timeout=105,
        )
        if reply.exit_status == 3:
            return {
                "ok": False,
                "error": "Saga could not read ~/.local/lib/chembook3d/saga_prepare.py. "
                "Check the installed helper on the connected account.",
            }
        if reply.exit_status == 4:
            return {
                "ok": False,
                "error": f"The running keeper expects Saga helper SHA-256 {_sha}. "
                "Compare the installed helper with the workstation checkout. "
                "If those match, restart the keeper using the Saga test procedure.",
            }
        answer = json.loads(reply.stdout)
        if reply.exit_status == 1 and answer.get("ok") is False:
            return {"ok": False, "error": str(answer.get("error", "Saga request failed."))[:500]}
        if (
            reply.exit_status != 0
            or answer["ok"] is not True
            or not isinstance(answer["result"], dict)
        ):
            raise ValueError
        return {"ok": True, "result": answer["result"]}
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return _lost("The Saga helper returned an invalid response.")
    except (OSError, TimeoutError, asyncssh.Error):
        return _lost("The Saga helper channel closed before the result arrived.")


async def prepare(connection, root: str) -> dict:
    answer = await _request(connection, {"operation": "prepare_minimum"})
    if not answer["ok"]:
        return answer
    try:
        result = answer["result"]
        contents = result["input"].encode("utf-8")
        sha = hashlib.sha256(contents).hexdigest()
        if (
            result.keys()
            != {"state", "directory", "input_name", "sha256", "reference_sha256", "input"}
            or result["state"] != "prepared"
            or not 0 < len(contents) <= saga_prepare.LIMIT
            or not sha == result["sha256"] == result["reference_sha256"]
            or posixpath.dirname(result["directory"]) != root
            or not re.fullmatch(r"prepare-[a-f0-9]{32}", posixpath.basename(result["directory"]))
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}\.inp", result["input_name"])
        ):
            raise ValueError
        return {"ok": True, "result": result}
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return {"ok": False, "error": "The Saga helper returned an invalid preparation result."}


def validate_ts_preview(result: dict) -> None:
    """Cross-check the archived parent, input and checkpoint against the reviewed bundle."""
    review = result.get("review")
    saga_prepare.validate_ts_review(review)
    if not isinstance(result.get("input"), str):
        raise ValueError("Missing TS input.")
    contents = result["input"].encode("utf-8")
    if (
        result.get("state") != "prepared"
        or not 0 < len(contents) <= saga_prepare.LIMIT
        or result.get("input_name") != review["input_name"]
        or result.get("revision") != review["input_sha256"]
        or hashlib.sha256(contents).hexdigest() != review["input_sha256"]
        or result.get("checkpoint_sha256") != review["checkpoint_sha256"]
        or hashlib.sha256(saga_prepare.review_bytes(review)).hexdigest()
        != result.get("review_sha256")
    ):
        raise ValueError("The prepared TS no longer matches its enrolled review.")


async def prepare_ts(connection, root: str, policy: TSSubmissionPolicy) -> dict:
    pins = policy.pins()
    answer = await _request(connection, {"operation": "prepare_ts", **pins})
    if not answer["ok"]:
        return answer
    try:
        result = answer["result"]
        if (
            result.keys() != TS_PREVIEW_FIELDS
            or any(result[k] != v for k, v in pins.items())
            or result["directory"] != posixpath.join(root, "ts-" + policy.attempt)
        ):
            raise ValueError
        validate_ts_preview(result)
        return answer
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError, OverflowError):
        return {"ok": False, "error": "The Saga helper returned an invalid TS preparation result."}


async def enrolled_job(
    connection, root: str, policy: SubmissionPolicy | RetiredTSPolicy, request: dict
) -> dict:
    """Sign only the fixed submit operation for this enrollment. Status needs no signature."""
    ts = isinstance(policy, (TSSubmissionPolicy, RetiredTSPolicy))
    submit_op, status_op, prefix = (
        ("submit_ts", "ts_status", "ts-")
        if ts
        else ("submit_minimum", "minimum_status", "prepare-")
    )
    if not isinstance(request, dict) or request.get("operation") not in (submit_op, status_op):
        return {"ok": False, "error": "Unknown Saga job operation."}
    submitting = request["operation"] == submit_op
    if submitting and isinstance(policy, RetiredTSPolicy):
        return {"ok": False, "error": "The operator retired this Saga TS attempt."}
    pins = policy.pins()
    fields = {"operation", *pins}
    if submitting:
        fields.update(RESOURCES)
    if (
        request.keys() != fields
        or any(request[k] != v for k, v in pins.items())
        or (submitting and not _resources_match(request))
    ):
        return {"ok": False, "error": "The request does not match the enrolled preparation."}
    if submitting:
        request = {**request, "signature": job_pilot.signature(policy.key, request)}
    answer = await _request(connection, request)
    if not answer["ok"]:
        return answer
    result = answer["result"]
    expected_dir = posixpath.join(root, prefix + policy.attempt, "submission")
    try:
        state = result["state"]
        if (
            result.keys() != {*pins, "state", "directory", "job_id", "detail", *RESOURCES}
            or any(result[k] != v for k, v in pins.items())
            or result["directory"] != expected_dir
            or not _resources_match(result)
            or state not in ("prepared", "submitted", "rejected", "uncertain")
            or (submitting and state == "prepared")
            or (result["detail"] is not None and not isinstance(result["detail"], str))
        ):
            raise ValueError
        if state == "submitted":
            if not re.fullmatch(r"[1-9][0-9]{0,19}", result["job_id"]):
                raise ValueError
        elif result["job_id"] is not None:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return _lost("The Saga helper returned an invalid submission result.")
    return answer


async def minimum_job(connection, root: str, policy: SubmissionPolicy, request: dict) -> dict:
    return await enrolled_job(connection, root, policy, request)


async def file_request(connection, request: dict, root: str) -> dict:
    """Use only the pinned launcher. Treat a partial or malformed reply as failure."""
    operation = request["operation"]
    if operation not in {"list_files", "read_file", "create_xyz"}:
        return {"ok": False, "error": "Unknown Saga file operation."}
    answer = await _request(connection, request)
    if not answer["ok"]:
        return answer
    try:
        result = answer["result"]
        path = result["path"]
        if posixpath.normpath(path) != path or (path != root and not path.startswith(root + "/")):
            raise ValueError
        if operation == "list_files":
            entries = result["entries"]
            if (
                result["agent_read_root"] != root
                or not isinstance(entries, list)
                or len(entries) > 2000
            ):
                raise ValueError
            for entry in entries:
                name = entry["name"]
                if not isinstance(name, str) or name in {"", ".", ".."} or "/" in name:
                    raise ValueError
                if entry["kind"] not in {"directory", "file", "outside"}:
                    raise ValueError
        elif operation == "read_file":
            size = result["size"]
            if type(size) is not int or size < 0 or type(result["modified"]) is not int:
                raise ValueError
            if not re.fullmatch(r"[0-9a-f]{64}", result["version"]):
                raise ValueError
            offset = request["offset"]
            start = max(size + offset, 0) if offset < 0 else min(offset, size)
            count = min(request["length"], size - start)
            if type(result["offset"]) is not int or result["offset"] != start:
                raise ValueError
            data = base64.b64decode(result["data"], validate=True)
            if len(data) != count:
                raise ValueError
        elif path != request["path"] or type(result["written"]) is not bool:
            raise ValueError
        elif result["written"] and result["size"] != len(
            request["text"].replace("\r\n", "\n").encode("utf-8")
        ):
            raise ValueError
        return {**result, "ok": True}
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return {"ok": False, "error": "The Saga helper returned an invalid file result."}


# ---------- D271: one node request (05 §9) ----------
NODE_PREVIEW_FIELDS = {
    "kind",
    "request",
    "attempt",
    "geometry",
    "charge",
    "multiplicity",
    "freeze",  # D302: the frozen coordinates, or None (freeze_distance before it)
    "job_file",
    "job_sha256",
    "generator_sha256",
    "builder",  # D279b: the input builder's file name, shown beside its digest
    "input_name",
    "revision",
    "xyz_sha256",
    "state",
    "directory",
    "input",
    "limits",
}
NODE_CHILD_FIELDS = (NODE_PREVIEW_FIELDS - {"xyz_sha256"}) | {
    "parent_attempt",
    "parent_job_id",
    "mode_index",
    "output_sha256",
    "checkpoint_name",
    "checkpoint_sha256",
}
# D272f: the single point of a verified geometry
NODE_SP_FIELDS = NODE_PREVIEW_FIELDS | {
    "source_attempt",
    "source_job_id",
    "output_sha256",
    "checkpoint_name",  # D274: the verified checkpoint staged beside it, or None
    "checkpoint_sha256",
}
# D277: a relaxed scan; its coordinate and lines are the helper's, checked again here
NODE_SCAN_FIELDS = NODE_PREVIEW_FIELDS | {"scan", "hold", "coordinate", "constraints"}
# D277b: the TS child from a scan's top
NODE_TOP_FIELDS = NODE_PREVIEW_FIELDS | {
    "scan_attempt",
    "scan_job_id",
    "coordinate_atoms",
    "drops",
    "output_sha256",
    "top",
    "shape",
}
# D303b: the TS child from a structure the agent chose, as the person approved it
NODE_STRUCTURE_FIELDS = NODE_PREVIEW_FIELDS | {"structure", "exception"}
NODE_JOB_FIELDS = {"request", "attempt", "revision", *RESOURCES, "directory", "job_id", "detail"}
# D272c: what a retry adds to the preview of its kind
# D277b: a scan that continues or reverses another
NODE_NEXT_FIELDS = NODE_SCAN_FIELDS | {
    "scan_attempt",
    "direction",
    "drops",
    "output_sha256",
    "scan_job_id",
    "from_point",
    "shape",
}
RETRY_FIELDS = {"retry_of", "retry_class", "retry_evidence", "retry_job_id", "retry_from"}
# A220: `copy`, the time-limit copy of a wall-time stop; `top`, a scan's top in it
FAILURE_FIELDS = {"attempt", "revision", "class", "evidence", "retry", "job_id", "copy", "top"}
FAILURE_CLASSES = {
    "completed",
    "wall_time",
    "wall_time_no_output",
    "cancelled",
    "node_failure",  # D337: Slurm's node failed; nobody cancelled the job
    "salvaged",  # D303e: stopped to salvage at the person's approval
    "unconverged",
    "scf_failure",
    "crash",
    "unknown",
    "running",
    "uncertain",
}


def _builder_named(name) -> bool:
    """D279b: the input builder's file name, as the review shows it."""
    return isinstance(name, str) and bool(saga_prepare.BUILDER_NAME.fullmatch(name))


@dataclass(frozen=True)
class NodePolicy:
    """The operator's enrolled job descriptions and the key that signs node submissions."""

    jobs: dict
    key: bytes = field(repr=False)

    @property
    def key_id(self) -> str:
        return hashlib.sha256(self.key).hexdigest()


async def node_policy(sftp) -> NodePolicy | None:
    policy = await _policy(sftp, NODE_SUBMISSION_MARKER)
    if policy is None or "jobs" not in policy:  # D279b: a builder enrolled before the jobs
        return None
    try:
        jobs = policy["jobs"]
        if (
            jobs.keys() not in (saga_prepare.REQUIRED_JOBS, saga_prepare.REQUIRED_JOBS | {"sp"})
            or any(
                job.keys() != {"name", "sha256"}
                or not saga_prepare.JD_NAME.fullmatch(job["name"])
                or not re.fullmatch(r"[0-9a-f]{64}", job["sha256"])
                for job in jobs.values()
            )
            or not re.fullmatch(r"[0-9a-f]{64}", policy["key"])
            # D278: an enrollment from before set-resources pinned 1/40/24
            or (RESOURCES.keys() & policy.keys() and not _resources_match(policy))
            or policy["limits"] != saga_prepare.NODE_LIMITS
        ):
            raise ValueError
        return NodePolicy({k: dict(v) for k, v in jobs.items()}, bytes.fromhex(policy["key"]))
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("Invalid Saga node job enrollment.") from None


def electrons_in_steps(text: str) -> list[tuple[int, int]]:
    """Charge and multiplicity of each linked step, read again on the workstation (D271a)."""
    found = []
    for step in saga_prepare.linked_steps(text):
        sections = re.split(r"\n(?:[ \t]*\n)+", step.strip())
        if len(sections) < 3:
            raise ValueError("A step has no molecule section.")
        found.append(saga_prepare.charge_spin(sections[2].splitlines()[0]))
    return found


def check_node_preview(result: dict, root: str, policy: NodePolicy, request: dict) -> None:
    """The helper's preview of a parent must echo the request and carry the node's state."""
    contents = result["input"].encode("utf-8")
    expected = {k: request[k] for k in ("request", "attempt", "geometry", "charge", "multiplicity")}
    job = policy.jobs[saga_prepare.NODE_KINDS["parent"]]
    freeze = request.get("freeze")
    if (
        result.keys() != NODE_PREVIEW_FIELDS
        or result["kind"] != "parent"
        or result["state"] != "prepared"
        or any(type(result[k]) is not type(v) or result[k] != v for k, v in expected.items())
        or result["freeze"] != freeze
        or result["job_file"] != job["name"]
        or result["job_sha256"] != job["sha256"]
        or result["limits"] != saga_prepare.NODE_LIMITS
        or result["input_name"] != request["geometry"][:-4] + ".inp"
        or result["directory"] != posixpath.join(root, "node-" + request["attempt"])
        or not 0 < len(contents) <= saga_prepare.LIMIT
        or hashlib.sha256(contents).hexdigest() != result["revision"]
        or not re.fullmatch(r"[0-9a-f]{64}", result["xyz_sha256"])
        or not re.fullmatch(r"[0-9a-f]{64}", result["generator_sha256"])
        or not _builder_named(result["builder"])
    ):
        raise ValueError("The Saga helper returned an invalid node preparation.")
    steps = electrons_in_steps(result["input"])
    saga_prepare.layout(result["input"], "prepared input", frequency=True)  # D279d
    if set(steps) != {(request["charge"], request["multiplicity"])}:
        raise ValueError("The prepared input does not carry the node's charge and multiplicity.")
    frozen = [
        line.strip()
        for line in result["input"].splitlines()
        if re.fullmatch(r"\s*[A-Z]\s.*\b[FS]\s*", line)
    ]
    if freeze is not None:
        saga_prepare.freeze_shape(freeze)  # D302a: 1 to 4 coordinates, each named once
    # D302b: one B, A or D line per coordinate, in the order given, and nothing else
    lines = [
        saga_prepare.SCAN_LETTERS[len(atoms)] + " " + " ".join(map(str, atoms)) + " F"
        for atoms in freeze or []
    ]
    if frozen != lines:
        raise ValueError("The prepared input does not freeze exactly the requested coordinates.")


def check_child_preview(result: dict, root: str, policy: NodePolicy, request: dict) -> None:
    """D271b: the TS child echoes its parent, mode and digests and keeps the node's state."""
    contents = result["input"].encode("utf-8")
    job = policy.jobs[saga_prepare.NODE_KINDS["child"]]
    if (
        result.keys() != NODE_CHILD_FIELDS
        or result["kind"] != "child"
        or result["state"] != "prepared"
        or any(type(result[k]) is not type(v) or result[k] != v for k, v in request.items())
        or result["job_file"] != job["name"]
        or result["job_sha256"] != job["sha256"]
        or result["limits"] != saga_prepare.NODE_LIMITS
        or not saga_prepare.XYZ_NAME.fullmatch(result["geometry"])
        or result["input_name"] != result["geometry"][:-4] + ".inp"
        # D279d: None when the whole TS input runs on the parent's last geometry
        or result["checkpoint_name"] not in (None, result["geometry"][:-4] + ".fchk.gz")
        or result["directory"] != posixpath.join(root, "node-" + request["attempt"])
        or not re.fullmatch(r"[1-9][0-9]{0,19}", result["parent_job_id"])
        or not 0 < len(contents) <= saga_prepare.LIMIT
        or hashlib.sha256(contents).hexdigest() != result["revision"]
        or not re.fullmatch(r"[0-9a-f]{64}", result["generator_sha256"])
        or not _builder_named(result["builder"])
    ):
        raise ValueError("The Saga helper returned an invalid TS child preparation.")
    if result["checkpoint_name"] is None:
        _check_ts_steps(result["input"], "The TS child")
    else:
        saga_prepare.ts_checkpoint_directives(contents, result["input_name"], (1, 2))
        saga_prepare.layout(result["input"], "TS child", frequency=True)  # D279d
        steps = saga_prepare.linked_steps(result["input"])
        if "TS" not in saga_prepare.route_keys(steps[0]).get("OPT", []):
            raise ValueError("The TS child's first step must optimize to a TS.")
    if set(electrons_in_steps(result["input"])) != {
        (request["charge"], request["multiplicity"])
    } or any(re.fullmatch(r"\s*[A-Z]\s.*\b[FS]\s*", line) for line in result["input"].splitlines()):
        raise ValueError("The TS child must be unconstrained, with the node's charge and spin.")


def check_sp_preview(result: dict, root: str, policy: NodePolicy, request: dict) -> None:
    """D272f: the single point echoes its verified source and digests, keeps the node's state
    in every step and moves nothing."""
    contents = result["input"].encode("utf-8")
    job = policy.jobs.get("sp")
    if (
        job is None
        or result.keys() != NODE_SP_FIELDS
        or result["kind"] != "sp"
        or result["state"] != "prepared"
        or any(type(result[k]) is not type(v) or result[k] != v for k, v in request.items())
        or result["freeze"] is not None
        or result["job_file"] != job["name"]
        or result["job_sha256"] != job["sha256"]
        or result["limits"] != saga_prepare.NODE_LIMITS
        or not saga_prepare.XYZ_NAME.fullmatch(result["geometry"])
        or result["input_name"] != result["geometry"][:-4] + ".inp"
        or result["checkpoint_name"] not in (None, result["input_name"][:-4] + ".fchk.gz")
        or result["directory"] != posixpath.join(root, "node-" + request["attempt"])
        or not re.fullmatch(r"[1-9][0-9]{0,19}", result["source_job_id"])
        or not 0 < len(contents) <= saga_prepare.LIMIT
        or hashlib.sha256(contents).hexdigest() != result["revision"]
        or not re.fullmatch(r"[0-9a-f]{64}", result["xyz_sha256"])
        or not re.fullmatch(r"[0-9a-f]{64}", result["generator_sha256"])
        or not _builder_named(result["builder"])
    ):
        raise ValueError("The Saga helper returned an invalid single-point preparation.")
    if set(electrons_in_steps(result["input"])) != {
        (request["charge"], request["multiplicity"])
    } or any(re.fullmatch(r"\s*[A-Z]\s.*\b[FS]\s*", line) for line in result["input"].splitlines()):
        raise ValueError("The single point must keep the node's charge and spin and fix nothing.")


CONSTRAINT_LINE = re.compile(
    r"[ \t]*[BAD](?:[ \t]+[0-9]+){2,4}[ \t]+(?:F|S[ \t]+\S+[ \t]+\S+)[ \t]*"
)


def constraint_lines(text: str) -> list[str]:
    """Every ModRedundant-like line of an input (a frozen or scanned coordinate)."""
    return [line.strip() for line in text.splitlines() if CONSTRAINT_LINE.fullmatch(line)]


def check_scan_preview(result: dict, root: str, policy: NodePolicy, request: dict) -> None:
    """D277: the scan echoes its request, runs the enrolled minimum without its frequency
    (D279d) with the node's state, and its only constraint lines are those the request makes,
    within the limits, read again from the helper's own start and end."""
    contents = result["input"].encode("utf-8")
    expected = {
        k: request[k]
        for k in ("request", "attempt", "geometry", "charge", "multiplicity", "scan", "hold")
    }
    job = policy.jobs[saga_prepare.NODE_KINDS["scan"]]
    coordinate = result["coordinate"]
    if (
        result.keys() != NODE_SCAN_FIELDS
        or result["kind"] != "scan"
        or result["state"] != "prepared"
        or any(type(result[k]) is not type(v) or result[k] != v for k, v in expected.items())
        or result["freeze"] is not None
        or result["job_file"] != job["name"]
        or result["job_sha256"] != job["sha256"]
        or result["limits"] != saga_prepare.NODE_LIMITS
        or result["input_name"] != request["geometry"][:-4] + ".inp"
        or result["directory"] != posixpath.join(root, "node-" + request["attempt"])
        or not 0 < len(contents) <= saga_prepare.LIMIT
        or hashlib.sha256(contents).hexdigest() != result["revision"]
        or not re.fullmatch(r"[0-9a-f]{64}", result["xyz_sha256"])
        or not re.fullmatch(r"[0-9a-f]{64}", result["generator_sha256"])
        or not _builder_named(result["builder"])
        or not isinstance(coordinate, dict)
        or coordinate.keys() != {"type", "start", "end"}
        or any(type(coordinate[k]) not in (int, float) for k in ("start", "end"))
    ):
        raise ValueError("The Saga helper returned an invalid scan preparation.")
    scan = request["scan"]
    letter = saga_prepare.SCAN_LETTERS.get(len(scan["atoms"]))
    if letter is None or coordinate["type"] != saga_prepare.SCAN_NAMES[letter]:
        raise ValueError("The Saga helper returned an invalid scan preparation.")
    # The plan again, on a stand-in geometry with the helper's starting value: same lines,
    # same limits, and the end the steps reach.
    start = coordinate["start"]
    if abs(coordinate["end"] - (start + scan["steps"] * scan["step"])) > 1e-3:
        raise ValueError("The scan's end does not follow from its start and steps.")
    lines = scan_lines(scan, request["hold"], start)
    if result["constraints"] != lines or constraint_lines(result["input"]) != lines:
        raise ValueError("The prepared input does not carry exactly the requested scan.")
    steps = electrons_in_steps(result["input"])
    kinds, at = saga_prepare.layout(result["input"], "scan's input")  # D279d
    if (
        kinds[at] != "opt"
        or "freq" in kinds
        or set(steps) != {(request["charge"], request["multiplicity"])}
    ):
        raise ValueError(
            "The scan must run without a frequency, with the node's charge and multiplicity."
        )
    for number, step in enumerate(saga_prepare.linked_steps(result["input"])):
        keys = saga_prepare.route_keys(step)
        if ("MODREDUNDANT" in keys.get("OPT", [])) != (number == at):
            raise ValueError("Only the scan's optimization step may carry ModRedundant.")


def check_top_preview(result: dict, root: str, policy: NodePolicy, request: dict) -> None:
    """D277b: the TS child echoes its scan, the drops the agent named and the digest it read;
    its steps keep the node's state, constrain nothing and optimize to a TS in the
    optimization step (D279d);
    and the top follows from the helper's own points and steps by the A202 rule."""
    contents = result["input"].encode("utf-8")
    job = policy.jobs[saga_prepare.NODE_KINDS["child"]]
    shape, top = result["shape"], result["top"]
    atoms = result["coordinate_atoms"]
    fields = NODE_TOP_FIELDS
    if "snapshot" in request:
        fields = fields | ({"snapshot", "exception"} if "exception" in request else {"snapshot"})
        check_snapshot_read(result, request)
    if (
        result.keys() != fields
        or result["kind"] != "child"
        or result["state"] != "prepared"
        or any(
            type(result[k]) is not type(v) or result[k] != v
            for k, v in request.items()
            if k != "snapshot"
        )
        or result["job_file"] != job["name"]
        or result["job_sha256"] != job["sha256"]
        or result["limits"] != saga_prepare.NODE_LIMITS
        or not saga_prepare.XYZ_NAME.fullmatch(result["geometry"])
        or not result["geometry"].endswith("-top.xyz")
        or result["input_name"] != result["geometry"][:-4] + ".inp"
        or result["directory"] != posixpath.join(root, "node-" + request["attempt"])
        or not re.fullmatch(r"[1-9][0-9]{0,19}", result["scan_job_id"])
        or not 0 < len(contents) <= saga_prepare.LIMIT
        or hashlib.sha256(contents).hexdigest() != result["revision"]
        or not re.fullmatch(r"[0-9a-f]{64}", result["xyz_sha256"])
        or not re.fullmatch(r"[0-9a-f]{64}", result["generator_sha256"])
        or not _builder_named(result["builder"])
        or not isinstance(atoms, list)
        or len(atoms) not in saga_prepare.SCAN_LETTERS
        or result["freeze"] != ([atoms] if len(atoms) == 2 else None)
        or not isinstance(shape, dict)
        or shape.keys() != {"steps", "parts", "top", "shape", "points"}
        or not isinstance(top, dict)
        or top.keys() != {"point", "energy"}
    ):
        raise ValueError("The Saga helper returned an invalid TS child from a scan.")
    again = _shape_again(shape, request["drops"])
    if (
        again["top"] is None
        or again["top"] != shape["top"]
        or top != shape["points"][again["top"] - 1]
    ):
        raise ValueError("The top of the scan does not follow from its points (A202).")
    if set(electrons_in_steps(result["input"])) != {(request["charge"], request["multiplicity"])}:
        raise ValueError("The TS child must keep the node's charge and spin in every step.")
    _check_ts_steps(result["input"], "The TS child from a scan")


def check_structure_preview(result: dict, root: str, policy: NodePolicy, request: dict) -> None:
    """D303b: the TS child from a chosen structure echoes the request, the exception and the
    approved XYZ's name, digest and source; its `freeze` is exactly the named bonds; it runs
    every step of the enrolled TS job description from coordinates with the node's state in
    each, and constrains nothing (no ModRedundant, no frozen line)."""
    contents = result["input"].encode("utf-8")
    job = policy.jobs[saga_prepare.NODE_KINDS["child"]]
    echoed = ("request", "attempt", "geometry", "charge", "multiplicity", "exception")
    bonds = request["bonds"]
    saga_prepare.freeze_shape(bonds)
    saga_prepare.exception_shape(request["exception"], ("ts_from_structure",))
    structure = {k: request[v] for k, v in (("xyz", "geometry"), ("sha256", "xyz_sha256"),
                                            ("source", "source"))}  # fmt: skip
    if (
        result.keys() != NODE_STRUCTURE_FIELDS
        or result["kind"] != "child"
        or result["state"] != "prepared"
        or any(type(result[k]) is not type(request[k]) or result[k] != request[k] for k in echoed)
        or any(len(pair) != 2 for pair in bonds)
        or result["freeze"] != bonds
        or result["structure"] != structure
        or result["job_file"] != job["name"]
        or result["job_sha256"] != job["sha256"]
        or result["limits"] != saga_prepare.NODE_LIMITS
        or result["input_name"] != request["geometry"][:-4] + ".inp"
        or result["directory"] != posixpath.join(root, "node-" + request["attempt"])
        or not 0 < len(contents) <= saga_prepare.LIMIT
        or hashlib.sha256(contents).hexdigest() != result["revision"]
        or not re.fullmatch(r"[0-9a-f]{64}", result["xyz_sha256"])
        or not re.fullmatch(r"[0-9a-f]{64}", result["generator_sha256"])
        or not _builder_named(result["builder"])
    ):
        raise ValueError("The Saga helper returned an invalid TS child from a chosen structure.")
    if set(electrons_in_steps(result["input"])) != {(request["charge"], request["multiplicity"])}:
        raise ValueError("The TS child must keep the node's charge and spin in every step.")
    _check_ts_steps(result["input"], "The TS child from a chosen structure")


def check_snapshot_read(result: dict, request: dict) -> None:
    """D303d-e: a scan's top or continuation read the snapshot named: with the person's
    approval (an exception) any snapshot of the scan, without it only a salvage snapshot or,
    for a top (A220), the time-limit copy of a scan stopped at its wall time."""
    taken = result.get("snapshot")
    purposes = ("salvage", saga_prepare.TIME_LIMIT) if "direction" not in result else ("salvage",)
    if "exception" in request:
        purposes = saga_prepare.SNAPSHOT_PURPOSES
    check_snapshot(taken, request["scan_attempt"], purposes)
    if (
        request["snapshot"] not in ("latest", taken["name"])
        or taken["sha256"] != request["output_sha256"]
        or taken["job_id"] != result["scan_job_id"]
    ):
        raise ValueError("The scan's next job does not come from the snapshot named.")


def _check_ts_steps(text: str, what: str) -> None:
    """D277b, D279d: a whole TS input laid out by the rule, from coordinates, whose
    optimization step alone optimizes, to a TS, unconstrained."""
    _, at = saga_prepare.layout(text, "TS input", frequency=True)
    if constraint_lines(text):
        raise ValueError(what + " must be unconstrained.")
    for number, step in enumerate(saga_prepare.linked_steps(text)):
        keys = saga_prepare.route_keys(step)
        if ("TS" in keys.get("OPT", [])) != (number == at) or "MODREDUNDANT" in keys.get("OPT", []):
            raise ValueError("Only the optimization step of " + what[0].lower() + what[1:]
                             + " optimizes, to a TS.")  # fmt: skip
        if number == 0 and ({"GEOM", "GUESS"} & keys.keys() or "%oldchk" in step.lower()):
            raise ValueError(what + " must start from coordinates.")


def _shape_again(shape: dict, drops: list) -> dict:
    """A202: the helper's parts, steps and top of a scan, computed again from its points and
    each step's energy change and RMSD, with the drops the agent named."""
    energies = [p["energy"] for p in shape["points"]]
    if [p["point"] for p in shape["points"]] != list(range(1, len(energies) + 1)):
        raise ValueError("The scan's points are not in order.")
    steps = [{k: s[k] for k in ("to", "energy_change", "rmsd")} for s in shape["steps"]]
    named = {d["point"]: d["reason"].strip() for d in drops}
    again = saga_prepare.scan_shape(energies, steps, named)
    if (
        again["parts"] != shape["parts"]
        or again["steps"] != shape["steps"]
        or again["top"] != shape["top"]
        or again["shape"] != shape["shape"]
    ):
        raise ValueError("The scan's parts do not follow from its points (A202).")
    return again


def check_next_preview(result: dict, root: str, policy: NodePolicy, request: dict) -> None:
    """D277b: a scan that continues or reverses another echoes it, the direction, the drops
    the agent named and the digest it read; it starts from the point the direction gives (the
    last, or the first after the last drop) of a scan with no top and that shape; and it is a
    scan with the same checks as one from an XYZ."""
    shape, point = result["shape"], result["from_point"]
    scan = result["scan"]
    direction = request["direction"]
    echoed = {k: v for k, v in request.items() if k not in ("steps", "snapshot")}
    fields = NODE_NEXT_FIELDS
    if "snapshot" in request:  # D303e: from the salvage snapshot of a scan stopped to salvage
        fields = fields | {"snapshot"}
        check_snapshot_read(result, request)
    if (
        result.keys() != fields
        or direction not in saga_prepare.DIRECTIONS
        or any(type(result[k]) is not type(v) or result[k] != v for k, v in echoed.items())
        or not isinstance(scan, dict)
        or type(scan.get("steps")) is not int
        or scan["steps"] != request["steps"]
        or not saga_prepare.XYZ_NAME.fullmatch(result["geometry"])
        or not result["geometry"].endswith(saga_prepare.DIRECTIONS[direction][1] + ".xyz")
        or not re.fullmatch(r"[1-9][0-9]{0,19}", result["scan_job_id"])
        or not isinstance(shape, dict)
        or shape.keys() != {"steps", "parts", "top", "shape", "points"}
        or not isinstance(point, dict)
        or point.keys() != {"point", "energy"}
    ):
        raise ValueError("The Saga helper returned an invalid continued or reversed scan.")
    again = _shape_again(shape, request["drops"])
    if again["top"] is not None or again["shape"] != saga_prepare.DIRECTIONS[direction][0]:
        raise ValueError("The scan's shape does not allow this direction (D277b).")
    start = len(shape["points"]) if direction == "continue" else again["parts"][-1][0]
    if point != shape["points"][start - 1]:
        raise ValueError("The scan does not start from the point its direction gives (D277b).")
    base = {k: v for k, v in result.items() if k not in fields - NODE_SCAN_FIELDS}
    echo = {k: result[k] for k in ("request", "attempt", "geometry", "charge", "multiplicity")}
    check_scan_preview(base, root, policy, {**echo, "scan": scan, "hold": result["hold"]})


def scan_lines(scan: dict, hold: list, start: float) -> list[str]:
    """The helper's ModRedundant lines for a scan starting at `start`, from its own plan."""
    letter = saga_prepare.SCAN_LETTERS[len(scan["atoms"])]
    if letter == "B":
        positions = [[0.0, 0.0, 0.0], [0.0, 0.0, start]]
    elif letter == "A":
        angle = math.radians(start)
        positions = [[1.0, 0.0, 0.0], [0.0, 0.0, 0.0], [math.cos(angle), math.sin(angle), 0.0]]
    else:
        angle = math.radians(start)
        positions = [
            [1.0, 0.0, 1.0],
            [0.0, 0.0, 1.0],
            [0.0, 0.0, 0.0],
            [math.cos(angle), math.sin(angle), 0.0],
        ]
    # Held coordinates are frozen at their own value, which the lines do not carry; a
    # stand-in far from every limit lets the plan check only the scanned one.
    count = max([len(positions)] + [max(a) for a in [scan["atoms"], *hold] if a])
    stand_in = [[10.0 * n, 3.0 * (n % 2), 0.0] for n in range(count)]
    for atom, position in zip(scan["atoms"], positions, strict=True):
        stand_in[atom - 1] = position
    _, lines = saga_prepare.scan_plan(scan, [], stand_in)
    return lines + [
        saga_prepare.SCAN_LETTERS[len(a)] + " " + " ".join(str(n) for n in a) + " F" for a in hold
    ]


def check_retry_preview(result: dict, root: str, policy: NodePolicy, request: dict) -> None:
    """D272c: the retry is a preview of its kind with the same checks, of the requested job,
    for a class the helper retries."""
    kind = result.get("kind")
    if (
        kind not in ("parent", "child", "sp", "scan")
        or not RETRY_FIELDS <= result.keys()
        or result["retry_of"] != request["retry_of"]
        or result["request"] != request["request"]
        or result["attempt"] != request["attempt"]
        or result["retry_class"] not in saga_prepare.RETRYABLE[kind]
        or not all(isinstance(result[k], str) for k in RETRY_FIELDS)
        or not re.fullmatch(r"[1-9][0-9]{0,19}", result["retry_job_id"])
    ):
        raise ValueError("The Saga helper returned an invalid retry.")
    base = {k: v for k, v in result.items() if k not in RETRY_FIELDS}
    if kind == "child" and "scan_attempt" in base:  # D277b: its retry restarts from coordinates
        echo = ("request", "attempt", "scan_attempt", "charge", "multiplicity", "output_sha256",
                "drops", "exception")  # fmt: skip
        check_top_preview(base, root, policy, {k: base[k] for k in echo if k in base}
                          | _snapshot_echo(base))  # fmt: skip
        return
    if kind == "child" and "structure" in base:  # D303b: it restarts from coordinates
        found = base["structure"]
        check_structure_preview(base, root, policy, {
            **{k: base[k] for k in ("request", "attempt", "geometry", "charge", "multiplicity",
                                    "exception")},
            "bonds": base["freeze"], "source": found["source"], "xyz_sha256": found["sha256"],
        })  # fmt: skip
        return
    if kind == "scan":  # D277c: it continues from its last converged point
        echo = ("request", "attempt", "charge", "multiplicity")
        if "direction" in base:
            echo += ("scan_attempt", "direction", "output_sha256", "drops")
            check_next_preview(base, root, policy, {**{k: base[k] for k in echo},
                                                     "steps": base["scan"]["steps"],
                                                     **_snapshot_echo(base)})  # fmt: skip
        else:
            echo += ("geometry", "scan", "hold")
            check_scan_preview(base, root, policy, {k: base[k] for k in echo})
        return
    echoed = {
        "parent": ("request", "attempt", "geometry", "charge", "multiplicity", "freeze"),
        "child": (
            "request",
            "attempt",
            "parent_attempt",
            "charge",
            "multiplicity",
            "mode_index",
            "output_sha256",
            "checkpoint_sha256",
        ),
        "sp": (
            "request",
            "attempt",
            "source_attempt",
            "charge",
            "multiplicity",
            "output_sha256",
            "checkpoint_sha256",
        ),
    }[kind]
    check = {"parent": check_node_preview, "child": check_child_preview, "sp": check_sp_preview}
    check[kind](base, root, policy, {k: base[k] for k in echoed})


def _snapshot_echo(base: dict) -> dict:
    """A retry copies the snapshot its source read (D303d-e), named as the source asked."""
    taken = base.get("snapshot")
    return {"snapshot": taken["name"]} if isinstance(taken, dict) else {}


async def prepare_node(
    connection, root: str, policy: NodePolicy, request: dict, by: dict | None = None
) -> dict:
    child = "parent_attempt" in request
    sp = "source_attempt" in request
    retry = "retry_of" in request
    scan = "scan" in request
    following = "direction" in request
    top = "scan_attempt" in request and not following
    if "xyz_sha256" in request:  # D303b: a TS child from a chosen structure
        operation = "prepare_node_ts_structure"
        if retry or sp or child or scan or top or following:
            return {"ok": False, "error": "Invalid fields for the Saga node request."}
    else:
        operation = None
    operation = operation or {
        (True, False, False, False, False, False): "prepare_node_retry",
        (False, True, False, False, False, False): "prepare_node_sp",
        (False, False, True, False, False, False): "prepare_node_child",
        (False, False, False, True, False, False): "prepare_node_scan",
        (False, False, False, False, True, False): "prepare_node_scan_top",
        (False, False, False, False, False, True): "prepare_node_scan_next",
    }.get((retry, sp, child, scan, top, following), "prepare_node")
    answer = await _request(connection, {"operation": operation, **request}, by)
    if not answer["ok"]:
        return answer
    try:
        result = answer["result"]
        if not RESOURCES.keys() & result.keys():
            result.update(RESOURCES)  # a helper from before D278 prepares 1/40/24
        if not resources_within(result):
            raise ValueError("The Saga helper returned job settings outside its bounds.")
        check = {
            "prepare_node_ts_structure": check_structure_preview,
            "prepare_node_scan_top": check_top_preview,
            "prepare_node_scan_next": check_next_preview,
            "prepare_node_scan": check_scan_preview,
            "prepare_node_retry": check_retry_preview,
            "prepare_node_sp": check_sp_preview,
            "prepare_node_child": check_child_preview,
        }.get(operation, check_node_preview)
        check({k: v for k, v in result.items() if k not in RESOURCES}, root, policy, request)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except (AttributeError, KeyError, TypeError, RecursionError):
        return {"ok": False, "error": "The Saga helper returned an invalid node preparation."}
    return answer


BUDGET_FIELDS = {"jobs", "core_hours", "renewed", "spent", "left", "in_flight", "allocation",
                 "charges", "renew"}  # fmt: skip
CHARGE_FIELDS = {"attempt", "at", "charged", "in_flight"}


def _count(value) -> bool:
    return type(value) is int and 0 <= value <= 10**9


def check_budget(result: dict) -> None:
    """D272a-b: the helper's account of the standing budget, or None when none is set."""
    if not isinstance(result, dict) or result.keys() - {"paused"} not in (
        {"budget"},
        {"budget", "resources"},
    ):
        raise ValueError
    if "paused" in result and type(result["paused"]) is not bool:  # D312e
        raise ValueError
    if "resources" in result and (  # D278: the job settings in force per kind
        not isinstance(result["resources"], dict)
        or result["resources"].keys() != saga_prepare.NODE_KINDS.keys()
        or not all(
            isinstance(v, dict) and saga_prepare.resources_within(v)
            for v in result["resources"].values()
        )
    ):
        raise ValueError
    budget = result["budget"]
    if budget is None:
        return
    if (
        not isinstance(budget, dict)
        or budget.keys() != BUDGET_FIELDS
        or not all(
            _count(budget[k])
            for k in ("jobs", "core_hours", "spent", "left", "in_flight", "allocation")
        )  # fmt: skip
        or not isinstance(budget["renewed"], str)
        or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", budget["renewed"])
        or not isinstance(budget["renew"], str)
        or not re.fullmatch(
            r"python3 ~/\.local/lib/chembook3d/saga_prepare\.py set-budget \d+ \d+",
            budget["renew"],
        )
        or not isinstance(budget["charges"], list)
        or len(budget["charges"]) > 20
    ):
        raise ValueError
    for line in budget["charges"]:
        if (
            not isinstance(line, dict)
            or line.keys() != CHARGE_FIELDS
            or not isinstance(line["attempt"], str)
            or not job_pilot.ATTEMPT.fullmatch(line["attempt"])
            or not isinstance(line["at"], str)
            or len(line["at"]) > 32
            or not _count(line["charged"])
            or type(line["in_flight"]) is not bool
        ):
            raise ValueError


async def node_budget(connection) -> dict:
    """D272a-b: the standing budget of unattended node jobs as the helper keeps it."""
    answer = await _request(connection, {"operation": "node_budget"})
    if not answer["ok"]:
        return answer
    try:
        check_budget(answer["result"])
    except (ValueError, AttributeError, KeyError, TypeError):
        return {"ok": False, "error": "The Saga helper returned an invalid budget."}
    return answer


PAUSE_OPERATIONS = ("pause_node_jobs", "resume_node_jobs")


async def node_pause(connection, policy: NodePolicy, operation: str) -> dict:
    """D312e: the person's Pause or Resume of every submission on the account, signed as
    their Stop is; the helper answers whether jobs are paused now."""
    if operation not in PAUSE_OPERATIONS:
        return {"ok": False, "error": "Unknown Saga pause operation."}
    request = {"operation": operation}
    request["signature"] = job_pilot.signature(policy.key, request)
    answer = await _request(connection, request)
    if answer["ok"] and answer["result"] != {"paused": operation == "pause_node_jobs"}:
        return {"ok": False, "error": "The Saga helper returned an invalid pause result."}
    return answer


async def node_progress(connection, request: dict, by: dict | None = None) -> dict:
    """D303c: a byte range, at most 1 MiB, of one of the agent's own running node jobs'
    output, which the helper finds under the enrolled scratch root. A read: nothing signed."""
    if (
        request.keys() != {"operation", "attempt", "offset", "length"}
        or not isinstance(request["attempt"], str)
        or not job_pilot.ATTEMPT.fullmatch(request["attempt"])
        or type(request["offset"]) is not int
        or type(request["length"]) is not int
        or not 0 <= request["length"] <= saga_prepare.FILE_LIMIT
    ):
        return {"ok": False, "error": "The request does not match a node attempt's output."}
    answer = await _request(connection, request, by)
    if not answer["ok"]:
        return answer
    result = answer["result"]
    try:
        data = base64.b64decode(result["data"], validate=True)
        if (
            result.keys() != PROGRESS_FIELDS
            or result["attempt"] != request["attempt"]
            or not re.fullmatch(r"[1-9][0-9]{0,19}", result["job_id"])
            or not saga_prepare.SLURM_STATE.fullmatch(result["slurm_state"])
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}\.out", result["name"])
            or not all(_count(result[k]) for k in ("size", "offset"))
            or type(result["modified"]) is not int
            or len(data) > request["length"]
            or result["offset"] + len(data) > result["size"]
        ):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        return {"ok": False, "error": "The Saga helper returned an invalid running output."}
    return answer


PROGRESS_FIELDS = {"attempt", "job_id", "slurm_state", "name", "size", "modified", "offset",
                   "data"}  # fmt: skip
SNAPSHOT_FIELDS = {"attempt", "name", "source", "size", "sha256", "at", "slurm_state", "job_id",
                   "purpose"}  # fmt: skip


def check_snapshot(
    result, attempt: str, purpose: str | tuple[str, ...], stem: str | None = None
) -> None:
    """D303d, A216: a snapshot record: a new file `<stem>-<n>.out` of at most 64 MiB, n at most
    5, with its digest, time (UTC), Slurm state and job ID and what it was taken for."""
    if (
        not isinstance(result, dict)
        or result.keys() != SNAPSHOT_FIELDS
        or result["attempt"] != attempt
        or result["purpose"] not in ((purpose,) if isinstance(purpose, str) else purpose)
        or not isinstance(result["name"], str)
        or not saga_prepare.SNAPSHOT_NAME.fullmatch(result["name"])
        or (stem is not None and result["name"].rsplit("-", 1)[0] != stem)
        or result["source"] != result["name"].rsplit("-", 1)[0] + ".out"
        or type(result["size"]) is not int
        or not 0 < result["size"] <= saga_prepare.SNAPSHOT_LIMIT
        or not isinstance(result["sha256"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", result["sha256"])
        or not isinstance(result["at"], str)
        or not saga_prepare.UTC_STAMP.fullmatch(result["at"])
        or not isinstance(result["slurm_state"], str)
        or not saga_prepare.SLURM_STATE.fullmatch(result["slurm_state"])
        or not isinstance(result["job_id"], str)
        or not re.fullmatch(r"[1-9][0-9]{0,19}", result["job_id"])
    ):
        raise ValueError("The Saga helper returned an invalid snapshot.")


def _time_limit_ok(result: dict) -> bool:
    """A220: a time-limit copy comes only with a wall-time stop, of that job; a top only with
    it, as a converged point, and then the job is not retried."""
    if "copy" in result:
        try:
            check_snapshot(result["copy"], result["attempt"], saga_prepare.TIME_LIMIT)
        except ValueError:
            return False
        if result["class"] != "wall_time" or result["copy"]["job_id"] != result.get("job_id"):
            return False
    if "top" in result:
        top = result["top"]
        return (
            "copy" in result
            and result["retry"] is False
            and isinstance(top, dict)
            and top.keys() == {"point", "energy"}
            and type(top["point"]) is int
            and 2 <= top["point"] <= saga_prepare.SCAN_STEPS
            and type(top["energy"]) is float
        )
    return True


def _exception_shape(exception) -> bool:
    try:
        saga_prepare.exception_shape(exception)
    except ValueError:
        return False
    return True


SALVAGE_FIELDS = {"attempt", "revision", "job_id", "state", "detail", "snapshots", "again"}


def check_salvage(result, request: dict) -> None:
    """D303e: the helper snapshotted the output, stopped the job on its receipt's job ID and,
    when the output grew, snapshotted it again: one or two salvage snapshots of that job."""
    if (
        not isinstance(result, dict)
        or result.keys() != SALVAGE_FIELDS
        or result["attempt"] != request["attempt"]
        or result["revision"] != request["revision"]
        or result["state"] != "salvaged"
        or not isinstance(result["job_id"], str)
        or not re.fullmatch(r"[1-9][0-9]{0,19}", result["job_id"])
        or not isinstance(result["detail"], str)
        or not (result["again"] is None or isinstance(result["again"], str))
        or not isinstance(result["snapshots"], list)
        or not 1 <= len(result["snapshots"]) <= 2
    ):
        raise ValueError("The Saga helper returned an invalid salvage stop.")
    for taken in result["snapshots"]:
        check_snapshot(taken, request["attempt"], "salvage")
        if taken["job_id"] != result["job_id"]:
            raise ValueError("The salvage snapshot is of another Slurm job.")
    snapshots = result["snapshots"]
    if len(snapshots) == 2 and (
        snapshots[0]["name"] == snapshots[1]["name"] or snapshots[1]["size"] <= snapshots[0]["size"]
    ):
        raise ValueError("The second salvage snapshot is not of the grown output.")


NODE_JOB_OPERATIONS = (
    "submit_node",
    "node_status",
    "node_failure",
    "cancel_node",
    "node_progress",
    "snapshot_node_output",
    "salvage_node",
)
# The acts on Saga, which the helper takes only when signed; the others only read.
SIGNED_NODE_JOB_OPERATIONS = ("submit_node", "cancel_node", "snapshot_node_output", "salvage_node")


async def node_job(
    connection, root: str, policy: NodePolicy, request: dict, by: dict | None = None
) -> dict:
    """Sign only a submission of a prepared node attempt with its fixed resources, the
    person's Stop of one (D272b), or the snapshot of its running output (D303d) or its stop to
    salvage (D303e) that the person approved; read its running output (D303c). Gives the
    helper's answer once it is found to match the request, else `ok` False with the error."""
    operation = request.get("operation") if isinstance(request, dict) else None
    if operation not in NODE_JOB_OPERATIONS:
        return {"ok": False, "error": "Unknown Saga node job operation."}
    if operation == "node_progress":
        return await node_progress(connection, request, by)
    if not _node_request_ok(request):
        return {"ok": False, "error": "The request does not match the prepared node attempt."}
    if operation in SIGNED_NODE_JOB_OPERATIONS:
        request = {**request, "signature": job_pilot.signature(policy.key, request)}
    answer = await _request(connection, request, by)
    if not answer["ok"]:
        return answer
    problem = _node_result_problem(answer["result"], request, root)
    if problem is not None:
        return _lost(problem)
    return answer


def _node_request_ok(request: dict) -> bool:
    """Whether a node job request has exactly its operation's fields, each as the helper
    takes it."""
    operation = request["operation"]
    fields = {"operation", "attempt", "revision"}
    if operation == "submit_node":
        fields.update(RESOURCES)
    elif operation == "snapshot_node_output":
        fields.add("purpose")
    elif operation == "salvage_node":
        fields.add("exception")
    elif operation == "node_status" and request.get("slurm") is True:  # D337
        fields.add("slurm")
    if (
        request.keys() != fields
        or not isinstance(request["attempt"], str)
        or not job_pilot.ATTEMPT.fullmatch(request["attempt"])
        or not isinstance(request["revision"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", request["revision"])
    ):
        return False
    if operation == "submit_node":
        return resources_within(request)
    if operation == "snapshot_node_output":
        return request["purpose"] == "scan_top"  # a salvage snapshot comes only with its stop
    if operation == "salvage_node":
        return _exception_shape(request["exception"])
    return True


def _node_result_problem(result: dict, request: dict, root: str) -> str | None:
    """Why the helper's result is not an answer to this node job request, or None when it is."""
    operation = request["operation"]
    if operation in ("snapshot_node_output", "salvage_node"):
        try:
            if operation == "snapshot_node_output":
                check_snapshot(result, request["attempt"], request["purpose"])
            else:
                check_salvage(result, request)
        except ValueError as exc:
            return str(exc)
        return None
    if operation == "cancel_node":
        matches, described = _stop_ok(result, request), "stop result"
    elif operation == "node_failure":
        matches, described = _failure_ok(result, request), "failure report"
    else:
        matches, described = _submission_ok(result, request, root), "submission result"
    return None if matches else f"The Saga helper returned an invalid {described}."


def _stop_ok(result, request: dict) -> bool:
    """D272b: the helper ran scancel on the job ID of this attempt's receipt."""
    return (
        isinstance(result, dict)
        and result.keys() == {"attempt", "revision", "job_id", "state", "detail"}
        and result["attempt"] == request["attempt"]
        and result["revision"] == request["revision"]
        and result["state"] == "stopped"
        and isinstance(result["job_id"], str)
        and re.fullmatch(r"[1-9][0-9]{0,19}", result["job_id"]) is not None
        and isinstance(result["detail"], str)
    )


def _failure_ok(result, request: dict) -> bool:
    """D272c: a report of what ended this attempt's job; the fields it need not have are its
    job ID and, after a wall-time stop, the copy and the top of `_time_limit_ok`."""
    return (
        isinstance(result, dict)
        and {"attempt", "revision", "class", "evidence", "retry"} <= result.keys()
        and result.keys() <= FAILURE_FIELDS
        and result["attempt"] == request["attempt"]
        and result["revision"] == request["revision"]
        and isinstance(result["class"], str)
        and result["class"] in FAILURE_CLASSES
        and isinstance(result["evidence"], str)
        and type(result["retry"]) is bool
        and (
            "job_id" not in result
            or (
                isinstance(result["job_id"], str)
                and re.fullmatch(r"[1-9][0-9]{0,19}", result["job_id"]) is not None
            )
        )
        and _time_limit_ok(result)
    )


def _submission_ok(result: dict, request: dict, root: str) -> bool:
    """Whether the result is this attempt's receipt: after its submission, with the resources
    that were asked for; on a status request, perhaps of an attempt not submitted yet, and with
    Slurm's state when that was asked for (D337). Only a submitted job has a job ID."""
    directory = posixpath.join(root, "node-" + request["attempt"], "submission")
    submitting = request["operation"] == "submit_node"
    states = ("submitted", "rejected", "uncertain")
    if not submitting:
        states += ("prepared",)
    asked = {"slurm_state"} if "slurm" in request else set()
    try:
        state = result["state"]
        if (
            result.keys() != {*NODE_JOB_FIELDS, "state", *asked}
            or any(not saga_prepare.SLURM_STATE.fullmatch(result[name]) for name in asked)
            or result["attempt"] != request["attempt"]
            or result["revision"] != request["revision"]
            or not job_pilot.ATTEMPT.fullmatch(result["request"])
            or result["directory"] != directory
            or not resources_within(result)
            or (submitting and any(result[name] != request[name] for name in RESOURCES))
            or state not in states
            or (result["detail"] is not None and not isinstance(result["detail"], str))
        ):
            return False
        if state == "submitted":
            return re.fullmatch(r"[1-9][0-9]{0,19}", result["job_id"]) is not None
        return result["job_id"] is None
    except (KeyError, TypeError, ValueError):
        return False


# ---------- D320c-d: the Saga lease of an investigation, and what Saga knows of its jobs ----------

LEASE_OPERATIONS = saga_prepare.LEASE_OPERATIONS
ATTEMPT_FIELDS = {"attempt", "node", "state", "job_id", "detail", "receipt", "record", "input",
                  "directory"}  # fmt: skip


def check_by(by) -> dict:
    """The acting computer and investigation the app names for an act on its node jobs."""
    return saga_prepare.lease_by(by)


def _lease_ok(lease) -> bool:
    return (
        isinstance(lease, dict)
        and type(lease.get("lapsed")) is bool
        and bool(saga_prepare.valid_lease({k: v for k, v in lease.items() if k != "lapsed"}))
    )


def _attempt_ok(found, root: str) -> bool:
    return (
        isinstance(found, dict)
        and found.keys() == ATTEMPT_FIELDS
        and isinstance(found["attempt"], str)
        and job_pilot.ATTEMPT.fullmatch(found["attempt"]) is not None
        and (found["node"] is None or (isinstance(found["node"], str)
                                       and saga_prepare.HEX32.fullmatch(found["node"])))
        and found["state"] in ("submitted", "rejected", "uncertain")
        and (found["job_id"] is None if found["state"] != "submitted"
             else isinstance(found["job_id"], str)
             and re.fullmatch(r"[1-9][0-9]{0,19}", found["job_id"]) is not None)
        and (found["detail"] is None or isinstance(found["detail"], str))
        and type(found["receipt"]) is bool
        and (found["record"] is None or (isinstance(found["record"], dict)
                                         and found["record"].get("attempt") == found["attempt"]))
        and found["input"] in ("kept", "changed", "missing")
        and found["directory"] == posixpath.join(root, "node-" + found["attempt"])
    )  # fmt: skip


async def node_lease(connection, root: str, policy: NodePolicy, request: dict) -> dict:
    """D320c: Take over and Hand over's release, signed as the person's Stop is (the app sends
    them from page-only routes); the holder's renewal; the leases of an investigation and its
    playgrounds; and (D320d) the claimed node jobs Saga knows of an investigation."""
    operation = request.get("operation") if isinstance(request, dict) else None
    if operation not in LEASE_OPERATIONS:
        return {"ok": False, "error": "Unknown Saga lease operation."}
    fields = {"operation", "by"}
    if operation == "take_lease":
        fields.add("force")
    try:
        if operation in ("lease_status", "node_attempts"):
            wanted = request.get("investigation")
            if (
                request.keys() - {"investigation"} != {"operation"}
                or (operation == "node_attempts" and wanted is None)
                or (
                    wanted is not None
                    and not (isinstance(wanted, str) and saga_prepare.HEX32.fullmatch(wanted))
                )
            ):
                raise ValueError
        elif request.keys() != fields or (
            operation == "take_lease" and type(request["force"]) is not bool
        ):
            raise ValueError
        else:
            check_by(request["by"])
    except ValueError:
        return {"ok": False, "error": "Invalid fields for the Saga lease."}
    if operation in ("take_lease", "release_lease"):
        request = {**request, "signature": job_pilot.signature(policy.key, request)}
    answer = await _request(connection, request)
    if not answer["ok"]:
        return answer
    result = answer["result"]
    if operation == "lease_status":
        valid = (
            result.keys() == {"now", "lapse", "leases"}
            and all(type(result[k]) is int for k in ("now", "lapse"))
            and isinstance(result["leases"], list)
            and all(_lease_ok(lease) for lease in result["leases"])
        )
    elif operation == "node_attempts":
        valid = (
            result.keys() == {"attempts"}
            and isinstance(result["attempts"], list)
            and len(result["attempts"]) <= saga_prepare.LISTED_ATTEMPTS
            and all(_attempt_ok(found, root) for found in result["attempts"])
        )
    else:
        by = request["by"]
        lease = result.get("lease")
        valid = (
            result.keys() == ({"lease", "previous"} if operation == "take_lease" else {"lease"})
            and _lease_ok(lease)
            and lease["investigation"] == by["investigation"]
            and lease["computer"] == by["computer"]
            and (lease["released"] is not None) == (operation == "release_lease")
            and (result.get("previous") is None or _lease_ok(result["previous"]))
        )
    if not valid:
        return {"ok": False, "error": "The Saga helper returned an invalid lease answer."}
    return answer
