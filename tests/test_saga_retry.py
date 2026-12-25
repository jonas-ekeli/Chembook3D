"""D272c (T-SSH-47): what ended a Saga node job, and its one retry, in the helper."""

import gzip
import json
from pathlib import Path

import pytest

from chembook3d import saga_starts
from chembook3d.remote import saga_prepare as helper
from chembook3d.services import geometry
from tests import gaussian_text as g
from tests import preopt_fixture
from tests.hpc_pilot_runner import NODE_GENERATOR
from tests.test_saga_node_helper import _finish, child, linux, pilot, prepare, sp, status, submit  # noqa: F401

LAST = g.moved(g.WATER, 0.05)  # the optimization's last point
OPT = "#p B3LYP/ChkBasis Geom=Check Guess=Read Opt=Tight"
STOPPED = [" Optimization stopped.", "    -- Number of steps exceeded,  NStep= 150"]


def error(link="l9999"):
    return [
        " Error termination request processed by link 9999.",
        f" Error termination via Lnk1e in /apps/g16/{link}.exe at Tue Nov 24 10:00:00 2026.",
    ]


def parent_output(*, opt_after=None, steps=4, freq_after=()):
    """The project minimum's five steps, cut at `steps`; step 4 ends with `opt_after`, by
    default stopped at its step limit."""
    opt_after = STOPPED + error() if opt_after is None else opt_after
    common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
    parts = [
        g.step("#p HF/Gen SP", [g.WATER]),
        g.step(common + " SP", [g.WATER]),
        g.step(common + " Stable=(Opt,RRHF)", [g.WATER]),
        g.step(OPT, [g.WATER, LAST], terminate=not opt_after, after=list(opt_after)),
        g.step(common + " Freq", [LAST], terminate=not freq_after, after=list(freq_after)),
    ]
    return g.output(*parts[:steps])


def log(job="4321", end="Job 4321 completed at noon"):
    return f"Starting job {job} on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n{end}\n"


NODE_FAILED = (
    "slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon DUE TO NODE FAILURE, SEE LOG ***\n"
)
RECORD = {
    "kind": "parent",
    "input_name": "guess.inp",
    "input": "\n".join(  # the steps' routes as the project minimum has them
        f"%chk=guess\n{route}\n\nt\n\n0 1\n\n"
        for route in ("#p HF/Gen SP", "# SP", "# Stable=(Opt,RRHF)", "# Opt=Tight", "# Freq")
    ).replace("\n\n%chk", "\n\n--Link1--\n%chk"),
}


@pytest.mark.parametrize(
    ("log_text", "output", "found", "evidence"),
    [
        (log(job="99"), None, "unknown", "does not name this job"),
        (log(end=""), None, "running", "no end yet"),
        (log(end="slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon ***"), None, "cancelled",
         "CANCELLED AT"),
        (log(end="slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon DUE TO TIME LIMIT ***"),
         parent_output(opt_after=(), steps=4), "wall_time", "DUE TO TIME LIMIT"),
        (log(end="slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon DUE TO TIME LIMIT ***"),
         None, "wall_time_no_output", "DUE TO TIME LIMIT"),
        (log(end="Job exited normally."), parent_output(opt_after=(), steps=5), "completed",
         "Every step"),
        (log(), parent_output(), "unconverged", "Optimization stopped. -- Number of steps"),
        (log(), parent_output(opt_after=(), steps=5, freq_after=STOPPED + error()), "crash",
         "l9999.exe"),
        (log(), parent_output(opt_after=error("l502")), "scf_failure", "l502.exe"),
        (log(), parent_output(opt_after=error()), "crash", "l9999.exe"),
        (log(), parent_output(opt_after=(), steps=3), "crash", "stops in step 3 of 5"),
        (log(end="slurmstepd: error: Detected 1 oom_kill event in StepId=4321.batch"), None,
         "crash", "oom_kill"),
        (log(end=NODE_FAILED + "Job was cancelled."), None, "node_failure", "NODE FAILURE"),
        # D337: started again under the same ID, its last start counts
        (log(end=NODE_FAILED) + log(end=""), None, "running", "no end yet"),
        (log(end=NODE_FAILED) + log(end="Job exited normally."),
         parent_output(opt_after=(), steps=5), "completed", "Every step"),
        (log(end=NODE_FAILED) + log(job="99"), None, "unknown", "does not name this job"),
    ],
)  # fmt: skip
def test_what_ended_a_job_is_classified_from_public_markers(log_text, output, found, evidence):
    """A197: Slurm's cancellation and time-limit lines, Gaussian's error terminations; an
    "Optimization stopped" counts only in the optimization step itself."""
    got, text = helper.classify_failure(log_text, "4321", output, RECORD)
    assert got == found and evidence in text, (got, text)


def test_the_last_point_is_the_optimization_steps_own():
    point = helper.last_point(parent_output(), RECORD)
    assert [a[0] for a in point] == ["O", "H", "H"]
    assert point[0][1] == pytest.approx([0.0, 0.0, 0.1673])
    assert helper.last_point(parent_output(steps=3), RECORD) is None
    standard = parent_output().replace("Input orientation", "Standard orientation")
    assert helper.last_point(standard, RECORD) == point
    shifted = [(s, [x + 1.0, y, z]) for s, (x, y, z) in point]
    assert helper.same_geometry(point, shifted) and not helper.same_geometry(point, point[::-1])


def _ended(pilot, prepared, text, end="Job 4321 completed at noon", checkpoint=None):  # noqa: F811
    submission = Path(prepared["directory"]) / "submission"
    stem = prepared["input_name"][:-4]
    copied = f"Copying './{stem}.fchk.gz' to submission folder...\n" if checkpoint else ""
    (submission / (stem + ".log")).write_text(log(end=copied + end))
    if text is not None:
        (submission / (stem + ".out")).write_text(text)
    if checkpoint is not None:
        (submission / (stem + ".fchk.gz")).write_bytes(checkpoint)


def failure(pilot, prepared):  # noqa: F811
    request = {"operation": "node_failure", "attempt": prepared["attempt"]}
    return helper.dispatch({**request, "revision": prepared["revision"]}, pilot.policy)


def retry(pilot, source, attempt="d" * 32):  # noqa: F811
    request = {"request": source["request"], "attempt": attempt, "retry_of": source["attempt"]}
    return helper.dispatch({"operation": "prepare_node_retry", **request}, pilot.policy)


@linux
def test_slurm_says_how_a_job_ended_that_its_log_does_not(pilot, monkeypatch):  # noqa: F811
    """T-SSH-76, D337: with no log, a log with no end or a line Slurm also writes before it
    starts a job again, Slurm's state decides; no such job is retried; when Slurm cannot say,
    the log stands."""
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    asked = {"operation": "node_status", "attempt": parent["attempt"],
             "revision": parent["revision"], "slurm": True}  # fmt: skip
    assert helper.dispatch(asked, pilot.policy)["slurm_state"] == "UNKNOWN"  # not submitted
    submit(pilot, parent)
    says = {"state": ""}
    monkeypatch.setattr(helper, "slurm", lambda command: says["state"])

    def found(state):
        says["state"] = state + "\n"
        assert helper.dispatch(asked, pilot.policy)["slurm_state"] == (state.split() or [
            "UNKNOWN"])[0]  # fmt: skip
        answer = failure(pilot, parent)
        assert answer["retry"] is False and (not state or f"Slurm says {state.split()[0]}. " in
                                             answer["evidence"])  # fmt: skip
        return answer["class"]

    never_ran = {"PENDING": "running", "CANCELLED by 1000": "cancelled", "BOOT_FAIL":
                 "node_failure", "COMPLETED": "unknown"}  # fmt: skip
    assert {state: found(state) for state in never_ran} == never_ran
    with pytest.raises(ValueError, match="wrapper log is not in its submission folder"):
        found("")
    logs = {
        "": {"RUNNING": "running", "COMPLETING": "running", "NODE_FAIL": "node_failure",
             "OUT_OF_MEMORY": "crash", "FAILED": "crash", "TIMEOUT": "unknown",
             "PREEMPTED": "unknown", "": "running"},
        NODE_FAILED: {"PENDING": "running", "RUNNING": "running", "COMPLETING": "running",
                      "NODE_FAIL": "node_failure", "CANCELLED": "cancelled",
                      "COMPLETED": "unknown", "": "node_failure"},
        "Job was cancelled.": {"COMPLETING": "cancelled", "CANCELLED": "cancelled",
                               "REQUEUED": "running", "NODE_FAIL": "node_failure",
                               "PREEMPTED": "unknown", "": "cancelled"},
        "Detected 1 oom_kill event": {"RUNNING": "running", "OUT_OF_MEMORY": "crash",
                                      "COMPLETED": "crash", "": "crash"},
    }  # fmt: skip
    for end, states in logs.items():
        _ended(pilot, parent, None, end=end)
        assert {state: found(state) for state in states} == states, end
    says["state"] = "NODE_FAIL\n"
    with pytest.raises(ValueError, match="Not retried: the job ended as"):
        retry(pilot, parent)
    with pytest.raises(ValueError, match="Unexpected fields for node_status"):
        helper.dispatch({**asked, "slurm": 1}, pilot.policy)


@linux
def test_an_unconverged_parent_is_retried_once_from_its_last_point(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    assert failure(pilot, parent)["class"] == "uncertain"  # no receipt: never retried
    with pytest.raises(ValueError, match="uncertain"):
        retry(pilot, parent)
    submit(pilot, parent)
    with pytest.raises(ValueError, match="wrapper log is not in its submission folder"):
        failure(pilot, parent)
    _ended(pilot, parent, parent_output())
    found = failure(pilot, parent)
    assert found == {
        "attempt": parent["attempt"],
        "revision": parent["revision"],
        "class": "unconverged",
        "evidence": "Optimization stopped. -- Number of steps exceeded,  NStep= 150",
        "retry": True,
        "job_id": "4321",
    }
    again = retry(pilot, parent)
    assert again["retry_of"] == parent["attempt"] and again["retry_class"] == "unconverged"
    assert again["retry_from"] == "the optimization step's last point"
    assert again["kind"] == "parent" and again["freeze"] == [[1, 3]]
    assert "\nB 1 3 F\n" in again["input"] and again["input_name"] == "guess.inp"
    moved = (Path(again["directory"]) / "guess.xyz").read_text().splitlines()
    assert moved[2].split() == ["O", "0.0000000000", "0.0000000000", "0.1673000000"]
    assert retry(pilot, parent) == again  # a lost reply
    with pytest.raises(ValueError, match="retried already, as attempt " + "d" * 32):
        retry(pilot, parent, attempt="e" * 32)
    # The retry is not counted toward D271c's 2 parents, and is never retried itself.
    second = prepare(pilot, attempt="4" * 32)
    assert submit(pilot, again)["state"] == "submitted"
    assert submit(pilot, second)["state"] == "submitted"
    _ended(pilot, again, parent_output())
    assert failure(pilot, again)["retry"] is False
    with pytest.raises(ValueError, match="is the retry already"):
        retry(pilot, again, attempt="f" * 32)


@linux
@pytest.mark.parametrize(
    ("end", "text", "message"),
    [
        ("slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon ***", None, "ended as cancelled"),
        ("Job 4321 completed at noon", parent_output(opt_after=error("l502")), "scf failure"),
        ("Job 4321 completed at noon", parent_output(opt_after=error()), "ended as crash"),
        ("slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon DUE TO TIME LIMIT ***", None,
         "wall time no output"),
        ("", None, "ended as running"),
    ],
)  # fmt: skip
def test_other_endings_are_not_retried(pilot, end, text, message):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    submit(pilot, parent)
    _ended(pilot, parent, text, end=end)
    assert failure(pilot, parent)["retry"] is False
    with pytest.raises(ValueError, match=message):
        retry(pilot, parent)


@linux
def test_a_wall_time_stop_before_the_optimization_restarts_from_the_jobs_geometry(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot, freeze=None)
    submit(pilot, parent)
    wall = "slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon DUE TO TIME LIMIT ***"
    _ended(pilot, parent, parent_output(steps=2), end=wall)
    again = retry(pilot, parent)
    assert again["retry_class"] == "wall_time"
    assert again["retry_from"] == "the job's starting geometry"
    assert (Path(again["directory"]) / "guess.xyz").read_bytes() == (
        Path(parent["directory"]) / "guess.xyz"
    ).read_bytes()


@linux
def test_a_retry_keeps_the_enrolled_job_description(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    submit(pilot, parent)
    _ended(pilot, parent, parent_output())
    (pilot.jobs / "min-project.jd").write_text("0 1 project minimum, revised\n")
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    with pytest.raises(ValueError, match="enrolled another job description since this job"):
        retry(pilot, parent)
    with pytest.raises(ValueError, match="Choose an attempt of this node request"):
        helper.dispatch(
            {"operation": "prepare_node_retry", "request": "9" * 32, "attempt": "d" * 32,
             "retry_of": parent["attempt"]}, pilot.policy)  # fmt: skip


@linux
def test_a_retry_keeps_the_enrolled_input_builder(pilot):  # noqa: F811
    """D279f: a builder enrolled since the job is another method: no retry."""
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    submit(pilot, parent)
    _ended(pilot, parent, parent_output())
    builder = pilot.home / "bin/make_input.sh"
    builder.parent.mkdir()
    builder.write_bytes(NODE_GENERATOR + b"# the operator's own\n")
    builder.chmod(0o700)
    helper.enroll_builder(str(builder))
    with pytest.raises(ValueError, match="enrolled another input builder since this job"):
        retry(pilot, parent)
    helper.enroll_builder("default")
    assert retry(pilot, parent)["retry_of"] == parent["attempt"]


def _ts_child_output():
    after = STOPPED + error()
    common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
    route = common + " Opt=(RecalcFC=30,MaxCycles=150,TS,NoLinear,NoEigenTest,Tight)"
    return g.output(g.step(route, [g.WATER, LAST], terminate=not after, after=list(after)))


def _fchk(atoms):
    numbers = [a[1] for a in atoms]
    bohr = [v / helper.BOHR for a in atoms for v in a[2:]]
    lines = [
        "t",
        f"{'Charge':40s}   I     {0:12d}",
        f"{'Multiplicity':40s}   I     {1:12d}",
        f"{'Atomic numbers':40s}   I   N={len(numbers):12d}",
        "".join(f"{n:12d}" for n in numbers),
        f"{'Current cartesian coordinates':40s}   R   N={len(bohr):12d}",
        "".join(f"{v:16.8E}" for v in bohr),
    ]
    return gzip.compress(("\n".join(lines) + "\n").encode())


@linux
def test_an_unconverged_ts_child_is_retried_from_its_own_checkpoint(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    submit(pilot, parent)
    output, checkpoint = _finish(pilot, parent)
    ts = child(pilot, parent, output, checkpoint)
    submit(pilot, ts)
    _ended(pilot, ts, _ts_child_output())
    with pytest.raises(ValueError, match="no optimization point and formatted checkpoint"):
        retry(pilot, ts)
    _ended(pilot, ts, _ts_child_output(), checkpoint=_fchk(g.WATER))
    with pytest.raises(ValueError, match="does not hold the optimization's last point"):
        retry(pilot, ts, attempt="e" * 32)
    own = _fchk(LAST)
    _ended(pilot, ts, _ts_child_output(), checkpoint=own)
    again = retry(pilot, ts, attempt="f" * 32)
    assert again["kind"] == "child" and again["input"] == ts["input"]
    assert again["checkpoint_sha256"] == helper.digest(own)
    assert again["retry_from"] == "the optimization step's last point, in its own checkpoint"
    receipt = submit(pilot, again)
    staged = Path(receipt["directory"])
    assert (staged / "guess-ts.fchk.gz").read_bytes() == own  # the child's own, not the parent's


@linux
def test_a_single_point_is_retried_only_after_a_wall_time_stop(pilot):  # noqa: F811
    (pilot.jobs / "sp-project.jd").write_text("0 1 project SP\n")
    helper.enroll_jobs("min-project.jd", "ts-project.jd", "sp-project.jd")
    minimum = prepare(pilot, freeze=None)
    submit(pilot, minimum)
    fchk = gzip.compress(preopt_fixture.water_fchk("4321"))
    output, checkpoint = _finish(pilot, minimum, checkpoint=fchk)
    single = sp(pilot, minimum, output, checkpoint)
    submit(pilot, single)
    _ended(pilot, single, g.output(g.step("#p HF/Gen SP", [g.WATER], after=error("l502"),
                                           terminate=False)))  # fmt: skip
    with pytest.raises(ValueError, match="scf failure"):
        retry(pilot, single)
    wall = "slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon DUE TO TIME LIMIT ***"
    _ended(pilot, single, None, end=wall)
    (Path(single["directory"]) / "submission" / "guess-sp.out").unlink()
    again = retry(pilot, single)
    assert again["kind"] == "sp" and again["input"] == single["input"]
    assert again["retry_class"] == "wall_time_no_output" or again["retry_class"] == "wall_time"
    assert json.loads(json.dumps(again))["retry_from"] == "the same verified geometry"
    assert status(pilot, again)["state"] == "prepared"


@linux
def test_a_retry_writes_the_same_frozen_lines(pilot):  # noqa: F811
    """D302b, T-SSH-57: a parent freezing several coordinates is retried with the same lines,
    in the same order, on its last point."""
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    freeze = [[1, 3], [1, 2], [2, 1, 3]]
    parent = prepare(pilot, freeze=freeze)
    lines = "\n\nB 1 3 F\nB 1 2 F\nA 2 1 3 F\n\n"
    assert lines in parent["input"]
    submit(pilot, parent)
    _ended(pilot, parent, parent_output())
    again = retry(pilot, parent)
    assert again["freeze"] == freeze and again["retry_from"] == "the optimization step's last point"
    assert lines in again["input"] and again["input"].count(" F\n") == 3


@linux
def test_a_parent_prepared_before_d302_is_retried_with_its_one_pair(pilot):  # noqa: F811
    """A215: the receipt's freeze_distance reads as one frozen bond; the retry stores freeze."""
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    path = pilot.control / ("node-" + parent["attempt"] + ".done")
    record = json.loads(path.read_bytes())
    record["freeze_distance"] = record.pop("freeze")[0]
    helper.atomic_write(path, json.dumps(record).encode())
    submit(pilot, parent)
    _ended(pilot, parent, parent_output())
    again = retry(pilot, parent)
    assert again["freeze"] == [[1, 3]] and "freeze_distance" not in again
    assert "\n\nB 1 3 F\n\n" in again["input"]
    stored = json.loads((pilot.control / ("node-" + "d" * 32 + ".done")).read_bytes())
    assert stored["freeze"] == [[1, 3]] and "freeze_distance" not in stored


@linux
def test_a_timed_out_parent_retries_from_the_last_point_of_its_time_limit_copy(pilot, tmp_path):  # noqa: F811
    """A220 (T-SSH-63): the wrapper copied nothing back, so the helper copies the run
    directory's output once; the job is a wall-time stop with output, nothing is imported, and
    its retry starts from the optimization's last point in the copy."""
    from tests.test_saga_exceptions import running_log

    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    submit(pilot, parent)
    scratch = tmp_path.resolve() / "scratch"
    (scratch / "4321-guess").mkdir(parents=True)
    (scratch / "4321-guess" / "guess.out").write_text(parent_output(opt_after=(), steps=4))
    wall = "slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon DUE TO TIME LIMIT ***\n"
    submission = Path(parent["directory"]) / "submission"
    (submission / "guess.log").write_text(running_log(scratch=scratch) + wall)
    helper.enroll_scratch(str(scratch))
    found = failure(pilot, parent)
    assert found["class"] == "wall_time" and found["retry"] is True and "top" not in found
    assert found["copy"]["name"] == "guess-1.out" and found["copy"]["purpose"] == "time_limit"
    assert not (submission / "guess.out").exists()  # the helper writes only its own new file
    again = retry(pilot, parent)
    assert again["retry_class"] == "wall_time"
    assert again["retry_from"] == (
        "the optimization step's last point, read from its time-limit copy guess-1.out"
    )
    moved = (Path(again["directory"]) / "guess.xyz").read_text().splitlines()
    assert moved[2].split() == ["O", "0.0000000000", "0.0000000000", "0.1673000000"]


# ---------- T-SSH-75: what the app takes from a retry's and a stopped job's outputs ----------


def test_a_retry_is_joined_to_the_stopped_job_by_their_outputs():
    """The retry's first geometry must be the last point of the stopped attempt's own output,
    with its atoms in order; then it counts as started where that job did."""
    stopped = {**RECORD, "attempt": "a" * 32}
    record = {**RECORD, "retry_of": "a" * 32, "retry_from": "the optimization step's last point"}

    def output(start):
        opt = [g.step(OPT, [start, g.moved(g.WATER, 0.4)])]
        return g.output(*(g.step("#p B3LYP/ChkBasis Geom=Check SP", [start]) for _ in "abc"), *opt)

    link = saga_starts.retry_start(record, output(LAST), stopped, parent_output())
    assert link["attempt"] == "a" * 32
    assert geometry.matches(link["first"], [[a[0], *a[2:]] for a in g.WATER], 1e-4)
    assert geometry.matches(link["last"], [[a[0], *a[2:]] for a in LAST], 1e-4)
    for wrong in (g.moved(g.WATER, 0.051), [LAST[1], LAST[0], LAST[2]]):
        with pytest.raises(ValueError, match="does not start at the last point"):
            saga_starts.retry_start(record, output(wrong), stopped, parent_output())
    with pytest.raises(ValueError, match="no optimization point"):
        saga_starts.retry_start(record, output(LAST), stopped, parent_output(steps=3))

    # Which retries go on from another job's end: a minimum and every TS child, also one from
    # a scan's top or a chosen structure; not a job repeated from its own start, a single point,
    # or one kept beside the node's geometry anyway.
    top, structure = {"scan_attempt": "b" * 32}, {"structure": {}}
    for kind in ({}, {"kind": "child"}, {"kind": "child", **top}, {"kind": "child", **structure}):
        assert saga_starts.goes_on({**record, **kind})
    for other in ({"kind": "sp"}, {"kind": "scan"}, {"freeze": [[1, 2]]}, {"retry_of": None},
                  {"retry_from": "the job's starting geometry"}):  # fmt: skip
        assert not saga_starts.goes_on({**record, **other})


@pytest.mark.parametrize(
    ("output", "whole"),
    [
        (parent_output(opt_after=(), steps=5), True),
        (parent_output(opt_after=(), steps=5)[:-120], False),  # cut in its last step
        # fewer steps than the input has: never held back for that, the checks judge it
        (parent_output(opt_after=(), steps=4), True),
        (parent_output(), True),  # it says itself that it failed
        ("", False),
    ],
)
def test_a_part_of_an_output_is_told_from_one_that_failed(output, whole):
    assert saga_starts.copied_whole(output) is whole
