"""D303e (part 2): a running node job stopped to salvage, on the Saga helper and the keeper:
snapshot before scancel, a second snapshot when the output grew, no stop without the first
snapshot, the class `salvaged` (never retried, the node goes on), and a scan's top or
continuation from its salvage snapshot without a second approval."""

import asyncio
import json
from pathlib import Path

import pytest

from chembook3d.remote import job_pilot, saga_access
from chembook3d.remote import saga_prepare as helper
from tests import gaussian_text
from tests.test_saga_exceptions import (
    EXCEPTION,
    JOB_ID,
    SNAPSHOT,
    helper_policy,
    running,  # noqa: F401
    running_log,
    signed,
    snapshot,
)
from tests.test_saga_node_helper import linux, pilot  # noqa: F401
from tests.test_saga_node_transport import POLICY, ROOT, responding
from tests.test_saga_scan_next import next_request
from tests.test_saga_scan_top import top_request

STOP = {**EXCEPTION, "rule": "stop_salvage", "reason": "Its first points are what we need."}


@pytest.fixture
def scancel(running, tmp_path, monkeypatch):  # noqa: F811
    """A scancel that records, for each call, whether the first salvage snapshot and the stop
    marker were there already; `grow` makes the output grow as a stopped job flushes it."""
    calls = tmp_path / "scancel-calls"
    control = helper.control_dir()
    stopped = control / f"node-{running.scan['attempt']}.stopped"
    salvage = Path(running.scan["directory"]) / "salvage"
    grow = tmp_path / "grow"
    output = running.run / "guess.out"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "scancel").write_text(
        "#!/bin/sh\n"
        f"if ls {salvage}/*.json >/dev/null 2>&1; then s=snapshot; else s=none; fi\n"
        f"if [ -f {stopped} ]; then m=marker; else m=none; fi\n"
        f'echo "$* $s $m" >> {calls}\n'
        f'if [ -f {grow} ]; then printf " Flushed after the stop.\\n" >> {output}; fi\n'
    )
    (bin_dir / "scancel").chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setattr(helper, "SALVAGE_POLL", 0.01)
    return type("Scancel", (), {"calls": calls, "grow": grow, "stopped": stopped,
                                "salvage": salvage})  # fmt: skip


def salvage(scan, exception=STOP, key=None):
    request = {"operation": "salvage_node", "attempt": scan["attempt"],
               "revision": scan["revision"], "exception": exception}  # fmt: skip
    return helper.dispatch(signed(request, key), helper_policy())


def failure(scan):
    request = {"operation": "node_failure", "attempt": scan["attempt"],
               "revision": scan["revision"]}  # fmt: skip
    return helper.dispatch(request, helper_policy())


@linux
def test_salvage_snapshots_before_the_stop_and_again_when_the_output_grew(running, scancel):  # noqa: F811
    helper.enroll_scratch(str(running.scratch))
    scancel.grow.write_text("")
    with pytest.raises(ValueError, match="Invalid submission authorization"):
        salvage(running.scan, key="00" * 32)
    with pytest.raises(ValueError, match="Invalid exception record"):
        salvage(running.scan, {**STOP, "rule": "anything"})
    assert not scancel.calls.exists()
    found = salvage(running.scan)
    # the snapshot was there, and the stop marker, before scancel ran
    assert scancel.calls.read_text() == f"{JOB_ID} snapshot marker\n"
    assert found["state"] == "salvaged" and found["job_id"] == JOB_ID
    assert found["detail"] == "scancel exited with 0" and found["again"] is None
    first, second = found["snapshots"]
    assert first["name"] == "guess-1.out" and second["name"] == "guess-2.out"
    assert first["purpose"] == second["purpose"] == "salvage"
    data = running.text.encode()
    assert (scancel.salvage / "guess-1.out").read_bytes() == data
    assert (scancel.salvage / "guess-2.out").read_bytes() == data + b" Flushed after the stop.\n"
    assert second["size"] > first["size"]
    marker = json.loads(scancel.stopped.read_text())
    assert marker["salvage"] == STOP and marker["snapshot"] == "guess-1.out"
    # D303e: its own class, never retried; a second stop is refused
    found = failure(running.scan)
    assert found["class"] == "salvaged" and found["retry"] is False
    assert STOP["reason"] in found["evidence"] and "guess-1.out" in found["evidence"]
    with pytest.raises(ValueError, match="stopped already"):
        salvage(running.scan)
    # the keeper's check of what the helper returned
    request = {"operation": "salvage_node", "attempt": running.scan["attempt"],
               "revision": running.scan["revision"], "exception": STOP}  # fmt: skip
    returned = {"attempt": request["attempt"], "revision": request["revision"],
                "job_id": JOB_ID, "state": "salvaged", "detail": "scancel exited with 0",
                "snapshots": [first, second], "again": None}  # fmt: skip
    saga_access.check_salvage(returned, request)


@linux
def test_salvage_without_growth_takes_one_snapshot(running, scancel):  # noqa: F811
    helper.enroll_scratch(str(running.scratch))
    found = salvage(running.scan)
    assert [s["name"] for s in found["snapshots"]] == ["guess-1.out"]
    assert scancel.calls.read_text() == f"{JOB_ID} snapshot marker\n"


@linux
def test_no_stop_when_the_first_snapshot_fails(running, scancel):  # noqa: F811
    # no scratch root enrolled: nothing is salvaged, so the job is not stopped
    with pytest.raises(ValueError, match="Not stopped: its output could not be salvaged"):
        salvage(running.scan)
    assert not scancel.calls.exists() and not scancel.stopped.exists()
    # the run directory gone
    helper.enroll_scratch(str(running.scratch))
    (running.run / "guess.out").unlink()
    with pytest.raises(ValueError, match="Not stopped"):
        salvage(running.scan)
    assert not scancel.calls.exists() and not scancel.stopped.exists()
    # a person's plain Stop: the job counts as cancelled, and is not stopped again
    (running.run / "guess.out").write_text(running.text)
    request = {"operation": "cancel_node", "attempt": running.scan["attempt"],
               "revision": running.scan["revision"]}  # fmt: skip
    helper.dispatch(signed(request), helper_policy())
    assert failure(running.scan)["class"] == "cancelled"
    with pytest.raises(ValueError, match="stopped already"):
        salvage(running.scan)


@linux
def test_the_snapshot_cap_is_shared_with_the_salvage(running, scancel):  # noqa: F811
    helper.enroll_scratch(str(running.scratch))
    scancel.grow.write_text("")
    for _ in range(4):
        snapshot(running.scan)
    found = salvage(running.scan)  # the fifth; the grown output cannot be taken again
    assert [s["name"] for s in found["snapshots"]] == ["guess-5.out"]
    assert "5 snapshots already" in found["again"]
    assert failure(running.scan)["class"] == "salvaged"


@linux
def test_with_five_snapshots_the_job_is_not_stopped(running, scancel):  # noqa: F811
    helper.enroll_scratch(str(running.scratch))
    for _ in range(5):
        snapshot(running.scan)
    with pytest.raises(ValueError, match="Not stopped.*5 snapshots already"):
        salvage(running.scan)
    assert not scancel.calls.exists()


@linux
def test_a_salvage_snapshot_is_never_taken_on_its_own(running):  # noqa: F811
    helper.enroll_scratch(str(running.scratch))
    with pytest.raises(ValueError, match="Unknown snapshot purpose"):
        snapshot(running.scan, purpose="salvage")


@linux
def test_scan_top_from_the_salvage_snapshot_needs_no_second_approval(running, scancel):  # noqa: F811
    helper.enroll_scratch(str(running.scratch))
    scancel.grow.write_text("")
    early = snapshot(running.scan)  # a running scan's snapshot (scan_top), before the stop
    # not salvaged yet: no top from a snapshot without the person's approval
    with pytest.raises(ValueError, match="Only a scan stopped to salvage"):
        helper.dispatch(
            top_request(running.scan, early["sha256"], snapshot="latest"), helper_policy()
        )
    found = salvage(running.scan)
    last = found["snapshots"][-1]
    assert last["name"] == "guess-3.out"
    with pytest.raises(ValueError, match="Name a salvage snapshot"):
        helper.dispatch(
            top_request(running.scan, early["sha256"], snapshot=early["name"]), helper_policy()
        )
    request = top_request(running.scan, last["sha256"], snapshot="latest")
    child = helper.dispatch(request, helper_policy())
    assert child["top"] == {"point": 3, "energy": -76.38} and child["snapshot"] == last
    assert "exception" not in child
    assert helper.dispatch(request, helper_policy()) == child  # a repeat recovers it


@linux
def test_scan_continuation_from_the_salvage_snapshot(running, scancel):  # noqa: F811
    helper.enroll_scratch(str(running.scratch))
    rising = [-76.40, -76.39, -76.38, -76.37, -76.36]
    text = gaussian_text.relaxed_scan([1, 2], 0.025, rising, converged=4, terminate=False)
    (running.run / "guess.out").write_text(text)
    # not salvaged: no continuation from a snapshot
    with pytest.raises(ValueError, match="Only a scan stopped to salvage"):
        helper.dispatch(
            next_request(running.scan, "0" * 64, "continue", snapshot="latest"), helper_policy()
        )
    found = salvage(running.scan)
    taken = found["snapshots"][-1]
    request = next_request(running.scan, taken["sha256"], "continue", snapshot="latest")
    scan = helper.dispatch(request, helper_policy())
    assert scan["from_point"]["point"] == 4 and scan["snapshot"] == taken
    assert helper.dispatch(request, helper_policy()) == scan  # a repeat recovers it
    with pytest.raises(ValueError, match="Unexpected fields"):
        helper.dispatch({**request, "exception": STOP}, helper_policy())


# ---------- A220 (T-SSH-63): a wall-time stop's output, copied from the run directory ----------

TIME_LIMIT = "slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon DUE TO TIME LIMIT ***\n"


def timed_out(running, text=None, log=None):  # noqa: F811
    """The job ran out of wall time and the wrapper copied no output back; its run directory
    is still there."""
    if text is not None:
        (running.run / "guess.out").write_text(text)
    submission = Path(running.scan["directory"]) / "submission"
    (submission / "guess.log").write_text(
        (log or running_log(scratch=running.scratch)) + TIME_LIMIT
    )
    assert not (submission / "guess.out").exists()


def retry(scan, attempt="d" * 32):
    request = {"operation": "prepare_node_retry", "request": scan["request"],
               "attempt": attempt, "retry_of": scan["attempt"]}  # fmt: skip
    return helper.dispatch(request, helper_policy())


@linux
def test_a_scan_timed_out_past_its_top_goes_on_from_its_time_limit_copy(running, monkeypatch):  # noqa: F811
    helper.enroll_scratch(str(running.scratch))
    monkeypatch.setattr(helper, "slurm", lambda command: "TIMEOUT\n")
    timed_out(running)
    found = failure(running.scan)
    copy = found["copy"]
    assert found["class"] == "wall_time" and found["retry"] is False
    assert found["top"] == {"point": 3, "energy": -76.38}
    assert copy["name"] == "guess-1.out" and copy["purpose"] == "time_limit"
    assert copy["slurm_state"] == "TIMEOUT" and copy["job_id"] == JOB_ID
    assert "DUE TO TIME LIMIT" in found["evidence"] and "salvage/guess-1.out" in found["evidence"]
    assert "take the scan top from the time-limit copy" in found["evidence"]
    salvage = Path(running.scan["directory"]) / "salvage"
    assert (salvage / "guess-1.out").read_bytes() == running.text.encode()
    # taken once: a second look returns the same copy, even after the run directory changed
    (running.run / "guess.out").write_text(running.text + " More.\n")
    assert failure(running.scan) == found
    assert sorted(p.name for p in salvage.iterdir()) == ["guess-1.json", "guess-1.out"]
    # the scan top, not a retry
    with pytest.raises(ValueError, match="past its top.*time-limit copy"):
        retry(running.scan)
    request = top_request(running.scan, copy["sha256"], snapshot="latest")
    child = helper.dispatch(request, helper_policy())
    assert child["top"] == {"point": 3, "energy": -76.38} and child["snapshot"] == copy
    assert "exception" not in child
    with pytest.raises(ValueError, match="Name the scan's time-limit copy"):
        helper.dispatch(
            top_request(running.scan, copy["sha256"], attempt="9" * 32, snapshot="guess-2.out"),
            helper_policy(),
        )
    # the keeper's check of the failure report
    report = {"attempt": running.scan["attempt"], "revision": running.scan["revision"],
              **found}  # fmt: skip
    assert saga_access._time_limit_ok(report)
    assert not saga_access._time_limit_ok({**report, "class": "wall_time_no_output"})
    assert not saga_access._time_limit_ok({**report, "retry": True})
    assert not saga_access._time_limit_ok({**report, "copy": {**copy, "purpose": "salvage"}})
    assert not saga_access._time_limit_ok({k: v for k, v in report.items() if k != "copy"})


@linux
def test_a_scan_timed_out_without_a_top_retries_from_its_copy(running):  # noqa: F811
    helper.enroll_scratch(str(running.scratch))
    rising = [-76.40, -76.39, -76.38, -76.37, -76.36]
    timed_out(running, gaussian_text.relaxed_scan([1, 2], 0.025, rising, converged=3,
                                                  terminate=False))  # fmt: skip
    found = failure(running.scan)
    assert found["class"] == "wall_time" and found["retry"] is True and "top" not in found
    assert found["copy"]["purpose"] == "time_limit"
    again = retry(running.scan)
    assert again["retry_class"] == "wall_time" and again["scan"]["steps"] == 2
    assert again["retry_from"] == (
        "the scan's last converged point 3, with the 2 steps it has left, read from its "
        "time-limit copy guess-1.out"
    )
    # no top in it: no scan top from it
    with pytest.raises(ValueError, match="No TS child"):
        helper.dispatch(
            top_request(running.scan, found["copy"]["sha256"], snapshot="latest"),
            helper_policy(),
        )


@linux
def test_without_the_scratch_root_a_wall_time_stop_keeps_no_output(running):  # noqa: F811
    timed_out(running)
    found = failure(running.scan)
    assert found["class"] == "wall_time_no_output" and found["retry"] is False
    assert "copy" not in found and "enroll-scratch PATH" in found["evidence"]
    assert not (Path(running.scan["directory"]) / "salvage").exists()
    with pytest.raises(ValueError, match="Only a scan stopped to salvage, or one stopped"):
        helper.dispatch(top_request(running.scan, "0" * 64, snapshot="latest"),
                              helper_policy())  # fmt: skip


@linux
def test_a_time_limit_copy_follows_no_link_and_stays_under_the_scratch_root(running, tmp_path):  # noqa: F811
    helper.enroll_scratch(str(running.scratch))
    # the wrapper log names a run directory outside the enrolled root
    elsewhere = tmp_path.resolve() / "elsewhere"
    (elsewhere / f"{JOB_ID}-guess").mkdir(parents=True)
    (elsewhere / f"{JOB_ID}-guess" / "guess.out").write_text(running.text)
    timed_out(running, log=running_log(scratch=elsewhere))
    found = failure(running.scan)
    assert (
        found["class"] == "wall_time_no_output"
        and "outside the enrolled scratch root" in found["evidence"]
    )
    # the output is a symbolic link
    (running.run / "guess.out").unlink()
    (running.run / "guess.out").symlink_to(elsewhere / f"{JOB_ID}-guess" / "guess.out")
    timed_out(running)
    found = failure(running.scan)
    assert found["class"] == "wall_time_no_output" and "not a regular file" in found["evidence"]
    # the run directory is a symbolic link
    (running.run / "guess.out").unlink()
    running.run.rmdir()
    running.run.symlink_to(elsewhere / f"{JOB_ID}-guess")
    found = failure(running.scan)
    assert found["class"] == "wall_time_no_output" and "No time-limit copy" in found["evidence"]
    assert not (Path(running.scan["directory"]) / "salvage" / "guess-1.out").exists()


@linux
def test_a_persons_stop_at_the_wall_time_takes_no_copy(running, scancel):  # noqa: F811
    helper.enroll_scratch(str(running.scratch))
    request = {"operation": "cancel_node", "attempt": running.scan["attempt"],
               "revision": running.scan["revision"]}  # fmt: skip
    helper.dispatch(signed(request), helper_policy())
    timed_out(running)
    assert failure(running.scan)["class"] == "cancelled"
    assert not (Path(running.scan["directory"]) / "salvage").exists()


# ---------- the keeper's side (saga_access) ----------

SALVAGED = {"attempt": "7" * 32, "revision": "6" * 64, "job_id": "4321", "state": "salvaged",
            "detail": "scancel exited with 0", "again": None,
            "snapshots": [{**SNAPSHOT, "purpose": "salvage"},
                          {**SNAPSHOT, "purpose": "salvage", "name": "guess-2.out",
                           "size": 1300}]}  # fmt: skip


@pytest.mark.parametrize(
    "change",
    [{}, {"state": "stopped"}, {"snapshots": []}, {"job_id": "1"}, {"again": 1},
     {"snapshots": [{**SNAPSHOT, "purpose": "scan_top"}]},
     {"snapshots": [SALVAGED["snapshots"][1], SALVAGED["snapshots"][0]]},
     {"snapshots": [SALVAGED["snapshots"][0]] * 2}, {"extra": 1}],
)  # fmt: skip
def test_a_salvage_stop_is_signed_and_its_result_checked(change):
    request = {"operation": "salvage_node", "attempt": "7" * 32, "revision": "6" * 64,
               "exception": STOP}  # fmt: skip
    connection = responding({**SALVAGED, **change})
    reply = asyncio.run(saga_access.node_job(connection, ROOT, POLICY, request))
    assert reply["ok"] is (not change), reply
    wire = json.loads(connection.run.await_args.kwargs["input"])
    assert wire.pop("signature") == job_pilot.signature(POLICY.key, request)
    assert wire == request
    for bad in ({"exception": {**STOP, "rule": "other"}}, {"exception": None}, {"purpose": "x"}):
        connection = responding(SALVAGED)
        refused = asyncio.run(saga_access.node_job(connection, ROOT, POLICY, request | bad))
        assert not refused["ok"]
        connection.run.assert_not_awaited()


def test_the_keeper_refuses_a_salvage_snapshot_asked_for_on_its_own():
    request = {"operation": "snapshot_node_output", "attempt": "7" * 32, "revision": "6" * 64,
               "purpose": "salvage"}  # fmt: skip
    connection = responding({**SNAPSHOT, "purpose": "salvage"})
    assert not asyncio.run(saga_access.node_job(connection, ROOT, POLICY, request))["ok"]
    connection.run.assert_not_awaited()


def test_keeper_checks_a_ts_child_from_a_salvage_snapshot():
    from tests.test_saga_scan_top import TOP_REQUEST, _top_preview

    taken = {**SNAPSHOT, "attempt": TOP_REQUEST["scan_attempt"], "purpose": "salvage"}
    request = {**TOP_REQUEST, "output_sha256": taken["sha256"], "snapshot": "latest"}
    good = _top_preview(output_sha256=taken["sha256"], snapshot=taken)
    reply = asyncio.run(saga_access.prepare_node(responding(good), ROOT, POLICY, request))
    assert reply["ok"], reply
    # without the person's approval, a running scan's own snapshot is not read
    scan_top = {**good, "snapshot": {**taken, "purpose": "scan_top"}}
    reply = asyncio.run(saga_access.prepare_node(responding(scan_top), ROOT, POLICY, request))
    assert not reply["ok"]
    # an exception the request did not carry is refused
    extra = {**good, "exception": EXCEPTION}
    reply = asyncio.run(saga_access.prepare_node(responding(extra), ROOT, POLICY, request))
    assert not reply["ok"]
    # with the approval (the stop choice), the salvage snapshot is read too
    approved = {**request, "exception": EXCEPTION}
    reply = asyncio.run(saga_access.prepare_node(responding(extra), ROOT, POLICY, approved))
    assert reply["ok"], reply


COPY = {**SNAPSHOT, "purpose": "time_limit", "slurm_state": "TIMEOUT"}
REPORT = {"attempt": "7" * 32, "revision": "6" * 64, "class": "wall_time", "evidence": "e",
          "retry": False, "job_id": JOB_ID, "copy": COPY,
          "top": {"point": 3, "energy": -76.38}}  # fmt: skip


@pytest.mark.parametrize(
    ("change", "ok"),
    [({}, True), ({"top": None}, True), ({"class": "wall_time_no_output"}, False),
     ({"job_id": "1"}, False), ({"copy": {**COPY, "purpose": "scan_top"}}, False),
     ({"copy": None, "top": None}, True), ({"copy": None}, False), ({"retry": True}, False),
     ({"top": {"point": 3}}, False), ({"top": {"point": 1, "energy": -76.0}}, False),
     ({"class": ["wall_time"]}, False), ({"job_id": 72412}, False)],
)  # fmt: skip
def test_the_keeper_checks_a_failure_report_with_a_time_limit_copy(change, ok):
    """A220: a copy only with a wall-time stop of that job; a top only with it, not retried."""
    result = {k: v for k, v in {**REPORT, **change}.items() if v is not None}
    request = {"operation": "node_failure", "attempt": "7" * 32, "revision": "6" * 64}
    reply = asyncio.run(saga_access.node_job(responding(result), ROOT, POLICY, request))
    assert reply["ok"] is ok, reply


def test_keeper_checks_a_ts_child_from_a_time_limit_copy():
    """A220: the scan top reads the time-limit copy without an exception; a continuation does
    not."""
    from tests.test_saga_scan_next import _next_preview
    from tests.test_saga_scan_top import TOP_REQUEST, _top_preview

    taken = {**COPY, "attempt": TOP_REQUEST["scan_attempt"]}
    request = {**TOP_REQUEST, "output_sha256": taken["sha256"], "snapshot": "latest"}
    good = _top_preview(output_sha256=taken["sha256"], snapshot=taken)
    reply = asyncio.run(saga_access.prepare_node(responding(good), ROOT, POLICY, request))
    assert reply["ok"], reply
    preview = _next_preview()
    taken = {**COPY, "attempt": preview["scan_attempt"], "job_id": preview["scan_job_id"],
             "sha256": preview["output_sha256"]}  # fmt: skip
    with pytest.raises(ValueError, match="invalid snapshot"):
        saga_access.check_snapshot_read(
            {**preview, "snapshot": taken}, {"snapshot": "latest", "scan_attempt": taken["attempt"]}
        )


def test_the_answers_say_what_came_back_and_what_follows(monkeypatch):
    """A220: the failure's follow-up and the watcher's word name the scan top from the copy."""
    from fastapi import HTTPException

    from chembook3d import saga_watch
    from chembook3d.api import hpc_jobs

    follow_up = hpc_jobs._failure_follow_up(REPORT, "scan")
    assert "prepare_saga_scan_top" in follow_up and "'latest'" in follow_up
    assert "retry_saga_node_job" not in follow_up
    entry = {"attempt": "7" * 32, "node_id": "n1", "node_label": "TS1", "job_id": JOB_ID,
             "kind": "scan", "ending": "timed_out", "failure": REPORT}  # fmt: skip
    text = saga_watch.ended_text(entry)
    assert "guess-1.out" in text and "past its top (point 3)" in text
    assert "do not retry" in text and len(text) < 400
    found = {"value": REPORT}

    async def ended(server_id, attempt, record):
        return found["value"]

    monkeypatch.setattr(hpc_jobs, "_node_failure", ended)
    assert asyncio.run(hpc_jobs._time_limit_copy("s", "7" * 32, {}, "latest")) == COPY
    with pytest.raises(HTTPException, match="Name its time-limit copy"):
        asyncio.run(hpc_jobs._time_limit_copy("s", "7" * 32, {}, "guess-2.out"))
    found["value"] = {k: v for k, v in REPORT.items() if k not in ("copy", "top")}
    with pytest.raises(HTTPException) as refused:
        asyncio.run(hpc_jobs._time_limit_copy("s", "7" * 32, {}, "latest"))
    assert "time-limit copy" in refused.value.detail


def test_only_slurms_word_makes_a_stop_a_stop():
    """D272b: scancel's exit 0, or Slurm saying the job is over already; nothing else."""
    from chembook3d.api.hpc_jobs import _stop_confirmed

    kill = "scancel: error: Kill job error on job id 72412: "
    over = [kill + "Job/step already completing or completed", kill + "Invalid job id specified"]
    for detail in ["scancel exited with 0", *over]:
        assert _stop_confirmed(detail), detail
    for detail in [
        "scancel exited with 1",
        "scancel did not run: Command '['scancel', '72412']' timed out after 60 seconds",
        kill + "Access/permission denied",
        over[1] + "\nscancel: error: Unable to contact slurm controller (connect failure)",
        "",
        None,
    ]:
        assert not _stop_confirmed(detail), detail
