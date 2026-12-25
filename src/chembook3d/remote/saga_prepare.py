"""Standalone Linux helper for Saga. Run setup manually with a verified .inp path."""

import base64
import calendar
import gzip
import hashlib
import hmac
import io
import json
import math
import os
import posixpath
import re
import secrets
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path

JOB = "min-go_PBEPBE-GD3MBJ_DZ_singlet_CONVER9.jd"
MARKER = ".prepare-minimum.json"
SUBMIT_MARKER = ".submit-minimum.json"
TS_MARKER = ".submit-ts.json"
NODE_MARKER = ".submit-node.json"
CHECKPOINT_LIMIT = 64 * 1024 * 1024
TS_IDENTITY = ("attempt", "revision", "checkpoint_sha256", "review_sha256")
# The D266 pilot operations keep 1 node, 40 cores and 24 h; node jobs take the operator's
# set-resources values, these when none are set (D278, A205).
RESOURCES = {"nodes": 1, "cores": 40, "hours": 24}
RESOURCE_BOUNDS = {"nodes": (1, 4), "cores": (1, 64), "hours": (1, 168)}  # Saga normal: 7 days
RESOURCES_FILE = ".node-resources.json"
# A replaced TS enrollment keeps every field but its signing key (D270).
TS_RETIRED_FIELDS = (
    "work_root",
    "minimum_attempt",
    "minimum_sha256",
    *TS_IDENTITY,
    *RESOURCES,
    "wrapper",
    "wrapper_sha256",
)
WRAPPER = "tools/uibkvant-tools/runnable/submit_job_g16-C.01"
OUTPUT_LIMIT = 65_536
SUBMIT_TIMEOUT = 60
SUBMISSION_TAKES = 300  # seconds after its claim in which a submission may still be under way
# D345: what is known of a submission whose claim has no receipt, while the claim is fresh and
# after that; the app stores only the second as the submission's end
UNDER_WAY = (
    "Submission was claimed less than 5 minutes ago and has no receipt yet, so it may still be "
    "under way. Check this same attempt again in a few minutes."
)
CLAIMED = "Submission was claimed. Reconcile the attempt before taking further action."
SLURM_REFUSAL = re.compile(
    rb"(?:invalid (?:account|partition|qos|allocation|time limit|node count)\b|"
    rb"job violates accounting/qos policy\b|requested node configuration is not available\b|"
    rb"access/permission denied\b)",
    re.I,
)
WRAPPER_SAID = 300  # characters of the wrapper's output kept in a receipt without a job
LIMIT = 256_000
FILE_LIMIT = 1024**2
JSON_LIMIT = 6 * FILE_LIMIT + 32_768  # One MiB of JSON-escaped text and its path/header
MAX_LISTED = 2000
XYZ_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.xyz")
PROJECTS = Path("/cluster/projects")
# D281: the operator names the work folder; it sits directly in their project folder, beside
# the jobdescriptions folder (A208).
WORKSPACE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_file(path, limit=LIMIT):
    if path.is_symlink():
        raise ValueError("Expected a regular file: " + path.name)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags | getattr(os, "O_BINARY", 0)), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected a regular file: " + path.name)
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError("Missing or oversized file: " + path.name)
    return data


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink()
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def control_dir():
    return Path.home() / ".local/lib/chembook3d"


def check_root(root):
    if (
        not WORKSPACE_NAME.fullmatch(root.name)
        or root.name == "jobdescriptions"
        or root != root.resolve(strict=True)
    ):
        raise ValueError(
            "Select the work folder itself, named with letters, digits, '-' and '_' and not "
            "jobdescriptions (D281)."
        )
    if (
        len(root.parents) < 3
        or root.parents[2] != PROJECTS
        or not all(re.fullmatch(r"[a-zA-Z0-9_-]+", part) for part in root.parts[-3:])
    ):
        raise ValueError("The reference must be in a test directory under the project pilot.")


def inputs(root, reference_dir, stem):
    check_root(root)
    if not re.fullmatch(r"min-test-[a-zA-Z0-9_-]+", reference_dir) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", stem
    ):
        raise ValueError("Expected the named geometry in the manual min-test directory.")
    baseline = root / reference_dir
    if baseline.is_symlink():
        raise ValueError("The reference and job directories must not be links.")
    descriptions, generator = project_tools(root)
    return baseline / (stem + ".xyz"), descriptions / JOB, generator


def install(reference):
    if reference.suffix != ".inp" or reference.is_symlink() or reference.parent.is_symlink():
        raise ValueError("Choose the .inp from the successful manual minimum test.")
    reference = reference.resolve(strict=True)
    root = reference.parent.parent
    geometry, job, generator = inputs(root, reference.parent.name, reference.stem)
    policy = {
        "work_root": str(root),
        "reference_dir": reference.parent.name,
        "stem": reference.stem,
        "xyz_sha256": digest(read_file(geometry)),
        "job_sha256": digest(read_file(job)),
        "generator_sha256": digest(read_file(generator)),
        "reference_sha256": digest(read_file(reference)),
        "attempt": secrets.token_hex(16),
    }
    private = install_helper(root)
    atomic_write(private / MARKER, json.dumps(policy).encode())
    return policy["reference_sha256"]


def install_helper(root):
    """The pilot's geometries directory and the helper's protected directory with a copy of
    the helper, for setup and init."""
    inbox = root / "geometries"
    if inbox.is_symlink():
        raise ValueError("The geometries directory must be inside the pilot.")
    inbox.mkdir(mode=0o700, exist_ok=True)
    private = control_dir()
    private.mkdir(parents=True, mode=0o700, exist_ok=True)
    if (
        private.resolve() != private
        or private.stat().st_uid != os.getuid()
        or private.stat().st_mode & 0o022
    ):
        raise ValueError("Choose a user-owned, non-writable-by-others helper directory.")
    atomic_write(private / "saga_prepare.py", read_file(Path(__file__), FILE_LIMIT))
    return private


NODE_ONLY = {"work_root", "attempt", "node_only"}  # D279a: a pilot enrolled with init


def init(folder):
    """Operator command (D279a): `init PILOT_FOLDER` enrolls a pilot for node jobs alone, with
    no hand-made reference input: the helper and the geometries directory as setup installs
    them, and an enrollment of the pilot with an attempt of its own, which the node job
    enrollment pins. The D266 operations (enrolled minimum, archived TS replay) refuse on it."""
    path = Path(folder).expanduser()
    if path.is_symlink():
        raise ValueError("Name the work folder itself, not a link to it.")
    root = fresh_root(path)
    if os.path.lexists(control_dir() / MARKER):
        raise ValueError(
            "This account has a work folder enrolled already: init only starts one. Its node "
            "jobs keep their enrollment (enroll-builder, enroll-jobs). To move to a new work "
            "folder, run init NEW_FOLDER --switch (D281)."
        )
    private = install_helper(root)
    policy = {"work_root": str(root), "attempt": secrets.token_hex(16), "node_only": True}
    atomic_write(private / MARKER, json.dumps(policy).encode())
    with open_directory(private, readable=True) as directory:
        os.fsync(directory)
    return root


def fresh_root(path):
    """D281: a work folder for init: a real directory, named and placed as check_root says,
    holding nothing yet but, at most, its own geometries directory, so node jobs never write
    among the operator's own files."""
    if path.is_symlink():
        raise ValueError("Name the work folder itself, not a link to it.")
    root = path.resolve(strict=True)
    check_root(root)
    if not root.is_dir() or any(entry.name != "geometries" for entry in root.iterdir()):
        raise ValueError(
            "Give init a new, empty folder: " + root.name + " already holds files (D281)."
        )
    return root


# D281: the operator's own enrollment files that belong to one work folder; a switch keeps
# them in a retired-<attempt> directory beside the helper, never deletes them.
WORKSPACE_FILES = (MARKER, SUBMIT_MARKER, TS_MARKER, ".node-budget.json")


def jobs_in_flight(control, root):
    """D281: the Slurm job IDs of node jobs from this work folder still queued or running, and
    how many submissions are uncertain (claimed with no receipt)."""
    busy, uncertain = [], 0
    for claim in sorted(control.glob("node-*.submit.claim")):
        attempt = claim.name[len("node-") : -len(".submit.claim")]
        if not HEX32.fullmatch(attempt):
            continue
        paths = node_paths(control, attempt)
        outcome = saved_outcome(paths["receipt"], paths["submit_claim"])
        if outcome is None or outcome["state"] == "rejected":
            continue
        if outcome["state"] == "uncertain":
            uncertain += 1
            continue
        try:
            record = prepared_node(control, attempt)
        except ValueError:
            continue
        if job_times(root, record, outcome["job_id"])[0]:
            busy.append(outcome["job_id"])
    return busy, uncertain


def switch(folder):
    """Operator command (D281): `init NEW_FOLDER --switch` moves the enrollment to a new, empty
    work folder once no node job of the current one is queued or running. The current
    folder and its results stay as they are; its enrollment files go to retired-<attempt>.
    The input builder stays enrolled; the job descriptions and the budget are enrolled again
    for the new folder (enroll-jobs, set-budget)."""
    control = checked_control()
    with policy_lock(control, ".submit-node.lock"):
        try:
            policy = json.loads(private_read(control / MARKER))
        except FileNotFoundError:
            raise ValueError("No work folder is enrolled yet: run init NEW_FOLDER.") from None
        old = Path(policy["work_root"])
        path = Path(folder).expanduser()
        if not path.is_symlink() and path.resolve() == old:
            raise ValueError("That is the work folder enrolled now.")
        root = fresh_root(path)
        busy, uncertain = jobs_in_flight(control, old)
        if busy:
            raise ValueError(
                "Node jobs from " + old.name + " are still queued or running (Slurm "
                + ", ".join(busy) + "): wait for them to end, or Stop them in the app, then "
                "switch (D281)."
            )  # fmt: skip
        marker = read_node_marker(control)
        retired = control / ("retired-" + policy["attempt"])
        retired.mkdir(mode=0o700)
        for name in WORKSPACE_FILES + (NODE_MARKER,):
            if os.path.lexists(control / name):
                os.replace(control / name, retired / name)
        install_helper(root)
        fresh = {"work_root": str(root), "attempt": secrets.token_hex(16), "node_only": True}
        atomic_write(control / MARKER, json.dumps(fresh).encode())
        if marker is not None:  # the builder stays; job descriptions are enrolled again
            kept = {k: marker[k] for k in ("builder", "generator_sha256") if k in marker}
            atomic_write(control / NODE_MARKER, json.dumps(kept).encode())
        with open_directory(control, readable=True) as directory:
            os.fsync(directory)
    return {"old": str(old), "new": str(root), "retired": str(retired), "uncertain": uncertain}


def node_enrollment(policy):
    """The pilot's enrollment as the node jobs need it: one from init (D279a), or setup's."""
    if not isinstance(policy, dict) or not policy.get("node_only"):
        return enrolled_submission(policy)
    if (
        set(policy) != NODE_ONLY
        or policy["node_only"] is not True
        or not isinstance(policy["attempt"], str)
        or not HEX32.fullmatch(policy["attempt"])
        or not isinstance(policy["work_root"], str)
    ):
        raise ValueError("Invalid preparation enrollment.")
    return None


def prepare(request, policy):
    if request != {"operation": "prepare_minimum"}:
        raise ValueError("Only the enrolled minimum preparation is available.")
    if policy.get("node_only"):
        enrolled_submission(policy)  # refuses a pilot enrolled with init (D279a)
    root = Path(policy["work_root"])
    stem = policy["stem"]
    geometry, job, generator = inputs(root, policy["reference_dir"], stem)
    xyz = read_file(geometry)
    if digest(xyz) != policy["xyz_sha256"] or digest(read_file(job)) != policy["job_sha256"]:
        raise ValueError("The enrolled geometry or job description has changed.")
    if digest(read_file(generator)) != policy["generator_sha256"]:
        raise ValueError("The enrolled generator has changed.")
    if not re.fullmatch(r"[a-f0-9]{32}", policy["attempt"]):
        raise ValueError("Invalid enrollment.")
    folder = root / ("prepare-" + policy["attempt"])
    claim = control_dir() / (policy["attempt"] + ".claim")
    receipt = control_dir() / (policy["attempt"] + ".done")
    expected = policy["reference_sha256"]
    path = folder / (stem + ".inp")
    try:
        claim.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        if (
            folder.is_symlink()
            or not folder.is_dir()
            or not receipt.is_file()
            or read_file(receipt) != expected.encode()
        ):
            raise ValueError(
                "Preparation is in progress or incomplete. Inspect the attempt at " + str(folder)
            ) from None
    else:
        if folder.exists() or folder.is_symlink() or receipt.exists():
            raise ValueError("Existing or incomplete attempt. Inspect " + str(folder))
        folder.mkdir(mode=0o700)
        with (folder / geometry.name).open("xb") as stream:
            stream.write(xyz)
        result = subprocess.run(
            [str(generator), str(job), geometry.name, "nosub"],
            cwd=folder,
            timeout=90,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode:
            raise ValueError(
                "The preparation wrapper failed. Inspect the .accLog in " + str(folder)
            )
    data = read_file(path)
    if digest(data) != expected:
        raise ValueError(
            "Generated input differs from the enrolled manual reference. Inspect " + str(folder)
        )
    contents = data.decode("utf-8")
    if not receipt.exists():
        atomic_write(receipt, expected.encode())
    return {
        "state": "prepared",
        "directory": str(folder),
        "input_name": path.name,
        "sha256": expected,
        "reference_sha256": expected,
        "input": contents,
    }


def checked_control():
    directory = control_dir()
    attrs = directory.stat()
    if (
        directory.resolve(strict=True) != directory
        or not stat.S_ISDIR(attrs.st_mode)
        or attrs.st_uid != os.getuid()
        or attrs.st_mode & 0o022
    ):
        raise ValueError("Submission requires the operator's protected helper directory.")
    return directory


def private_read(path, limit=4096):
    attrs = path.lstat()
    if not stat.S_ISREG(attrs.st_mode) or attrs.st_uid != os.getuid() or attrs.st_mode & 0o077:
        raise ValueError("Expected a private operator-owned control file.")
    return read_file(path, limit)


def submission_wrapper(root):
    path = trusted_executable(Path.home() / WRAPPER, root, "submission wrapper")
    return {"wrapper": str(path), "wrapper_sha256": digest(read_file(path, FILE_LIMIT))}


def trusted_executable(path, root, what):
    """The resolved path of a regular executable owned by the operator or root, not writable by
    others, outside the pilot and in a trusted chain of directories: the submission wrapper,
    and an enrolled input builder (D279f)."""
    home = Path.home()
    try:
        path = path.resolve(strict=True)
    except RuntimeError as exc:  # Symlink loop on Python 3.8
        raise ValueError("Cannot resolve the configured " + what + ".") from exc
    attrs = path.stat()
    # The observed Saga installation inherits group write inside a 2700 home.
    # Apply the exception only below the canonical, operator-only home directory.
    home_attrs = home.lstat()
    private_home = (
        home in path.parents
        and home == home.resolve(strict=True)
        and home_attrs.st_uid == os.getuid()
        and not home_attrs.st_mode & 0o077
    )
    forbidden_write = 0o002 if private_home else 0o022
    if (
        root in path.parents
        or not stat.S_ISREG(attrs.st_mode)
        or attrs.st_uid not in {0, os.getuid()}
        or attrs.st_mode & forbidden_write
        or (attrs.st_mode & 0o020 and attrs.st_nlink != 1)
        or not os.access(path, os.X_OK)
    ):
        raise ValueError("Expected a trusted executable outside the pilot: the " + what + ".")
    for parent in path.parents:
        attrs = parent.stat()
        sticky_root = attrs.st_uid == 0 and attrs.st_mode & stat.S_ISVTX
        if parent == home:
            forbidden_write = 0o022
        if attrs.st_uid not in {0, os.getuid()} or (
            attrs.st_mode & forbidden_write and not sticky_root
        ):
            raise ValueError("The " + what + " must be in a trusted installation.")
    return path


def enrolled_submission(policy):
    if policy.get("node_only"):
        raise ValueError(
            "This pilot was enrolled for node jobs alone (init, D279a): the enrolled minimum "
            "and the archived TS replay need setup with a hand-verified reference input."
        )
    if not (
        re.fullmatch(r"[a-f0-9]{32}", policy["attempt"])
        and re.fullmatch(r"[a-f0-9]{64}", policy["reference_sha256"])
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", policy["stem"])
    ):
        raise ValueError("Invalid preparation enrollment.")
    return {"attempt": policy["attempt"], "revision": policy["reference_sha256"], **RESOURCES}


def submit_policy(path):
    try:
        policy = json.loads(private_read(path))
    except FileNotFoundError:
        raise ValueError("The operator has not enabled minimum submission.") from None
    if not isinstance(policy, dict) or not re.fullmatch(r"[a-f0-9]{64}", policy.get("key", "")):
        raise ValueError("The enrolled submission policy is invalid.")
    return policy


@contextmanager
def policy_lock(control, lock_name):
    # A permanent lock file serializes concurrent enables across login nodes. Exclusive
    # flock on NFS needs a descriptor opened for writing.
    import fcntl

    lock = control / lock_name
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(lock, flags, 0o600), "wb") as guard:
        attrs = os.fstat(guard.fileno())
        if not stat.S_ISREG(attrs.st_mode) or attrs.st_uid != os.getuid() or attrs.st_mode & 0o077:
            raise ValueError("Expected a private submission policy lock.")
        fcntl.flock(guard, fcntl.LOCK_EX)
        yield


def enable_submit():
    control = checked_control()
    with policy_lock(control, ".submit-minimum.lock"):
        policy = json.loads(private_read(control / MARKER))
        expected = enrolled_submission(policy)
        root = Path(policy["work_root"])
        check_root(root)
        expected.update(submission_wrapper(root))
        marker = control / SUBMIT_MARKER
        try:
            current = json.loads(private_read(marker))
        except FileNotFoundError:
            current = {}
        if not isinstance(current, dict):
            raise ValueError("The enrolled submission policy is invalid.")
        if current.get("attempt") == expected["attempt"]:
            if any(current.get(k) != v for k, v in expected.items()) or not re.fullmatch(
                r"[a-f0-9]{64}", current.get("key", "")
            ):
                raise ValueError("The enrolled submission wrapper or policy has changed.")
        else:
            atomic_write(marker, json.dumps({**expected, "key": secrets.token_hex(32)}).encode())
            with open_directory(control, readable=True) as directory:
                os.fsync(directory)
    return expected["attempt"]


def scheduler_output(args, cwd):
    """Keep both streams bounded, including when a descendant inherits a pipe."""
    deadline = time.monotonic() + SUBMIT_TIMEOUT
    with subprocess.Popen(
        args,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    ) as process:
        try:
            outputs = [bytearray(), bytearray()]
            with selectors.DefaultSelector() as selector:
                for i, pipe in enumerate((process.stdout, process.stderr)):
                    selector.register(pipe, selectors.EVENT_READ, outputs[i])
                size = 0
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ValueError("Submission wrapper timed out.")
                    for event, _ in selector.select(remaining):
                        block = os.read(event.fd, 16_384)
                        size += len(block)
                        if size > OUTPUT_LIMIT:
                            raise ValueError("Submission wrapper output exceeded its limit.")
                        if block:
                            event.data.extend(block)
                        else:
                            selector.unregister(event.fileobj)
            process.wait(timeout=max(0, deadline - time.monotonic()))
            return tuple(bytes(output) for output in outputs)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise


def wrapper_said(stdout, stderr):
    """The end of what the submission wrapper printed, on one line of printable ASCII, short
    enough for its receipt."""
    text = (stdout + b" " + stderr).decode("ascii", errors="replace")
    printable = "".join(c if " " <= c <= "~" else " " for c in text)
    said = " ".join(printable.split())[-WRAPPER_SAID:]
    return " It printed: " + said if said else " It printed nothing."


def scheduler_outcome(stdout, stderr):
    # Only the site's exact Slurm receipt on stdout identifies an accepted job. The
    # wrapper may exit zero on sbatch failure, so process exit status is insufficient.
    lines = stdout.splitlines()
    receipts = [line for line in lines if line.startswith(b"Submitted batch job")]
    prefix = b"sbatch: error: Batch job submission failed: "
    failures = [
        line[len(prefix) :] for line in lines + stderr.splitlines() if line.startswith(prefix)
    ]
    stderr_receipt = any(line.startswith(b"Submitted batch job") for line in stderr.splitlines())
    if len(receipts) == 1 and not failures and not stderr_receipt:
        match = re.fullmatch(rb"Submitted batch job ([1-9][0-9]{0,19})", receipts[0])
        if match:
            return "submitted", match[1].decode("ascii"), None
    # sbatch also uses this prefix for transport failures after sending a request.
    # Classify only recognized scheduler refusals as definitive.
    if (
        not receipts
        and not stderr_receipt
        and failures
        and all(SLURM_REFUSAL.match(message) for message in failures)
    ):
        detail = "Slurm reported that batch job submission failed."
        return "rejected", None, detail + wrapper_said(stdout, stderr)
    detail = "The wrapper did not return one unambiguous Slurm receipt."
    return "uncertain", None, detail + wrapper_said(stdout, stderr)


def prepared_snapshot(folder, name, control, record):
    if private_read(control / (record["attempt"] + ".done")) != record["revision"].encode():
        raise ValueError("Missing a matching preparation receipt.")
    with open_directory(folder) as directory:
        data = read_file(Path("/proc/self/fd") / str(directory) / name)
    if digest(data) != record["revision"]:
        raise ValueError("The prepared input changed. Review a new preparation.")
    return data


def stage_and_submit(folder, name, data, wrapper, checkpoint=None, resources=RESOURCES):
    # Hold the directories by descriptor across staging and launch. A pre-existing
    # directory (including a link or matching checkpoint) consumes this claim safely.
    try:
        with open_directory(folder, readable=True) as parent:
            attrs = os.fstat(parent)
            if attrs.st_uid != os.getuid() or attrs.st_mode & 0o022:
                return "rejected", None, "The preparation directory must be operator-controlled."
            os.mkdir("submission", mode=0o700, dir_fd=parent)
            fd = os.open("submission", os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=parent)
            try:
                cwd = Path("/proc/self/fd") / str(fd)
                files = [(name, data)]
                if checkpoint is not None:
                    files.append(checkpoint)
                for filename, contents in files:
                    with (cwd / filename).open("xb") as stream:
                        stream.write(contents)
                        stream.flush()
                        os.fsync(stream.fileno())
                os.fsync(fd)
                os.fsync(parent)
                args = [
                    wrapper,
                    name,
                    "-n",
                    str(resources["nodes"]),
                    "-c",
                    str(resources["cores"]),
                    "-t",
                    str(resources["hours"]),
                ]
                try:
                    return scheduler_outcome(*scheduler_output(args, cwd))
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    return "uncertain", None, "The wrapper did not return a verifiable receipt."
            finally:
                os.close(fd)
    except OSError:
        return "rejected", None, "Could not stage the approved input in a fresh directory."


def authorize_minimum(request, expected, enabled):
    if any(type(enabled.get(k)) is not type(v) or enabled[k] != v for k, v in expected.items()):
        raise ValueError("Submission is not enabled for this preparation.")
    keys = {"operation", "attempt", "revision"}
    submit = request["operation"] == "submit_minimum"
    if not submit and request["operation"] != "minimum_status":
        raise ValueError("Unsupported minimum operation.")
    if submit:
        keys = keys.union(RESOURCES, {"signature"})
    if set(request) != keys or any(
        type(request[k]) is not type(expected[k]) or request[k] != expected[k]
        for k in keys - {"operation", "signature"}
    ):
        raise ValueError("Request must match the enrolled attempt, input revision and resources.")
    if submit:
        verify_signature(request, enabled["key"])
    return submit


def verify_signature(request, key):
    signed = {k: v for k, v in request.items() if k != "signature"}
    payload = json.dumps(signed, sort_keys=True, separators=(",", ":")).encode()
    mac = hmac.digest(bytes.fromhex(key), payload, "sha256").hex()
    supplied = request["signature"]
    if (
        not isinstance(supplied, str)
        or not re.fullmatch(r"[a-f0-9]{64}", supplied)
        or not hmac.compare_digest(mac, supplied)
    ):
        raise ValueError("Invalid submission authorization.")


def claimed_outcome(claim):
    """What a claim with no receipt says, or None when there is no claim: the wrapper may still
    be at work while the claim is fresh (D345). Never that nothing was submitted."""
    try:
        age = abs(time.time() - os.lstat(claim).st_mtime)
    except FileNotFoundError:
        return None
    detail = UNDER_WAY if age < SUBMISSION_TAKES else CLAIMED
    return {"state": "uncertain", "job_id": None, "detail": detail}


def saved_outcome(receipt, claim):
    uncertain = {"state": "uncertain", "job_id": None, "detail": CLAIMED}
    try:
        stored = json.loads(private_read(receipt))
    except FileNotFoundError:
        return claimed_outcome(claim)
    except (OSError, ValueError):
        return uncertain
    # D320d: a node receipt also names its investigation and node; older receipts lack them
    if not isinstance(stored, dict) or stored.keys() - RECEIPT_IDS != {"state", "job_id", "detail"}:
        return uncertain
    stored = {k: stored[k] for k in ("state", "job_id", "detail")}
    if stored["detail"] is not None and not isinstance(stored["detail"], str):
        return uncertain
    if stored["state"] == "submitted":
        if not isinstance(stored["job_id"], str) or not re.fullmatch(
            r"[1-9][0-9]{0,19}", stored["job_id"]
        ):
            return uncertain
    elif stored["state"] not in ("rejected", "uncertain") or stored["job_id"] is not None:
        return uncertain
    return stored


def minimum_operation(request, policy):
    control = checked_control()
    if json.loads(private_read(control / MARKER)) != policy:
        raise ValueError("The preparation enrollment changed.")
    expected = enrolled_submission(policy)
    enabled = submit_policy(control / SUBMIT_MARKER)
    submit = authorize_minimum(request, expected, enabled)

    attempt = expected["attempt"]
    root = Path(policy["work_root"])
    folder = root / ("prepare-" + attempt)
    record = {**expected, "directory": str(folder / "submission"), "job_id": None, "detail": None}
    receipt = control / (attempt + ".submit.done")
    claim = control / (attempt + ".submit.claim")
    stored = saved_outcome(receipt, claim)
    if stored is not None:
        return {**record, **stored}
    check_root(root)
    name = policy["stem"] + ".inp"
    data = prepared_snapshot(folder, name, control, record)
    if not submit:
        return {**record, "state": "prepared"}
    pin = submission_wrapper(root)
    if any(enabled.get(k) != v for k, v in pin.items()):
        raise ValueError("The enrolled submission wrapper has changed.")
    with policy_lock(control, ".submit-node.lock"):
        refuse_paused(control)  # D312e: the operator's test jobs too
        return claim_and_submit(record, receipt, claim, folder, name, data, pin["wrapper"])


def claim_and_submit(
    record, receipt, claim, folder, name, data, wrapper, checkpoint=None, resources=RESOURCES,
    ids=None,
):  # fmt: skip
    """`ids` (D320d): a node job's investigation and node IDs, kept in its claim and receipt."""
    with open_directory(claim.parent, readable=True) as directory:
        try:
            fd = os.open(claim.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        except FileExistsError:
            return {**record, **saved_outcome(receipt, claim)}
        try:
            if ids:
                os.write(fd, json.dumps(ids).encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(directory)
        state, job_id, detail = stage_and_submit(folder, name, data, wrapper, checkpoint, resources)
        outcome = {"state": state, "job_id": job_id, "detail": detail}
        try:
            atomic_write(receipt, json.dumps({**outcome, **(ids or {})}).encode())
        except OSError as exc:
            return {**record, **without_receipt(outcome, exc)}
        with suppress(OSError):  # the receipt is written and answers from now on
            os.fsync(directory)
    return {**record, **outcome}


def without_receipt(outcome, error):
    """D345: the answer when the wrapper ran but its receipt could not be written: the job may
    run, so it is uncertain, with the Slurm job ID in words, for no receipt proves it."""
    said = outcome["detail"] or ""
    if outcome["job_id"]:
        said = (
            "Slurm accepted the job as " + outcome["job_id"] + ", so it may be waiting or running "
            "on Saga, but Chembook cannot follow it."
        )  # fmt: skip
    why = " The receipt could not be written (" + (error.strerror or str(error)) + ")."
    return {"state": "uncertain", "job_id": None, "detail": (said + why).strip()}


def review_bytes(review):
    return (
        json.dumps(review, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()


def validate_ts_review(review):
    fields = {
        "format",
        "parent_job_id",
        "parent_stem",
        "input_name",
        "checkpoint_name",
        "input_sha256",
        "checkpoint_sha256",
        "output_sha256",
        "freeze_distance",
        "mode_index",
        "frequency_cm1",
        "bond_projection",
        "alignment",
    }
    stem = r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}"
    if not isinstance(review, dict) or set(review) != fields:
        raise ValueError("Expected the complete archived TS review.")
    strings = {
        "parent_job_id": r"[1-9][0-9]{0,19}",
        "parent_stem": stem,
        "input_name": stem + r"\.inp",
        "input_sha256": r"[0-9a-f]{64}",
        "output_sha256": r"[0-9a-f]{64}",
        "checkpoint_sha256": r"[0-9a-f]{64}",
    }
    if (
        review["format"] != "chembook3d-saga-ts-v1"
        or any(
            not isinstance(review[k], str) or not re.fullmatch(v, review[k])
            for k, v in strings.items()
        )
        or review["checkpoint_name"] != review["input_name"][:-4] + ".fchk.gz"
    ):
        raise ValueError("Invalid archived TS review identity or checkpoint basename.")
    pair = review["freeze_distance"]
    if (
        not isinstance(pair, list)
        or len(pair) != 2
        or any(type(atom) is not int or atom < 1 for atom in pair)
        or pair[0] == pair[1]
        or type(review["mode_index"]) is not int
        or review["mode_index"] < 1
        or any(
            type(review[k]) not in (int, float)
            or not -sys.float_info.max <= review[k] <= sys.float_info.max
            for k in ("frequency_cm1", "bond_projection", "alignment")
        )
        or review["frequency_cm1"] >= 0
        or not 0 <= review["alignment"] <= 1
    ):
        raise ValueError("Invalid frozen atom pair or imaginary-mode evidence.")


def ts_checkpoint_directives(data, input_name, counts=(2,)):
    # Scientific route/geometry/mode checks run on the workstation. Here enforce
    # the receiving basename before allowing a site wrapper to use the archive. A node's TS
    # child may be its optimization alone, with Freq on its route (D279d).
    text = data.decode("utf-8").replace("\r\n", "\n")
    steps = re.split(r"^[ \t]*--link1--[ \t]*$", text, flags=re.I | re.M)
    if len(steps) not in counts:
        raise ValueError("Expected two linked TS input steps.")
    for step in steps:
        directives = [line.strip() for line in step.splitlines() if line.lstrip().startswith("%")]
        checks = []
        for directive in directives:
            key, _, value = directive.partition("=")
            if key.lower() == "%chk":
                checks.append(value)
            elif not re.fullmatch(
                r"%(?:nproc(?:shared)?=[1-9]\d*|mem=[1-9]\d*(?:[kmgt][bw])?)", directive, re.I
            ):
                raise ValueError("Unsupported TS input directive.")
        if checks != [input_name[:-4]]:
            raise ValueError("Both TS steps must use the receiving checkpoint basename.")


def ts_bundle(directory, private=False):
    with open_directory(directory) as fd:
        path = Path("/proc/self/fd") / str(fd)
        read = private_read if private else read_file
        manifest = read(path / "review.json", 4096)
        review = json.loads(manifest, object_pairs_hook=distinct_fields)
        validate_ts_review(review)
        if manifest != review_bytes(review):
            raise ValueError("Expected the canonical archived TS review.")
        data = read(path / "child.inp", LIMIT)
        checkpoint = read(path / "parent.fchk.gz", CHECKPOINT_LIMIT)
    if digest(data) != review["input_sha256"] or digest(checkpoint) != review["checkpoint_sha256"]:
        raise ValueError("The archived TS input or checkpoint differs from the review.")
    ts_checkpoint_directives(data, review["input_name"])
    return review, data, checkpoint


def retired_ts_path(control, attempt):
    if not isinstance(attempt, str) or not re.fullmatch(r"[0-9a-f]{32}", attempt):
        raise ValueError("Invalid TS attempt.")
    return control / ("ts-" + attempt + ".retired.json")


def retire_ts(control, current):
    """Keep the outgoing enrollment for status only: its fields and key digest, never its key."""
    path = retired_ts_path(control, current.get("attempt"))
    if any(k not in current for k in TS_RETIRED_FIELDS):
        raise ValueError("Invalid TS enrollment.")
    retired = {k: current[k] for k in TS_RETIRED_FIELDS}
    retired.update(key_id=digest(bytes.fromhex(current["key"])), retired=True)
    if os.path.lexists(path):
        # Only an interrupted replacement leaves this record beside its own marker.
        if retired_ts_policy(control, current["attempt"]) != retired:
            raise ValueError("A different retired record exists for this TS attempt.")
        return
    atomic_write(path, json.dumps(retired).encode())
    with open_directory(control, readable=True) as directory:
        os.fsync(directory)


def retired_ts_policy(control, attempt):
    try:
        retired = json.loads(
            private_read(retired_ts_path(control, attempt)), object_pairs_hook=distinct_fields
        )
    except FileNotFoundError:
        raise ValueError("Request must match the enrolled TS review and resources.") from None
    if (
        not isinstance(retired, dict)
        or set(retired) != {*TS_RETIRED_FIELDS, "key_id", "retired"}
        or retired["retired"] is not True
        or retired["attempt"] != attempt
        or not isinstance(retired["key_id"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", retired["key_id"])
    ):
        raise ValueError("Invalid retired TS enrollment.")
    return retired


def enroll_ts(source, replace=False):
    control = checked_control()
    review, data, checkpoint = ts_bundle(source.absolute())
    with policy_lock(control, ".submit-ts.lock"):
        minimum = private_read(control / MARKER)
        policy = json.loads(minimum)
        enrolled_submission(policy)
        root = Path(policy["work_root"])
        check_root(root)
        expected = {
            "work_root": str(root),
            "minimum_attempt": policy["attempt"],
            "minimum_sha256": digest(minimum),
            "revision": review["input_sha256"],
            "checkpoint_sha256": review["checkpoint_sha256"],
            "review_sha256": digest(review_bytes(review)),
            **RESOURCES,
            **submission_wrapper(root),
        }
        marker = control / TS_MARKER
        if os.path.lexists(marker):
            current = submit_policy(marker)
            if current.get("minimum_attempt") == expected["minimum_attempt"]:
                if not re.fullmatch(r"[0-9a-f]{32}", current.get("attempt", "")):
                    raise ValueError("Invalid TS enrollment.")
                if any(current.get(k) != v for k, v in expected.items()):
                    if not replace:
                        raise ValueError(
                            "A different TS pair or wrapper is enrolled for this pilot. "
                            "Run enroll-ts with --replace to retire it."
                        )
                    # D270: the old attempt stays readable for status and loses its key.
                    retire_ts(control, current)
                else:
                    # Retrying enrollment cannot repair or replace an existing authorization.
                    original, _, _ = ts_bundle(control / ("ts-" + current["attempt"]), private=True)
                    if review != original:
                        raise ValueError("The enrolled TS review changed.")
                    return current["attempt"]
        attempt = secrets.token_hex(16)
        folder = control / ("ts-" + attempt)
        folder.mkdir(mode=0o700)
        for name, contents in (
            ("child.inp", data),
            ("parent.fchk.gz", checkpoint),
            ("review.json", review_bytes(review)),
        ):
            atomic_write(folder / name, contents)
        with open_directory(folder, readable=True) as directory:
            os.fsync(directory)
        marker_bytes = json.dumps({**expected, "attempt": attempt, "key": secrets.token_hex(32)})
        atomic_write(marker, marker_bytes.encode())
        with open_directory(control, readable=True) as directory:
            os.fsync(directory)
    return attempt


def authorize_ts(request, enabled):
    identity = {k: enabled[k] for k in TS_IDENTITY}
    if (
        not re.fullmatch(r"[0-9a-f]{32}", identity["attempt"])
        or any(not re.fullmatch(r"[0-9a-f]{64}", identity[k]) for k in TS_IDENTITY[1:])
        or any(type(enabled.get(k)) is not int or enabled[k] != v for k, v in RESOURCES.items())
    ):
        raise ValueError("Invalid TS enrollment.")
    operation = request["operation"]
    if operation not in ("prepare_ts", "ts_status", "submit_ts"):
        raise ValueError("Unsupported TS operation.")
    expected = dict(identity, operation=operation)
    if operation == "submit_ts":
        expected.update(RESOURCES)
        if "signature" not in request:
            raise ValueError("Missing TS submission authorization.")
        expected["signature"] = request["signature"]
    if set(request) != set(expected) or any(
        type(request[k]) is not type(v) or request[k] != v for k, v in expected.items()
    ):
        raise ValueError("Request must match the enrolled TS review and resources.")
    if operation == "submit_ts":
        verify_signature(request, enabled["key"])
    return identity


def prepare_ts_snapshot(folder, name, data, done, identity):
    with policy_lock(done.parent, ".submit-ts.lock"):
        if not os.path.lexists(done):
            with open_directory(folder.parent, readable=True) as parent:
                os.mkdir(folder.name, 0o700, dir_fd=parent)
                fd = os.open(
                    folder.name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent
                )
                try:
                    atomic_write(Path("/proc/self/fd") / str(fd) / name, data)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.fsync(parent)
            atomic_write(done, identity["revision"].encode())
            with open_directory(done.parent, readable=True) as directory:
                os.fsync(directory)


def ts_operation(request, policy):
    control = checked_control()
    if not os.path.lexists(control / TS_MARKER):
        raise ValueError("The operator has not enrolled a Saga TS replay.")
    enabled = submit_policy(control / TS_MARKER)
    operation = request["operation"]
    retired = request.get("attempt") != enabled.get("attempt")
    if retired:
        # D270: an attempt the operator replaced answers status only, without its key.
        if operation != "ts_status":
            if os.path.lexists(retired_ts_path(control, request.get("attempt"))):
                raise ValueError(
                    "The operator retired this TS attempt. It cannot be prepared or submitted; "
                    "use get_prepared_job for its status."
                )
            raise ValueError("Request must match the enrolled TS review and resources.")
        enabled = retired_ts_policy(control, request["attempt"])
    minimum = private_read(control / MARKER)
    root = Path(policy["work_root"])
    if (
        json.loads(minimum) != policy
        or digest(minimum) != enabled.get("minimum_sha256")
        or enabled.get("work_root") != str(root)
    ):
        raise ValueError("The TS replay belongs to a different minimum enrollment.")
    check_root(root)
    identity = authorize_ts(request, enabled)
    attempt = identity["attempt"]
    folder = root / ("ts-" + attempt)
    record = {
        **identity,
        **RESOURCES,
        "directory": str(folder / "submission"),
        "job_id": None,
        "detail": None,
    }
    claim = control / ("ts-" + attempt + ".submit.claim")
    receipt = control / ("ts-" + attempt + ".submit.done")
    stored = saved_outcome(receipt, claim)
    if stored is not None:
        if operation == "prepare_ts":
            raise ValueError(
                "Submission has already been claimed. Use get_prepared_job for " + attempt
            )
        return {**record, **stored}
    if retired:
        return {
            **record,
            "state": "rejected",
            "detail": "Retired by the operator before submission.",
        }
    review, data, checkpoint = ts_bundle(control / ("ts-" + attempt), private=True)
    if (
        digest(review_bytes(review)) != identity["review_sha256"]
        or review["input_sha256"] != identity["revision"]
        or review["checkpoint_sha256"] != identity["checkpoint_sha256"]
    ):
        raise ValueError("The private TS bundle differs from the enrollment.")
    name = review["input_name"]
    done = control / ("ts-" + attempt + ".done")
    if operation == "prepare_ts":
        prepare_ts_snapshot(folder, name, data, done, identity)
    if private_read(done) != identity["revision"].encode():
        raise ValueError("Missing a matching TS preparation receipt.")
    with open_directory(folder) as directory:
        snapshot = read_file(Path("/proc/self/fd") / str(directory) / name)
    if digest(snapshot) != identity["revision"]:
        raise ValueError("The prepared TS input has changed.")
    if operation == "prepare_ts":
        return {
            **identity,
            "state": "prepared",
            "directory": str(folder),
            "input_name": name,
            "input": snapshot.decode("utf-8"),
            "review": review,
        }
    if operation == "ts_status":
        return {**record, "state": "prepared"}
    pin = submission_wrapper(root)
    if any(enabled.get(k) != v for k, v in pin.items()):
        raise ValueError("The enrolled submission wrapper has changed.")
    # A replacement retires the attempt under this lock, so it cannot slip between the
    # authorization above and the claim (D270).
    with policy_lock(control, ".submit-ts.lock"), policy_lock(control, ".submit-node.lock"):
        refuse_paused(control)  # D312e: the operator's test jobs too
        if submit_policy(control / TS_MARKER) != enabled:
            raise ValueError("The operator changed the TS enrollment. Check the attempt status.")
        return claim_and_submit(
            record,
            receipt,
            claim,
            folder,
            name,
            snapshot,
            pin["wrapper"],
            (review["checkpoint_name"], checkpoint),
        )


# ---------- D271: one node request, prepared from the agent's XYZ (05 §9) ----------
# The operator enrolls the project's job descriptions once by name and SHA-256. The agent
# supplies only a flat XYZ in the geometries directory, the node's charge and multiplicity,
# and optionally one to four bonds, angles or dihedrals to freeze (D302). The pinned generator
# writes the input, and every check below runs here, independently of the workstation.

NODE_KINDS = {"parent": "minimum", "child": "ts", "sp": "sp", "scan": "minimum"}
NODE_LIMITS = {"parent": 2, "child": 2}  # Starts per node request (D271c)
# D272f: a node request also starts at most 2 single points, each on a verified geometry. Kept
# apart from NODE_LIMITS, which the enrollment pins, so an enrollment without one stays valid.
# D277c: and at most 2 relaxed scans, beside the parents, children and single points.
START_LIMITS = {**NODE_LIMITS, "sp": 2, "scan": 2}
PLURAL = {"parent": "constrained parents", "child": "TS children", "sp": "single points",
          "scan": "relaxed scans"}  # fmt: skip
REQUIRED_JOBS = {"minimum", "ts"}  # the SP job description (D272f) is enrolled when needed
# D272f: a single point's steps neither move the geometry nor compute frequencies.
MOVES = {"OPT", "FREQ", "IRC", "IRCMAX", "SCAN", "ADMP", "BOMD"}
BOHR = 0.529177210903  # angstrom (CODATA 2018), the unit of a formatted checkpoint's coordinates
SYMBOLS = (
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As "
    "Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu "
    "Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn"
).split()
STAGES = ("SP", "SP", "STABLE", "OPT", "FREQ")
LINK1 = r"^[ \t]*--link1--[ \t]*$"
JD_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\.jd")
HEX32 = re.compile(r"[0-9a-f]{32}")
HEX64 = re.compile(r"[0-9a-f]{64}")


BUILDER = "tools/scripts/submit_all_DFT.sh"  # D279: the default input builder, in the home
BUILDER_LOG = "builder.log"  # D279c: the builder's own messages, in the attempt folder
BUILDER_LOG_LIMIT = 65_536
BUILDER_TIMEOUT = 90
BUILDER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}")  # as each review shows it
BUILDER_KINDS = {"minimum": "parent", "ts": "child", "sp": "sp"}  # job description -> node kind
# D279e: the built-in test geometry, a neutral singlet (tests/fixtures/gaussian/water-pilot.xyz)
WATER = [("O", [0.0, 0.0, 0.0]), ("H", [0.757, 0.0, 0.586]), ("H", [-0.757, 0.0, 0.586])]
TEST_STEM = "builder-test"


def project_tools(root):
    """The operator's job directory beside the pilot and the generator in the home."""
    descriptions = root.parent / "jobdescriptions"
    if descriptions.is_symlink():
        raise ValueError("The reference and job directories must not be links.")
    generator = Path.home() / BUILDER
    if root in generator.resolve(strict=True).parents:
        raise ValueError("The generator must be installed outside the pilot.")
    return descriptions, generator


def read_node_marker(control):
    """`.submit-node.json`, or None: the enrolled builder (D279b) and, once enroll-jobs ran, the
    job descriptions, limits, wrapper and key."""
    path = control / NODE_MARKER
    if not os.path.lexists(path):
        return None
    marker = json.loads(private_read(path))
    if (
        not isinstance(marker, dict)
        or ("builder" in marker and not isinstance(marker["builder"], str))
        or not isinstance(marker.get("generator_sha256"), str)
        or not HEX64.fullmatch(marker["generator_sha256"])
    ):
        raise ValueError("The node job enrollment is invalid.")
    return marker


def enrolled_builder(root, enabled):
    """D279f: the pinned input builder and its digest, checked again before every preparation.
    An enrolled script passes the wrapper's trust checks; without an enrollment it is the
    default generator, checked as before D279."""
    path = enabled.get("builder")
    if path is None:
        generator = project_tools(root)[1]
        if digest(read_file(generator)) != enabled["generator_sha256"]:
            raise ValueError("The generator changed since the job descriptions were enrolled.")
        return str(generator)
    found = trusted_executable(Path(path), root, "input builder")
    if str(found) != path or digest(read_file(found, FILE_LIMIT)) != enabled["generator_sha256"]:
        raise ValueError(
            "The input builder " + path + " changed since it was enrolled. Ask the operator to "
            "enroll it again (saga_prepare.py enroll-builder)."
        )
    return path


def builder_name(command):
    return Path(command[0]).name


def builder_env(kind, charge, multiplicity, values):
    """D279c: the fixed variables a builder gets on top of the helper's own environment."""
    env = dict(os.environ)
    env.update(
        CHEMBOOK_KIND=NODE_KINDS[kind],
        CHEMBOOK_CHARGE=str(charge),
        CHEMBOOK_MULTIPLICITY=str(multiplicity),
        CHEMBOOK_NODES=str(values["nodes"]),
        CHEMBOOK_CORES=str(values["cores"]),
        CHEMBOOK_HOURS=str(values["hours"]),
    )
    return env


def builder_output(command, folder, env):
    """Run the builder with no input stream; keep its first 64 KiB of messages. Returns the
    messages and the exit status, or None when it ran past its 90 s."""
    deadline = time.monotonic() + BUILDER_TIMEOUT
    log = bytearray()
    with subprocess.Popen(
        command,
        cwd=str(folder),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    ) as process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while selector.get_map() and time.monotonic() < deadline:
                    if process.poll() is not None:  # a descendant may keep the pipe open
                        deadline = min(deadline, time.monotonic() + 2)
                    for event, _ in selector.select(max(0, min(0.5, deadline - time.monotonic()))):
                        block = os.read(event.fd, 16_384)
                        if not block:
                            selector.unregister(event.fileobj)
                        log.extend(block[: max(0, BUILDER_LOG_LIMIT - len(log))])
            status = process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            status = None
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    return bytes(log), status


def run_builder(folder, command, name, atoms, env):
    """D279c: write the XYZ from the parsed atoms, with its stem as the comment line, so no
    agent text reaches the builder; run `BUILDER JOB_FILE NAME.xyz nosub` once in the folder;
    keep its messages in builder.log; read NAME.inp. Returns the input text and the XYZ."""
    stem = name[:-4]
    xyz = xyz_text(atoms, stem)
    with (folder / name).open("xb") as stream:
        stream.write(xyz)
    log, status = builder_output(command + [name, "nosub"], folder, env)
    path = folder / BUILDER_LOG
    if os.path.lexists(path):
        path.unlink()
    with os.fdopen(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(log)
    where = " Inspect " + BUILDER_LOG + " (and the builder's own log, such as the .accLog of "
    where += Path(BUILDER).name + ") in " + str(folder)
    if status is None:
        raise ValueError("The input builder did not finish within 90 s." + where)
    if status:
        raise ValueError("The input builder failed with exit status " + str(status) + "." + where)
    try:
        data = read_file(folder / (stem + ".inp"))
    except FileNotFoundError:
        raise ValueError("The input builder wrote no " + stem + ".inp." + where) from None
    try:
        return data.decode("utf-8"), xyz
    except UnicodeDecodeError:
        raise ValueError("The generated input is not UTF-8 text." + where) from None


def check_built(kind, text, atoms, stem, charge, multiplicity):
    """The checks a preparation of this kind applies to the builder's input, on their own: for
    the enrollment test (D279e)."""
    if kind == "parent":
        check_node_input(text, atoms, stem, charge, multiplicity)
        freeze_coordinates(text, ["B 1 2 F"])  # the freeze and a scan edit the optimization step
    elif kind == "child":
        check_node_input(text, atoms, stem, charge, multiplicity, ts=True)  # from a scan's top
        child_input(text, stem, charge, multiplicity)  # from a parent's checkpoint
    else:
        check_sp_input(text, atoms, stem, charge, multiplicity)


def try_builder(control, root, command, jobs, test):
    """D279e: run the builder once per enrolled job description in a temporary folder on the
    test geometry and apply a preparation's checks; nothing is submitted. Refuses with the
    reason and keeps the folder when one fails."""
    descriptions = project_tools(root)[0]
    atoms, charge, multiplicity = test
    settings = read_resources(control)
    for kind, job in sorted(jobs.items()):
        node_kind = BUILDER_KINDS[kind]
        folder = Path(tempfile.mkdtemp(prefix="chembook3d-builder-test-"))
        try:
            data = read_file(descriptions / job["name"])
            if digest(data) != job["sha256"]:
                raise ValueError(
                    "The enrolled job description " + job["name"] + " changed: enroll the job "
                    "descriptions again (enroll-jobs)."
                )  # fmt: skip
            env = builder_env(node_kind, charge, multiplicity, kind_resources(settings, node_kind))
            text, _ = run_builder(
                folder, command + [str(descriptions / job["name"])], TEST_STEM + ".xyz", atoms, env
            )
            check_built(node_kind, text, atoms, TEST_STEM, charge, multiplicity)
        except ValueError as exc:
            raise ValueError(
                "The input builder failed its test with " + job["name"] + " (" + kind + "): "
                + str(exc) + " Nothing was enrolled; the test ran in " + str(folder) + ". To "
                "test on a geometry of your own, add --test FILE.xyz CHARGE MULTIPLICITY."
            ) from None  # fmt: skip
        shutil.rmtree(str(folder))


def trial_geometry(args):
    """`--test FILE.xyz CHARGE MULTIPLICITY` from the command line, or the built-in water."""
    if not args:
        return WATER, 0, 1
    if len(args) != 4 or args[0] != "--test":
        raise ValueError("Give a test geometry as --test FILE.xyz CHARGE MULTIPLICITY.")
    try:
        charge, multiplicity = int(args[2], 10), int(args[3], 10)
    except ValueError:
        raise ValueError(
            "Give the test geometry's charge and multiplicity as whole numbers."
        ) from None
    if not -20 <= charge <= 20 or not 1 <= multiplicity <= 20:
        raise ValueError("Give a charge from -20 to 20 and a multiplicity from 1 to 20.")
    return parse_xyz(read_file(Path(args[1]), FILE_LIMIT)), charge, multiplicity


def enrollment_root(control):
    try:
        policy = json.loads(private_read(control / MARKER))
    except FileNotFoundError:
        raise ValueError(
            "Enroll the work folder first: saga_prepare.py init /cluster/projects/.../FOLDER"
        ) from None
    node_enrollment(policy)
    root = Path(policy["work_root"])
    check_root(root)
    return policy, root


def enroll_builder(*args):
    """Operator command (D279b): `enroll-builder PATH [--test FILE.xyz CHARGE MULTIPLICITY]`
    pins a script as the input builder of node jobs after the wrapper's trust checks and a test
    on every enrolled job description; `enroll-builder default` goes back to the default
    generator; `enroll-builder` alone shows what is enrolled."""
    control = checked_control()
    with policy_lock(control, ".submit-node.lock"):
        marker = read_node_marker(control)
        _, root = enrollment_root(control)
        if not args:
            if marker is None or "builder" not in marker:
                path, how = Path.home() / BUILDER, "the default; none enrolled with enroll-builder"
            else:
                path, how = Path(marker["builder"]), "enrolled"
            found = {"builder": str(path), "how": how, "jobs": (marker or {}).get("jobs", {})}
            if marker is not None:
                found["sha256"] = marker["generator_sha256"]
                try:
                    enrolled_builder(root, marker)
                except (OSError, ValueError) as exc:
                    found["problem"] = str(exc)
            return found
        test = trial_geometry(args[1:])
        default = args[0] == "default"
        if default:
            path = project_tools(root)[1].resolve(strict=True)
        else:
            path = trusted_executable(Path(args[0]).expanduser(), root, "input builder")
            if not BUILDER_NAME.fullmatch(path.name):
                raise ValueError(
                    "Name the builder with letters, digits, dots, dashes and underscores only."
                )
        sha = digest(read_file(path, FILE_LIMIT))
        jobs = (marker or {}).get("jobs", {})
        try_builder(control, root, [str(path)], jobs, test)
        updated = {k: v for k, v in (marker or {}).items() if k != "builder"}
        if not default:
            updated["builder"] = str(path)
        updated["generator_sha256"] = sha
        atomic_write(control / NODE_MARKER, json.dumps(updated).encode())
        with open_directory(control, readable=True) as directory:
            os.fsync(directory)
    return {"builder": str(path), "how": "the default" if default else "enrolled",
            "sha256": sha, "jobs": jobs}  # fmt: skip


def enroll_jobs(minimum, ts, sp=None, test=None):
    """Operator command: pin the project minimum and TS job descriptions (D271d) and, when
    named, the single-point one (D272f), after testing the input builder on each (D279e)."""
    control = checked_control()
    with policy_lock(control, ".submit-node.lock"):
        policy, root = enrollment_root(control)
        descriptions = project_tools(root)[0]
        marker = read_node_marker(control) or {}
        if "builder" in marker:
            command = [enrolled_builder(root, marker)]
            sha = marker["generator_sha256"]
        else:
            generator = project_tools(root)[1]
            command, sha = [str(generator)], digest(read_file(generator))
        jobs = {}
        named = [("minimum", minimum), ("ts", ts)] + ([("sp", sp)] if sp is not None else [])
        for kind, name in named:
            if not JD_NAME.fullmatch(name):
                raise ValueError("Name a .jd file in the jobdescriptions directory: " + name)
            jobs[kind] = {"name": name, "sha256": digest(read_file(descriptions / name))}
        try_builder(control, root, command, jobs, test or (WATER, 0, 1))
        # Prepared attempts keep their reviewed bytes, so re-enrollment keeps the key.
        key = marker.get("key")
        if not isinstance(key, str) or not HEX64.fullmatch(key):
            key = secrets.token_hex(32)
        enabled = {
            "work_root": str(root),
            "minimum_attempt": policy["attempt"],
            "jobs": jobs,
            **({"builder": marker["builder"]} if "builder" in marker else {}),
            "generator_sha256": sha,
            "limits": NODE_LIMITS,
            **submission_wrapper(root),
            "key": key,
        }
        atomic_write(control / NODE_MARKER, json.dumps(enabled).encode())
        with open_directory(control, readable=True) as directory:
            os.fsync(directory)
    return jobs


def node_policy(control, policy):
    enabled = read_node_marker(control)
    if enabled is None or "jobs" not in enabled:
        raise ValueError("The operator has not enrolled the project job descriptions.")
    jobs = enabled.get("jobs")
    if (
        not isinstance(enabled.get("key"), str)
        or not HEX64.fullmatch(enabled["key"])
        or enabled.get("work_root") != policy["work_root"]
        or enabled.get("minimum_attempt") != policy["attempt"]
        or not isinstance(jobs, dict)
        or set(jobs) not in (REQUIRED_JOBS, REQUIRED_JOBS | {"sp"})
        or any(
            not isinstance(job, dict)
            or set(job) != {"name", "sha256"}
            or not isinstance(job["name"], str)
            or not JD_NAME.fullmatch(job["name"])
            or not isinstance(job["sha256"], str)
            or not HEX64.fullmatch(job["sha256"])
            for job in jobs.values()
        )
        # D278: an enrollment from before set-resources pinned 1/40/24 and stays valid
        or any(
            k in enabled and (type(enabled[k]) is not int or enabled[k] != v)
            for k, v in RESOURCES.items()
        )  # fmt: skip
        or enabled.get("limits") != NODE_LIMITS
    ):
        raise ValueError("The node job enrollment belongs to a different pilot or is invalid.")
    return enabled


# ---------- D278: the operator's node job settings (05 §9, A205) ----------


def resources_within(values):
    """Nodes, cores per node and hours, each a whole number inside RESOURCE_BOUNDS."""
    return (
        isinstance(values, dict)
        and set(values) == set(RESOURCE_BOUNDS)
        and all(
            type(values[k]) is int and low <= values[k] <= high
            for k, (low, high) in RESOURCE_BOUNDS.items()
        )
    )


def read_resources(control):
    """The operator's set-resources values: one set for every node job and a kind's own; 1 node,
    40 cores and 24 h when none were set (A205)."""
    try:
        data = json.loads(
            private_read(control / RESOURCES_FILE, 16384), object_pairs_hook=distinct_fields
        )
    except FileNotFoundError:
        return {"default": dict(RESOURCES), "kinds": {}}
    if (
        not isinstance(data, dict)
        or set(data) != {"default", "kinds"}
        or not resources_within(data["default"])
        or not isinstance(data["kinds"], dict)
        or any(
            kind not in NODE_KINDS or not resources_within(v) for kind, v in data["kinds"].items()
        )
    ):
        raise ValueError("Invalid node job settings. Ask the operator to run set-resources again.")
    return data


def kind_resources(settings, kind):
    return dict(settings["kinds"].get(kind, settings["default"]))


def resources_in_force(settings):
    """The values each kind of node job is prepared with now."""
    return {kind: kind_resources(settings, kind) for kind in NODE_KINDS}


def allocation(values):
    """Core-hours a job with these values holds while it is in flight (D278d)."""
    return values["nodes"] * values["cores"] * values["hours"]


def largest_allocation(control):
    return max(allocation(v) for v in resources_in_force(read_resources(control)).values())


def as_asked(stored, computed):
    """A stored preparation without what the helper added, to compare with a request again
    (the job settings pinned by D278 and the builder's name of D279 among them)."""
    return {
        k: v
        for k, v in stored.items()
        if k not in RESOURCES and k != "builder" and k not in computed
    }


def record_resources(record):
    """The values a node preparation pinned; 1/40/24 for one prepared before D278."""
    if not any(k in record for k in RESOURCES):
        return dict(RESOURCES)
    values = {k: record.get(k) for k in RESOURCES}
    if not resources_within(values):
        raise ValueError("Invalid node preparation receipt.")
    return values


def resources_command(args=()):
    return " ".join(["python3 ~/.local/lib/chembook3d/saga_prepare.py set-resources", *args])


def resource_values(numbers):
    """NODES CORES HOURS from the command line, inside the bounds of A205."""
    values = None
    if len(numbers) == len(RESOURCES):
        try:
            values = {k: int(numbers[i], 10) for i, k in enumerate(RESOURCES)}
        except ValueError:
            pass
    if not resources_within(values):
        raise ValueError(
            "Give whole numbers: 1 to 4 nodes, 1 to 64 cores per node and 1 to 168 hours, "
            "for example: " + resources_command(["1", "40", "24"])
        )
    return values


def set_resources(*args):
    """Operator command (D278): `set-resources NODES CORES HOURS` sets every node job,
    `set-resources KIND NODES CORES HOURS` one kind's own, `set-resources KIND default` drops it
    again and `set-resources` alone shows what is set. A change applies to new preparations only.
    Returns the settings and the values in force per kind."""
    control = checked_control()
    with policy_lock(control, ".submit-node.lock"):
        settings = read_resources(control)
        if args:
            kind = None
            if args[0] in NODE_KINDS:
                kind, args = args[0], args[1:]
            elif not args[0].isdigit():
                raise ValueError(
                    "Name a kind of node job (" + ", ".join(NODE_KINDS) + ") or give "
                    "NODES CORES HOURS."
                )
            if kind is not None and list(args) == ["default"]:
                settings["kinds"].pop(kind, None)
            elif len(args) != 3:
                raise ValueError(
                    "Usage: " + resources_command(["[KIND]", "NODES", "CORES", "HOURS"]) + " | "
                    + resources_command(["KIND", "default"]) + " | " + resources_command()
                )  # fmt: skip
            elif kind is None:
                settings["default"] = resource_values(args)
            else:
                settings["kinds"][kind] = resource_values(args)
            atomic_write(control / RESOURCES_FILE, json.dumps(settings).encode())
            with open_directory(control, readable=True) as directory:
                os.fsync(directory)
        found = {"default": settings["default"], "kinds": settings["kinds"],
                 "in_force": resources_in_force(settings)}  # fmt: skip
        budget = read_budget(control)
        largest = max(allocation(v) for v in found["in_force"].values())
        if budget is not None and budget["core_hours"] < largest:
            found["note"] = (
                "The standing budget of " + str(budget["core_hours"]) + " core-hours is below "
                "the largest allocation, " + str(largest) + ": raise it with "
                + budget_command(budget["jobs"], largest) + "."
            )  # fmt: skip
    return found


def parse_xyz(data):
    """Elements and coordinates of a single-frame XYZ file, all finite."""
    try:
        lines = data.decode("utf-8").replace("\r\n", "\n").split("\n")
        count = int(lines[0].strip())
    except (UnicodeDecodeError, ValueError):
        raise ValueError("Expected an XYZ file with its atom count on the first line.") from None
    if not 0 < count <= 2000 or len(lines) < count + 2:
        raise ValueError("The XYZ atom count does not match its atom lines.")
    atoms = []
    for line in lines[2 : count + 2]:
        fields = line.split()
        if len(fields) != 4 or not re.fullmatch(r"[A-Z][a-z]?", fields[0]):
            raise ValueError("Expected an element symbol and three coordinates on each atom line.")
        try:
            position = [float(value) for value in fields[1:]]
        except ValueError:
            raise ValueError("XYZ coordinates must be numbers.") from None
        if not all(abs(value) < 1e6 for value in position):
            raise ValueError("XYZ coordinates must be finite.")
        atoms.append((fields[0], position))
    if any(line.strip() for line in lines[count + 2 :]):
        raise ValueError("Expected one geometry: the XYZ file has lines after its atoms.")
    return atoms


def route_words(route):
    """Port of parsers.gaussian.split_route_words: words outside parentheses."""
    route = re.sub(r"^\s*#[PNTpnt]?", " ", re.sub(r"\s*=\s*", "=", route))
    words, depth, current = [], 0, ""
    for char in route:
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        if depth == 0 and (char.isspace() or char == "#"):
            if current:
                words.append(current)
            current = ""
        else:
            current += char
    if current:
        words.append(current)
    return words


def route_keyword(word):
    """Port of parsers.gaussian.keyword_of: `Opt=(TS,CalcFC)` -> ('OPT', ['TS', 'CALCFC'])."""
    match = re.match(r"^([A-Za-z0-9_\-+*]+)\s*=?\s*(.*)$", word)
    if not match:
        return word.upper(), []
    name, rest = match.group(1).upper(), match.group(2).strip()
    if rest.startswith("(") and rest.endswith(")"):
        rest = rest[1:-1]
    options, depth, current = [], 0, ""
    for char in rest:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0:
            options.append(current.strip())
            current = ""
        else:
            current += char
    if current.strip():
        options.append(current.strip())
    return name, [option.upper() for option in options]


def linked_steps(text):
    return re.split(LINK1, text.replace("\r\n", "\n"), flags=re.I | re.M)


def step_header(header, stem, ts=False):
    """The route of one step and its checkpoint, refusing other Link0 directives; `ts` lets
    the TS keyword through, for the five-step TS input from a scan's top (D277b)."""
    lines = header.splitlines()
    route = next((i for i, line in enumerate(lines) if line.lstrip().startswith("#")), None)
    if route is None:
        raise ValueError("Expected a Gaussian route in every step.")
    checkpoint = None
    for line in lines[:route]:
        directive, _, value = line.strip().partition("=")
        if directive.lower() == "%chk":
            if checkpoint is not None or value not in (stem, stem + ".chk"):
                raise ValueError("Every step must use the attempt's own checkpoint " + stem + ".")
            checkpoint = value
        elif directive.lower() not in ("%mem", "%nprocshared", "%nproc"):
            raise ValueError("Unsupported Gaussian directive in the generated input.")
    keywords = " ".join(lines[route:])
    if "%" in keywords or re.search(
        r"\b(?:" + ("" if ts else "TS|") + r"QST[23]|IRC|Scan|ModRedundant|Restart|AllCheck"
        r"|External)\b",
        keywords,
        re.I,
    ):
        raise ValueError(
            "The generated input is not a fresh project " + ("TS." if ts else "minimum.")
        )
    if checkpoint is None:
        raise ValueError("Every linked step must use the attempt's own checkpoint.")
    return route_words(keywords)


def electrons(charge, multiplicity):
    return "charge " + str(charge) + " and multiplicity " + str(multiplicity)


def charge_spin(line):
    match = re.fullmatch(r"\s*([+-]?\d+)\s+([1-9]\d*)\s*", line)
    if not match:
        raise ValueError("Expected charge and multiplicity in every step.")
    return int(match.group(1)), int(match.group(2))


LAYOUT = (
    "single-point or stability steps, then one optimization step, then at most one frequency "
    "step or Freq on the optimization's route (D279d)"
)


def step_kind(keys):
    """D279d: what one linked step does, from its route keywords: 'sp' (a single point or a
    stability check), 'opt', 'optfreq' (Freq on the optimization's route) or 'freq'."""
    other = set(keys) & MOVES - {"OPT", "FREQ"}
    if other:
        raise ValueError("A node job step may not run " + ", ".join(sorted(other)) + ".")
    if "OPT" in keys:
        return "optfreq" if "FREQ" in keys else "opt"
    return "freq" if "FREQ" in keys else "sp"


def check_layout(kinds, what="input"):
    """D279d: any single points, then exactly one optimization, then at most one frequency
    step, which is none when Freq is on the optimization's route. Returns the optimization's
    index."""
    found = [i for i, kind in enumerate(kinds) if kind in ("opt", "optfreq")]
    if len(found) != 1:
        raise ValueError("Expected " + LAYOUT + ": the " + what + " has " + str(len(found))
                         + " optimization steps.")  # fmt: skip
    index = found[0]
    after = kinds[index + 1 :]
    if any(kind != "sp" for kind in kinds[:index]) or after not in (
        [[]] if kinds[index] == "optfreq" else [[], ["freq"]]
    ):
        raise ValueError("Expected " + LAYOUT + ".")
    return index


def route_keys(step):
    """The route keywords of one linked step of an input, by name."""
    lines = re.split(r"\n(?:[ \t]*\n)+", step.strip())[0].splitlines()
    start = next((i for i, line in enumerate(lines) if line.lstrip().startswith("#")), None)
    words = [] if start is None else route_words(" ".join(lines[start:]))
    return dict(route_keyword(word) for word in words)


def layout(text, what="input", frequency=False):
    """The kind of each step of an input and its optimization's index, by the rule of D279d;
    the keeper checks a preview with it again. With `frequency`, the input must compute
    frequencies after its optimization, as a minimum, a parent and a TS need for their
    checks (D271b, D272d)."""
    kinds = [step_kind(route_keys(step)) for step in linked_steps(text)]
    at = check_layout(kinds, what)
    if frequency:
        needs_frequency(kinds, what)
    return kinds, at


def needs_frequency(kinds, what):
    if kinds[-1] not in ("freq", "optfreq"):
        raise ValueError(
            "The " + what + " has no frequency after its optimization: the modes of a parent "
            "and the check of a minimum or TS need one (D271b, D272d)."
        )


def output_step_count(text):
    """The job steps a Gaussian run of this input prints: Freq on an optimization's route runs
    as a second job step (D279d)."""
    return sum(2 if step_kind(route_keys(s)) == "optfreq" else 1 for s in linked_steps(text))


def check_node_input(text, atoms, stem, charge, multiplicity, ts=False):
    """Port of job_pilot._verify_input for a project minimum laid out by the rule of D279d
    (Jonas's five steps among them), with the node's charge and multiplicity checked in every
    step (D271a); with `ts`, a project TS whose optimization alone, and always, is a TS
    optimization (D277b). Returns the index of the optimization step."""
    steps = linked_steps(text)
    kinds = []
    for index, step in enumerate(steps):
        sections = re.split(r"\n(?:[ \t]*\n)+", step.strip())
        if len(sections) < 3:
            raise ValueError("Generated input lacks a Gaussian route, title or molecule.")
        if re.search(r"^[ \t]*@", step, re.M) or any(
            re.search(r"^[ \t]*%", section, re.M) for section in sections[1:]
        ):
            raise ValueError("Expected a self-contained Gaussian input.")
        keys = {}
        words = step_header(sections[0], stem, ts)
        for word in words:
            key, options = route_keyword(word)
            if key in ("GUESS", "GEOM") and key in keys:
                raise ValueError("Conflicting geometry or guess directives.")
            keys[key] = options
        kinds.append(step_kind(keys))
        if ts and ("TS" in keys.get("OPT", []) or "TS" in keys) != (
            kinds[-1] in ("opt", "optfreq")
        ):
            raise ValueError("Expected the TS optimization in the optimization step only.")
        from_checkpoint = any(w.upper().split("/")[-1] == "CHKBASIS" for w in words)
        molecule = sections[2].splitlines()
        found = charge_spin(molecule[0])
        if found != (charge, multiplicity):
            raise ValueError(
                "Step "
                + str(index + 1)
                + " of the generated input has "
                + electrons(*found)
                + "; the node has "
                + electrons(charge, multiplicity)
                + "."
            )
        if index == 0:
            if from_checkpoint or any(
                option in ("CHECK", "TCHECK", "READ")
                for key in ("GEOM", "GUESS")
                for option in keys.get(key, [])
            ):
                raise ValueError("The first step must start from the XYZ coordinates.")
            generated = parse_xyz(
                (str(len(molecule) - 1) + "\n\n" + "\n".join(molecule[1:])).encode()
            )
            if len(generated) != len(atoms) or any(
                atoms[i][0] != generated[i][0]
                or sum((atoms[i][1][k] - generated[i][1][k]) ** 2 for k in range(3)) > 1e-10
                for i in range(len(atoms))
            ):
                raise ValueError("Generated coordinates do not match the selected XYZ geometry.")
        elif (
            not from_checkpoint
            or keys.get("GEOM") != ["CHECK"]
            or keys.get("GUESS") != ["READ"]
            or len(molecule) != 1
            or len(sections) != 3
        ):
            raise ValueError("Linked steps must reuse this basis, geometry and guess.")
    what = "generated " + ("TS input" if ts else "input")
    at = check_layout(kinds, what)
    needs_frequency(kinds, what)
    return at


def freeze_distance(text, pair):
    """Port of job_pilot._freeze_optimization_distance: freeze one distance in step 4. The
    operator's D266 test jobs keep this one pair (D302g); a node parent uses
    `freeze_coordinates`."""
    return constrain_optimization(text, ["B " + str(pair[0]) + " " + str(pair[1]) + " F"])


# ---------- D302: a node parent freezes one to four bonds, angles or dihedrals ----------
FREEZE_LIMIT = 4  # coordinates at most (A215: a relaxed scan's one scanned and two held, plus one)


def frozen_coordinates(record):
    """D302a, A215: the coordinates a node record froze, as lists of atom numbers in the order
    given, or None. A record from before D302 carries one `freeze_distance` pair, read as that
    one frozen bond."""
    if "freeze" in record:
        return record["freeze"]
    pair = record.get("freeze_distance")
    return [pair] if pair else None


def freeze_shape(freeze):
    """D302a: 1 to 4 coordinates, each 2, 3 or 4 distinct atom numbers from 1, none named twice
    (the same atoms in any order are the same coordinate, A215); the geometry is checked by
    `freeze_plan`."""
    if (
        not isinstance(freeze, list)
        or not 1 <= len(freeze) <= FREEZE_LIMIT
        or any(
            not isinstance(atoms, list)
            or len(atoms) not in (2, 3, 4)
            or any(type(atom) is not int or atom < 1 for atom in atoms)
            or len(set(atoms)) != len(atoms)
            for atoms in freeze
        )
    ):
        raise ValueError(
            "Invalid freeze: name 1 to " + str(FREEZE_LIMIT) + " bonds, angles or dihedrals, "
            "each by 2, 3 or 4 distinct atom numbers from 1 (D302)."
        )
    if len({tuple(sorted(atoms)) for atoms in freeze}) != len(freeze):
        raise ValueError("Name each frozen coordinate once (D302, A215).")


def freeze_plan(freeze, positions):
    """D302a-b: the ModRedundant lines that freeze each coordinate at its starting value, in
    the order given, after checking them on the geometry: atoms within it, no linear angle
    and no dihedral whose atoms lie in a line (Gaussian could not hold either)."""
    freeze_shape(freeze)
    lines = []
    for atoms in freeze:
        letter = coordinate_atoms(atoms, len(positions))
        value = coordinate_value(positions, atoms)  # raises for coinciding or collinear atoms
        if letter == "A" and not 0.5 < value < 179.5:
            raise ValueError("A frozen angle must not be linear (D302).")
        if letter == "D" and not all(
            0.5 < coordinate_value(positions, atoms[n : n + 3]) < 179.5 for n in (0, 1)
        ):  # nor nearly so: the dihedral is then undefined
            raise ValueError("A frozen dihedral's atoms must not lie in a line (D302).")
        lines.append(letter + " " + " ".join(str(a) for a in atoms) + " F")
    return lines


def freeze_coordinates(text, lines):
    """D302b: ModRedundant on the optimization step and one frozen line per coordinate."""
    return constrain_optimization(text, lines, what="the freeze")


def step_spans(text):
    """(start, end) of each linked step of the raw text, without its Link1 separator line."""
    links = list(re.finditer(r"^[ \t]*--link1--[ \t]*\r?\n", text, re.I | re.M))
    starts = [0] + [m.end() for m in links]
    ends = [m.start() for m in links] + [len(text)]
    return [(starts[n], ends[n]) for n in range(len(starts))]


def keyword_match(route, name, what):
    """The one occurrence of a route keyword with its options, as text in the route."""
    matches = list(
        re.finditer(
            r"(?<![^\s#])(" + name + r")(?:[ \t]*=[ \t]*(?:\(([^()\r\n]+)\)|([a-z0-9]+)))?"
            r"(?=[\s#]|$)(?!\s*[=(])",
            route,
            re.I,
        )
    )
    found = [word for word in route_words(route) if route_keyword(word)[0] == name.upper()]
    if len(matches) != 1 or found != [re.sub(r"\s*=\s*", "=", matches[0].group(0))]:
        raise ValueError("Expected one supported " + name + " keyword for " + what + ".")
    return matches[0], found[0]


def constrain_optimization(text, lines, drop_frequency=False, what="the distance freeze"):
    """Add ModRedundant to the one optimization keyword of the optimization step (D279d; step 4
    of Jonas's five) and the constraint lines after its molecule section; for a relaxed scan
    (D277a) also drop the frequency, its own step or Freq on the optimization's route."""
    steps = linked_steps(text)
    index = optimization_step({"input": text})
    spans = step_spans(text)
    if index is None or len(spans) != len(steps):
        raise ValueError(what[0].upper() + what[1:] + " requires an optimization step.")
    start, end = spans[index]
    step = text[start:end]
    route_start = re.search(r"^[ \t]*#", step, re.M).start()
    route, rest = re.split(r"(?=\r?\n[ \t]*\r?\n)", step[route_start:], maxsplit=1)
    match, opt_word = keyword_match(route, "opt", what)
    for option in route_keyword(opt_word)[1]:
        if not re.fullmatch(r"TIGHT|(?:RECALCFC|MAXCYCLES)=[0-9]+", option):
            raise ValueError("Unsupported optimization option for " + what + ": " + option)
    existing = match.group(2) or match.group(3)
    options = "(" + existing + ",ModRedundant)" if existing else "ModRedundant"
    route = route[: match.start()] + match.group(1) + "=" + options + route[match.end() :]
    if drop_frequency and "FREQ" in route_keys(route):
        freq, _ = keyword_match(route, "freq", what)
        route = route[: freq.start()].rstrip(" \t") + " " + route[freq.end() :].lstrip(" \t")
        route = route.rstrip(" \t")
    newline = "\r\n" if "\r\n" in step else "\n"
    # The constraints follow the molecule; a basis set of a step starting from coordinates
    # comes after them (Gaussian's order of input sections).
    parts = re.split(r"(\r?\n(?:[ \t]*\r?\n)+)", rest)
    head = "".join(parts[:5]).rstrip(" \t\r\n")
    extra = "".join(parts[6:]).rstrip(" \t\r\n")
    revised = step[:route_start] + route + head + newline * 2 + newline.join(lines) + newline * 2
    if extra:
        revised += extra + newline * 2
    tail = "" if drop_frequency else text[end:]
    return text[:start] + revised + tail


def node_paths(control, attempt):
    if not isinstance(attempt, str) or not HEX32.fullmatch(attempt):
        raise ValueError("Invalid node attempt.")
    return {
        "claim": control / ("node-" + attempt + ".claim"),
        "done": control / ("node-" + attempt + ".done"),
        "submit_claim": control / ("node-" + attempt + ".submit.claim"),
        "receipt": control / ("node-" + attempt + ".submit.done"),
    }


def node_request_state(control, request):
    if not isinstance(request, str) or not HEX32.fullmatch(request):
        raise ValueError("Invalid node request.")
    path = control / ("node-request-" + request + ".json")
    try:
        state = json.loads(private_read(path, 16384), object_pairs_hook=distinct_fields)
    except FileNotFoundError:
        return path, None
    keys = {"charge", "multiplicity", "attempts", "started"}
    if (
        not isinstance(state, dict)
        or set(state) not in (keys, keys | {"retries"})
        or not all(isinstance(state.get(k, {}), dict) for k in ("attempts", "started", "retries"))
    ):
        raise ValueError("Invalid node request record.")
    return path, state


def started(state, kind):
    """Starts of a kind, without the retries (D272c)."""
    retries = set(state.get("retries", {}).values())
    return sum(1 for a, value in state["started"].items() if value == kind and a not in retries)


def prepared_node(control, attempt):
    """The receipt of a finished preparation: its reviewed fields and input digest."""
    try:
        record = json.loads(
            private_read(node_paths(control, attempt)["done"], 65536),  # D303f: and its exception
            object_pairs_hook=distinct_fields,
        )
    except FileNotFoundError:
        raise ValueError("Unknown node attempt. Prepare it first.") from None
    if not isinstance(record, dict) or record.get("attempt") != attempt:
        raise ValueError("Invalid node preparation receipt.")
    if "freeze_distance" in record:  # D302, A215: a receipt from before, with its one pair
        if "freeze" in record:
            raise ValueError("Invalid node preparation receipt.")
        record["freeze"] = frozen_coordinates(record)
        del record["freeze_distance"]
    return record


def node_fields(request):
    fields = {"operation", "request", "attempt", "geometry", "charge", "multiplicity"}
    if "freeze" in request:  # D302: in place of the one freeze_distance pair
        fields.add("freeze")
    if set(request) != fields:
        raise ValueError("Unexpected fields for prepare_node.")
    if (
        not isinstance(request["request"], str)
        or not HEX32.fullmatch(request["request"])
        or not isinstance(request["attempt"], str)
        or not HEX32.fullmatch(request["attempt"])
        or not isinstance(request["geometry"], str)
        or not XYZ_NAME.fullmatch(request["geometry"])
        or type(request["charge"]) is not int
        or not -20 <= request["charge"] <= 20
        or type(request["multiplicity"]) is not int
        or not 1 <= request["multiplicity"] <= 20
    ):
        raise ValueError("Invalid node request, attempt, geometry, charge or multiplicity.")
    freeze = request.get("freeze")
    if "freeze" in request:
        freeze_shape(freeze)
    return freeze


def generate(folder, claim_path, command, name, atoms, env):
    """Run the pinned builder once in a fresh attempt directory on an XYZ the helper writes
    from `atoms` (D279c). Returns the input text and the XYZ bytes."""
    try:
        claim = os.open(str(claim_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ValueError(
            "Preparation of this attempt is in progress or incomplete. Inspect " + str(folder)
        ) from None
    os.close(claim)
    if os.path.lexists(folder):
        raise ValueError("Existing or incomplete attempt. Inspect " + str(folder))
    folder.mkdir(mode=0o700)
    return run_builder(folder, command, name, atoms, env)


def commit_node(control, paths, record, values=None, builder=None):
    """Publish the preparation receipt and add the attempt to its node request, with the job
    settings and the builder's name it was prepared with."""
    with policy_lock(control, ".submit-node.lock"):
        state_path, state = node_request_state(control, record["request"])
        if state is None:
            state = {
                "charge": record["charge"],
                "multiplicity": record["multiplicity"],
                "attempts": {},
                "started": {},
            }
        elif (state["charge"], state["multiplicity"]) != (record["charge"], record["multiplicity"]):
            raise ValueError("This node request was opened for another charge or multiplicity.")
        if record.get("retry_of"):  # D272c: once per job
            retries = state.setdefault("retries", {})
            if retries.get(record["retry_of"], record["attempt"]) != record["attempt"]:
                raise ValueError("This job was retried already (D272c).")
            retries[record["retry_of"]] = record["attempt"]
        state["attempts"][record["attempt"]] = record["kind"]
        # D278: the values in force when it is prepared; a later set-resources leaves them
        record.update(values or kind_resources(read_resources(control), record["kind"]))
        if builder is not None:  # D279b: shown in its review
            record["builder"] = builder
        atomic_write(paths["done"], json.dumps(record).encode())
        atomic_write(state_path, json.dumps(state).encode())
        with open_directory(control, readable=True) as directory:
            os.fsync(directory)


def check_request_open(control, request, charge, multiplicity, kind, opens=None):
    """The request's electronic state and its starts of this kind (D271c). A TS child needs
    its request open, except one from a chosen structure (D303b), which may open it (`opens`)."""
    with policy_lock(control, ".submit-node.lock"):
        _, state = node_request_state(control, request)
    if state is None:
        if not (kind != "child" if opens is None else opens):
            raise ValueError("Unknown node request.")
        return
    if (state["charge"], state["multiplicity"]) != (charge, multiplicity):
        raise ValueError(
            "This node request was opened for "
            + electrons(state["charge"], state["multiplicity"])
            + "."
        )
    if started(state, kind) >= START_LIMITS[kind]:
        raise ValueError(
            "This node request has started its "
            + str(START_LIMITS[kind])
            + " "
            + PLURAL[kind]
            + " (D271c)."
        )


def enrolled_tools(root, enabled, kind):
    descriptions = project_tools(root)[0]
    job = enrolled_job(enabled, kind)
    builder = enrolled_builder(root, enabled)
    if digest(read_file(descriptions / job["name"])) != job["sha256"]:
        raise ValueError(
            "The enrolled job description " + job["name"] + " changed. Ask the operator to "
            "enroll it again."
        )
    return [builder, str(descriptions / job["name"])]


def enrolled_job(enabled, kind):
    job = enabled["jobs"].get(NODE_KINDS[kind])
    if job is None:
        raise ValueError(
            "The operator has not enrolled the project single-point job description "
            "(saga_prepare.py enroll-jobs MINIMUM.jd TS.jd SP.jd)."
        )
    return job


def prepare_node(request, policy, enabled, control):
    freeze = node_fields(request)
    root = Path(policy["work_root"])
    check_root(root)
    attempt, name = request["attempt"], request["geometry"]
    stem = name[:-4]
    job = enabled["jobs"][NODE_KINDS["parent"]]
    record = {
        "kind": "parent",
        "request": request["request"],
        "attempt": attempt,
        "geometry": name,
        "charge": request["charge"],
        "multiplicity": request["multiplicity"],
        "freeze": freeze,
        "job_file": job["name"],
        "job_sha256": job["sha256"],
        "generator_sha256": enabled["generator_sha256"],
        "input_name": stem + ".inp",
    }
    paths = node_paths(control, attempt)
    folder = root / ("node-" + attempt)
    if os.path.lexists(paths["done"]):
        stored = prepared_node(control, attempt)
        if as_asked(stored, ("revision", "xyz_sha256")) != record:
            raise ValueError("This node attempt was prepared with different arguments.")
        return node_preview(folder, stored)
    check_request_open(
        control, record["request"], record["charge"], record["multiplicity"], "parent"
    )
    command = enrolled_tools(root, enabled, "parent")
    inbox = root / "geometries"
    if inbox.is_symlink():
        raise ValueError("The geometries directory must be inside the pilot.")
    xyz = read_file(inbox / name, FILE_LIMIT)
    atoms = parse_xyz(xyz)
    lines = None if freeze is None else freeze_plan(freeze, [a[1] for a in atoms])
    values = kind_resources(read_resources(control), "parent")
    env = builder_env("parent", record["charge"], record["multiplicity"], values)
    text, xyz = generate(folder, paths["claim"], command, name, atoms, env)
    try:
        check_node_input(text, atoms, stem, record["charge"], record["multiplicity"])
        if lines is not None:
            text = freeze_coordinates(text, lines)
    except ValueError as exc:
        raise ValueError(str(exc) + " Inspect " + str(folder)) from None
    data = text.encode("utf-8")
    if len(data) > LIMIT:
        raise ValueError("The constrained input is too large.")
    atomic_write(folder / record["input_name"], data)
    record.update(revision=digest(data), xyz_sha256=digest(xyz))
    commit_node(control, paths, record, values, builder_name(command))
    return node_preview(folder, record)


def child_fields(request):
    fields = {
        "operation",
        "request",
        "attempt",
        "parent_attempt",
        "charge",
        "multiplicity",
        "mode_index",
        "output_sha256",
        "checkpoint_sha256",
    }
    if set(request) != fields:
        raise ValueError("Unexpected fields for prepare_node_child.")
    if (
        any(
            not isinstance(request[k], str) or not HEX32.fullmatch(request[k])
            for k in ("request", "attempt", "parent_attempt")
        )
        or request["attempt"] == request["parent_attempt"]
        or any(
            not isinstance(request[k], str) or not HEX64.fullmatch(request[k])
            for k in ("output_sha256", "checkpoint_sha256")
        )
        or type(request["mode_index"]) is not int
        or request["mode_index"] < 1
        or type(request["charge"]) is not int
        or type(request["multiplicity"]) is not int
    ):
        raise ValueError("Invalid node request, attempts, mode or digests.")


def parent_results(root, control, parent):
    """The parent's own copied-back output and checkpoint, read by descriptor (D271b)."""
    paths = node_paths(control, parent["attempt"])
    outcome = saved_outcome(paths["receipt"], paths["submit_claim"])
    if outcome is None or outcome["state"] != "submitted":
        raise ValueError("Choose a submitted parent with a recorded Slurm receipt.")
    stem = parent["input_name"][:-4]
    submission = root / ("node-" + parent["attempt"]) / "submission"
    with open_directory(submission) as directory:
        base = Path("/proc/self/fd") / str(directory)
        output = read_file(base / (stem + ".out"), CHECKPOINT_LIMIT)
        checkpoint = read_file(base / (stem + ".fchk.gz"), CHECKPOINT_LIMIT)
    return outcome["job_id"], digest(output), checkpoint


def child_input(text, stem, charge, multiplicity):
    """The TS child's input from the generated TS input (D271b, D279d): when its optimization
    step reads the checkpoint, that step onward with its Link1 separators, to run on the
    parent's staged checkpoint (steps 4 and 5 of Jonas's five); None when the optimization
    starts from coordinates, so the whole input runs on the parent's last geometry."""
    steps = linked_steps(text)
    for index, step in enumerate(steps):
        sections = re.split(r"\n(?:[ \t]*\n)+", step.strip())
        if len(sections) < 3:
            raise ValueError("Generated TS input lacks a route, title or molecule.")
        if charge_spin(sections[2].splitlines()[0]) != (charge, multiplicity):
            raise ValueError(
                "Step " + str(index + 1) + " of the generated TS input does not have the "
                "node's " + electrons(charge, multiplicity) + "."
            )
    _, at = layout(text, "generated TS input", frequency=True)
    if at == 0:
        return None
    child = text[step_spans(text)[at][0] :]
    ts_checkpoint_directives(child.encode("utf-8"), stem + ".inp", (1, 2))
    for number, step in enumerate(linked_steps(child)):
        sections = re.split(r"\n(?:[ \t]*\n)+", step.strip())
        keys = route_keys(step)
        if (
            ("OPT" in keys) != (number == 0)
            or (number == 0 and "TS" not in keys["OPT"])
            or (number == 1 and "FREQ" not in keys)
            or keys.get("GEOM") != ["CHECK"]
            or keys.get("GUESS") != ["READ"]
            or "MODREDUNDANT" in " ".join(keys.get("OPT", []))
            or len(sections) != 3
            or len(sections[2].splitlines()) != 1
        ):
            raise ValueError(
                "Expected an unconstrained TS optimization and a frequency step that read the "
                "checkpoint geometry and guess."
            )
    return child


def prepare_node_child(request, policy, enabled, control):
    child_fields(request)
    root = Path(policy["work_root"])
    check_root(root)
    parent = prepared_node(control, request["parent_attempt"])
    if (
        parent.get("kind") != "parent"
        or parent["request"] != request["request"]
        or not parent["freeze"]  # D302e: a TS guess freezes at least one coordinate
        or (parent["charge"], parent["multiplicity"])
        != (request["charge"], request["multiplicity"])
    ):
        raise ValueError("Choose a constrained parent of this node request.")
    job = enabled["jobs"][NODE_KINDS["child"]]
    stem = parent["input_name"][:-4][:77] + "-ts"
    attempt = request["attempt"]
    record = {
        "kind": "child",
        "request": request["request"],
        "attempt": attempt,
        "parent_attempt": parent["attempt"],
        "geometry": stem + ".xyz",
        "charge": parent["charge"],
        "multiplicity": parent["multiplicity"],
        "freeze": parent["freeze"],
        "mode_index": request["mode_index"],
        "output_sha256": request["output_sha256"],
        "checkpoint_name": stem + ".fchk.gz",
        "checkpoint_sha256": request["checkpoint_sha256"],
        "job_file": job["name"],
        "job_sha256": job["sha256"],
        "generator_sha256": enabled["generator_sha256"],
        "input_name": stem + ".inp",
    }
    paths = node_paths(control, attempt)
    folder = root / ("node-" + attempt)
    if os.path.lexists(paths["done"]):
        stored = prepared_node(control, attempt)
        derived = ("revision", "parent_job_id", "checkpoint_name")
        if as_asked(stored, derived) != {k: v for k, v in record.items() if k not in derived}:
            raise ValueError("This node attempt was prepared with different arguments.")
        return node_preview(folder, stored)
    check_request_open(
        control, record["request"], record["charge"], record["multiplicity"], "child"
    )
    job_id, output, checkpoint = parent_results(root, control, parent)
    if output != record["output_sha256"]:
        raise ValueError("The parent output changed. Inspect the modes again.")
    if digest(checkpoint) != record["checkpoint_sha256"]:
        raise ValueError("The parent checkpoint differs from the reviewed one.")
    command = enrolled_tools(root, enabled, "child")
    with open_directory(root / ("node-" + parent["attempt"])) as directory:
        xyz = read_file(Path("/proc/self/fd") / str(directory) / parent["geometry"], FILE_LIMIT)
    if digest(xyz) != parent["xyz_sha256"]:
        raise ValueError("The parent's copy of its XYZ changed.")
    values = kind_resources(read_resources(control), "child")
    env = builder_env("child", record["charge"], record["multiplicity"], values)
    text, _ = generate(folder, paths["claim"], command, record["geometry"], parse_xyz(xyz), env)
    try:
        child = child_input(text, stem, record["charge"], record["multiplicity"])
        if child is None:
            # D279d: the TS input starts from coordinates, so all of it runs on the parent's
            # last geometry, read from its checkpoint, with nothing staged (as from a scan's top)
            title = stem
            atoms = parse_xyz(
                checkpoint_xyz(checkpoint, record["charge"], record["multiplicity"], title)
            )
            for name in (record["geometry"], record["input_name"]):
                (folder / name).unlink()
            child, _ = run_builder(folder, command, record["geometry"], atoms, env)
            check_node_input(child, atoms, stem, record["charge"], record["multiplicity"], ts=True)
            record["checkpoint_name"] = None
        data = child.encode("utf-8")
    except ValueError as exc:
        raise ValueError(str(exc) + " Inspect " + str(folder)) from None
    if len(data) > LIMIT:
        raise ValueError("The TS input is too large.")
    atomic_write(folder / record["input_name"], data)
    record.update(revision=digest(data), parent_job_id=job_id)
    commit_node(control, paths, record, values, builder_name(command))
    return node_preview(folder, record)


# ---------- D272f: the single point of a verified geometry ----------


def sp_fields(request):
    fields = {
        "operation",
        "request",
        "attempt",
        "source_attempt",
        "charge",
        "multiplicity",
        "output_sha256",
        "checkpoint_sha256",
    }
    if set(request) != fields:
        raise ValueError("Unexpected fields for prepare_node_sp.")
    if (
        any(
            not isinstance(request[k], str) or not HEX32.fullmatch(request[k])
            for k in ("request", "attempt", "source_attempt")
        )
        or request["attempt"] == request["source_attempt"]
        or any(
            not isinstance(request[k], str) or not HEX64.fullmatch(request[k])
            for k in ("output_sha256", "checkpoint_sha256")
        )
        or type(request["charge"]) is not int
        or type(request["multiplicity"]) is not int
    ):
        raise ValueError("Invalid node request, attempts or output digest.")


def fchk_sections(text, names):
    """The named scalar and array sections of a formatted checkpoint."""
    found, lines, index = {}, text.splitlines(), 0
    while index < len(lines):
        line = lines[index]
        index += 1
        name, kind = line[:43].strip(), line[43:44]
        if name not in names or kind not in ("I", "R"):
            continue
        rest = line[44:].split()
        cast = int if kind == "I" else float
        if len(rest) == 1:
            found[name] = cast(rest[0])
            continue
        if len(rest) != 2 or rest[0] != "N=":
            raise ValueError("Invalid formatted checkpoint section " + name + ".")
        count, values = int(rest[1]), []
        while len(values) < count and index < len(lines):
            values.extend(cast(v) for v in lines[index].split())
            index += 1
        if len(values) != count:
            raise ValueError("Truncated formatted checkpoint section " + name + ".")
        found[name] = values
    return found


def checkpoint_xyz(data, charge, multiplicity, title):
    """The geometry stored in a verified job's own formatted checkpoint as XYZ text, after
    checking its charge and multiplicity are the node's (D272f)."""
    if len(data) > CHECKPOINT_LIMIT:
        raise ValueError("The checkpoint is too large.")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            text = stream.read(16 * CHECKPOINT_LIMIT + 1).decode("ascii")
    except (OSError, EOFError, UnicodeDecodeError):
        raise ValueError("The verified job's checkpoint is not a gzipped formatted one.") from None
    if len(text) > 16 * CHECKPOINT_LIMIT:
        raise ValueError("The checkpoint is too large.")
    names = ("Charge", "Multiplicity", "Atomic numbers", "Current cartesian coordinates")
    sections = fchk_sections(text, names)
    if set(sections) != set(names):
        raise ValueError("The checkpoint lacks the charge, multiplicity, atoms or coordinates.")
    if (sections["Charge"], sections["Multiplicity"]) != (charge, multiplicity):
        raise ValueError(
            "The checkpoint has "
            + electrons(sections["Charge"], sections["Multiplicity"])
            + "; the node has "
            + electrons(charge, multiplicity)
            + "."
        )
    numbers, coordinates = sections["Atomic numbers"], sections["Current cartesian coordinates"]
    if (
        not 0 < len(numbers) <= 2000
        or len(coordinates) != 3 * len(numbers)
        or any(not 1 <= n <= len(SYMBOLS) for n in numbers)
        or any(v != v or abs(v) > 1e6 for v in coordinates)
    ):
        raise ValueError("The checkpoint geometry is invalid.")
    rows = [str(len(numbers)), title]
    for n, atom in enumerate(numbers):
        x, y, z = (coordinates[3 * n + k] * BOHR for k in range(3))
        rows.append(f"{SYMBOLS[atom - 1]:<2} {x:16.10f} {y:16.10f} {z:16.10f}")
    return ("\n".join(rows) + "\n").encode("ascii")


def check_sp_input(text, atoms, stem, charge, multiplicity):
    """D272f: the generated single point keeps the node's state in every step, starts from the
    checkpoint's coordinates with the job description's own basis (never ChkBasis), reuses that
    basis, geometry and guess afterwards, and never moves the geometry. D274: the first step
    may instead read the geometry (Geom=Check, with Guess=Read or none) from the verified job's
    checkpoint, which is then staged under the single point's name. Returns whether it does."""
    steps = linked_steps(text)
    if not steps:
        raise ValueError("The generated single point has no Gaussian step.")
    staged = False
    for index, step in enumerate(steps):
        sections = re.split(r"\n(?:[ \t]*\n)+", step.strip())
        if len(sections) < 3:
            raise ValueError("Generated input lacks a Gaussian route, title or molecule.")
        if re.search(r"^[ \t]*@", step, re.M) or any(
            re.search(r"^[ \t]*%", section, re.M) for section in sections[1:]
        ):
            raise ValueError("Expected a self-contained Gaussian input.")
        keys = {}
        words = step_header(sections[0], stem)
        for word in words:
            key, options = route_keyword(word)
            if key in ("GUESS", "GEOM") and key in keys:
                raise ValueError("Conflicting geometry or guess directives.")
            keys[key] = options
        if set(keys) & MOVES:
            raise ValueError(
                "Step "
                + str(index + 1)
                + " of the generated single point is not a single point (Opt, Freq, IRC, "
                "scan or dynamics)."
            )
        found = charge_spin(sections[2].splitlines()[0])
        if found != (charge, multiplicity):
            raise ValueError(
                "Step "
                + str(index + 1)
                + " of the generated single point has "
                + electrons(*found)
                + "; the node has "
                + electrons(charge, multiplicity)
                + "."
            )
        from_checkpoint = any(w.upper().split("/")[-1] == "CHKBASIS" for w in words)
        molecule = sections[2].splitlines()
        if index == 0:
            reads = keys.get("GEOM") == ["CHECK"] and keys.get("GUESS") in (None, ["READ"])
            if reads and not from_checkpoint and len(molecule) == 1:
                staged = True  # D274: the geometry is the staged verified checkpoint's
                continue
            if from_checkpoint or any(
                option in ("CHECK", "TCHECK", "READ")
                for key in ("GEOM", "GUESS")
                for option in keys.get(key, [])
            ):
                raise ValueError(
                    "The first step must start from the checkpoint's coordinates, or read the "
                    "geometry with Geom=Check (and the guess with Guess=Read) and the job "
                    "description's own basis set."
                )
            generated = parse_xyz(
                (str(len(molecule) - 1) + "\n\n" + "\n".join(molecule[1:])).encode()
            )
            if len(generated) != len(atoms) or any(
                atoms[i][0] != generated[i][0]
                or sum((atoms[i][1][k] - generated[i][1][k]) ** 2 for k in range(3)) > 1e-10
                for i in range(len(atoms))
            ):
                raise ValueError("Generated coordinates do not match the verified geometry.")
        elif (
            not from_checkpoint
            or keys.get("GEOM") != ["CHECK"]
            or keys.get("GUESS") != ["READ"]
            or len(molecule) != 1
            or len(sections) != 3
        ):
            raise ValueError("Linked steps must reuse this basis, geometry and guess.")
    return staged


def prepare_node_sp(request, policy, enabled, control):
    """D272f: the single point of a verified geometry of this node request, generated by the
    pinned generator from the enrolled single-point job description on the geometry in the
    verified job's own copied-back checkpoint. The app checks the verdict; this checks the
    output is the one it verified, the state and the generated input."""
    sp_fields(request)
    root = Path(policy["work_root"])
    check_root(root)
    source = prepared_node(control, request["source_attempt"])
    if (
        source["request"] != request["request"]
        or source.get("kind") not in ("parent", "child")
        or (source["kind"] == "parent" and source["freeze"])
        or (source["charge"], source["multiplicity"])
        != (request["charge"], request["multiplicity"])
    ):
        raise ValueError("Choose a TS child or an unconstrained minimum of this node request.")
    job = enrolled_job(enabled, "sp")
    stem = source["input_name"][:-4][:77] + "-sp"
    attempt = request["attempt"]
    record = {
        "kind": "sp",
        "request": request["request"],
        "attempt": attempt,
        "source_attempt": source["attempt"],
        "geometry": stem + ".xyz",
        "charge": source["charge"],
        "multiplicity": source["multiplicity"],
        "freeze": None,
        "output_sha256": request["output_sha256"],
        "checkpoint_sha256": request["checkpoint_sha256"],
        "job_file": job["name"],
        "job_sha256": job["sha256"],
        "generator_sha256": enabled["generator_sha256"],
        "input_name": stem + ".inp",
    }
    paths = node_paths(control, attempt)
    folder = root / ("node-" + attempt)
    if os.path.lexists(paths["done"]):
        stored = prepared_node(control, attempt)
        derived = ("revision", "xyz_sha256", "source_job_id", "checkpoint_name")
        if as_asked(stored, derived) != record:
            raise ValueError("This node attempt was prepared with different arguments.")
        return node_preview(folder, stored)
    check_request_open(control, record["request"], record["charge"], record["multiplicity"], "sp")
    job_id, output, checkpoint = parent_results(root, control, source)
    if output != record["output_sha256"]:
        raise ValueError("The verified output changed. Import and check it again.")
    if digest(checkpoint) != record["checkpoint_sha256"]:
        raise ValueError("The verified job's checkpoint differs from the one the app checked.")
    command = enrolled_tools(root, enabled, "sp")
    title = "Geometry of attempt " + source["attempt"] + " (Slurm job " + job_id + ")"
    atoms = parse_xyz(checkpoint_xyz(checkpoint, record["charge"], record["multiplicity"], title))
    values = kind_resources(read_resources(control), "sp")
    env = builder_env("sp", record["charge"], record["multiplicity"], values)
    text, xyz = generate(folder, paths["claim"], command, record["geometry"], atoms, env)
    try:
        staged = check_sp_input(text, atoms, stem, record["charge"], record["multiplicity"])
    except ValueError as exc:
        raise ValueError(str(exc) + " Inspect " + str(folder)) from None
    # D274: the verified checkpoint is staged beside an input that reads it
    record["checkpoint_name"] = stem + ".fchk.gz" if staged else None
    data = text.encode("utf-8")
    if len(data) > LIMIT:
        raise ValueError("The single-point input is too large.")
    atomic_write(folder / record["input_name"], data)
    record.update(revision=digest(data), xyz_sha256=digest(xyz), source_job_id=job_id)
    commit_node(control, paths, record, values, builder_name(command))
    return node_preview(folder, record)


# ---------- D272c: what ended a node job, and its one retry ----------

# The public markers of Slurm and Gaussian 16 (Q100 is open: the rule is A197, awaiting Jonas).
RETRYABLE = {"parent": {"wall_time", "unconverged"}, "child": {"wall_time", "unconverged"},
             "sp": {"wall_time", "wall_time_no_output"},
             "scan": {"wall_time", "unconverged"}}  # fmt: skip
STARTED = re.compile(r"^Starting job ([0-9]+) on \S+ on Saga at .+$", re.M)
SLURM_CANCEL = re.compile(r"\*\*\* JOB ([0-9]+) ON \S+ CANCELLED AT ")
# A linked step starts Link 1 again; Freq on an optimization's route runs as an internal step
GAUSSIAN_STEP = re.compile(
    r"^ (?:Entering Link 1 = |Link1:  Proceeding to internal job step)", re.M
)
ERROR_END = re.compile(r"^ Error termination via Lnk1e in \S*?(l[0-9]+)\.exe", re.M)
NORMAL_END = re.compile(r"^ Normal termination of Gaussian ", re.M)
ORIENTATION = re.compile(r"^ +(Input|Standard) orientation: *$", re.M)
GEOMETRY_MATCH = 2e-4  # Å between any two atoms; the output prints six decimals


def last_start(log, job_id):
    """The match of the log's last start line when every one names this job, else None: Slurm
    starts a job whose node failed again under its own ID, perhaps in the same log (D337)."""
    starts = list(STARTED.finditer(log))
    return starts[-1] if starts and {m.group(1) for m in starts} == {job_id} else None


def log_ending(log, job_id):
    """What the wrapper log says ended the job's last start: (ending, evidence)."""
    start = last_start(log, job_id)
    if start is None:
        return "unknown", "The wrapper log does not name this job alone."
    ending, evidence = "running", "The wrapper log has no end yet."
    for line in log[start.end() :].splitlines():
        text = line.strip()
        marker = SLURM_CANCEL.search(line)
        if marker and marker.group(1) == job_id:
            if "DUE TO TIME LIMIT" in line.upper():
                return "wall_time", text
            failed = "DUE TO NODE FAIL" in line.upper()
            ending, evidence = "node_failure" if failed else "cancelled", text
        elif text == "Job was cancelled." and ending not in ("cancelled", "node_failure"):
            ending, evidence = "cancelled", text
        elif re.search(r"\boom[-_ ]kill", text, re.I) and ending == "running":
            ending, evidence = "crash", text
        elif ending == "running" and (
            text == "Job exited normally." or text.startswith("Job " + job_id + " completed at ")
        ):
            ending, evidence = "ended", text
    return ending, evidence


# D337: Slurm's states of a job that is over, each with the class of one whose wrapper log does
# not say how it ended. `unknown` is never retried: a time limit is a wall-time stop only when
# the log says so, as before.
SLURM_ENDED = {"CANCELLED": "cancelled", "NODE_FAIL": "node_failure", "BOOT_FAIL": "node_failure",
               "OUT_OF_MEMORY": "crash", "FAILED": "crash", "TIMEOUT": "unknown",
               "DEADLINE": "unknown", "PREEMPTED": "unknown", "COMPLETED": "unknown"}  # fmt: skip
# What a log says that Slurm may know better: no end, or a line Slurm also writes before it
# starts the job again
ASK_SLURM = ("running", "node_failure", "cancelled", "crash")


def ending_by_slurm(ending, state):
    """D337: how a job ended, by Slurm's state first and what its wrapper log says (`ending`,
    one of ASK_SLURM) second: `running` while Slurm has it waiting or running, also after a line
    that its node failed; the log's own ending when Slurm cannot say."""
    if state in IN_FLIGHT:  # a cancelled job is COMPLETING for a moment
        return ending if (ending, state) == ("cancelled", "COMPLETING") else "running"
    if state not in SLURM_ENDED:
        return ending
    known = SLURM_ENDED[state]
    lost = (ending, state) in (("node_failure", "COMPLETED"), ("cancelled", "PREEMPTED"))
    if ending == "running" or known in ("cancelled", "node_failure") or lost:
        return known
    return ending


def ask_slurm(job_id, ending, evidence):
    """`ending_by_slurm` for a job as it is now: (class, evidence naming Slurm's state)."""
    state = slurm_state(job_id)
    if state not in IN_FLIGHT and state not in SLURM_ENDED:
        return ending, evidence
    return ending_by_slurm(ending, state), "Slurm says " + state + ". " + evidence


def output_steps(text):
    """The job steps of a Gaussian output, each from its "Entering Link 1" line."""
    starts = [m.start() for m in GAUSSIAN_STEP.finditer(text)]
    ends = starts[1:] + [len(text)]
    chunks = [text[starts[n] : ends[n]] for n in range(len(starts))]
    # a marker right before another one (both printed) starts no step of its own
    return [c for n, c in enumerate(chunks) if n == len(chunks) - 1 or re.search(r"^ #", c, re.M)]


def optimization_step(record):
    """The index of the input's optimization step, or None (a single point)."""
    for index, step in enumerate(linked_steps(record["input"])):
        lines = re.split(r"\n(?:[ \t]*\n)+", step.strip())[0].splitlines()
        start = next((i for i, line in enumerate(lines) if line.lstrip().startswith("#")), None)
        words = [] if start is None else route_words(" ".join(lines[start:]))
        if any(route_keyword(word)[0] == "OPT" for word in words):
            return index
    return None


def classify_failure(log, job_id, output, record):
    """D272c: (class, evidence) for an ended node job from its wrapper log and copied-back
    output (None when not copied back). Classes: completed, wall_time, wall_time_no_output,
    cancelled, node_failure, unconverged, scf_failure, crash, unknown; running while it has not
    ended."""
    ending, evidence = log_ending(log, job_id)
    if ending in ("unknown", "running", "cancelled", "node_failure", "crash"):
        return ending, evidence
    if ending == "wall_time":
        return ("wall_time" if output is not None else "wall_time_no_output"), evidence
    if output is None:
        return "crash", "The job ended without its output copied home."
    steps = output_steps(output.replace("\r\n", "\n"))
    expected = output_step_count(record["input"])  # D279d: Opt Freq runs as two job steps
    if not steps:
        return "crash", "The output has no Gaussian job step."
    last, index = steps[-1], len(steps) - 1
    error = ERROR_END.search(last)
    if error:
        line = last[error.start() :].splitlines()[0].strip()
        stopped = re.search(r"^ Optimization stopped\.", last, re.M)
        if stopped and index == optimization_step(record):
            reason = last[stopped.start() :].splitlines()[:2]
            return "unconverged", " ".join(r.strip() for r in reason)
        if error.group(1) == "l502" or "Convergence failure -- run terminated." in last:
            return "scf_failure", line
        return "crash", line
    if NORMAL_END.search(last) and len(steps) == expected:
        return "completed", "Every step terminated normally."
    return "crash", "The output stops in step " + str(index + 1) + " of " + str(expected) + "."


def last_point(output, record):
    """The optimization step's own last geometry, in its atom order (Input orientation, or
    Standard orientation when none is printed), skipping a last table that a stop cut off;
    None when the step has none."""
    index = optimization_step(record)
    steps = output_steps(output.replace("\r\n", "\n"))
    if index is None or index >= len(steps):
        return None
    step = steps[index]
    blocks = list(ORIENTATION.finditer(step))
    kind = "Input" if any(b.group(1) == "Input" for b in blocks) else "Standard"
    blocks = [b for b in blocks if b.group(1) == kind]
    for n, block in enumerate(reversed(blocks)):
        try:
            return orientation_atoms(step[block.end() :].splitlines()[1:])
        except ValueError:
            if n:  # only the last table may be cut off, by a stop at the wall time
                raise
    return None


def orientation_atoms(lines):
    """The atoms of one printed orientation table, from the line after its title."""
    atoms, dashes = [], 0
    for line in lines:
        if line.strip().startswith("-----"):
            dashes += 1
            if dashes == 3:
                break
            continue
        if dashes == 2:
            parts = line.split()
            if len(parts) != 6 or not parts[1].isdigit() or not 1 <= int(parts[1]) <= len(SYMBOLS):
                raise ValueError("The output's geometry is unreadable.")
            atoms.append((SYMBOLS[int(parts[1]) - 1], [float(v) for v in parts[3:]]))
    if dashes != 3 or not atoms:
        raise ValueError("The output's geometry is unreadable.")
    return atoms


def same_geometry(first, second):
    """Same atoms in the same order at the same interatomic distances (any orientation)."""
    if [a[0] for a in first] != [a[0] for a in second]:
        return False
    for i in range(len(first)):
        for j in range(i + 1, len(first)):
            a = sum((first[i][1][k] - first[j][1][k]) ** 2 for k in range(3)) ** 0.5
            b = sum((second[i][1][k] - second[j][1][k]) ** 2 for k in range(3)) ** 0.5
            if abs(a - b) > GEOMETRY_MATCH:
                return False
    return True


def attempt_results(root, record):
    """An attempt's own copied-back log, output and checkpoint, read by descriptor; None for a
    file that is not there."""
    stem = record["input_name"][:-4]
    found = {}
    with open_directory(root / ("node-" + record["attempt"]) / "submission") as directory:
        base = Path("/proc/self/fd") / str(directory)
        for suffix, limit in ((".log", FILE_LIMIT), (".out", CHECKPOINT_LIMIT),
                              (".fchk.gz", CHECKPOINT_LIMIT)):  # fmt: skip
            try:
                found[suffix] = read_file(base / (stem + suffix), limit)
            except FileNotFoundError:
                found[suffix] = None
    if found[".log"] is None:
        raise ValueError("The job's wrapper log is not in its submission folder yet.")
    return found


def with_input(root, record):
    """The record with its prepared input, read from its attempt directory."""
    if "input" in record:
        return record
    return {**record, "input": node_preview(root / ("node-" + record["attempt"]), record)["input"]}


def node_failure(control, root, record):
    """D272c: the class of an ended node job, its evidence and whether it may be retried; a
    person's Stop is `cancelled`, a stop to salvage `salvaged` (D303e). A log with no end, or
    none at all, is read with Slurm's own state (D337). A wall-time stop with
    no output copied back gets its time-limit copy here (A220): then `copy` names it, and a
    scan past its top in it has `top` and is not retried."""
    record = with_input(root, record)
    outcome = saved_outcome(*(node_paths(control, record["attempt"])[k]
                              for k in ("receipt", "submit_claim")))  # fmt: skip
    if outcome is None or outcome["state"] != "submitted":
        return {"class": "uncertain", "evidence": "No Slurm receipt is recorded.",
                "retry": False}  # fmt: skip
    stop = stopped_by_person(control, record["attempt"])
    if stop is not None and stop.get("job_id") == outcome["job_id"] and stop.get("salvage"):
        # D303e: stopped to salvage at the person's approval: never retried (D272c), but the
        # node goes on from what it salvaged
        return {"class": "salvaged", "evidence": "Stopped to salvage in Chembook at the "
                "person's approval at " + str(stop["at"]) + " (scancel " + outcome["job_id"]
                + "), salvage snapshot " + str(stop.get("snapshot")) + ". Reason: "
                + str(stop["salvage"].get("reason")), "retry": False,
                "job_id": outcome["job_id"]}  # fmt: skip
    if stop is not None and stop.get("job_id") == outcome["job_id"]:
        return {"class": "cancelled", "evidence": "Stopped in Chembook at " + str(stop["at"])
                + " (scancel " + outcome["job_id"] + ").", "retry": False,
                "job_id": outcome["job_id"]}  # fmt: skip
    if wrapper_log(root, record) is None:
        found, evidence = ask_slurm(outcome["job_id"], "running", "It has no wrapper log, so it "
                                    "was not seen to start.")  # fmt: skip
        if evidence.startswith("Slurm says"):
            return {"class": found, "evidence": evidence, "retry": False,
                    "job_id": outcome["job_id"]}  # fmt: skip
    files = attempt_results(root, record)
    try:
        log = files[".log"].decode("utf-8")
        output = None if files[".out"] is None else files[".out"].decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("The wrapper log or output is not text.") from None
    found, evidence = classify_failure(log, outcome["job_id"], output, record)
    if log_ending(log, outcome["job_id"])[0] in ASK_SLURM:
        found, evidence = ask_slurm(outcome["job_id"], found, evidence)
    extra = {}
    if found == "wall_time_no_output":  # A220: the run directory's output, copied once
        copy, why_not = time_limit_copy(control, root, record)
        if copy is None:
            evidence += " " + why_not
        else:
            found, extra["copy"] = "wall_time", copy[0]
            evidence += (
                " The wrapper copied no output back; the helper copied the run directory's "
                "output to " + SNAPSHOT_DIR + "/" + copy[0]["name"] + " (A220)."
            )  # fmt: skip
    allowed = found in RETRYABLE[record["kind"]] and not record.get("retry_of")
    if "copy" in extra and record["kind"] == "scan":
        top = time_limit_top(root, control, record, copy)
        if top is not None:  # A220: past its top, the scan top comes from the copy
            extra["top"], allowed = top, False
            evidence += (
                " It timed out past its top (point " + str(top["point"]) + "); take the scan "
                "top from the time-limit copy."
            )  # fmt: skip
    elif "copy" in extra and own_checkpoint(record):
        allowed = False
        evidence += " Its retry needs its own checkpoint, which did not come back."
    return {"class": found, "evidence": evidence, "retry": allowed,
            "job_id": outcome["job_id"], **extra}  # fmt: skip


def own_checkpoint(record):
    """A TS child whose retry restarts from its own copied-back checkpoint (D272c), not from
    coordinates (a scan's top, a chosen structure, or a whole input on its parent's geometry)."""
    return (
        record["kind"] == "child"
        and not (record.get("scan_attempt") or record.get("structure"))
        and bool(record.get("checkpoint_name"))
    )


def retry_fields(request):
    if set(request) != {"operation", "request", "attempt", "retry_of"}:
        raise ValueError("Unexpected fields for prepare_node_retry.")
    if (
        any(
            not isinstance(request[k], str) or not HEX32.fullmatch(request[k])
            for k in ("request", "attempt", "retry_of")
        )
        or request["attempt"] == request["retry_of"]
    ):
        raise ValueError("Invalid node request or attempts.")


def checkpoint_atoms(data):
    """The atoms of a gzipped formatted checkpoint, without its state."""
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        text = stream.read(16 * CHECKPOINT_LIMIT + 1).decode("ascii")
    names = ("Atomic numbers", "Current cartesian coordinates")
    sections = fchk_sections(text, names)
    numbers, values = sections["Atomic numbers"], sections["Current cartesian coordinates"]
    return [
        (SYMBOLS[n - 1], [values[3 * i + k] * BOHR for k in range(3)])
        for i, n in enumerate(numbers)
    ]


def prepare_node_retry(request, policy, enabled, control):
    """D272c: one resubmission of an ended node job after a wall-time stop or an unconverged
    optimization (a single point only after a wall-time stop), with the same enrolled job
    description, from the optimization step's own last point, which the helper reads from the
    job's copied-back output itself. Never after a cancellation, without a Slurm receipt, a
    second time, of a retry, or across a re-enrolled job description."""
    retry_fields(request)
    root = Path(policy["work_root"])
    check_root(root)
    source = prepared_node(control, request["retry_of"])
    if source["request"] != request["request"]:
        raise ValueError("Choose an attempt of this node request.")
    if source.get("retry_of"):
        raise ValueError("This attempt is the retry already; it is not retried again (D272c).")
    attempt = request["attempt"]
    paths = node_paths(control, attempt)
    folder = root / ("node-" + attempt)
    if os.path.lexists(paths["done"]):
        stored = prepared_node(control, attempt)
        if stored.get("retry_of") != source["attempt"] or stored["request"] != source["request"]:
            raise ValueError("This node attempt was prepared with different arguments.")
        return node_preview(folder, stored)
    with policy_lock(control, ".submit-node.lock"):
        _, state = node_request_state(control, source["request"])
    done = (state or {}).get("retries", {}).get(source["attempt"])
    if done is not None:
        raise ValueError("This job was retried already, as attempt " + done + " (D272c).")
    kind = source["kind"]
    job = enrolled_job(enabled, kind)
    if job["sha256"] != source["job_sha256"] or job["name"] != source["job_file"]:
        raise ValueError(
            "The operator enrolled another job description since this job: a retry keeps the "
            "method (D266), so none is made."
        )
    if enabled["generator_sha256"] != source["generator_sha256"]:
        raise ValueError(
            "The operator enrolled another input builder since this job: a retry keeps the "
            "method (D266, D279f), so none is made."
        )
    source = with_input(root, source)
    failure = node_failure(control, root, source)
    if "top" in failure:
        raise ValueError(
            "Not retried: the scan timed out past its top (point " + str(failure["top"]["point"])
            + "); prepare the scan top from its time-limit copy (A220)."
        )  # fmt: skip
    if not failure["retry"]:
        raise ValueError(
            "Not retried: the job ended as " + failure["class"].replace("_", " ") + " ("
            + failure["evidence"] + "). Only a wall-time stop or an unconverged optimization "
            "is resubmitted, once (D272c)."
        )  # fmt: skip
    files = attempt_results(root, source)
    output = None if files[".out"] is None else files[".out"].decode("utf-8")
    if output is None and "copy" in failure:  # A220: from its time-limit copy
        try:
            output = read_snapshot(root, control, source, failure["copy"]["name"])[1].decode()
        except UnicodeDecodeError:
            raise ValueError("The time-limit copy is not text.") from None
    point = None if output is None or kind == "scan" else last_point(output, source)
    record = {k: v for k, v in source.items() if k not in ("attempt", "revision", "input")}
    record.update(
        attempt=attempt,
        retry_of=source["attempt"],
        retry_class=failure["class"],
        retry_evidence=failure["evidence"],
        retry_job_id=failure["job_id"],
    )
    # A TS child from a scan's top (D277b) starts from coordinates as a parent does, with the
    # TS job description's five steps and no freeze.
    # D279d: as does a TS child whose whole input ran on its parent's last geometry.
    # D303b: as does a TS child from a chosen structure, from its own copy of that XYZ.
    regenerated = kind == "parent" or (kind == "child" and not own_checkpoint(source))
    values = kind_resources(read_resources(control), kind)
    builder = None  # a retry that reuses the job's input keeps the builder's name it had
    if kind == "scan":
        text, builder = retry_scan(root, enabled, folder, paths, source, record, output, values)
    elif regenerated:
        if point is None:  # stopped before the optimization: from the job's own start again
            with open_directory(root / ("node-" + source["attempt"])) as directory:
                xyz = read_file(Path("/proc/self/fd") / str(directory) / source["geometry"])
            record["retry_from"] = "the job's starting geometry"
        else:
            rows = [str(len(point)), "Last point of attempt " + source["attempt"]]
            rows += [f"{s:<2} {x:16.10f} {y:16.10f} {z:16.10f}" for s, (x, y, z) in point]
            xyz = ("\n".join(rows) + "\n").encode("ascii")
            record["retry_from"] = "the optimization step's last point"
        atoms = parse_xyz(xyz)
        frozen = source["freeze"] if kind == "parent" else None
        # D302b: the same lines as the job, checked again on the geometry it restarts from
        lines = freeze_plan(frozen, [a[1] for a in atoms]) if frozen else None
        command = enrolled_tools(root, enabled, kind)
        env = builder_env(kind, source["charge"], source["multiplicity"], values)
        text, xyz = generate(folder, paths["claim"], command, source["geometry"], atoms, env)
        builder = builder_name(command)
        try:
            check_node_input(text, atoms, source["input_name"][:-4], source["charge"],
                             source["multiplicity"], ts=kind == "child")  # fmt: skip
            if lines:
                text = freeze_coordinates(text, lines)
        except ValueError as exc:
            raise ValueError(str(exc) + " Inspect " + str(folder)) from None
        if "xyz_sha256" in record:  # a TS child of a parent's checkpoint has none (D279d)
            record["xyz_sha256"] = digest(xyz)
    else:
        text = source["input"]
        if kind == "child":
            checkpoint = files[".fchk.gz"]
            name = source["checkpoint_name"]
            lines = [line.strip() for line in files[".log"].decode("utf-8").splitlines()]
            # The staged start checkpoint has the same name: only one the wrapper copied back
            # after this job, and not the staged bytes, is the child's own.
            copied = (
                "Copying './" + name + "' to submission folder..." in lines
                and "File './" + name + "' could not be copied back home!" not in lines
            )
            if (
                point is None
                or checkpoint is None
                or not copied
                or digest(checkpoint) == source["checkpoint_sha256"]
            ):
                raise ValueError(
                    "Not retried: the TS child left no optimization point and formatted "
                    "checkpoint to start from (D272c)."
                )
            try:
                atoms = checkpoint_atoms(checkpoint)
            except (OSError, EOFError, UnicodeDecodeError, KeyError, ValueError, IndexError):
                raise ValueError("The TS child's checkpoint is unreadable.") from None
            if not same_geometry(atoms, point):
                raise ValueError(
                    "The TS child's checkpoint does not hold the optimization's last point."
                )
            record.update(output_sha256=digest(files[".out"]), checkpoint_sha256=digest(checkpoint))
            record["retry_from"] = "the optimization step's last point, in its own checkpoint"
        else:
            record["retry_from"] = "the same verified geometry"
        try:
            claim = os.open(str(paths["claim"]), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise ValueError("Preparation of this attempt is in progress or incomplete.") from None
        os.close(claim)
        if os.path.lexists(folder):
            raise ValueError("Existing or incomplete attempt. Inspect " + str(folder))
        folder.mkdir(mode=0o700)
    if "copy" in failure and record["retry_from"].startswith(
        ("the optimization step's last point", "the scan's last converged point")
    ):
        record["retry_from"] += ", read from its time-limit copy " + failure["copy"]["name"]
    data = text.encode("utf-8")
    if len(data) > LIMIT:
        raise ValueError("The retried input is too large.")
    atomic_write(folder / record["input_name"], data)
    record["revision"] = digest(data)
    commit_node(control, paths, record, values, builder)
    return node_preview(folder, record)


# ---------- D277: a relaxed scan from the enrolled minimum job description ----------
# The agent names the scanned coordinate and the coordinates held fixed by their atoms; the
# helper writes every ModRedundant line itself and refuses anything past the limits of D277d
# and A202.

SCAN_LETTERS = {2: "B", 3: "A", 4: "D"}  # a bond, an angle or a dihedral, by its atom count
SCAN_STEPS = 10  # at most, per scan (D277d)
# The step size and the range of each coordinate (A202): a bond in Å, an angle and a dihedral
# in degrees. The written step keeps `places` decimals, so the agent's step is the one run.
SCAN_LIMITS = {
    "B": {"step": (0.01, 0.10), "range": (0.8, 4.0), "places": 3},
    "A": {"step": (1.0, 15.0), "range": (30.0, 179.0), "places": 1},
    "D": {"step": (1.0, 30.0), "turn": 360.0, "places": 1},
}
SCAN_NAMES = {"B": "bond", "A": "angle", "D": "dihedral"}
ARTICLES = {"B": "A bond", "A": "An angle", "D": "A dihedral"}
HELD = 2  # further coordinates held fixed, at most


def coordinate_atoms(atoms, count):
    """One coordinate's 1-based atom numbers: 2 to 4 distinct ones within the geometry."""
    if (
        not isinstance(atoms, list)
        or len(atoms) not in SCAN_LETTERS
        or any(type(atom) is not int or not 1 <= atom <= count for atom in atoms)
        or len(set(atoms)) != len(atoms)
    ):
        raise ValueError(
            "Name a bond, an angle or a dihedral by 2, 3 or 4 distinct atom numbers of the "
            "XYZ geometry, from 1."
        )
    return SCAN_LETTERS[len(atoms)]


def coordinate_value(positions, atoms):
    """A bond in Å, an angle or a dihedral in degrees, of 0-based positions."""
    points = [positions[atom - 1] for atom in atoms]

    def minus(a, b):
        return [a[k] - b[k] for k in range(3)]

    def dot(a, b):
        return sum(a[k] * b[k] for k in range(3))

    def cross(a, b):
        return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]

    if len(points) == 2:
        return math.sqrt(dot(minus(points[0], points[1]), minus(points[0], points[1])))
    if len(points) == 3:
        a, b = minus(points[0], points[1]), minus(points[2], points[1])
        size = math.sqrt(dot(a, a) * dot(b, b))
        if size < 1e-8:
            raise ValueError("The angle's atoms coincide in the XYZ geometry.")
        return math.degrees(math.acos(max(-1.0, min(1.0, dot(a, b) / size))))
    b1, b2, b3 = (minus(points[n + 1], points[n]) for n in range(3))
    n1, n2 = cross(b1, b2), cross(b2, b3)
    length = math.sqrt(dot(b2, b2))
    if length < 1e-8 or dot(n1, n1) < 1e-12 or dot(n2, n2) < 1e-12:
        raise ValueError("The dihedral's atoms are collinear in the XYZ geometry.")
    m1 = cross(n1, [b2[k] / length for k in range(3)])
    return math.degrees(math.atan2(dot(m1, n2), dot(n1, n2)))


def scan_fields(request):
    """The fields of prepare_node_scan, without the geometry's own checks."""
    fields = {"operation", "request", "attempt", "geometry", "charge", "multiplicity", "scan",
              "hold"}  # fmt: skip
    if set(request) != fields:
        raise ValueError("Unexpected fields for prepare_node_scan.")
    scan, hold = request["scan"], request["hold"]
    if (
        any(
            not isinstance(request[k], str) or not HEX32.fullmatch(request[k])
            for k in ("request", "attempt")
        )
        or not isinstance(request["geometry"], str)
        or not XYZ_NAME.fullmatch(request["geometry"])
        or type(request["charge"]) is not int
        or not -20 <= request["charge"] <= 20
        or type(request["multiplicity"]) is not int
        or not 1 <= request["multiplicity"] <= 20
        or not isinstance(scan, dict)
        or set(scan) != {"atoms", "steps", "step"}
        or type(scan["steps"]) is not int
        or type(scan["step"]) not in (int, float)
        or not isinstance(hold, list)
    ):
        raise ValueError("Invalid node request, attempt, geometry, charge, multiplicity or scan.")


def scan_plan(scan, hold, positions):
    """D277a, d and A202: the scanned coordinate's letter, start and end, checked against the
    limits, and the ModRedundant lines that run it: the scan first, then each held coordinate,
    frozen at its value in the starting geometry."""
    count = len(positions)
    letter = coordinate_atoms(scan["atoms"], count)
    limits, name = SCAN_LIMITS[letter], SCAN_NAMES[letter]
    steps, step = scan["steps"], scan["step"]
    if not 1 <= steps <= SCAN_STEPS:
        raise ValueError("A scan takes 1 to " + str(SCAN_STEPS) + " steps (D277d).")
    low, high = limits["step"]
    unit = " Å" if letter == "B" else "°"
    if not isinstance(step, (int, float)) or not low - 1e-9 <= abs(step) <= high + 1e-9:
        raise ValueError(
            f"{ARTICLES[letter]} scan takes steps of {low:g} to {high:g}{unit}, signed for the "
            "direction "
            "(A202)."
        )
    if abs(round(step, limits["places"]) - step) > 1e-9:
        raise ValueError(
            "Give the step to " + str(limits["places"]) + " decimals for "
            + ARTICLES[letter].lower() + " scan."
        )  # fmt: skip
    if not isinstance(hold, list) or len(hold) > HELD:
        raise ValueError("Hold at most " + str(HELD) + " further coordinates fixed (D277a).")
    named = [sorted(scan["atoms"])]
    for atoms in hold:
        coordinate_atoms(atoms, count)
        if sorted(atoms) in named:
            raise ValueError("Name each coordinate once: the scanned and held ones differ (A202).")
        named.append(sorted(atoms))
    start = coordinate_value(positions, scan["atoms"])
    end = start + steps * step
    if letter == "D":
        if abs(steps * step) > limits["turn"] + 1e-9:
            raise ValueError("A dihedral scan turns at most 360° in all (A202).")
    else:
        bottom, top = limits["range"]
        for value in (start, end):
            if not bottom <= value <= top:
                raise ValueError(
                    f"{ARTICLES[letter]} scan stays between {bottom:g} and {top:g}{unit} at both "
                    "ends; "
                    f"this one runs from {start:.3f} to {end:.3f}{unit} (D277d, A202)."
                )
    for atoms in hold:  # a coordinate Gaussian could not hold: linear, or atoms in a line
        if not 0.5 < coordinate_value(positions, atoms) < 179.5 and len(atoms) == 3:
            raise ValueError("A held angle must not be linear.")
    written = format(step, "." + str(limits["places"]) + "f")
    lines = [letter + " " + " ".join(str(a) for a in scan["atoms"]) + f" S {steps} {written}"]
    lines += [SCAN_LETTERS[len(a)] + " " + " ".join(str(n) for n in a) + " F" for a in hold]
    coordinate = {"type": name, "start": round(start, 4), "end": round(end, 4)}
    return coordinate, lines


def scan_input(text, lines):
    """The four steps of the enrolled minimum with the scan's lines in step 4 (D277a)."""
    return constrain_optimization(text, lines, drop_frequency=True, what="a relaxed scan")


def prepare_node_scan(request, policy, enabled, control):
    """D277: a relaxed scan of a node request from the agent's XYZ with the enrolled minimum."""
    scan_fields(request)
    root = Path(policy["work_root"])
    check_root(root)
    attempt, name = request["attempt"], request["geometry"]
    stem = name[:-4]
    job = enabled["jobs"][NODE_KINDS["scan"]]
    record = {
        "kind": "scan",
        "request": request["request"],
        "attempt": attempt,
        "geometry": name,
        "charge": request["charge"],
        "multiplicity": request["multiplicity"],
        "freeze": None,
        "scan": request["scan"],
        "hold": request["hold"],
        "job_file": job["name"],
        "job_sha256": job["sha256"],
        "generator_sha256": enabled["generator_sha256"],
        "input_name": stem + ".inp",
    }
    paths = node_paths(control, attempt)
    folder = root / ("node-" + attempt)
    computed = ("revision", "xyz_sha256", "coordinate", "constraints")
    if os.path.lexists(paths["done"]):
        stored = prepared_node(control, attempt)
        if as_asked(stored, computed) != record:
            raise ValueError("This node attempt was prepared with different arguments.")
        return node_preview(folder, stored)
    check_request_open(control, record["request"], record["charge"], record["multiplicity"], "scan")
    inbox = root / "geometries"
    if inbox.is_symlink():
        raise ValueError("The geometries directory must be inside the pilot.")
    xyz = read_file(inbox / name, FILE_LIMIT)
    atoms = parse_xyz(xyz)
    coordinate, lines = scan_plan(record["scan"], record["hold"], [a[1] for a in atoms])
    command = enrolled_tools(root, enabled, "scan")
    values = kind_resources(read_resources(control), "scan")
    env = builder_env("scan", record["charge"], record["multiplicity"], values)
    text, xyz = generate(folder, paths["claim"], command, name, atoms, env)
    try:
        check_node_input(text, atoms, stem, record["charge"], record["multiplicity"])
        text = scan_input(text, lines)
    except ValueError as exc:
        raise ValueError(str(exc) + " Inspect " + str(folder)) from None
    data = text.encode("utf-8")
    if len(data) > LIMIT:
        raise ValueError("The scan's input is too large.")
    atomic_write(folder / record["input_name"], data)
    record.update(
        revision=digest(data), xyz_sha256=digest(xyz), coordinate=coordinate, constraints=lines
    )
    commit_node(control, paths, record, values, builder_name(command))
    return node_preview(folder, record)


# ---------- D277b: the top of a scan and the TS child it starts ----------
# The helper reads the scan's own copied-back output, never the agent's numbers: each converged
# point's SCF energy and geometry, the structure's jump in each step, the sudden drops that
# split the scan into parts, and the top, a converged point between two lower ones of its part.

SCAN_POINT = re.compile(
    r"^ Step number\s+\d+ out of a maximum of\s+\d+ on scan point\s+(\d+) out of\s+(\d+)"
)
SCF_DONE = re.compile(r"^ SCF Done:\s+E\(\S+\)\s+=\s+(\S+)")
# A converged point ends on " Optimization completed." or, when it starts converged (often
# point 1), " Optimization completed on the basis of negligible forces.": match both.
CONVERGED = " Optimization completed"
DROP_FACTOR = 3.0  # A202: a drop's step jumps at least this many times the other steps' median
HARTREE = 627.509474  # kcal/mol (CODATA 2018), for the review


def scan_points(output, record):
    """The scan step's converged points in order: (point, SCF energy, atoms in the input
    orientation, else the standard one, in the XYZ's atom order) (A202)."""
    index = optimization_step(record)
    steps = output_steps(output.replace("\r\n", "\n"))
    if index is None or index >= len(steps):
        raise ValueError("The output has no scan step.")
    lines = steps[index].splitlines()
    titles = [(n, m.group(1)) for n, line in enumerate(lines) for m in [ORIENTATION.match(line)]
              if m]  # fmt: skip
    kind = "Input" if any(found == "Input" for _, found in titles) else "Standard"
    points, atoms, energy, point = [], None, None, None
    for n, line in enumerate(lines):
        title = ORIENTATION.match(line)
        if title and title.group(1) == kind:
            atoms = orientation_atoms(lines[n + 1 :])
            continue
        match = SCF_DONE.match(line)
        if match:
            try:
                energy = float(match.group(1).replace("D", "E"))
            except ValueError:
                raise ValueError("The scan's SCF energy is unreadable.") from None
            continue
        match = SCAN_POINT.match(line)
        if match:
            point = int(match.group(1))
        elif line.startswith(CONVERGED):
            if point is None or atoms is None or energy is None:
                raise ValueError("A converged scan point has no point number, geometry or energy.")
            if points and point != points[-1][0] + 1 or not points and point != 1:
                raise ValueError("The scan's converged points are not in order from point 1.")
            points.append((point, energy, atoms))
    return points


def jacobi_largest(matrix):
    """The largest eigenvalue of a small symmetric matrix (cyclic Jacobi rotations)."""
    a = [row[:] for row in matrix]
    size = len(a)
    for _ in range(100):
        off = sum(a[i][j] ** 2 for i in range(size) for j in range(size) if i != j)
        if off < 1e-22:
            break
        for p in range(size):
            for q in range(p + 1, size):
                if abs(a[p][q]) < 1e-30:
                    continue
                theta = (a[q][q] - a[p][p]) / (2 * a[p][q])
                t = math.copysign(1.0, theta) / (abs(theta) + math.sqrt(theta * theta + 1))
                c = 1 / math.sqrt(t * t + 1)
                s = t * c
                for k in range(size):
                    akp, akq = a[k][p], a[k][q]
                    a[k][p], a[k][q] = c * akp - s * akq, s * akp + c * akq
                for k in range(size):
                    apk, aqk = a[p][k], a[q][k]
                    a[p][k], a[q][k] = c * apk - s * aqk, s * apk + c * aqk
    return max(a[i][i] for i in range(size))


def aligned_rmsd(first, second):
    """RMSD in Å of two geometries after the best rotation and translation, on all atoms
    (Horn's quaternion method)."""
    n = len(first)
    centres = [[sum(p[k] for p in g) / n for k in range(3)] for g in (first, second)]
    a = [[p[k] - centres[0][k] for k in range(3)] for p in first]
    b = [[p[k] - centres[1][k] for k in range(3)] for p in second]
    m = [[sum(a[i][x] * b[i][y] for i in range(n)) for y in range(3)] for x in range(3)]
    (sxx, sxy, sxz), (syx, syy, syz), (szx, szy, szz) = m
    horn = [
        [sxx + syy + szz, syz - szy, szx - sxz, sxy - syx],
        [syz - szy, sxx - syy - szz, sxy + syx, szx + sxz],
        [szx - sxz, sxy + syx, -sxx + syy - szz, syz + szy],
        [sxy - syx, szx + sxz, syz + szy, -sxx - syy + szz],
    ]
    total = sum(v * v for p in a + b for v in p)
    return math.sqrt(max(0.0, (total - 2 * jacobi_largest(horn)) / n))


def median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def scan_steps(points):
    """Each step between consecutive converged points: its energy change in kcal/mol and the
    aligned RMSD of the structures."""
    return [
        {
            "to": points[n][0],
            "energy_change": round((points[n][1] - points[n - 1][1]) * HARTREE, 3),
            "rmsd": round(
                aligned_rmsd([a[1] for a in points[n - 1][2]], [a[1] for a in points[n][2]]), 4
            ),
        }  # fmt: skip
        for n in range(1, len(points))
    ]


def scan_shape(energies, steps, named):
    """A202: the drops of a scan, its parts and its top, from each point's energy (in order
    from point 1), each step's energy change and RMSD, and the agent's named drops
    ({point: reason}, the step's end point). A step is a drop when the energy falls and its
    RMSD is at least DROP_FACTOR times the median of the scan's other steps (with at least two
    others), or when the agent names it. The top is the highest point between two lower
    converged points of one part, the highest such over the parts."""
    if [s["to"] for s in steps] != list(range(2, len(energies) + 1)):
        raise ValueError("The scan's steps do not join its converged points in order.")
    marked = []
    for n, step in enumerate(steps):
        others = [s["rmsd"] for k, s in enumerate(steps) if k != n]
        typical = median(others) if len(others) >= 2 else None
        falls = step["energy_change"] < 0
        found = (
            falls
            and typical is not None
            and step["rmsd"] > 1e-3
            and step["rmsd"] >= DROP_FACTOR * typical
        )
        reason = named.get(step["to"])
        if reason is not None and not falls:
            raise ValueError(
                "The energy does not fall in the step to point " + str(step["to"])
                + "; a named drop must be one in which it does (A202)."
            )  # fmt: skip
        marked.append({**step, "median_others": None if typical is None else round(typical, 4),
                       "drop": bool(found or reason is not None), "named": reason})  # fmt: skip
    unknown = set(named) - {s["to"] for s in steps}
    if unknown:
        raise ValueError("Name a drop by the point after it, one of the scan's converged points.")
    parts, current = [], [1] if energies else []
    for step in marked:
        if step["drop"]:
            parts.append(current)
            current = []
        current.append(step["to"])
    if current:
        parts.append(current)
    top = None
    for part in parts:
        highest = max(part, key=lambda point: energies[point - 1])
        inside = part[0] < highest < part[-1]
        lower = inside and all(
            energies[neighbour - 1] < energies[highest - 1] for neighbour in (highest - 1,
                                                                              highest + 1)
        )  # fmt: skip
        if lower and (top is None or energies[highest - 1] > energies[top - 1]):
            top = highest
    last = parts[-1] if parts else []
    if top is not None:
        shape = "top"
    elif len(last) < 2:
        shape = "too_few"
    elif max(last, key=lambda p: energies[p - 1]) == last[-1]:
        shape = "climbs_to_end"
    elif len(parts) > 1:
        shape = "falls_after_drop"
    else:
        shape = "falls_from_start"
    return {"steps": marked, "parts": parts, "top": top, "shape": shape}


SHAPES = {
    "climbs_to_end": "climbs to its last converged point: no top yet; continue it outward",
    "falls_after_drop": "falls after its last drop: reverse it from the first point after the drop",
    "falls_from_start": "falls from its start: no top in this direction",
    "too_few": "has too few converged points after its last drop for a top",
}


def top_fields(request):
    fields = {"operation", "request", "attempt", "scan_attempt", "charge", "multiplicity",
              "output_sha256", "drops"}  # fmt: skip
    extra = set(request) - fields
    if not fields <= set(request) or extra not in (set(), {"snapshot", "exception"},
                                                   {"snapshot"}):  # fmt: skip
        raise ValueError("Unexpected fields for prepare_node_scan_top.")
    if "exception" in extra:  # D303d: from a snapshot of the running scan, approved
        exception_shape(request["exception"], ("scan_top_running",))
    if extra:  # D303e: alone, from the salvage snapshot of a scan stopped to salvage
        if not isinstance(request["snapshot"], str) or not (
            request["snapshot"] == "latest" or SNAPSHOT_NAME.fullmatch(request["snapshot"])
        ):
            raise ValueError("Name a snapshot of the scan, or 'latest'.")
    drops = request["drops"]
    if (
        any(
            not isinstance(request[k], str) or not HEX32.fullmatch(request[k])
            for k in ("request", "attempt", "scan_attempt")
        )
        or request["attempt"] == request["scan_attempt"]
        or not isinstance(request["output_sha256"], str)
        or not HEX64.fullmatch(request["output_sha256"])
        or type(request["charge"]) is not int
        or type(request["multiplicity"]) is not int
        or not isinstance(drops, list)
        or len(drops) > SCAN_STEPS
        or any(
            not isinstance(d, dict)
            or set(d) != {"point", "reason"}
            or type(d["point"]) is not int
            or not 2 <= d["point"] <= SCAN_STEPS + 1
            or not isinstance(d["reason"], str)
            or not 0 < len(d["reason"].strip()) <= 1000
            for d in drops
        )
        or len({d["point"] for d in drops}) != len(drops)
    ):
        raise ValueError("Invalid node request, attempts, digest or named drops.")


def scan_output(root, control, scan):
    """The scan's own copied-back output and its Slurm job ID, read by descriptor."""
    outcome = saved_outcome(*(node_paths(control, scan["attempt"])[k]
                              for k in ("receipt", "submit_claim")))  # fmt: skip
    if outcome is None or outcome["state"] != "submitted":
        raise ValueError("Choose a submitted scan with a recorded Slurm receipt.")
    files = attempt_results(root, scan)
    if files[".out"] is None:
        raise ValueError("The scan's output is not in its submission folder yet.")
    return outcome["job_id"], files[".out"]


def read_scan(root, control, scan, named, snapshot=None):
    """The scan's job ID, output digest, converged points and shape, from its own output; or,
    D303d, from a snapshot of it running (`snapshot`: its record and bytes), up to its last
    converged point."""
    if snapshot is None:
        job_id, data = scan_output(root, control, scan)
        read = data
    else:
        job_id, data = snapshot[0]["job_id"], snapshot[1]
        read = converged_part(data)
    try:
        text = read.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("The scan's output is not text.") from None
    points = scan_points(text, with_input(root, scan))
    if not points:
        raise ValueError("The scan has no converged point.")
    shape = scan_shape([p[1] for p in points], scan_steps(points), named)
    shape["points"] = [{"point": p[0], "energy": p[1]} for p in points]
    return job_id, digest(data), points, shape


def same_snapshot(request, stored):
    """A repeated preparation names the snapshot it read, or 'latest', or none as before."""
    if ("snapshot" in request) != ("snapshot" in stored):
        return False
    if "snapshot" not in request:
        return True
    return request["snapshot"] in ("latest", stored["snapshot"]["name"])


def xyz_text(atoms, title):
    rows = [str(len(atoms)), title]
    rows += [f"{s:<2} {x:16.10f} {y:16.10f} {z:16.10f}" for s, (x, y, z) in atoms]
    return ("\n".join(rows) + "\n").encode("ascii")


def prepare_node_scan_top(request, policy, enabled, control):
    """D277b: the TS child from the top of a finished scan, all five steps of the enrolled TS
    job description started from the top's coordinates, which the helper reads itself."""
    top_fields(request)
    root = Path(policy["work_root"])
    check_root(root)
    scan = prepared_node(control, request["scan_attempt"])
    if (
        scan.get("kind") != "scan"
        or scan["request"] != request["request"]
        or (scan["charge"], scan["multiplicity"]) != (request["charge"], request["multiplicity"])
    ):
        raise ValueError("Choose a relaxed scan of this node request.")
    job = enabled["jobs"][NODE_KINDS["child"]]
    stem = scan["input_name"][:-4][:76] + "-top"
    atoms = scan["scan"]["atoms"]
    record = {
        "kind": "child",
        "request": request["request"],
        "attempt": request["attempt"],
        "scan_attempt": scan["attempt"],
        "geometry": stem + ".xyz",
        "charge": scan["charge"],
        "multiplicity": scan["multiplicity"],
        # a scanned bond takes the frozen bond's place in the verdict (A202, D302)
        "freeze": [atoms] if len(atoms) == 2 else None,
        "coordinate_atoms": atoms,
        "drops": request["drops"],
        "output_sha256": request["output_sha256"],
        "job_file": job["name"],
        "job_sha256": job["sha256"],
        "generator_sha256": enabled["generator_sha256"],
        "input_name": stem + ".inp",
    }
    if "exception" in request:  # D303f, A216: the receipt holds the exception
        record["exception"] = request["exception"]
    paths = node_paths(control, request["attempt"])
    folder = root / ("node-" + request["attempt"])
    computed = ("revision", "xyz_sha256", "scan_job_id", "top", "shape", "snapshot")
    if os.path.lexists(paths["done"]):
        stored = prepared_node(control, request["attempt"])
        if as_asked(stored, computed) != record or not same_snapshot(request, stored):
            raise ValueError("This node attempt was prepared with different arguments.")
        return node_preview(folder, stored)
    check_request_open(control, record["request"], record["charge"], record["multiplicity"],
                       "child")  # fmt: skip
    named = {d["point"]: d["reason"].strip() for d in request["drops"]}
    snapshot = None
    if "exception" in request:
        snapshot = read_snapshot(root, control, scan, request["snapshot"])
    elif "snapshot" in request:  # D303e, A220: a salvage snapshot or a time-limit copy
        snapshot = ended_snapshot(root, control, scan, request["snapshot"])
    job_id, output, points, shape = read_scan(root, control, scan, named, snapshot)
    if output != request["output_sha256"]:
        raise ValueError("The scan's output changed since it was read. Read it again.")
    again = [str(step["to"]) for step in shape["steps"] if step["drop"]]
    if scan.get("direction") == "reverse" and again:
        raise ValueError(
            "No TS child: the reversal drops again, into point " + ", ".join(again)
            + " (A202). Report its curve instead."
        )  # fmt: skip
    if shape["top"] is None:
        raise ValueError(
            "No TS child: the scan " + SHAPES[shape["shape"]] + " (D277b). Its parts: "
            + "; ".join("points " + str(p[0]) + "-" + str(p[-1]) for p in shape["parts"]) + "."
        )  # fmt: skip
    with open_directory(root / ("node-" + scan["attempt"])) as directory:
        first = read_file(Path("/proc/self/fd") / str(directory) / scan["geometry"], FILE_LIMIT)
    if digest(first) != scan["xyz_sha256"]:
        raise ValueError("The scan's copy of its XYZ changed.")
    top = points[shape["top"] - 1]
    if [a[0] for a in top[2]] != [a[0] for a in parse_xyz(first)]:
        raise ValueError("The scan's top has other atoms than its starting XYZ.")
    title = "Top of scan attempt " + scan["attempt"] + ", point " + str(top[0])
    atoms = parse_xyz(xyz_text(top[2], title))
    command = enrolled_tools(root, enabled, "child")
    values = kind_resources(read_resources(control), "child")
    env = builder_env("child", record["charge"], record["multiplicity"], values)
    text, xyz = generate(folder, paths["claim"], command, record["geometry"], atoms, env)
    try:
        check_node_input(text, atoms, stem, record["charge"], record["multiplicity"], ts=True)
    except ValueError as exc:
        raise ValueError(str(exc) + " Inspect " + str(folder)) from None
    data = text.encode("utf-8")
    if len(data) > LIMIT:
        raise ValueError("The TS input is too large.")
    atomic_write(folder / record["input_name"], data)
    record.update(
        revision=digest(data),
        xyz_sha256=digest(xyz),
        scan_job_id=job_id,
        top={"point": top[0], "energy": top[1]},
        shape=shape,
    )
    if snapshot is not None:  # A216: the review names the file it read and its time
        record["snapshot"] = snapshot[0]
    commit_node(control, paths, record, values, builder_name(command))
    return node_preview(folder, record)


# ---------- D277b-c: a scan that continues or reverses another, and a scan's retry ----------
# The agent names the scan and the direction; the helper reads the starting point from the
# scan's own output and keeps its coordinate, step size and held coordinates.

COMPLETED = "\n" + CONVERGED
DIRECTIONS = {  # the shape each needs (D277b) and the suffix of its XYZ
    "continue": ("climbs_to_end", "-cont"),
    "reverse": ("falls_after_drop", "-rev"),
}


def next_fields(request):
    fields = {"operation", "request", "attempt", "scan_attempt", "direction", "steps", "charge",
              "multiplicity", "output_sha256", "drops"}  # fmt: skip
    extra = set(request) - fields
    if not fields <= set(request) or extra not in (set(), {"snapshot"}):  # D303e
        raise ValueError("Unexpected fields for prepare_node_scan_next.")
    if request["direction"] not in DIRECTIONS or type(request["steps"]) is not int:
        raise ValueError("Give the direction, continue or reverse, and the number of steps.")
    top_fields({k: v for k, v in request.items() if k not in ("direction", "steps")})


def scan_start_xyz(root, scan, atoms, title):
    """A point of the scan as an XYZ, after checking that it has the scan's own atoms."""
    with open_directory(root / ("node-" + scan["attempt"])) as directory:
        first = read_file(Path("/proc/self/fd") / str(directory) / scan["geometry"], FILE_LIMIT)
    if digest(first) != scan["xyz_sha256"]:
        raise ValueError("The scan's copy of its XYZ changed.")
    if [a[0] for a in atoms] != [a[0] for a in parse_xyz(first)]:
        raise ValueError("The scan's point has other atoms than its starting XYZ.")
    return xyz_text(atoms, title)


def scan_job_input(root, enabled, folder, paths, record, xyz, values):
    """The enrolled minimum generated on `xyz`, checked as for a parent, with the record's scan
    and held coordinates written into step 4 (D277a); records the plan. Returns the input and
    the builder's name."""
    atoms = parse_xyz(xyz)
    coordinate, lines = scan_plan(record["scan"], record["hold"], [a[1] for a in atoms])
    command = enrolled_tools(root, enabled, "scan")
    env = builder_env("scan", record["charge"], record["multiplicity"], values)
    text, xyz = generate(folder, paths["claim"], command, record["geometry"], atoms, env)
    try:
        check_node_input(text, atoms, record["input_name"][:-4], record["charge"],
                         record["multiplicity"])  # fmt: skip
        text = scan_input(text, lines)
    except ValueError as exc:
        raise ValueError(str(exc) + " Inspect " + str(folder)) from None
    record.update(xyz_sha256=digest(xyz), coordinate=coordinate, constraints=lines)
    return text, builder_name(command)


def prepare_node_scan_next(request, policy, enabled, control):
    """D277b: a scan that continues another outward from its last converged point, or reverses
    it from the first point after its last drop back toward its start, with the same
    coordinate, step size and held coordinates. The helper reads the point from the scan's
    own output; a continuation needs a scan that climbs to its end, a reversal one that falls
    after a drop. It is one of the request's 2 scans."""
    next_fields(request)
    root = Path(policy["work_root"])
    check_root(root)
    scan = prepared_node(control, request["scan_attempt"])
    if (
        scan.get("kind") != "scan"
        or scan["request"] != request["request"]
        or (scan["charge"], scan["multiplicity"]) != (request["charge"], request["multiplicity"])
    ):
        raise ValueError("Choose a relaxed scan of this node request.")
    direction = request["direction"]
    needed, suffix = DIRECTIONS[direction]
    job = enabled["jobs"][NODE_KINDS["scan"]]
    stem = scan["input_name"][:-4][: 80 - len(suffix)] + suffix
    step = scan["scan"]["step"]
    record = {
        "kind": "scan",
        "request": request["request"],
        "attempt": request["attempt"],
        "scan_attempt": scan["attempt"],
        "direction": direction,
        "geometry": stem + ".xyz",
        "charge": scan["charge"],
        "multiplicity": scan["multiplicity"],
        "freeze": None,
        "scan": {
            "atoms": scan["scan"]["atoms"],
            "steps": request["steps"],
            "step": step if direction == "continue" else -step,
        },
        "hold": scan["hold"],
        "drops": request["drops"],
        "output_sha256": request["output_sha256"],
        "job_file": job["name"],
        "job_sha256": job["sha256"],
        "generator_sha256": enabled["generator_sha256"],
        "input_name": stem + ".inp",
    }
    paths = node_paths(control, request["attempt"])
    folder = root / ("node-" + request["attempt"])
    computed = ("revision", "xyz_sha256", "coordinate", "constraints", "scan_job_id",
                "from_point", "shape", "snapshot")  # fmt: skip
    if os.path.lexists(paths["done"]):
        stored = prepared_node(control, request["attempt"])
        if as_asked(stored, computed) != record or not same_snapshot(request, stored):
            raise ValueError("This node attempt was prepared with different arguments.")
        return node_preview(folder, stored)
    check_request_open(control, record["request"], record["charge"], record["multiplicity"],
                       "scan")  # fmt: skip
    named = {d["point"]: d["reason"].strip() for d in request["drops"]}
    snapshot = None
    if "snapshot" in request:  # D303e: from the salvage snapshot of a scan stopped to salvage
        snapshot = salvage_snapshot(root, control, scan, request["snapshot"])
    job_id, output, points, shape = read_scan(root, control, scan, named, snapshot)
    if output != request["output_sha256"]:
        raise ValueError("The scan's output changed since it was read. Read it again.")
    if shape["top"] is not None:
        raise ValueError(
            "The scan has a top at point " + str(shape["top"]) + ": prepare the TS child "
            "from it (D277b)."
        )  # fmt: skip
    if shape["shape"] != needed:
        raise ValueError(
            "Not " + ("continued" if direction == "continue" else "reversed") + ": the scan "
            + SHAPES[shape["shape"]] + " (D277b)."
        )  # fmt: skip
    # continued from its last converged point, reversed from the first point after its last drop
    point = points[-1] if direction == "continue" else points[shape["parts"][-1][0] - 1]
    title = "Point " + str(point[0]) + " of scan attempt " + scan["attempt"]
    xyz = scan_start_xyz(root, scan, point[2], title)
    values = kind_resources(read_resources(control), "scan")
    text, builder = scan_job_input(root, enabled, folder, paths, record, xyz, values)
    data = text.encode("utf-8")
    if len(data) > LIMIT:
        raise ValueError("The scan's input is too large.")
    atomic_write(folder / record["input_name"], data)
    record.update(
        revision=digest(data),
        scan_job_id=job_id,
        from_point={"point": point[0], "energy": point[1]},
        shape=shape,
    )
    if snapshot is not None:  # A216: the review names the file it read and its time
        record["snapshot"] = snapshot[0]
    commit_node(control, paths, record, values, builder)
    return node_preview(folder, record)


def retry_scan(root, enabled, folder, paths, source, record, output, values):
    """D277c: a scan's one retry (D272c) continues from its last converged point with the steps
    it has left, the same coordinate, step size and held coordinates; with no converged point
    it starts again from its own XYZ."""
    # read up to its last converged point: a job stopped at its wall time may end mid-table
    text = "" if output is None else output.replace("\r\n", "\n")
    end = text.rfind(COMPLETED)
    points = [] if end < 0 else scan_points(text[: end + len(COMPLETED)] + "\n", source)
    if points:
        last = points[-1]
        left = source["scan"]["steps"] - (last[0] - 1)
        if left < 1:
            raise ValueError("Not retried: the scan converged all its points (D272c).")
        title = "Last converged point " + str(last[0]) + " of attempt " + source["attempt"]
        xyz = scan_start_xyz(root, source, last[2], title)
        record["scan"] = dict(source["scan"], steps=left)
        record["retry_from"] = (
            "the scan's last converged point " + str(last[0]) + ", with the "
            + str(left) + " steps it has left"
        )  # fmt: skip
    else:
        with open_directory(root / ("node-" + source["attempt"])) as directory:
            xyz = read_file(Path("/proc/self/fd") / str(directory) / source["geometry"])
        record["retry_from"] = "the scan's starting geometry, with all its steps"
    return scan_job_input(root, enabled, folder, paths, record, xyz, values)


# ---------- D272a-b: the standing budget of node submissions ----------

BUDGET_FILE = ".node-budget.json"  # private to the operator; the helper keeps its ledger here
DEFAULT_BUDGET = {"jobs": 4, "core_hours": 4000}  # D272b
IN_FLIGHT = {"PENDING", "RUNNING", "REQUEUED", "RESIZING", "SUSPENDED", "CONFIGURING",
             "COMPLETING", "STAGE_OUT", "SIGNALING", "REQUEUE_HOLD", "REQUEUE_FED"}  # fmt: skip
SLURM_TIME = "%Y-%m-%dT%H:%M:%S"
BUDGET_FIELDS = {"work_root", "minimum_attempt", "jobs", "core_hours", "renewed", "ledger"}
WRAPPER_START = re.compile(
    r"^Starting job [0-9]+ on \S+ on Saga at \w+ (\w+) +(\d+) (\d\d:\d\d:\d\d) (CET|CEST) "
    r"(\d{4})$",
    re.M,
)


def now_stamp():
    return time.strftime(SLURM_TIME, time.localtime())


def parse_local(text):
    """A Slurm or ledger time, in Saga's local time, as a timestamp; None when unknown."""
    try:
        return time.mktime(time.strptime(text, SLURM_TIME))
    except (TypeError, ValueError, OverflowError):
        return None


def budget_command(jobs, core_hours):
    return (
        "python3 ~/.local/lib/chembook3d/saga_prepare.py set-budget "
        + str(jobs) + " " + str(core_hours)
    )  # fmt: skip


def set_budget(jobs=None, core_hours=None):
    """Operator command: set or renew the standing budget (D272a-b). Jobs still in flight carry
    over with what is left of their allocation; the ledger keeps its lines and gains a renewal
    line."""
    jobs = DEFAULT_BUDGET["jobs"] if jobs is None else int(jobs)
    core_hours = DEFAULT_BUDGET["core_hours"] if core_hours is None else int(core_hours)
    control = checked_control()
    # D278d: at least one allocation, the largest of the operator's current job settings
    least = largest_allocation(control)
    if not 1 <= jobs <= 100 or not least <= core_hours <= 10_000_000:
        raise ValueError(
            "Give 1 to 100 jobs at once and at least " + str(least) + " core-hours, the largest "
            "allocation of the current job settings (nodes x cores x hours)."
        )  # fmt: skip
    with policy_lock(control, ".submit-node.lock"):
        policy = json.loads(private_read(control / MARKER))
        node_policy(control, policy)  # the project job descriptions are enrolled
        budget = read_budget(control)
        if budget is None:
            budget = {"work_root": policy["work_root"], "minimum_attempt": policy["attempt"],
                      "ledger": []}  # fmt: skip
        elif (budget["work_root"], budget["minimum_attempt"]) != (
            policy["work_root"],
            policy["attempt"],
        ):
            raise ValueError("The budget belongs to a different pilot directory.")
        at = now_stamp()
        budget.update(jobs=jobs, core_hours=core_hours, renewed=at)
        budget["ledger"].append(
            {"type": "renewal", "at": at, "jobs": jobs, "core_hours": core_hours}
        )
        atomic_write(control / BUDGET_FILE, json.dumps(budget).encode())
    return budget


def read_budget(control):
    """The operator's budget with its ledger, or None when none was set."""
    try:
        budget = json.loads(
            private_read(control / BUDGET_FILE, FILE_LIMIT), object_pairs_hook=distinct_fields
        )
    except FileNotFoundError:
        return None
    if (
        not isinstance(budget, dict)
        or set(budget) != BUDGET_FIELDS
        or type(budget["jobs"]) is not int
        or type(budget["core_hours"]) is not int
        or not isinstance(budget["ledger"], list)
        or not all(isinstance(line, dict) for line in budget["ledger"])
        or parse_local(budget["renewed"]) is None
    ):
        raise ValueError("Invalid node budget. Ask the operator to run set-budget again.")
    return budget


def slurm(command):
    """A Slurm query's output; "" when Slurm does not know the job; None when it could not
    answer."""
    try:
        done = subprocess.run(
            command, timeout=30, stdin=subprocess.DEVNULL, capture_output=True, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode:
        return "" if b"Invalid job id" in done.stderr else None
    return done.stdout.decode("utf-8", errors="replace")


def wrapper_start(text):
    """The start on the wrapper log's first line (Saga's CET or CEST) as a timestamp."""
    match = WRAPPER_START.search(text)
    if not match:
        return None
    month, day, clock, zone, year = match.groups()
    try:
        parsed = time.strptime(" ".join((year, month, day, clock)), "%Y %b %d %H:%M:%S")
    except ValueError:
        return None
    return calendar.timegm(parsed) - (3600 if zone == "CET" else 7200)


def wrapper_log(root, record):
    """The attempt's wrapper log and when it last changed, or None."""
    try:
        with open_directory(root / ("node-" + record["attempt"]) / "submission") as directory:
            path = Path("/proc/self/fd") / str(directory) / (record["input_name"][:-4] + ".log")
            return read_file(path, FILE_LIMIT).decode("utf-8", errors="replace"), os.stat(
                path
            ).st_mtime
    except OSError:
        return None


# Ends after which Slurm may start the job again under its own ID (D345)
REQUEUED_AFTER = {"NODE_FAIL", "BOOT_FAIL", "PREEMPTED"}


def in_queue(job_id):
    """Whether squeue lists the job; None when it could not answer."""
    out = slurm(["squeue", "-h", "-j", job_id, "-o", "%T"])
    return None if out is None else bool(out.strip())


def job_times(root, record, job_id):
    """D272a: (in_flight, start, end) of a submitted job, from Slurm accounting first, then the
    queue, then the wrapper log; in flight when nothing can tell. After a node failure or a
    preemption the queue decides, since the job may wait to start again (D345)."""
    out = slurm(["sacct", "-j", job_id, "-X", "-n", "-P", "-o", "State,Start,End"])
    if out and out.strip():
        fields = (out.strip().splitlines()[0].split("|") + ["", "", ""])[:3]
        state = (fields[0].split() or [""])[0].rstrip("+")
        if state in IN_FLIGHT:
            return True, parse_local(fields[1]), None
        if state in REQUEUED_AFTER and in_queue(job_id) is not False:
            return True, None, None
        if state:
            return False, parse_local(fields[1]), parse_local(fields[2])
    queued = in_queue(job_id)
    if queued:
        return True, None, None
    log = wrapper_log(root, record)
    if log is None:
        return queued is None, None, None
    once = STARTED.findall(log[0]) == [job_id]  # started twice: its log does not end the charge
    start = wrapper_start(log[0]) if once else None
    if not once or log_ending(log[0], job_id)[0] in ("running", "unknown"):
        return queued is None, start, None
    return False, start, log[1]


def line_resources(line):
    """The values a ledger charge was made with; a charge from before D278 has 1/40/24."""
    values = {k: line.get(k) for k in RESOURCES}
    return values if resources_within(values) else dict(RESOURCES)


ASKED_AGAIN = 30 * 24 * 3600.0  # seconds after its charge in which a job may still come back


def known_end(line):
    """The times a ledger line keeps of its ended job, or None when Slurm is to be asked. A line
    from before D345 may hold the end of a run after which Slurm started the job again, so it is
    asked about once more, unless it is old; `settled` marks one that needs no asking."""
    if "ended" not in line:
        return None
    charged = parse_local(line.get("at"))
    old = charged is not None and time.time() - charged > ASKED_AGAIN
    return line["ended"] if old or line.get("settled") is True else None


def settle(line, start, end):
    """Keep in the ledger line when its job ran, now that it ended; times known before stay when
    Slurm no longer has them."""
    if "ended" not in line or None not in (start, end):
        line["ended"] = [start, end]
    line["settled"] = True
    return line["ended"]


def line_charge(control, root, line, since):
    """What one ledger charge counts in the period from `since`, and whether its job is in
    flight: in flight, the rest of its allocation (nodes x cores x hours of its own record,
    D278d); ended, its nodes x cores times its elapsed hours, rounded up; uncertain, the whole
    allocation. `line` gains the times once the job ended."""
    values = line_resources(line)
    cores = values["nodes"] * values["cores"]
    held = allocation(values)
    paths = node_paths(control, line["attempt"])
    outcome = saved_outcome(paths["receipt"], paths["submit_claim"])
    if outcome is None or outcome["state"] == "rejected":
        return 0, False
    if outcome["state"] != "submitted":  # until the operator reconciles it
        return held, True
    in_flight, times = False, known_end(line)
    if times is None:
        record = prepared_node(control, line["attempt"])
        in_flight, *times = job_times(root, record, outcome["job_id"])
        if not in_flight:
            times = settle(line, *times)
    start, end = times
    if in_flight:
        used = 0 if start is None else max(0.0, since - start) / 3600
        return max(0, held - math.floor(cores * used)), True
    if start is None or end is None:  # ended, times unknown: its whole allocation, once
        return (held if parse_local(line["at"]) >= since else 0), False
    hours = math.ceil(max(0.0, end - max(start, since)) / 3600)
    return min(held, cores * hours), False


def budget_state(control, root, budget):
    """What is spent and left in the current period and the jobs in flight (D272a-b)."""
    since = parse_local(budget["renewed"])
    spent, flying, charges = 0, 0, []
    for line in budget["ledger"]:
        if line.get("type") != "charge":
            continue
        cost, in_flight = line_charge(control, root, line, since)
        spent += cost
        flying += in_flight
        charges.append({"attempt": line["attempt"], "at": line["at"], "charged": cost,
                        "in_flight": in_flight})  # fmt: skip
    return {
        "jobs": budget["jobs"],
        "core_hours": budget["core_hours"],
        "renewed": budget["renewed"],
        "spent": spent,
        "left": max(0, budget["core_hours"] - spent),
        "in_flight": flying,
        "allocation": largest_allocation(control),  # D278d: of the current settings
        "charges": charges[-20:],
        "renew": budget_command(budget["jobs"], budget["core_hours"]),
    }


def fits_after_a_job_ends(control, root, budget, spent, held):
    """Whether `held` core-hours would fit the budget if the submitted jobs in flight gave
    theirs back; an uncertain submission gives nothing back until the operator reconciles it."""
    since = parse_local(budget["renewed"])
    running = 0
    for line in budget["ledger"]:
        if line.get("type") != "charge":
            continue
        cost, in_flight = line_charge(control, root, line, since)
        paths = node_paths(control, line["attempt"])
        outcome = saved_outcome(paths["receipt"], paths["submit_claim"])
        if in_flight and outcome["state"] == "submitted":
            running += cost
    return running > 0 and spent - running + held <= budget["core_hours"]


def charge_budget(control, root, budget, attempt, values):
    """Inside the submit lock: refuse a node submission past the budget, saying what is spent
    and left and how to renew it; else add its charge, with the values its preparation pinned
    (D278), to the ledger before the claim."""
    if any(line.get("attempt") == attempt for line in budget["ledger"]):
        return  # charged already; the claim decides what happened
    found = budget_state(control, root, budget)
    atomic_write(control / BUDGET_FILE, json.dumps(budget).encode())  # ended jobs' times
    renew = "The operator renews it on Saga with: " + found["renew"] + "."
    if found["in_flight"] >= budget["jobs"]:
        raise ValueError(
            "The standing budget allows " + str(budget["jobs"]) + " node jobs at once and "
            + str(found["in_flight"]) + " are in flight (D272b). Wait for one to end. " + renew
        )  # fmt: skip
    held = allocation(values)
    if found["spent"] + held > budget["core_hours"]:
        advice = ""
        if fits_after_a_job_ends(control, root, budget, found["spent"], held):
            advice = (
                "A running job's end gives back what it did not use: wait for one to end and "
                "submit this same attempt again; do not prepare a new one. "
            )
        raise ValueError(
            "The standing budget is spent: " + str(found["spent"]) + " of "
            + str(budget["core_hours"]) + " core-hours used or held by jobs in flight since "
            + budget["renewed"] + ", " + str(found["left"]) + " left, and this job holds "
            + str(held) + " (" + str(values["nodes"]) + " x " + str(values["cores"]) + " cores x "
            + str(values["hours"]) + " h) while it runs (D272b, D278d). " + advice + renew
        )  # fmt: skip
    budget["ledger"].append({"type": "charge", "at": now_stamp(), "attempt": attempt,
                             **values})  # fmt: skip
    atomic_write(control / BUDGET_FILE, json.dumps(budget).encode())


def node_budget(control, policy):
    """D272a-b: the budget as it stands, or None when the operator set none."""
    with policy_lock(control, ".submit-node.lock"):
        # D278: the job settings in force per kind, which the agent reads but cannot change
        resources = resources_in_force(read_resources(control))
        paused = os.path.lexists(control / PAUSE_FILE)  # D312e
        budget = read_budget(control)
        if budget is None:
            return {"budget": None, "resources": resources, "paused": paused}
        root = Path(policy["work_root"])
        check_root(root)
        found = budget_state(control, root, budget)
        atomic_write(control / BUDGET_FILE, json.dumps(budget).encode())
    return {"budget": found, "resources": resources, "paused": paused}


def cancel_node(control, root, record, policy):
    """D272b: the person's Stop of an unattended job: scancel on its Slurm receipt's job ID
    only, after a stopped marker, so the job counts as cancelled and is never retried."""
    paths = node_paths(control, record["attempt"])
    outcome = saved_outcome(paths["receipt"], paths["submit_claim"])
    if outcome is None or outcome["state"] != "submitted":
        raise ValueError("This attempt has no Slurm receipt to stop.")
    stopped = control / ("node-" + record["attempt"] + ".stopped")
    atomic_write(stopped, json.dumps({"job_id": outcome["job_id"], "at": now_stamp()}).encode())
    detail = scancel(outcome["job_id"], SUBMIT_TIMEOUT)
    return {"attempt": record["attempt"], "revision": record["revision"],
            "job_id": outcome["job_id"], "state": "stopped", "detail": detail}  # fmt: skip


def scancel(job_id, timeout):
    """scancel on one Slurm job ID; what it said, or why it did not run."""
    try:
        done = subprocess.run(
            ["scancel", job_id],
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
        detail = (done.stderr or done.stdout)[:OUTPUT_LIMIT].decode("utf-8", errors="replace")
        return detail.strip() or ("scancel exited with " + str(done.returncode))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "scancel did not run: " + str(exc)


def stopped_by_person(control, attempt):
    try:
        return json.loads(private_read(control / ("node-" + attempt + ".stopped")))
    except FileNotFoundError:
        return None


# ---------- D312e: Pause, a brake on every submission of this account ----------
# The pause file stays through init --switch (it is not one of WORKSPACE_FILES). Any entry by
# that name pauses, whatever it holds, so a damaged one never lets a submission through.

PAUSE_FILE = ".node-pause.json"  # private to the operator, beside the budget
PAUSED = (
    "Saga jobs are paused (resume them in Chembook's Saga section, or on Saga with: python3 "
    "~/.local/lib/chembook3d/saga_prepare.py resume)."
)


def refuse_paused(control):
    """Inside .submit-node.lock: no submission while the pause file exists (D312e)."""
    if os.path.lexists(control / PAUSE_FILE):
        raise ValueError(PAUSED)


def set_pause(on, by="operator"):
    """Operator command `pause` / `resume`, and the person's signed Pause / Resume in the app:
    write or remove the pause file under the submission lock; whether jobs are paused now."""
    control = checked_control()
    with policy_lock(control, ".submit-node.lock"):
        path = control / PAUSE_FILE
        if not on:
            path.unlink(missing_ok=True)
        elif not os.path.lexists(path):
            atomic_write(path, json.dumps({"at": now_stamp(), "by": by}).encode())
        with open_directory(control, readable=True) as directory:
            os.fsync(directory)
        return os.path.lexists(path)


# ---------- D320c-d: one computer at a time per investigation (the Saga lease) ----------
# Each request that acts on an investigation's node jobs names the computer and the
# investigation (`by`, from the keeper); inside .submit-node.lock the helper refuses it when
# another computer holds an unlapsed lease, and asks for Take over when that lease lapsed or
# was handed over. A never-held lease is taken by the first computer that acts; the holder's own
# act renews it. It guards against mistakes between the person's computers, not
# against programs on them. A damaged lease file reads as a lapsed lease of an unknown computer.

LEASE_LAPSE = 2 * 3600  # seconds without a renewal after which a lease lapses (D320c, A234)
LEASE_OPERATIONS = ("take_lease", "renew_lease", "release_lease", "lease_status", "node_attempts")
LEASE_KEYS = ("investigation", "computer", "name", "playground", "parent", "taken", "renewed",
              "released")  # fmt: skip
RECEIPT_IDS = {"investigation", "node"}
LISTED_ATTEMPTS = 500
SHOWN_NAME = re.compile(r"[^\x00-\x1f\x7f]{1,80}")


def lease_clock():
    return int(time.time())


def lease_by(by):
    """The acting computer as the keeper names it: its ID and name, the investigation, and for
    a playground (D320f) its name and the parent investigation; `node` where it is known."""
    if (
        not isinstance(by, dict)
        or not {"computer", "name", "investigation"} <= set(by)
        or not set(by) <= {"computer", "name", "investigation", "node", "playground", "parent"}
        or ("playground" in by) != ("parent" in by)
        or not all(isinstance(by[k], str) and HEX32.fullmatch(by[k])
                   for k in ("computer", "investigation", "node", "parent") if k in by)
        or not all(isinstance(by[k], str) and SHOWN_NAME.fullmatch(by[k])
                   for k in ("name", "playground") if k in by)
    ):  # fmt: skip
        raise ValueError("This request does not name the computer and investigation (D320c).")
    return by


def valid_lease(lease):
    return (
        isinstance(lease, dict)
        and set(lease) == set(LEASE_KEYS)
        and all(isinstance(lease[k], str) and HEX32.fullmatch(lease[k])
                for k in ("investigation", "computer"))
        and isinstance(lease["name"], str) and SHOWN_NAME.fullmatch(lease["name"]) is not None
        and (lease["playground"] is None) == (lease["parent"] is None)
        and (lease["playground"] is None or (isinstance(lease["playground"], str)
                                             and SHOWN_NAME.fullmatch(lease["playground"])))
        and (lease["parent"] is None or HEX32.fullmatch(lease["parent"]) is not None)
        and all(type(lease[k]) is int and lease[k] >= 0 for k in ("taken", "renewed"))
        and (lease["released"] is None or type(lease["released"]) is int)
    )  # fmt: skip


def read_lease(control, investigation):
    path = control / ("lease-" + investigation + ".json")
    try:
        lease = json.loads(private_read(path))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        lease = None
    if not valid_lease(lease) or lease["investigation"] != investigation:
        return {"investigation": investigation, "computer": "0" * 32,
                "name": "an unknown computer", "playground": None, "parent": None,
                "taken": 0, "renewed": 0, "released": None}  # fmt: skip
    return lease


def lease_lapsed(lease, now):
    return now - lease["renewed"] >= LEASE_LAPSE


def held_text(lease, now):
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(lease["renewed"]))
    if lease_lapsed(lease, now):
        return ("The Saga jobs of this investigation were followed by " + lease["name"]
                + " until " + when + "; that lease has lapsed. The person continues them here "
                "with Take over in Chembook's Saga section (D320c).")  # fmt: skip
    return ("The Saga jobs of this investigation are followed by " + lease["name"]
            + " (last look " + when + "). Only that computer acts on them until it hands them "
            "over, or the person presses Take over here (D320c).")  # fmt: skip


def write_lease(control, by, now, taken):
    lease = {"investigation": by["investigation"], "computer": by["computer"], "name": by["name"],
             "playground": by.get("playground"), "parent": by.get("parent"), "taken": taken,
             "renewed": now, "released": None}  # fmt: skip
    atomic_write(control / ("lease-" + by["investigation"] + ".json"), json.dumps(lease).encode())
    with open_directory(control, readable=True) as directory:
        os.fsync(directory)
    return lease


def check_lease(control, by, now=None):
    """Inside .submit-node.lock: refuse another computer's lease, and one another computer
    handed over (Take over recovers what this folder may lack, D320d); take a never-held one
    (first use); renew the acting computer's own, lapsed or not."""
    now = lease_clock() if now is None else now
    lease = read_lease(control, by["investigation"])
    held = lease is not None and lease["released"] is None
    if held and lease["computer"] != by["computer"]:
        raise ValueError(held_text(lease, now))
    if lease is not None and not held and lease["computer"] != by["computer"]:
        raise ValueError("The Saga jobs of this investigation were handed over by "
                         + lease["name"] + ". The person continues them here with Take over "
                         "in Chembook's Saga section, which also recovers jobs this copy "
                         "lacks (D320c-d).")  # fmt: skip
    return write_lease(control, by, now, lease["taken"] if held else now)


def shown_lease(lease, now):
    return None if lease is None else {**lease, "lapsed": lease_lapsed(lease, now)}


def lease_operation(control, root, request, key):
    """D320c: Take over (signed; `force` past an unlapsed lease, the person's confirmation),
    the holder's renewal and Hand over's release (signed), the leases of an investigation and
    its playgrounds, and (D320d) the attempts Saga knows of an investigation."""
    operation = request["operation"]
    now = lease_clock()
    if operation in ("lease_status", "node_attempts"):
        wanted = request.get("investigation")
        if (
            set(request) - {"investigation"} != {"operation"}
            or (operation == "node_attempts" and "investigation" not in request)
            or ("investigation" in request and not (isinstance(wanted, str)
                                                    and HEX32.fullmatch(wanted)))
        ):  # fmt: skip
            raise ValueError("Unexpected fields for " + operation + ".")
        if operation == "node_attempts":
            check_root(root)
            return {"attempts": node_attempts(control, root, wanted)}
        with policy_lock(control, ".submit-node.lock"):
            found = [read_lease(control, p.name[6:-5]) for p in control.glob("lease-*.json")
                     if HEX32.fullmatch(p.name[6:-5])]  # fmt: skip
        found = [shown_lease(lease, now) for lease in found if wanted is None
                 or wanted in (lease["investigation"], lease["parent"])]  # fmt: skip
        return {"now": now, "lapse": LEASE_LAPSE, "leases": found}
    fields = {"operation", "by"}
    if operation == "take_lease":
        fields |= {"force", "signature"}
    elif operation == "release_lease":
        fields.add("signature")
    if set(request) != fields or ("force" in request and type(request["force"]) is not bool):
        raise ValueError("Unexpected fields for " + operation + ".")
    if "signature" in request:  # the person's Take over and Hand over only
        verify_signature(request, key)
    by = lease_by(request["by"])
    with policy_lock(control, ".submit-node.lock"):
        lease = read_lease(control, by["investigation"])
        free = lease is None or lease["released"] is not None
        mine = not free and lease["computer"] == by["computer"]
        if operation == "renew_lease":
            return {"lease": shown_lease(check_lease(control, by, now), now)}
        if operation == "release_lease":
            if not mine:
                raise ValueError(
                    "This computer does not hold the Saga lease of this investigation."
                )
            lease["released"] = now
            atomic_write(control / ("lease-" + by["investigation"] + ".json"),
                         json.dumps(lease).encode())  # fmt: skip
            return {"lease": shown_lease(lease, now)}
        if not (free or mine or lease_lapsed(lease, now) or request["force"]):
            raise ValueError(held_text(lease, now))
        taken = write_lease(control, by, now, lease["taken"] if mine else now)
        return {"lease": shown_lease(taken, now),
                "previous": None if free or mine else shown_lease(lease, now)}  # fmt: skip


def receipt_ids(paths):
    """The investigation and node a node job's receipt (or, before it, its claim) names."""
    for name in ("receipt", "submit_claim"):
        try:
            found = json.loads(private_read(paths[name]) or b"{}")
        except (OSError, ValueError):
            continue
        if isinstance(found, dict) and isinstance(found.get("investigation"), str):
            return found.get("investigation"), found.get("node")
    return None, None


def node_attempts(control, root, investigation):
    """D320d: the claimed node jobs of one investigation, newest first: receipt, node, which
    control files are there and whether the reviewed input is as reviewed. Read only."""
    found = []
    claims = [c for c in control.glob("node-*.submit.claim") if HEX32.fullmatch(c.name[5:-13])]
    for claim in sorted(claims, key=lambda c: c.lstat().st_mtime, reverse=True):
        attempt = claim.name[5:-13]
        paths = node_paths(control, attempt)
        owner, node = receipt_ids(paths)
        if owner != investigation:
            continue
        outcome = saved_outcome(paths["receipt"], paths["submit_claim"])
        try:
            record = prepared_node(control, attempt)
        except ValueError:
            record = None
        kept = "missing"
        if record is not None:
            try:
                node_preview(root / ("node-" + attempt), record)
                kept = "kept"
            except OSError:
                pass
            except ValueError:
                kept = "changed"
        found.append({"attempt": attempt, "node": node, **outcome,
                      "receipt": os.path.lexists(paths["receipt"]), "record": record,
                      "input": kept, "directory": str(root / ("node-" + attempt))})  # fmt: skip
        if len(found) >= LISTED_ATTEMPTS:
            break
    return found


# ---------- D303c-d, A216: a running node job's output, read and snapshotted ----------
# The operator enrolls the wrapper's scratch root once (enroll-scratch). The helper then finds
# a running job's `.out` itself, from the attempt's own wrapper log, and reads it under that
# root only: regular files, no symbolic links, no listing, at most 1 MiB per read. A snapshot
# is a new file in the attempt's own folder, never a change to an existing one.

SCRATCH_FILE = ".scratch-root.json"  # private to the operator, beside the node enrollment
SNAPSHOT_DIR = "salvage"
SNAPSHOT_LIMIT = 64 * 1024 * 1024  # bytes per snapshot (A216)
SNAPSHOTS = 5  # snapshots per attempt, at most (A216)
# what a snapshot is taken for: a scan's top while it runs (D303d), a salvage stop (D303e), or
# a job that stopped at its wall time with no output copied back (A220); a salvage snapshot is
# taken only by salvage_node and a time-limit copy only by node_failure, never asked for alone
TIME_LIMIT = "time_limit"
SNAPSHOT_PURPOSES = ("scan_top", "salvage", TIME_LIMIT)
# D303d: a scan's top from a snapshot of it running; D303e: stop a node job to salvage it
EXCEPTION_RULES = ("scan_top_running", "stop_salvage")
SALVAGE_SETTLE = 8.0  # seconds, at most, that a salvage stop waits for the output to settle
SALVAGE_POLL = 1.0  # seconds between its looks at the output's size
SALVAGE_CANCEL = 30  # seconds scancel may take in a salvage stop, well inside the keeper's wait
UTC_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
SLURM_STATE = re.compile(r"[A-Z][A-Z_]{0,31}")
SNAPSHOT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,90}-[1-5]\.out")


def utc_stamp():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def scratch_command():
    return "python3 ~/.local/lib/chembook3d/saga_prepare.py enroll-scratch PATH"


def read_scratch(control):
    """The enrolled scratch root's record, or None when the operator enrolled none."""
    try:
        found = json.loads(private_read(control / SCRATCH_FILE), object_pairs_hook=distinct_fields)
    except FileNotFoundError:
        return None
    if (
        not isinstance(found, dict)
        or set(found) != {"scratch_root", "at"}
        or not isinstance(found["scratch_root"], str)
        or not found["scratch_root"].startswith("/")
        or not isinstance(found["at"], str)
    ):
        raise ValueError("The scratch root enrollment is invalid. Run enroll-scratch again.")
    return found


def checked_scratch(path):
    """An existing directory the operator owns and can read, named by its own real path."""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        raise ValueError("Name the scratch root by its absolute path.")
    try:
        real = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("The scratch root " + str(candidate) + " does not exist.") from None
    if real != candidate:
        raise ValueError(
            "Name the scratch root itself, not a link or a path through one: " + str(real)
        )
    attrs = os.lstat(str(real))
    if not stat.S_ISDIR(attrs.st_mode):
        raise ValueError("The scratch root must be a directory: " + str(real))
    if attrs.st_uid != os.getuid():
        raise ValueError("The scratch root must be owned by the operator: " + str(real))
    if not os.access(str(real), os.R_OK | os.X_OK):
        raise ValueError("The operator cannot read the scratch root: " + str(real))
    return real


def enroll_scratch(path=None):
    """Operator command (D303c, A216): `enroll-scratch PATH` enrolls the wrapper's scratch
    root, under which Claude and the watcher may read the output of Claude's own running node
    jobs; `enroll-scratch` alone shows it (None when none is enrolled)."""
    control = checked_control()
    with policy_lock(control, ".submit-node.lock"):
        enrollment_root(control)  # the work folder is enrolled first
        if path is None:
            return read_scratch(control)
        found = {"scratch_root": str(checked_scratch(path)), "at": utc_stamp()}
        atomic_write(control / SCRATCH_FILE, json.dumps(found).encode())
        with open_directory(control, readable=True) as directory:
            os.fsync(directory)
    return found


def scratch_root(control):
    """The enrolled scratch root, checked again; refused clearly when none is enrolled."""
    found = read_scratch(control)
    if found is None:
        raise ValueError(
            "The operator has not enrolled the scratch root, so no running output can be read "
            "(D303c). They run once on Saga: " + scratch_command()
        )
    try:
        return checked_scratch(found["scratch_root"])
    except (OSError, ValueError) as exc:
        raise ValueError(
            "The enrolled scratch root is no longer usable (" + str(exc) + "). The operator "
            "enrolls it again with: " + scratch_command()
        ) from None


def work_space(log, job_id, stem):
    """The run directory the wrapper log names for this job (its `Work space:` line), as
    parsers/saga_job.py reads it, after the job's last start: the log names this job only, its
    JobName is the attempt's stem and the directory is absolute, normalized and named
    `<job ID>-<stem>`."""
    text = log.replace("\r\n", "\n")
    start = last_start(text, job_id)
    if start is None:
        raise ValueError("The wrapper log does not name this attempt's Slurm job alone.")
    lines = text[start.end() :].splitlines()
    names = [line[len("JobName: ") :] for line in lines if line.startswith("JobName: ")]
    if not names:
        raise ValueError("The job has not started yet: its wrapper log names no job name.")
    if names[0] != stem:
        raise ValueError("The wrapper log names another job than this attempt's.")
    spaces = {line[len("Work space: ") :] for line in lines if line.startswith("Work space: ")}
    if not spaces:
        raise ValueError("The job has not started yet: its wrapper log names no run directory.")
    if len(spaces) != 1:
        raise ValueError("The wrapper log names more than one run directory.")
    path = spaces.pop()
    if (
        not path.startswith("/")
        or "\0" in path
        or posixpath.normpath(path) != path
        or posixpath.basename(path) != job_id + "-" + stem
    ):
        raise ValueError("The wrapper log's run directory is not this job's.")
    return Path(path)


def own_attempt(control, attempt):
    """A node attempt of one of the agent's node requests on this work folder."""
    record = prepared_node(control, attempt)
    with policy_lock(control, ".submit-node.lock"):
        _, state = node_request_state(control, record["request"])
    if state is None or state["attempts"].get(attempt) != record["kind"]:
        raise ValueError("This attempt is not part of its node request.")
    return record


@contextmanager
def run_output(control, root, record):
    """D303c: the running job's `.out`, pinned by descriptor: (fd, attrs, job ID, name). The
    path comes from the attempt's own wrapper log and must lie under the enrolled scratch
    root, with no symbolic link anywhere on it."""
    scratch = scratch_root(control)
    outcome = saved_outcome(*(node_paths(control, record["attempt"])[k]
                              for k in ("receipt", "submit_claim")))  # fmt: skip
    if outcome is None or outcome["state"] != "submitted":
        raise ValueError("This attempt has no Slurm receipt.")
    job_id = outcome["job_id"]
    log = wrapper_log(root, record)
    if log is None:
        raise ValueError("The job has not started yet: its wrapper log is not there.")
    stem = record["input_name"][:-4]
    directory = work_space(log[0], job_id, stem)
    if scratch not in directory.parents:
        raise ValueError("The job's run directory is outside the enrolled scratch root.")
    name = stem + ".out"
    try:
        with open_directory(directory) as folder:
            fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=folder)
    except FileNotFoundError:
        raise ValueError(
            "The job's running output is not there: it has not written one yet, or it ended "
            "and its run directory is gone (its output is then in its submission folder)."
        ) from None
    except NotADirectoryError:
        raise ValueError("The job's run directory has a symbolic link on its path.") from None
    try:
        attrs = os.fstat(fd)
        if not stat.S_ISREG(attrs.st_mode):
            raise ValueError("The job's running output is not a regular file.")
        yield fd, attrs, job_id, name
    finally:
        os.close(fd)


def slurm_state(job_id):
    """The job's Slurm state now (squeue, then sacct); UNKNOWN when Slurm cannot say."""
    for command in (["squeue", "-h", "-j", job_id, "-o", "%T"],
                    ["sacct", "-j", job_id, "-X", "-n", "-P", "-o", "State"]):  # fmt: skip
        out = slurm(command)
        words = (out or "").split()
        if words:
            state = words[0].rstrip("+")
            return state if SLURM_STATE.fullmatch(state) else "UNKNOWN"
    return "UNKNOWN"


def node_progress(control, root, record, offset, length):
    """D303c: a byte range, at most 1 MiB, of one of the agent's own running node jobs'
    output, with its size and the job's Slurm state. Reads only."""
    if type(offset) is not int or type(length) is not int or not 0 <= length <= FILE_LIMIT:
        raise ValueError("Expected an integer offset and a length between 0 and 1 MiB.")
    with run_output(control, root, record) as (fd, attrs, job_id, name):
        size = attrs.st_size
        start = max(size + offset, 0) if offset < 0 else min(offset, size)
        count = min(length, size - start)
        data = b""
        if count:
            with open("/proc/self/fd/" + str(fd), "rb") as stream:
                stream.seek(start)
                data = stream.read(count)
    return {
        "attempt": record["attempt"],
        "job_id": job_id,
        "slurm_state": slurm_state(job_id),
        "name": name,
        "size": size,
        "modified": int(attrs.st_mtime),
        "offset": start,
        "data": base64.b64encode(data).decode("ascii"),
    }


def exclusive_file(directory, name):
    """A new file, created exclusively; None when the name is taken."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        return os.open(name, flags, 0o600, dir_fd=directory)
    except FileExistsError:
        return None


def snapshot_node_output(control, root, record, purpose):
    """D303d, A216: copy the running job's `.out` into a new file of its attempt's folder,
    `salvage/<stem>-<n>.out` (at most 64 MiB, at most 5 per attempt), and beside it a record of
    its size, SHA-256, time (UTC), the job's Slurm state and ID, and what it was taken for."""
    if purpose not in SNAPSHOT_PURPOSES:
        raise ValueError("Unknown snapshot purpose.")
    if purpose == "scan_top" and record.get("kind") != "scan":
        raise ValueError("Only a relaxed scan's output is snapshotted for its top.")
    stem = record["input_name"][:-4]
    folder = root / ("node-" + record["attempt"])
    with run_output(control, root, record) as (fd, attrs, job_id, source):
        size = attrs.st_size
        if not size:
            raise ValueError("The job's running output is empty.")
        if size > SNAPSHOT_LIMIT:
            raise ValueError("The job's running output is larger than 64 MiB (A216).")
        state = slurm_state(job_id)
        with open_directory(folder) as directory:
            try:
                os.mkdir(SNAPSHOT_DIR, 0o700, dir_fd=directory)
            except FileExistsError:
                pass
        with open_directory(folder / SNAPSHOT_DIR, readable=True) as directory:
            name, sink = None, None
            for number in range(1, SNAPSHOTS + 1):
                candidate = stem + "-" + str(number) + ".out"
                sink = exclusive_file(directory, candidate)
                if sink is not None:
                    name = candidate
                    break
            if name is None:
                raise ValueError(
                    "This attempt has " + str(SNAPSHOTS) + " snapshots already, the most it "
                    "may have (A216)."
                )
            hasher, copied = hashlib.sha256(), 0
            with os.fdopen(sink, "wb") as out, open("/proc/self/fd/" + str(fd), "rb") as stream:
                while copied < size:
                    chunk = stream.read(min(FILE_LIMIT, size - copied))
                    if not chunk:
                        break
                    out.write(chunk)
                    hasher.update(chunk)
                    copied += len(chunk)
                out.flush()
                os.fsync(out.fileno())
            found = {
                "attempt": record["attempt"],
                "name": name,
                "source": source,
                "size": copied,
                "sha256": hasher.hexdigest(),
                "at": utc_stamp(),
                "slurm_state": state,
                "job_id": job_id,
                "purpose": purpose,
            }
            meta = exclusive_file(directory, name[:-4] + ".json")
            if meta is None:
                raise ValueError("The snapshot's record exists already. Inspect " + str(folder))
            with os.fdopen(meta, "wb") as out:
                out.write(json.dumps(found).encode())
                out.flush()
                os.fsync(out.fileno())
            os.fsync(directory)
    return found


def snapshot_names(record):
    stem = record["input_name"][:-4]
    return [stem + "-" + str(n) + ".out" for n in range(1, SNAPSHOTS + 1)]


def read_snapshot(root, control, scan, wanted):
    """A snapshot of the scan's output by name, or the latest one: (its record, its bytes),
    checked against its record and the scan's Slurm receipt."""
    outcome = saved_outcome(*(node_paths(control, scan["attempt"])[k]
                              for k in ("receipt", "submit_claim")))  # fmt: skip
    if outcome is None or outcome["state"] != "submitted":
        raise ValueError("Choose a submitted scan with a recorded Slurm receipt.")
    names = snapshot_names(scan)
    try:
        with open_directory(root / ("node-" + scan["attempt"]) / SNAPSHOT_DIR) as directory:
            base = Path("/proc/self/fd") / str(directory)
            if wanted == "latest":
                present = [n for n in names if os.path.lexists(str(base / (n[:-4] + ".json")))]
                if not present:
                    raise FileNotFoundError
                wanted = present[-1]
            elif wanted not in names:
                raise ValueError("Name one of the scan's own snapshots.")
            meta = json.loads(read_file(base / (wanted[:-4] + ".json"), 4096),
                              object_pairs_hook=distinct_fields)  # fmt: skip
            data = read_file(base / wanted, SNAPSHOT_LIMIT)
    except FileNotFoundError:
        raise ValueError("The scan has no such snapshot.") from None
    if (
        not isinstance(meta, dict)
        or meta.get("attempt") != scan["attempt"]
        or meta.get("name") != wanted
        or meta.get("job_id") != outcome["job_id"]
        or meta.get("purpose") not in SNAPSHOT_PURPOSES
        or meta.get("size") != len(data)
        or meta.get("sha256") != digest(data)
    ):
        raise ValueError("The snapshot does not match its record.")
    return meta, data


def converged_part(data):
    """A running output up to the end of its last converged point's line: a table the job was
    still writing is left out (D303d). Only converged points count, as for a finished scan."""
    at = data.rfind(COMPLETED.encode())
    if at < 0:
        return data
    end = data.find(b"\n", at + 1)
    return data if end < 0 else data[: end + 1]


def salvage_snapshot(root, control, scan, wanted):
    """D303e: a salvage snapshot of a scan stopped to salvage, which a scan top or continuation
    reads without a second approval: the helper reads a file it wrote itself."""
    outcome = saved_outcome(*(node_paths(control, scan["attempt"])[k]
                              for k in ("receipt", "submit_claim")))  # fmt: skip
    stop = stopped_by_person(control, scan["attempt"])
    if (
        outcome is None
        or stop is None
        or not stop.get("salvage")
        or stop.get("job_id") != outcome.get("job_id")
    ):
        raise ValueError(
            "Only a scan stopped to salvage is read from its snapshot without the person's "
            "approval (D303e)."
        )
    found = read_snapshot(root, control, scan, wanted)
    if found[0]["purpose"] != "salvage":
        raise ValueError("Name a salvage snapshot of the scan, or 'latest' (D303e).")
    return found


def ended_snapshot(root, control, scan, wanted):
    """D303e: the salvage snapshot of a scan stopped to salvage; A220: or the time-limit copy
    of a scan that stopped at its wall time. Either is a file the helper wrote itself after the
    job ended, so a scan top reads it without the person's approval."""
    stop = stopped_by_person(control, scan["attempt"])
    if stop is not None and stop.get("salvage"):
        return salvage_snapshot(root, control, scan, wanted)
    found = time_limit_found(root, control, scan)
    if found is None:
        raise ValueError(
            "Only a scan stopped to salvage, or one stopped at its wall time with a time-limit "
            "copy, is read from a snapshot without the person's approval (D303e, A220)."
        )
    if wanted not in ("latest", found[0]["name"]):
        raise ValueError("Name the scan's time-limit copy, or 'latest' (A220).")
    return found


# ---------- A220: a job stopped at its wall time, its output copied from the run directory ----
# When the wrapper copied no output back, the helper copies the run directory's `.out` into the
# attempt's own folder once, as the wrapper's copy-back would have: the same scratch root, the
# path from the attempt's own wrapper log, the same snapshot files and caps (D303c-d). The job
# has ended, so nothing is asked of the person; a person's Stop or a salvage keeps its class.


def time_limit_found(root, control, record):
    """The attempt's time-limit copy, (its record, its bytes), or None."""
    try:
        with open_directory(root / ("node-" + record["attempt"]) / SNAPSHOT_DIR) as directory:
            base = Path("/proc/self/fd") / str(directory)
            for name in snapshot_names(record):
                try:
                    meta = json.loads(read_file(base / (name[:-4] + ".json"), 4096),
                                      object_pairs_hook=distinct_fields)  # fmt: skip
                except FileNotFoundError:
                    continue
                if isinstance(meta, dict) and meta.get("purpose") == TIME_LIMIT:
                    return read_snapshot(root, control, record, name)
    except FileNotFoundError:
        return None
    return None


def time_limit_copy(control, root, record):
    """The attempt's time-limit copy, taken now when there is none: ((record, bytes), None),
    or (None, why there is none)."""
    with policy_lock(control, ".submit-node.lock"):
        found = time_limit_found(root, control, record)
        if found is not None:
            return found, None
        try:
            if read_scratch(control) is None:
                return None, (
                    "No output came back; with the scratch root enrolled the helper copies a "
                    "timed-out job's output from its run directory (A220): " + scratch_command()
                )  # fmt: skip
            taken = snapshot_node_output(control, root, record, TIME_LIMIT)
            return read_snapshot(root, control, record, taken["name"]), None
        except (OSError, ValueError) as exc:
            return None, "No time-limit copy from its run directory: " + str(exc)


def time_limit_top(root, control, scan, copy):
    """A scan's top in its time-limit copy by the D277b shape rules a scan top uses (with no
    named drops), or None."""
    try:
        _, _, _, shape = read_scan(root, control, scan, {}, copy)
    except ValueError:
        return None
    again = any(step["drop"] for step in shape["steps"])
    if shape["top"] is None or (scan.get("direction") == "reverse" and again):
        return None
    return dict(shape["points"][shape["top"] - 1])


def output_size(control, root, record):
    """The running output's size now; None when it cannot be read any more."""
    try:
        with run_output(control, root, record) as (_, attrs, _job, _name):
            return attrs.st_size
    except (OSError, ValueError):
        return None


def settled_size(control, root, record, size):
    """The output's size once it stopped growing after a stop, looked at every SALVAGE_POLL
    seconds for at most SALVAGE_SETTLE seconds (D303e); the last size seen."""
    deadline = time.monotonic() + SALVAGE_SETTLE
    steady = 0
    while time.monotonic() < deadline and steady < 2:
        time.sleep(SALVAGE_POLL)
        now = output_size(control, root, record)
        if now is None:
            break
        steady = steady + 1 if now == size else 0
        size = now
    return size


def salvage_node(control, root, record, exception):
    """D303e: stop one of the agent's running node jobs to use what it has done, as the person
    approved it: snapshot its output (purpose salvage), write the stop marker with the
    exception, scancel its Slurm job, then snapshot again if the output grew. When the first
    snapshot fails the job is not stopped. The marker makes the job `salvaged`: never retried,
    but the node goes on. Nothing on Saga is edited or deleted."""
    paths = node_paths(control, record["attempt"])
    outcome = saved_outcome(paths["receipt"], paths["submit_claim"])
    if outcome is None or outcome["state"] != "submitted":
        raise ValueError("This attempt has no Slurm receipt to stop.")
    stopped = control / ("node-" + record["attempt"] + ".stopped")
    if os.path.lexists(str(stopped)):
        raise ValueError("This job was stopped already, so it is not stopped to salvage.")
    try:
        first = snapshot_node_output(control, root, record, "salvage")
    except ValueError as exc:
        raise ValueError(
            "Not stopped: its output could not be salvaged first (" + str(exc) + ")"
        ) from None
    marker = {"job_id": outcome["job_id"], "at": now_stamp(), "salvage": exception,
              "snapshot": first["name"]}  # fmt: skip
    atomic_write(stopped, json.dumps(marker).encode())
    detail = scancel(outcome["job_id"], SALVAGE_CANCEL)
    snapshots, again = [first], None
    if settled_size(control, root, record, first["size"]) > first["size"]:
        try:
            snapshots.append(snapshot_node_output(control, root, record, "salvage"))
        except ValueError as exc:
            again = "The output grew after the stop but was not snapshotted again: " + str(exc)
    return {"attempt": record["attempt"], "revision": record["revision"],
            "job_id": outcome["job_id"], "state": "salvaged", "detail": detail,
            "snapshots": snapshots, "again": again}  # fmt: skip


def exception_shape(exception, rules=EXCEPTION_RULES):
    """A216: `exception: {rule, reason, confirmation, at}` of a job the person approved."""
    if (
        not isinstance(exception, dict)
        or set(exception) != {"rule", "reason", "confirmation", "at"}
        or exception["rule"] not in rules
        or not isinstance(exception["reason"], str)
        or not 0 < len(exception["reason"].strip()) <= 1000
        or not isinstance(exception["confirmation"], str)
        or not HEX32.fullmatch(exception["confirmation"])
        or not isinstance(exception["at"], str)
        or not UTC_STAMP.fullmatch(exception["at"])
    ):
        raise ValueError("Invalid exception record (rule, reason, confirmation, at).")


# ---------- D303b: a TS from a structure the agent chose, as the person approved it ----------
# A TS child needs a finished constrained parent (D271b, D302) or a finished scan (D277b); with
# the person's approval it starts instead from an XYZ the agent wrote in geometries/, with all
# steps of the enrolled TS job description, as from a scan's top. The bonds the agent names are
# the job's frozen coordinates for the verdict (D272d, D302d) only: the input constrains nothing.

SOURCE_LIMIT = 200  # characters of the agent's word on where the structure came from


def structure_fields(request):
    fields = {"operation", "request", "attempt", "geometry", "charge", "multiplicity", "bonds",
              "source", "xyz_sha256", "exception"}  # fmt: skip
    if set(request) != fields:
        raise ValueError("Unexpected fields for prepare_node_ts_structure.")
    exception_shape(request["exception"], ("ts_from_structure",))
    source = request["source"]
    if (
        any(
            not isinstance(request[k], str) or not HEX32.fullmatch(request[k])
            for k in ("request", "attempt")
        )
        or not isinstance(request["geometry"], str)
        or not XYZ_NAME.fullmatch(request["geometry"])
        or not isinstance(request["xyz_sha256"], str)
        or not HEX64.fullmatch(request["xyz_sha256"])
        or type(request["charge"]) is not int
        or not -20 <= request["charge"] <= 20
        or type(request["multiplicity"]) is not int
        or not 1 <= request["multiplicity"] <= 20
        or not isinstance(source, str)
        or not 0 < len(source.strip()) <= SOURCE_LIMIT
        or any(ord(c) < 32 for c in source)
    ):
        raise ValueError(
            "Invalid node request, attempt, geometry, charge, multiplicity, digest or source."
        )
    bonds = request["bonds"]
    if not isinstance(bonds, list) or any(not isinstance(b, list) or len(b) != 2 for b in bonds):
        raise ValueError("Name 1 to " + str(FREEZE_LIMIT) + " bonds, each by two atom numbers.")
    freeze_shape(bonds)  # 1 to 4, distinct atoms, none named twice


def prepare_node_ts_structure(request, policy, enabled, control):
    """D303b: the TS child from a structure the agent chose, all steps of the enrolled TS job
    description started from the XYZ it wrote in geometries/ (read here, by name, and only if
    its digest is the one the person approved), checked as for a parent. The named bonds are
    recorded as the job's `freeze`, for the verdict; no ModRedundant line is written. One of
    the request's 2 TS children (D271c)."""
    structure_fields(request)
    root = Path(policy["work_root"])
    check_root(root)
    name = request["geometry"]
    stem = name[:-4]
    job = enabled["jobs"][NODE_KINDS["child"]]
    record = {
        "kind": "child",
        "request": request["request"],
        "attempt": request["attempt"],
        "geometry": name,
        "charge": request["charge"],
        "multiplicity": request["multiplicity"],
        "freeze": request["bonds"],  # D302d: the verdict reads them via saga_verify.frozen
        "structure": {"xyz": name, "sha256": request["xyz_sha256"], "source": request["source"]},
        "exception": request["exception"],  # D303f, A216
        "job_file": job["name"],
        "job_sha256": job["sha256"],
        "generator_sha256": enabled["generator_sha256"],
        "input_name": stem + ".inp",
    }
    paths = node_paths(control, request["attempt"])
    folder = root / ("node-" + request["attempt"])
    if os.path.lexists(paths["done"]):
        stored = prepared_node(control, request["attempt"])
        if as_asked(stored, ("revision", "xyz_sha256")) != record:
            raise ValueError("This node attempt was prepared with different arguments.")
        return node_preview(folder, stored)
    # D271c: counted as a TS child; like a parent it may open the request (charge, spin)
    check_request_open(control, record["request"], record["charge"], record["multiplicity"],
                       "child", opens=True)  # fmt: skip
    command = enrolled_tools(root, enabled, "child")
    inbox = root / "geometries"
    if inbox.is_symlink():
        raise ValueError("The geometries directory must be inside the pilot.")
    with open_directory(inbox) as directory:
        chosen = read_file(Path("/proc/self/fd") / str(directory) / name, FILE_LIMIT)
    if digest(chosen) != request["xyz_sha256"]:
        raise ValueError(
            "geometries/" + name + " is not the structure the person approved (its SHA-256 "
            "differs). Ask again with the file as it is."
        )
    atoms = parse_xyz(chosen)
    freeze_plan(request["bonds"], [a[1] for a in atoms])  # atoms within it, apart; lines unused
    values = kind_resources(read_resources(control), "child")
    env = builder_env("child", record["charge"], record["multiplicity"], values)
    text, xyz = generate(folder, paths["claim"], command, name, atoms, env)
    try:
        check_node_input(text, atoms, stem, record["charge"], record["multiplicity"], ts=True)
        if any("MODREDUNDANT" in " ".join(route_keys(step).get("OPT", []))
               for step in linked_steps(text)):  # fmt: skip
            raise ValueError("The TS input must constrain nothing (D303b).")
    except ValueError as exc:
        raise ValueError(str(exc) + " Inspect " + str(folder)) from None
    data = text.encode("utf-8")
    if len(data) > LIMIT:
        raise ValueError("The TS input is too large.")
    atomic_write(folder / record["input_name"], data)
    record.update(revision=digest(data), xyz_sha256=digest(xyz))
    commit_node(control, paths, record, values, builder_name(command))
    return node_preview(folder, record)


def node_preview(folder, record):
    with open_directory(folder) as directory:
        data = read_file(Path("/proc/self/fd") / str(directory) / record["input_name"])
    if digest(data) != record["revision"]:
        raise ValueError("The prepared input changed. Prepare a new attempt for review.")
    return {
        **record,
        **record_resources(record),  # D278: the values it was prepared with
        "builder": record.get("builder", Path(BUILDER).name),  # D279b: before D279, the default
        "state": "prepared",
        "directory": str(folder),
        "input": data.decode("utf-8"),
        "limits": NODE_LIMITS,
    }


def node_operation(request, policy):
    control = checked_control()
    if json.loads(private_read(control / MARKER)) != policy:
        raise ValueError("The preparation enrollment changed.")
    enabled = node_policy(control, policy)
    operation = request.get("operation")
    if operation in LEASE_OPERATIONS:  # D320c-d
        return lease_operation(control, Path(policy["work_root"]), request, enabled["key"])
    by = None
    if operation in NODE_OPERATIONS - ACCOUNT_OPERATIONS:
        # D320c: every act on an investigation's jobs names the computer and investigation;
        # `by` is not signed and goes before the operation reads its own fields
        request = dict(request)
        by = lease_by(request.pop("by", None))
        with policy_lock(control, ".submit-node.lock"):
            check_lease(control, by)
    if operation == "prepare_node":
        return prepare_node(request, policy, enabled, control)
    if operation == "prepare_node_child":
        return prepare_node_child(request, policy, enabled, control)
    if operation == "prepare_node_sp":
        return prepare_node_sp(request, policy, enabled, control)
    if operation == "prepare_node_retry":
        return prepare_node_retry(request, policy, enabled, control)
    if operation == "prepare_node_scan":
        return prepare_node_scan(request, policy, enabled, control)
    if operation == "prepare_node_scan_top":
        return prepare_node_scan_top(request, policy, enabled, control)
    if operation == "prepare_node_scan_next":
        return prepare_node_scan_next(request, policy, enabled, control)
    if operation == "prepare_node_ts_structure":  # D303b, as the person approved it
        return prepare_node_ts_structure(request, policy, enabled, control)
    if operation == "node_budget":
        if set(request) != {"operation"}:
            raise ValueError("Unexpected fields for node_budget.")
        return node_budget(control, policy)
    if operation in ("pause_node_jobs", "resume_node_jobs"):  # D312e: the person's, signed
        if set(request) != {"operation", "signature"}:
            raise ValueError("Unexpected fields for " + operation + ".")
        verify_signature(request, enabled["key"])
        return {"paused": set_pause(operation == "pause_node_jobs", "app")}
    if operation == "node_progress":  # D303c: a read, of the agent's own running job
        if set(request) != {"operation", "attempt", "offset", "length"}:
            raise ValueError("Unexpected fields for node_progress.")
        root = Path(policy["work_root"])
        check_root(root)
        record = own_attempt(control, request["attempt"])
        return node_progress(control, root, record, request["offset"], request["length"])
    keys = {"operation", "attempt", "revision"}
    if operation == "submit_node":
        keys = keys.union(RESOURCES, {"signature"})
    elif operation == "cancel_node":
        keys = keys | {"signature"}
    elif operation == "snapshot_node_output":  # D303d: signed, as the person approved it
        keys = keys | {"purpose", "signature"}
    elif operation == "salvage_node":  # D303e: signed, as the person approved it
        keys = keys | {"exception", "signature"}
    elif operation == "node_status" and request.get("slurm") is True:  # D337
        keys = keys | {"slurm"}
    elif operation not in ("node_status", "node_failure"):
        raise ValueError("Unsupported node operation.")
    if set(request) != keys:
        raise ValueError("Unexpected fields for " + operation + ".")
    attempt = request["attempt"]
    paths = node_paths(control, attempt)
    record = prepared_node(control, attempt)
    values = record_resources(record)  # D278: as pinned when it was prepared
    if (
        type(request["revision"]) is not str
        or request["revision"] != record["revision"]
        or any(
            type(request[k]) is not int or request[k] != v
            for k, v in values.items()
            if k in request
        )
    ):
        raise ValueError("Request must match the prepared node attempt and resources.")
    if operation in ("submit_node", "cancel_node", "snapshot_node_output", "salvage_node"):
        verify_signature(request, enabled["key"])
    root = Path(policy["work_root"])
    folder = root / ("node-" + attempt)
    if operation == "cancel_node":
        return cancel_node(control, root, record, policy)
    if operation == "snapshot_node_output":
        if request["purpose"] != "scan_top":  # a salvage snapshot comes with its stop only
            raise ValueError("Unknown snapshot purpose.")
        check_root(root)
        own_attempt(control, attempt)
        return snapshot_node_output(control, root, record, request["purpose"])
    if operation == "salvage_node":
        exception_shape(request["exception"])
        if request["exception"]["rule"] == "scan_top_running" and record.get("kind") != "scan":
            raise ValueError("Only a relaxed scan is stopped for its top.")
        check_root(root)
        own_attempt(control, attempt)
        return salvage_node(control, root, record, request["exception"])
    if operation == "node_failure":
        check_root(root)
        return {"attempt": attempt, "revision": record["revision"],
                **node_failure(control, root, record)}  # fmt: skip
    reply = {
        "request": record["request"],
        "attempt": attempt,
        "revision": record["revision"],
        **values,
        "directory": str(folder / "submission"),
        "job_id": None,
        "detail": None,
    }
    stored = saved_outcome(paths["receipt"], paths["submit_claim"])
    if "slurm" in request:  # D337: what Slurm says of the job now, for a log with no end
        known = stored is not None and stored["state"] == "submitted"
        reply["slurm_state"] = slurm_state(stored["job_id"]) if known else "UNKNOWN"
    if stored is not None:
        return {**reply, **stored}
    check_root(root)
    snapshot = node_preview(folder, record)["input"].encode("utf-8")
    if operation == "node_status":
        return {**reply, "state": "prepared"}
    checkpoint = None
    if record["kind"] == "child" and record.get("checkpoint_name"):
        # Only the parent's own copied-back checkpoint, unchanged since review, is staged; for
        # a retry (D272c), the retried child's own.
        origin = record.get("retry_of") or record["parent_attempt"]
        _, output, data = parent_results(root, control, prepared_node(control, origin))
        if output != record["output_sha256"] or digest(data) != record["checkpoint_sha256"]:
            raise ValueError("The parent output or checkpoint changed since the TS preparation.")
        checkpoint = (record["checkpoint_name"], data)
    elif record["kind"] == "sp" and record.get("checkpoint_name"):
        # D274: the verified job's own copied-back checkpoint, unchanged since the app checked
        # it, under the single point's name (a retry keeps its source)
        source = prepared_node(control, record["source_attempt"])
        _, output, data = parent_results(root, control, source)
        if output != record["output_sha256"] or digest(data) != record["checkpoint_sha256"]:
            raise ValueError("The verified output or checkpoint changed since the single point.")
        checkpoint = (record["checkpoint_name"], data)
    pin = submission_wrapper(root)
    if any(enabled.get(k) != v for k, v in pin.items()):
        raise ValueError("The enrolled submission wrapper has changed.")
    with policy_lock(control, ".submit-node.lock"):
        refuse_paused(control)  # D312e: every node kind, retry, exception and unattended job
        check_lease(control, by)  # D320c: again, in the lock the submission holds
        if submit_policy(control / NODE_MARKER) != enabled:
            raise ValueError("The operator changed the node enrollment. Check the attempt status.")
        state_path, state = node_request_state(control, record["request"])
        kind = record["kind"]
        if state is None or state["attempts"].get(attempt) != kind:
            raise ValueError("This attempt is not part of its node request.")
        first = attempt not in state["started"]
        # D272c: the one retry of a job is not counted toward D271c's starts
        if first and not record.get("retry_of") and started(state, kind) >= START_LIMITS[kind]:
            raise ValueError(
                "This node request has already started "
                + str(START_LIMITS[kind])
                + " "
                + PLURAL[kind]
                + " (D271c)."
            )
        budget = read_budget(control)
        if budget is not None:  # D272b: once set, every node submission is charged to it
            charge_budget(control, root, budget, attempt, values)
        if first:
            # Count the start before the claim, so a crash cannot free the slot.
            state["started"][attempt] = kind
            atomic_write(state_path, json.dumps(state).encode())
        return claim_and_submit(
            reply,
            paths["receipt"],
            paths["submit_claim"],
            folder,
            record["input_name"],
            snapshot,
            pin["wrapper"],
            checkpoint,
            values,
            {"investigation": by["investigation"], "node": by.get("node")},  # D320d
        )


class Outside(ValueError):
    pass


def inside(root, path):
    if path != root and root not in path.parents:
        raise Outside("This path is outside the enrolled pilot directory.")
    return path


def resolved_inside(root, path):
    try:
        return inside(root, path.resolve())
    except RuntimeError as exc:  # Symlink loop on Python 3.8
        raise ValueError("Cannot resolve this path.") from exc


@contextmanager
def open_directory(path, readable=False):
    """Pin each directory by descriptor. A symlink swapped into a resolved path fails closed."""
    flags = os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags | os.O_PATH)
    try:
        parts = path.parts[1:]
        for index, part in enumerate(parts):
            access = os.O_RDONLY if readable and index + 1 == len(parts) else os.O_PATH
            child = os.open(part, flags | access, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def open_entry(path):
    # Linux O_PATH can inspect a device or FIFO without opening it for I/O.
    with open_directory(path.parent) as parent:
        fd = os.open(path.name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
        try:
            yield fd
        finally:
            os.close(fd)


def list_directory(root, path):
    path = resolved_inside(root, path)
    entries = []
    with open_directory(path, readable=True) as directory, os.scandir(directory) as listing:
        for item in listing:
            try:
                attrs = item.stat(follow_symlinks=False)
                if stat.S_ISLNK(attrs.st_mode):
                    target = resolved_inside(root, path / item.name)
                    with open_entry(target) as fd:
                        attrs = os.fstat(fd)
                if stat.S_ISDIR(attrs.st_mode):
                    kind = "directory"
                elif stat.S_ISREG(attrs.st_mode):
                    kind = "file"
                else:
                    continue
                entries.append(
                    {
                        "name": item.name,
                        "kind": kind,
                        "size": attrs.st_size,
                        "modified": int(attrs.st_mtime),
                    }
                )
            except Outside:
                entries.append({"name": item.name, "kind": "outside"})
            except (OSError, ValueError):
                continue  # Broken, vanished, or unreadable link
            if len(entries) >= MAX_LISTED:
                break
    return {"path": str(path), "entries": entries, "agent_read_root": str(root)}


def file_version(attrs):
    fields = (attrs.st_dev, attrs.st_ino, attrs.st_size, attrs.st_mtime_ns, attrs.st_ctime_ns)
    return digest(":".join(map(str, fields)).encode("ascii"))


def read_range(root, path, offset, length):
    if type(offset) is not int or type(length) is not int or not 0 <= length <= FILE_LIMIT:
        raise ValueError("Expected an integer offset and a length between 0 and 1 MiB.")
    path = resolved_inside(root, path)
    with open_entry(path) as fd:
        attrs = os.fstat(fd)
        if not stat.S_ISREG(attrs.st_mode):
            raise ValueError("Expected a regular file.")
        size = attrs.st_size
        version = file_version(attrs)
        start = max(size + offset, 0) if offset < 0 else min(offset, size)
        count = min(length, size - start)
        data = b""
        if count:
            # Reopen the inspected inode for reading, even if its name has since changed.
            with open("/proc/self/fd/" + str(fd), "rb") as stream:
                stream.seek(start)
                data = stream.read(count)
            if file_version(os.fstat(fd)) != version:
                raise ValueError("The file changed during the read.")
    return {
        "path": str(path),
        "size": size,
        "modified": int(attrs.st_mtime),
        "version": version,
        "offset": start,
        "data": base64.b64encode(data).decode("ascii"),
    }


def free_xyz(directory, path):
    stem = path.stem
    start = 2
    version = re.fullmatch(r"(.+)_v(\d+)", stem)
    if version:
        stem, start = version[1], int(version[2]) + 1
    for number in range(start, start + 100):
        suffix = "_v" + str(number)
        if len(suffix) >= 80:
            return None
        candidate = stem[: 80 - len(suffix)] + suffix + ".xyz"
        try:
            os.stat(candidate, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return str(path.with_name(candidate))
    return None


def create_xyz(root, path, text):
    inbox = root / "geometries"
    if inbox not in path.parents:
        raise Outside("Agent file creation on the pilot is limited to its geometries directory.")
    if path.parent != inbox or not XYZ_NAME.fullmatch(path.name):
        raise Outside("Agent writes on this deployment are limited to flat, named XYZ files.")
    if not isinstance(text, str) or "\0" in text:
        raise ValueError("Only text can be written.")
    data = text.replace("\r\n", "\n").encode("utf-8")
    if len(data) > FILE_LIMIT:
        raise ValueError("A geometry file may be at most 1 MiB.")
    with open_directory(path.parent) as directory:
        name = ".pending-" + secrets.token_hex(16)
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                # Publish complete data in one exclusive step; even a dangling link is taken.
                os.link(
                    name,
                    path.name,
                    src_dir_fd=directory,
                    dst_dir_fd=directory,
                    follow_symlinks=False,
                )
            except FileExistsError:
                return {"path": str(path), "written": False, "free": free_xyz(directory, path)}
        finally:
            os.unlink(name, dir_fd=directory)
    return {"path": str(path), "written": True, "size": len(data)}


def file_operation(request, policy):
    fields = {
        "list_files": {"operation", "path"},
        "read_file": {"operation", "path", "offset", "length"},
        "create_xyz": {"operation", "path", "text"},
    }
    operation = request.get("operation") if isinstance(request, dict) else None
    if not isinstance(operation, str) or operation not in fields:
        raise ValueError(
            "Only the enrolled minimum preparation and pilot file operations are available."
        )
    if set(request) != fields[operation]:
        raise ValueError("Unexpected fields for " + operation + ".")
    raw = request["path"]
    if not isinstance(raw, str) or not raw.startswith("/") or "\0" in raw:
        raise Outside("Expected an absolute path in the enrolled pilot directory.")
    if len(os.fsencode(raw)) > 4095:
        raise ValueError("Path is too long.")
    path = Path(raw)
    if ".." in path.parts or (operation == "create_xyz" and str(path) != raw):
        raise Outside("Expected a path within the enrolled pilot directory.")
    root = Path(policy["work_root"])
    check_root(root)
    if operation == "create_xyz":
        return create_xyz(root, path, request["text"])
    inside(root, path)
    if operation == "list_files":
        return list_directory(root, path)
    return read_range(root, path, request["offset"], request["length"])


def distinct_fields(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("Duplicate request field.")
    return result


def parse_request(raw):
    if len(raw) > JSON_LIMIT or (len(raw) > 256 and not raw.strip()):
        raise ValueError("Request is too large.")
    try:
        request = json.loads(raw, object_pairs_hook=distinct_fields)
    except RecursionError as exc:
        raise ValueError("Invalid request.") from exc
    if (
        isinstance(request, dict)
        and request.get("operation") == "prepare_minimum"
        and len(raw) > 256
    ):
        raise ValueError("Request is too large.")
    return request


def resources_text(found):
    """What set-resources prints: the values each kind of node job is prepared with now."""
    lines = ["Node job settings (D278), used by new preparations; prepared jobs keep theirs:"]
    for kind, values in found["in_force"].items():
        own = " (its own)" if kind in found["kinds"] else ""
        lines.append(
            "  " + kind + ": " + str(values["nodes"]) + " node(s), " + str(values["cores"])
            + " cores per node, " + str(values["hours"]) + " h, " + str(allocation(values))
            + " core-hours" + own
        )  # fmt: skip
    if "note" in found:
        lines.append(found["note"])
    return "\n".join(lines)


def builder_text(found, enrolled):
    """What enroll-builder prints (D279b)."""
    lines = [
        ("Enrolled the input builder " if enrolled else "Input builder: ") + found["builder"]
        + " (" + found["how"] + ")" + (", SHA-256 " + found["sha256"] if "sha256" in found else "")
    ]  # fmt: skip
    if found["jobs"]:
        names = ", ".join(job["name"] for _, job in sorted(found["jobs"].items()))
        lines.append(("Tested with " if enrolled else "Job descriptions: ") + names + ".")
    else:
        lines.append(
            "No job descriptions are enrolled yet: run enroll-jobs MINIMUM.jd TS.jd [SP.jd], "
            "which tests the builder on each."
        )
    if "problem" in found:
        lines.append("Node jobs are refused now: " + found["problem"])
    return "\n".join(lines)


# Every operation node_operation answers. main() routes by this one list, so an operation added
# to node_operation is reachable; before, prepare_node_ts_structure (D303b) was left out of
# main()'s own copy and fell through to file_operation's refusal.
NODE_OPERATIONS = frozenset(
    {
        "prepare_node",
        "prepare_node_child",
        "prepare_node_sp",
        "prepare_node_retry",
        "prepare_node_scan",  # D277
        "prepare_node_scan_top",
        "prepare_node_scan_next",
        "prepare_node_ts_structure",  # D303b
        "submit_node",
        "node_status",
        "node_failure",
        "node_budget",  # D272b
        "cancel_node",
        "node_progress",  # D303c
        "snapshot_node_output",  # D303d
        "salvage_node",  # D303e
        "pause_node_jobs",  # D312e
        "resume_node_jobs",
        *LEASE_OPERATIONS,  # D320c-d
    }
)
# Of the whole account, not of one investigation's jobs, so not under the lease (D320c)
ACCOUNT_OPERATIONS = frozenset({"node_budget", "pause_node_jobs", "resume_node_jobs",
                                *LEASE_OPERATIONS})  # fmt: skip


def dispatch(request, policy):
    """One request from the keeper to the operation that answers it."""
    operation = request.get("operation") if isinstance(request, dict) else None
    if operation == "prepare_minimum":
        return prepare(request, policy)
    if operation in ("submit_minimum", "minimum_status"):
        return minimum_operation(request, policy)
    if operation in ("prepare_ts", "submit_ts", "ts_status"):
        return ts_operation(request, policy)
    if isinstance(operation, str) and operation in NODE_OPERATIONS:
        return node_operation(request, policy)
    return file_operation(request, policy)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "setup":
        print("Enrolled manual reference SHA-256:", install(Path(sys.argv[2])))
        return
    if len(sys.argv) == 3 and sys.argv[1] == "init":
        print("Enrolled the work folder for node jobs (D279a):", init(sys.argv[2]))
        print("Next: enroll-builder (optional), then enroll-jobs MINIMUM.jd TS.jd [SP.jd].")
        return
    if len(sys.argv) == 4 and sys.argv[1] == "init" and sys.argv[3] == "--switch":
        moved = switch(sys.argv[2])
        print("Node jobs now use the work folder", moved["new"], "(D281).")
        print("The old folder", moved["old"], "stays as it is; its enrollment files are kept in",
              moved["retired"] + ".")  # fmt: skip
        if moved["uncertain"]:
            print("Note:", moved["uncertain"], "earlier submissions had no receipt; check them "
                  "in the old folder.")  # fmt: skip
        print(
            "Next: enroll-jobs MINIMUM.jd TS.jd [SP.jd], then set-budget, then log out of "
            "Saga in the app and start it again. The app reads only the new folder now."
        )
        return
    if sys.argv[1:] == ["enable-submit"]:
        print("Enabled minimum submission for preparation", enable_submit())
        return
    if (
        len(sys.argv) in (3, 4)
        and sys.argv[1] == "enroll-ts"
        and sys.argv[3:] in ([], ["--replace"])
    ):
        print(
            "Enrolled archived TS replay",
            enroll_ts(Path(sys.argv[2]), replace=sys.argv[3:] == ["--replace"]),
        )
        return
    if sys.argv[1:] == ["check-wrapper"]:
        policy = json.loads(private_read(checked_control() / MARKER))
        root = Path(policy["work_root"])
        check_root(root)
        print(json.dumps({"ok": True, **submission_wrapper(root)}))
        return
    if sys.argv[1:2] == ["enroll-jobs"]:
        names = sys.argv[2:]
        at = names.index("--test") if "--test" in names else len(names)
        if not 2 <= at <= 3:
            raise ValueError(
                "Usage: python3 saga_prepare.py enroll-jobs MINIMUM.jd TS.jd [SP.jd] "
                "[--test FILE.xyz CHARGE MULTIPLICITY]"
            )
        test = trial_geometry(names[at:]) if names[at:] else None
        jobs = enroll_jobs(*names[:at], test=test)
        for kind, job in jobs.items():
            print("Enrolled", kind, "job description", job["name"], job["sha256"])
        print("The input builder passed its test with each of them (D279e).")
        return
    if sys.argv[1:2] == ["enroll-builder"] and len(sys.argv) in (2, 3, 7):
        print(builder_text(enroll_builder(*sys.argv[2:]), len(sys.argv) > 2))
        return
    if len(sys.argv) in (2, 3, 4) and sys.argv[1] == "set-budget":
        budget = set_budget(*sys.argv[2:])
        print(
            "Standing budget for unattended node jobs (D272b):", budget["jobs"], "at once,",
            budget["core_hours"], "core-hours from", budget["renewed"],
        )  # fmt: skip
        return
    if len(sys.argv) in (2, 3) and sys.argv[1] == "enroll-scratch":
        found = enroll_scratch(*sys.argv[2:])
        if found is None:
            print("No scratch root is enrolled, so no running output can be read (D303c).")
        else:
            print(("Enrolled the scratch root " if len(sys.argv) == 3 else "Scratch root: ")
                  + found["scratch_root"] + " (" + found["at"] + ")")  # fmt: skip
        return
    if sys.argv[1:] in (["pause"], ["resume"]):  # D312e
        if set_pause(sys.argv[1] == "pause"):
            print("Saga jobs are paused (D312e): the helper refuses every submission until "
                  "resume, here or in Chembook's Saga section. Jobs already queued or running "
                  "go on; stop them in the app.")  # fmt: skip
        else:
            print("Saga jobs are resumed (D312e): submissions go on within the budget.")
        return
    if len(sys.argv) <= 6 and sys.argv[1:2] == ["set-resources"]:
        found = set_resources(*sys.argv[2:])
        print(resources_text(found))
        return
    if len(sys.argv) != 1:
        raise ValueError(
            "Usage: python3 saga_prepare.py [init /path/to/WORK_FOLDER [--switch] "
            "| setup /path/to/min-test-.../NAME.inp "
            "| check-wrapper | enable-submit | enroll-ts /path/to/review-bundle [--replace] "
            "| enroll-jobs MINIMUM.jd TS.jd [SP.jd] [--test FILE.xyz CHARGE MULTIPLICITY] "
            "| enroll-builder [PATH [--test FILE.xyz CHARGE MULTIPLICITY] | default] "
            "| set-budget [JOBS] [CORE_HOURS] | set-resources [[KIND] NODES CORES HOURS "
            "| KIND default]] | enroll-scratch [PATH] | pause | resume"
        )
    request = parse_request(sys.stdin.buffer.read(JSON_LIMIT + 1))
    policy = json.loads(read_file(control_dir() / MARKER, 4096))
    result = dispatch(request, policy)
    print(json.dumps({"ok": True, "result": result}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        sys.exit(1)
