"""D303 (part 1): the scratch root, reading a running node job's output, its snapshot and a
scan top from it, in the Saga helper (A216)."""

import base64
import hmac
import json
import os
import sys
from pathlib import Path

import pytest

from chembook3d.remote import saga_prepare as helper
from tests import gaussian_text
from tests.test_saga_node_helper import linux, pilot, submit  # noqa: F401
from tests.test_saga_scan import scan_request
from tests.test_saga_scan_top import CLIMB, top_request

JOB_ID = "4321"
EXCEPTION = {
    "rule": "scan_top_running",
    "reason": "The scan passed its top two points ago.",
    "confirmation": "c" * 32,
    "at": "2026-12-03T21:40:00Z",
}


def running_log(stem="guess", job_id=JOB_ID, name=None, space=None, scratch=None):
    name = stem if name is None else name
    space = space or f"{scratch}/{job_id}-{name}"
    return (
        f"Starting job {job_id} on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
        f"JobName: {name}\nWork space: {space}\nRunning Gaussian\n"
    )


@pytest.fixture
def running(pilot, tmp_path, monkeypatch):  # noqa: F811
    """A submitted relaxed scan whose job runs in a run directory under a scratch root."""
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    scan = helper.node_operation(
        scan_request(scan={"atoms": [1, 2], "steps": 4, "step": 0.025}, hold=[]), pilot.policy
    )
    submit(pilot, scan)
    scratch = tmp_path.resolve() / "scratch"
    run = scratch / f"{JOB_ID}-guess"
    run.mkdir(parents=True)
    text = gaussian_text.relaxed_scan([1, 2], 0.025, CLIMB, converged=4, terminate=False)
    (run / "guess.out").write_text(text)
    submission = Path(scan["directory"]) / "submission"
    (submission / "guess.log").write_text(running_log(scratch=scratch))
    monkeypatch.setattr(helper, "slurm", lambda command: "RUNNING\n")
    return type(
        "Running",
        (),
        {"scan": scan, "scratch": scratch, "run": run, "text": text, "pilot": pilot},  # fmt: skip
    )


def progress(scan, offset=0, length=helper.FILE_LIMIT, **changes):
    request = {"operation": "node_progress", "attempt": scan["attempt"], "offset": offset,
               "length": length, **changes}  # fmt: skip
    return helper.node_operation(request, helper_policy())


def helper_policy():
    return json.loads((helper.control_dir() / helper.MARKER).read_bytes())


def signed(request, key=None):
    enabled = json.loads((helper.control_dir() / helper.NODE_MARKER).read_bytes())
    payload = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
    mac = hmac.digest(bytes.fromhex(key or enabled["key"]), payload, "sha256").hex()
    return {**request, "signature": mac}


def snapshot(scan, purpose="scan_top", key=None):
    request = {"operation": "snapshot_node_output", "attempt": scan["attempt"],
               "revision": scan["revision"], "purpose": purpose}  # fmt: skip
    return helper.node_operation(signed(request, key), helper_policy())


@linux
def test_enroll_scratch_accepts_only_the_operators_own_directory(pilot, tmp_path):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    assert helper.enroll_scratch() is None
    with pytest.raises(ValueError, match="does not exist"):
        helper.enroll_scratch(str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="absolute path"):
        helper.enroll_scratch("relative/scratch")
    afile = tmp_path / "file"
    afile.write_text("x")
    with pytest.raises(ValueError, match="must be a directory"):
        helper.enroll_scratch(str(afile))
    real = tmp_path.resolve() / "scratch"
    real.mkdir()
    link = tmp_path.resolve() / "link"
    link.symlink_to(real)
    with pytest.raises(ValueError, match="not a link"):
        helper.enroll_scratch(str(link))
    found = helper.enroll_scratch(str(real))
    assert found["scratch_root"] == str(real)
    assert helper.enroll_scratch() == found
    stored = helper.control_dir() / helper.SCRATCH_FILE
    assert stored.stat().st_mode & 0o077 == 0
    # the node enrollment is left as it was
    assert "scratch_root" not in (helper.control_dir() / helper.NODE_MARKER).read_text()


@linux
def test_enroll_scratch_from_the_command_line(pilot, tmp_path, monkeypatch, capsys):  # noqa: F811
    real = tmp_path.resolve() / "scratch"
    real.mkdir()

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["saga_prepare.py", *args])
        helper.main()
        return capsys.readouterr().out

    assert "No scratch root is enrolled" in run("enroll-scratch")
    assert "Enrolled the scratch root " + str(real) in run("enroll-scratch", str(real))
    assert "Scratch root: " + str(real) in run("enroll-scratch")
    with pytest.raises(ValueError, match=r"enroll-scratch \[PATH\]"):
        run("enroll-scratch", "a", "b")


@linux
def test_progress_needs_the_enrolled_scratch_root(running):
    with pytest.raises(ValueError, match="has not enrolled the scratch root.*enroll-scratch PATH"):
        progress(running.scan)


@linux
def test_progress_reads_a_byte_range_of_the_running_output(running):
    helper.enroll_scratch(str(running.scratch))
    found = progress(running.scan)
    data = running.text.encode()
    assert found["job_id"] == JOB_ID and found["slurm_state"] == "RUNNING"
    assert found["name"] == "guess.out" and found["size"] == len(data)
    assert base64.b64decode(found["data"]) == data[: helper.FILE_LIMIT]
    tail = progress(running.scan, offset=-100, length=100)
    assert base64.b64decode(tail["data"]) == data[-100:]
    assert tail["offset"] == len(data) - 100
    with pytest.raises(ValueError, match="length between 0 and 1 MiB"):
        progress(running.scan, length=helper.FILE_LIMIT + 1)
    with pytest.raises(ValueError, match="Unexpected fields"):
        progress(running.scan, revision=running.scan["revision"])
    with pytest.raises(ValueError, match="Unknown node attempt"):
        progress({**running.scan, "attempt": "e" * 32})


@linux
def test_progress_refuses_another_job_or_a_path_outside_the_root(running, tmp_path):
    helper.enroll_scratch(str(running.scratch))
    log = Path(running.scan["directory"]) / "submission/guess.log"
    cases = [
        (running_log(job_id="9999", scratch=running.scratch), "name this attempt's Slurm job"),
        (running_log(name="other", scratch=running.scratch), "another job"),
        (running_log(space=f"{tmp_path}/elsewhere/{JOB_ID}-guess"), "outside the enrolled"),
        (running_log(space=f"{running.scratch}/{JOB_ID}-other"), "not this job's"),
        (running_log(space=f"{running.scratch}/x/../{JOB_ID}-guess"), "not this job's"),
        (running_log(scratch=running.scratch).replace("Work space", "Space"), "no run directory"),
    ]
    for text, message in cases:
        log.write_text(text)
        with pytest.raises(ValueError, match=message):
            progress(running.scan)
    log.unlink()
    with pytest.raises(ValueError, match="not started yet"):
        progress(running.scan)


@linux
def test_progress_refuses_symbolic_links_anywhere(running, tmp_path):
    helper.enroll_scratch(str(running.scratch))
    output = running.run / "guess.out"
    target = tmp_path / "secret.out"
    output.rename(target)
    output.symlink_to(target)
    with pytest.raises(ValueError, match="not a regular file"):
        progress(running.scan)
    # a linked run directory
    output.unlink()
    elsewhere = tmp_path.resolve() / "real-run"
    elsewhere.mkdir()
    (elsewhere / "guess.out").write_text("x")
    running.run.rmdir()
    running.run.symlink_to(elsewhere)
    with pytest.raises(ValueError, match="symbolic link"):
        progress(running.scan)
    running.run.unlink()
    with pytest.raises(ValueError, match="not there"):
        progress(running.scan)


@linux
def test_snapshot_is_signed_new_and_limited(running, monkeypatch):
    helper.enroll_scratch(str(running.scratch))
    with pytest.raises(ValueError, match="Invalid submission authorization"):
        snapshot(running.scan, key="00" * 32)
    with pytest.raises(ValueError, match="Unknown snapshot purpose"):
        snapshot(running.scan, purpose="salvage")
    first = snapshot(running.scan)
    data = running.text.encode()
    assert first["name"] == "guess-1.out" and first["size"] == len(data)
    assert first["sha256"] == helper.digest(data) and first["job_id"] == JOB_ID
    assert first["slurm_state"] == "RUNNING" and first["purpose"] == "scan_top"
    assert helper.UTC_STAMP.fullmatch(first["at"])
    folder = Path(running.scan["directory"]) / "salvage"
    assert (folder / "guess-1.out").read_bytes() == data
    assert json.loads((folder / "guess-1.json").read_text()) == first
    # the running output stays as it was, and an existing name is never written again
    assert (running.run / "guess.out").read_bytes() == data
    (folder / "guess-2.out").write_text("someone else's")
    third = snapshot(running.scan)
    assert third["name"] == "guess-3.out"
    assert (folder / "guess-2.out").read_text() == "someone else's"
    snapshot(running.scan)
    snapshot(running.scan)
    with pytest.raises(ValueError, match="5 snapshots already"):
        snapshot(running.scan)
    monkeypatch.setattr(helper, "SNAPSHOT_LIMIT", len(data) - 1)
    with pytest.raises(ValueError, match="larger than 64 MiB"):
        snapshot(running.scan)


@linux
def test_snapshot_of_a_parent_is_refused_for_a_scan_top(running):
    helper.enroll_scratch(str(running.scratch))
    record = helper.prepared_node(running.pilot.control, running.scan["attempt"])
    with pytest.raises(ValueError, match="Only a relaxed scan"):
        helper.snapshot_node_output(
            running.pilot.control, running.pilot.root, {**record, "kind": "parent"}, "scan_top"
        )


@linux
def test_scan_top_from_a_snapshot_records_the_exception(running):
    helper.enroll_scratch(str(running.scratch))
    taken = snapshot(running.scan)
    request = top_request(running.scan, taken["sha256"], snapshot=taken["name"],
                          exception=EXCEPTION)  # fmt: skip
    child = helper.node_operation(request, helper_policy())
    assert child["top"] == {"point": 3, "energy": -76.38}
    assert child["scan_job_id"] == JOB_ID and child["exception"] == EXCEPTION
    assert child["snapshot"] == taken
    stored = helper.prepared_node(running.pilot.control, child["attempt"])
    assert stored["exception"] == EXCEPTION and stored["snapshot"]["name"] == "guess-1.out"
    # repeating, by name or as the latest, recovers it
    assert helper.node_operation(request, helper_policy()) == child
    assert helper.node_operation({**request, "snapshot": "latest"}, helper_policy()) == child
    # one of the request's 2 TS children, as any (D271c)
    submit(running.pilot, child)


@linux
def test_scan_top_from_a_snapshot_refuses_what_does_not_match(running):
    helper.enroll_scratch(str(running.scratch))
    taken = snapshot(running.scan)

    def top(**changes):
        fields = {"snapshot": taken["name"], "exception": EXCEPTION, **changes}
        fields = {k: v for k, v in fields.items() if v is not None}
        return helper.node_operation(top_request(running.scan, taken["sha256"], **fields),
                                     helper_policy())  # fmt: skip

    with pytest.raises(ValueError, match="Only a scan stopped to salvage"):
        top(exception=None)  # D303e: without the approval, only a salvaged scan's snapshot
    with pytest.raises(ValueError, match="Unexpected fields"):
        top(snapshot=None)
    with pytest.raises(ValueError, match="Invalid exception record"):
        top(exception={**EXCEPTION, "rule": "anything"})
    with pytest.raises(ValueError, match="Invalid exception record"):
        top(exception={**EXCEPTION, "reason": " "})
    with pytest.raises(ValueError, match="Name a snapshot"):
        top(snapshot="../guess.out")
    with pytest.raises(ValueError, match="no such snapshot"):
        top(snapshot="guess-2.out")
    with pytest.raises(ValueError, match="one of the scan's own"):
        top(snapshot="other-1.out")
    folder = Path(running.scan["directory"]) / "salvage"
    data = (folder / "guess-1.out").read_bytes()
    os.chmod(folder / "guess-1.out", 0o600)
    (folder / "guess-1.out").write_bytes(data.replace(b"-76.38", b"-76.37", 1))
    with pytest.raises(ValueError, match="does not match its record"):
        top()


@linux
def test_scan_top_from_a_snapshot_cut_inside_a_table(running):
    """A snapshot taken while the job writes a table counts its converged points only."""
    helper.enroll_scratch(str(running.scratch))
    cut = running.text[: running.text.rindex("Input orientation:") + 60]
    (running.run / "guess.out").write_text(cut)
    taken = snapshot(running.scan)
    request = top_request(running.scan, taken["sha256"], snapshot="latest", exception=EXCEPTION)
    child = helper.node_operation(request, helper_policy())
    assert child["top"]["point"] == 3 and child["snapshot"]["name"] == "guess-1.out"


# ---------- the keeper's side (saga_access) ----------

SNAPSHOT = {
    "attempt": "7" * 32,
    "name": "guess-1.out",
    "source": "guess.out",
    "size": 1200,
    "sha256": "8" * 64,
    "at": "2026-12-03T21:40:00Z",
    "slurm_state": "RUNNING",
    "job_id": "4321",
    "purpose": "scan_top",
}


@pytest.mark.parametrize(
    "change",
    [{}, {"name": "../x-1.out"}, {"name": "guess-6.out"}, {"size": helper.SNAPSHOT_LIMIT + 1},
     {"purpose": "salvage"}, {"attempt": "9" * 32}, {"at": "today"}, {"extra": 1},
     {"source": "other.out"}],
)  # fmt: skip
def test_a_snapshot_is_signed_and_its_record_checked(change):
    import asyncio

    from chembook3d.remote import job_pilot, saga_access
    from tests.test_saga_node_transport import POLICY, ROOT, responding

    request = {"operation": "snapshot_node_output", "attempt": "7" * 32, "revision": "6" * 64,
               "purpose": "scan_top"}  # fmt: skip
    connection = responding({**SNAPSHOT, **change})
    reply = asyncio.run(saga_access.node_job(connection, ROOT, POLICY, request))
    assert reply["ok"] is (not change), reply
    wire = json.loads(connection.run.await_args.kwargs["input"])
    assert wire.pop("signature") == job_pilot.signature(POLICY.key, request)
    assert wire == request
    refused = asyncio.run(
        saga_access.node_job(responding(SNAPSHOT), ROOT, POLICY, {**request, "purpose": "x"})
    )
    assert not refused["ok"]


@pytest.mark.parametrize(
    "change",
    [{}, {"job_id": "x"}, {"name": "../guess.out"}, {"data": "!!"}, {"offset": -1},
     {"slurm_state": "running"}, {"size": 2}, {"extra": 1}],
)  # fmt: skip
def test_progress_is_a_read_and_its_result_checked(change):
    import asyncio

    from chembook3d.remote import saga_access
    from tests.test_saga_node_transport import POLICY, ROOT, responding

    request = {"operation": "node_progress", "attempt": "7" * 32, "offset": -10, "length": 10}
    answer = {"attempt": "7" * 32, "job_id": "4321", "slurm_state": "RUNNING",
              "name": "guess.out", "size": 30, "modified": 1, "offset": 20,
              "data": base64.b64encode(b"0123456789").decode(), **change}  # fmt: skip
    connection = responding(answer)
    reply = asyncio.run(saga_access.node_job(connection, ROOT, POLICY, request))
    assert reply["ok"] is (not change), reply
    assert json.loads(connection.run.await_args.kwargs["input"]) == request  # nothing signed
    for bad in ({"length": helper.FILE_LIMIT + 1}, {"revision": "6" * 64}, {"offset": "0"}):
        connection = responding(answer)
        refused = asyncio.run(saga_access.node_job(connection, ROOT, POLICY, request | bad))
        assert not refused["ok"]
        connection.run.assert_not_awaited()


def test_keeper_checks_a_ts_child_from_a_snapshot():
    import asyncio

    from chembook3d.remote import saga_access
    from tests.test_saga_node_transport import POLICY, ROOT, responding
    from tests.test_saga_scan_top import TOP_REQUEST, _top_preview

    request = {**TOP_REQUEST, "output_sha256": SNAPSHOT["sha256"], "snapshot": "guess-1.out",
               "exception": EXCEPTION}  # fmt: skip
    taken = {**SNAPSHOT, "attempt": TOP_REQUEST["scan_attempt"]}
    good = _top_preview(**{k: request[k] for k in ("output_sha256", "exception")},
                        snapshot=taken)  # fmt: skip
    reply = asyncio.run(saga_access.prepare_node(responding(good), ROOT, POLICY, request))
    assert reply["ok"], reply
    latest = asyncio.run(
        saga_access.prepare_node(responding(good), ROOT, POLICY, {**request, "snapshot": "latest"})
    )
    assert latest["ok"], latest
    for bad in (
        {"snapshot": {**taken, "sha256": "9" * 64}},
        {"snapshot": {**taken, "job_id": "1"}},
        {"snapshot": {**taken, "name": "guess-2.out"}},
        {"exception": {**EXCEPTION, "reason": "other"}},
        {"snapshot": None},
    ):
        reply = asyncio.run(
            saga_access.prepare_node(responding({**good, **bad}), ROOT, POLICY, request)
        )
        assert not reply["ok"], bad
    # without a snapshot asked for, a result with one is refused
    plain = {k: v for k, v in request.items() if k not in ("snapshot", "exception")}
    reply = asyncio.run(saga_access.prepare_node(responding(good), ROOT, POLICY, plain))
    assert not reply["ok"]


def test_an_exception_is_never_granted_by_work_on_its_own():
    """D303a: the action has no automatic approval, and the MCP tool asks for it."""
    from chembook3d.api.live import ACTIONS
    from chembook3d.mcp_server import running_top
    from chembook3d.mcp_tools import BY_NAME

    assert ACTIONS["saga_exception"].own is None
    assert BY_NAME["saga_exception"].kind == "confirm"
    asked = running_top(
        {
            "server_id": "saga",
            "scan_attempt": "7" * 32,
            "while_running": True,
            "reason": "r",
            "drops": [{"point": 4, "reason": "a jump"}],
        }  # fmt: skip
    )
    assert asked == {
        "server_id": "saga",
        "attempt": "7" * 32,
        "exception": "scan_top_running",
        "choice": "keep_running",
        "reason": "r",
        "drops": [{"point": 4, "reason": "a jump"}],
    }
