"""D272a-b (T-SSH-48): the standing budget of unattended Saga node jobs, and their Stop, in the
helper."""

import hmac
import json
import time

import pytest

from chembook3d.remote import job_pilot, saga_access
from chembook3d.remote import saga_prepare as helper
from tests.test_saga_node_helper import linux, pilot, prepare, submit  # noqa: F401
from tests.test_saga_retry import _ended, failure, parent_output, retry

FULL = helper.allocation(helper.RESOURCES)  # 40 cores x 24 h, without set-resources


def stamp(seconds):
    return time.strftime(helper.SLURM_TIME, time.localtime(seconds))


@pytest.fixture
def slurm(monkeypatch):
    """Slurm's answers by command, set per test: sacct and squeue lines for job 4321."""
    answers = {"sacct": None, "squeue": None}
    calls = []

    def fake(command):
        calls.append(command)
        return answers[command[0]]

    monkeypatch.setattr(helper, "slurm", fake)
    answers["calls"] = calls
    return answers


def budget(pilot):  # noqa: F811
    return helper.dispatch({"operation": "node_budget"}, pilot.policy)["budget"]


def signed(pilot, request):  # noqa: F811
    enabled = json.loads((pilot.control / helper.NODE_MARKER).read_bytes())
    payload = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
    mac = hmac.digest(bytes.fromhex(enabled["key"]), payload, "sha256").hex()
    return {**request, "signature": mac}


def cancel(pilot, prepared, **changes):  # noqa: F811
    request = {"operation": "cancel_node", "attempt": prepared["attempt"],
               "revision": prepared["revision"]}  # fmt: skip
    return helper.dispatch({**signed(pilot, request), **changes}, pilot.policy)


@linux
def test_operator_sets_and_renews_the_budget_keeping_the_ledger(pilot, slurm):  # noqa: F811
    with pytest.raises(ValueError, match="not enrolled the project job descriptions"):
        helper.set_budget()
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    assert budget(pilot) is None
    with pytest.raises(ValueError, match="at least 960 core-hours"):
        helper.set_budget(4, 959)
    with pytest.raises(ValueError, match="1 to 100 jobs"):
        helper.set_budget(0, 4000)
    first = helper.set_budget()
    assert (first["jobs"], first["core_hours"]) == (4, 4000)  # D272b defaults
    path = pilot.control / helper.BUDGET_FILE
    assert path.stat().st_mode & 0o777 == 0o600
    found = budget(pilot)
    assert found["spent"] == 0 and found["left"] == 4000 and found["in_flight"] == 0
    assert found["renew"].endswith("saga_prepare.py set-budget 4 4000")
    parent = prepare(pilot)
    assert submit(pilot, parent)["state"] == "submitted"
    renewed = helper.set_budget("2", "2000")
    kinds = [line["type"] for line in renewed["ledger"]]
    assert kinds == ["renewal", "charge", "renewal"]
    # The job in flight carries over, at what is left of its allocation.
    found = budget(pilot)
    assert (found["jobs"], found["core_hours"], found["in_flight"]) == (2, 2000, 1)
    assert found["spent"] == FULL and found["left"] == 2000 - FULL
    assert found["charges"] == [
        {"attempt": parent["attempt"], "at": renewed["ledger"][1]["at"], "charged": FULL,
         "in_flight": True}
    ]  # fmt: skip


@linux
def test_submissions_past_the_budget_are_refused_with_the_renewal(
    pilot,  # noqa: F811
    slurm,
    monkeypatch,
):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    # Without a budget the helper charges nothing: each submission was confirmed by the person.
    before = prepare(pilot, attempt="9" * 32, request="7" * 32)
    assert submit(pilot, before)["state"] == "submitted"
    assert not (pilot.control / helper.BUDGET_FILE).exists()
    helper.set_budget(1, 4000)
    first = prepare(pilot)
    # D312e: paused, every submission is refused inside the submission lock, before its charge
    assert helper.set_pause(True) is True
    assert (pilot.control / helper.PAUSE_FILE).stat().st_mode & 0o777 == 0o600
    checked = helper.refuse_paused

    def held(control):
        import fcntl

        with open(control / ".submit-node.lock", "wb") as other, pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        checked(control)

    monkeypatch.setattr(helper, "refuse_paused", held)
    with pytest.raises(ValueError, match=r"^Saga jobs are paused \(resume them in Chembook"):
        submit(pilot, first)
    status = helper.dispatch({"operation": "node_budget"}, pilot.policy)
    assert status["paused"] is True and status["budget"]["in_flight"] == 0
    # The person's Resume and Pause from the app are signed with the node enrollment's key.
    resume = {"operation": "resume_node_jobs"}
    for bad in ({**resume, "signature": "0" * 64}, resume, {**signed(pilot, resume), "x": 1}):
        with pytest.raises(ValueError, match="authorization|Unexpected fields"):
            helper.dispatch(bad, pilot.policy)
    assert helper.dispatch(signed(pilot, resume), pilot.policy) == {"paused": False}
    assert not (pilot.control / helper.PAUSE_FILE).exists()
    assert budget(pilot)["in_flight"] == 0
    pause = signed(pilot, {"operation": "pause_node_jobs"})
    assert helper.dispatch(pause, pilot.policy) == {"paused": True}
    assert helper.dispatch(pause, pilot.policy) == {"paused": True}  # stays paused
    with pytest.raises(ValueError, match="^Saga jobs are paused"):
        submit(pilot, first)
    assert helper.set_pause(False) is False  # the operator's resume
    assert submit(pilot, first)["state"] == "submitted"
    second = prepare(pilot, attempt="4" * 32)
    with pytest.raises(ValueError, match="allows 1 node jobs at once and 1 are in flight") as e:
        submit(pilot, second)
    assert "set-budget 1 4000" in str(e.value)
    state = json.loads((pilot.control / ("node-request-" + "3" * 32 + ".json")).read_bytes())
    assert second["attempt"] not in state["started"]  # a refusal does not use up a start
    helper.set_budget(3, FULL + FULL // 2)
    with pytest.raises(ValueError, match="standing budget is spent: 960 of 1440") as e:
        submit(pilot, second)
    assert "480 left, and this job holds 960 (1 x 40 cores x 24 h)" in str(e.value)
    assert "set-budget 3 1440" in str(e.value)
    # D338: it fits once the running job ends, so wait; a job too large for that is not told to
    assert "wait for one to end and submit this same attempt again" in str(e.value)
    found = helper.read_budget(pilot.control)
    for held, fits in ((FULL, True), (FULL * 2, False)):
        assert helper.fits_after_a_job_ends(pilot.control, pilot.root, found, FULL, held) is fits
    # The first ended after 2 h 10 min: it counts 3 h of 40 cores.
    start = helper.parse_local(helper.read_budget(pilot.control)["renewed"])
    slurm["sacct"] = f"COMPLETED|{stamp(start)}|{stamp(start + 7800)}\n"
    assert budget(pilot)["spent"] == 120
    assert submit(pilot, second)["state"] == "submitted"
    slurm["sacct"] = None  # (the helper's fake wrapper gives both jobs one ID)
    assert budget(pilot)["spent"] == 120 + FULL
    # The ended job's times are kept in the ledger: Slurm is not asked again.
    lines = json.loads((pilot.control / helper.BUDGET_FILE).read_bytes())["ledger"]
    assert [line.get("ended") is not None for line in lines if line["type"] == "charge"] == [
        True,
        False,
    ]
    # Resubmitting the same attempt is not charged twice.
    assert submit(pilot, second)["state"] == "submitted"
    assert budget(pilot)["spent"] == 120 + FULL


@linux
def test_how_a_job_is_charged(pilot, slurm):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    helper.set_budget()
    parent = prepare(pilot)
    submit(pilot, parent)
    now = time.time()
    since = helper.parse_local(helper.read_budget(pilot.control)["renewed"])
    record = helper.prepared_node(pilot.control, parent["attempt"])

    def charge(**slurm_answers):
        slurm.update({"sacct": None, "squeue": None, **slurm_answers})
        line = {"type": "charge", "at": stamp(now), "attempt": parent["attempt"],
                **helper.RESOURCES}  # fmt: skip
        return helper.line_charge(pilot.control, pilot.root, line, since)

    assert charge() == (FULL, True)  # nothing can tell: in flight, whole allocation
    assert charge(sacct="PENDING|Unknown|Unknown\n") == (FULL, True)
    assert charge(sacct="", squeue="RUNNING\n") == (FULL, True)
    # Started 2.5 h before the period: that part was the period before's.
    assert charge(sacct=f"RUNNING|{stamp(since - 9000)}|Unknown\n") == (FULL - 100, True)
    assert charge(sacct=f"CANCELLED by 1|{stamp(since)}|{stamp(since + 60)}\n") == (40, False)
    assert charge(sacct=f"TIMEOUT|{stamp(since)}|{stamp(since + 90000)}\n") == (FULL, False)
    # Slurm forgot it (squeue: unknown job): the wrapper log says when it started and ended.
    _ended(pilot, parent, None)
    # Started 2026-11-24 09:00 CET, ended now: only the hour since the renewal is this period's.
    assert charge(sacct="", squeue="") == (40, False)
    log = pilot.root / ("node-" + parent["attempt"]) / "submission/guess.log"
    log.write_text(log.read_text().replace("Job 4321 completed at noon\n", ""))
    # No end yet: in flight, with nothing left for this period of a run that started days ago.
    assert charge(sacct="", squeue=None) == (0, True)
    assert charge(sacct="", squeue="") == (FULL, False)  # gone from Slurm, end unknown: once
    assert helper.wrapper_start(log.read_text()) == 1795507200  # 08:00 UTC
    log.write_text(log.read_text() * 2 + "Job exited normally.\n")
    assert charge(sacct="", squeue=None) == (FULL, True)  # started twice (D337): held as before
    assert helper.wrapper_start("Starting job 1 on c1 on Saga at Mon Jun 1 12:00:00 CEST 2026") \
        == 1780308000  # fmt: skip
    del record


@linux
def test_a_job_that_slurm_starts_again_stays_in_the_budget(pilot, slurm):  # noqa: F811
    """T-SSH-79, D345: after a node failure the queue decides, and no end is saved while it has
    the job or cannot answer; an end saved by an older helper is asked about once more."""
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    helper.set_budget()
    submit(pilot, prepare(pilot))
    since = helper.parse_local(helper.read_budget(pilot.control)["renewed"])
    failed = f"|{stamp(since)}|{stamp(since + 600)}\n"

    def counted(**answers):
        """What the budget says, and the charge's line in the ledger."""
        slurm.update({"sacct": None, "squeue": None, **answers})
        found = budget(pilot)
        return (found["spent"], found["in_flight"]), helper.read_budget(pilot.control)["ledger"][1]

    for state in ("NODE_FAIL", "BOOT_FAIL", "PREEMPTED"):
        for queue in ("PENDING\n", "RUNNING\n", None):
            held, line = counted(sacct=state + failed, squeue=queue)
            assert held == (FULL, 1) and "ended" not in line, (state, queue)
    # An older helper saved the first run's end: the job is in flight again, then ends.
    path = pilot.control / helper.BUDGET_FILE
    saved = helper.read_budget(pilot.control)
    saved["ledger"][1]["ended"] = [since, since + 600]
    helper.atomic_write(path, json.dumps(saved).encode())
    assert counted(sacct="NODE_FAIL" + failed, squeue="RUNNING\n")[0] == (FULL, 1)
    ran = f"COMPLETED|{stamp(since)}|{stamp(since + 20 * 3600)}\n"
    held, line = counted(sacct=ran)
    assert held == (800, 0) and line["settled"] is True
    asked = len(slurm["calls"])
    assert counted()[0] == (800, 0) and len(slurm["calls"]) == asked
    # Slurm forgot an old one: the times saved stay. One from long ago is not asked about.
    saved["ledger"][1]["ended"] = [since, since + 600]
    helper.atomic_write(path, json.dumps(saved).encode())
    assert counted(sacct="", squeue="")[0] == (40, 0)
    saved["ledger"][1]["at"] = stamp(since - helper.ASKED_AGAIN - 60)
    helper.atomic_write(path, json.dumps(saved).encode())
    asked = len(slurm["calls"])
    assert counted(squeue="RUNNING\n")[0] == (40, 0) and len(slurm["calls"]) == asked
    # Gone from the queue after its node failed: it ended then.
    del saved["ledger"][1]["ended"]
    helper.atomic_write(path, json.dumps(saved).encode())
    assert counted(sacct="NODE_FAIL" + failed, squeue="")[0] == (40, 0)


@linux
def test_slurm_queries_answer_none_when_slurm_cannot_answer(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert helper.slurm(["sacct", "-j", "1"]) is None
    fake = tmp_path / "squeue"
    fake.write_text("#!/bin/sh\necho 'slurm_load_jobs error: Invalid job id specified' >&2\n"
                    "exit 1\n")  # fmt: skip
    fake.chmod(0o700)
    assert helper.slurm(["squeue", "-h", "-j", "1"]) == ""
    fake.write_text("#!/bin/sh\necho 'RUNNING'\n")
    assert helper.slurm(["squeue", "-h", "-j", "1"]) == "RUNNING\n"


@linux
def test_the_persons_stop_cancels_the_receipts_job_and_is_never_retried(
    pilot,  # noqa: F811
    slurm,
    monkeypatch,
    tmp_path,
):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    calls = tmp_path / "scancel-calls"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "scancel").write_text(f'#!/bin/sh\necho "$*" >> {calls}\n')
    (bin_dir / "scancel").chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    parent = prepare(pilot)
    with pytest.raises(ValueError, match="no Slurm receipt to stop"):
        cancel(pilot, parent)
    submit(pilot, parent)
    with pytest.raises(ValueError, match="Invalid submission authorization"):
        cancel(pilot, parent, signature="0" * 64)
    with pytest.raises(ValueError, match="Unexpected fields"):
        helper.dispatch(
            {"operation": "cancel_node", "attempt": parent["attempt"],
             "revision": parent["revision"]},
            pilot.policy,
        )  # fmt: skip
    stopped = cancel(pilot, parent)
    assert stopped == {"attempt": parent["attempt"], "revision": parent["revision"],
                       "job_id": "4321", "state": "stopped",
                       "detail": "scancel exited with 0"}  # fmt: skip
    assert calls.read_text() == "4321\n"
    # The job then ends as an unconverged optimization would: it is still the person's stop.
    _ended(pilot, parent, parent_output())
    found = failure(pilot, parent)
    assert found["class"] == "cancelled" and found["retry"] is False
    assert found["evidence"].startswith("Stopped in Chembook at ")
    with pytest.raises(ValueError, match="Not retried: the job ended as cancelled"):
        retry(pilot, parent)


# ---------- the keeper's side (saga_access, keeper) ----------

BUDGET = {
    "jobs": 4,
    "core_hours": 4000,
    "renewed": "2026-11-29T10:00:00",
    "spent": 960,
    "left": 3040,
    "in_flight": 1,
    "allocation": 960,
    "charges": [
        {"attempt": "4" * 32, "at": "2026-11-29T10:05:00", "charged": 960, "in_flight": True}
    ],  # fmt: skip
    "renew": "python3 ~/.local/lib/chembook3d/saga_prepare.py set-budget 4 4000",
}


@pytest.mark.parametrize(
    ("result", "ok"),
    [
        ({"budget": None}, True),
        ({"budget": BUDGET}, True),
        ({"budget": None, "resources": None, "paused": True}, False),  # resources: a dict
        ({"budget": BUDGET, "paused": False}, True),  # D312e
        ({"budget": BUDGET, "paused": "no"}, False),
        ({"budget": {**BUDGET, "renew": "rm -rf ~; set-budget 4 4000"}}, False),
        ({"budget": {**BUDGET, "left": -1}}, False),
        ({"budget": {**BUDGET, "extra": 1}}, False),
        (
            {
                "budget": {
                    **BUDGET,
                    "charges": [{"attempt": "../x", "at": "", "charged": 0, "in_flight": False}],
                }
            },
            False,
        ),  # fmt: skip
        ({}, False),
    ],
)
def test_the_keeper_checks_the_helpers_budget(result, ok):
    import asyncio

    from tests.test_saga_node_transport import responding

    connection = responding(result)
    reply = asyncio.run(saga_access.node_budget(connection))
    assert reply["ok"] is ok, reply
    assert json.loads(connection.run.await_args.kwargs["input"]) == {"operation": "node_budget"}


def test_the_keeper_reads_the_budget_with_no_attempt_or_directory(tmp_path, monkeypatch):
    import asyncio

    from tests.test_saga_node_transport import POLICY, TARGET, _worker, responding

    worker = _worker(tmp_path, monkeypatch, responding({"budget": BUDGET}))
    msg = {"op": "saga_node_budget", "token": worker.token, "server": "saga", "target": TARGET}
    reply = asyncio.run(worker.dispatch(msg["op"], msg))
    assert reply == {"ok": True, "result": {"budget": BUDGET}}
    for change in ({"request": {"operation": "submit_node"}}, {"target": ["x", 22, "y"]}):
        worker = _worker(tmp_path, monkeypatch, responding({"budget": BUDGET}))
        reply = asyncio.run(worker.dispatch(msg["op"], {**msg, **change}))
        assert not reply["ok"]
        worker.sessions["saga"].conn.run.assert_not_awaited()
    # D312e: the person's Pause and Resume, signed by the keeper, of the whole account
    msg = {**msg, "op": "saga_node_pause", "request": {"operation": "pause_node_jobs"}}
    worker = _worker(tmp_path, monkeypatch, responding({"paused": True}))
    assert asyncio.run(worker.dispatch(msg["op"], msg)) == {"ok": True, "result": {"paused": True}}
    wire = json.loads(worker.sessions["saga"].conn.run.await_args.kwargs["input"])
    plain = {"operation": "pause_node_jobs"}
    assert wire == {**plain, "signature": job_pilot.signature(POLICY.key, plain)}
    for change, answer in (
        ({"request": {"operation": "resume_node_jobs"}}, {"paused": True}),  # wrong answer
        ({"request": {"operation": "cancel_node"}}, None),
        ({"request": {"operation": "pause_node_jobs", "attempt": "4" * 32}}, None),
        ({"key_id": POLICY.key_id}, None),
    ):
        worker = _worker(tmp_path, monkeypatch, responding(answer))
        reply = asyncio.run(worker.dispatch(msg["op"], {**msg, **change}))
        assert not reply["ok"], change
        if answer is None:
            worker.sessions["saga"].conn.run.assert_not_awaited()


@pytest.mark.parametrize(
    "change",
    [{}, {"job_id": None}, {"state": "submitted"}, {"attempt": "9" * 32}, {"detail": None}],
)
def test_a_stop_is_signed_and_its_result_checked(change):
    import asyncio

    from tests.test_saga_node_transport import POLICY, REQUEST, ROOT, responding

    request = {"operation": "cancel_node", "attempt": REQUEST["attempt"], "revision": "7" * 64}
    answer = {"attempt": REQUEST["attempt"], "revision": "7" * 64, "job_id": "241",
              "state": "stopped", "detail": "", **change}  # fmt: skip
    connection = responding(answer)
    reply = asyncio.run(saga_access.node_job(connection, ROOT, POLICY, request))
    assert reply["ok"] is (not change), reply
    wire = json.loads(connection.run.await_args.kwargs["input"])
    assert wire.pop("signature") == job_pilot.signature(POLICY.key, request)
    assert wire == request
