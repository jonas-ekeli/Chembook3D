"""D277b-c: a Saga scan that continues or reverses another, and a scan's one retry, on the
helper and the keeper (T-SSH-49)."""

import asyncio
import hashlib
import json
import math
from pathlib import Path

import pytest

from chembook3d.remote import saga_access
from chembook3d.remote import saga_prepare as helper
from tests import gaussian_text
from tests.hpc_pilot_runner import linked_minimum_input
from tests.test_saga_node_helper import linux, pilot, submit  # noqa: F401
from tests.test_saga_node_transport import POLICY, ROOT, responding
from tests.test_saga_retry import failure, log, retry
from tests.test_saga_scan import scan_request
from tests.test_saga_scan_top import CLIMB, SCAN_RECORD, top_request

RISING = [-76.40, -76.39, -76.38, -76.37]  # climbs to its end
AFTER_DROP = [-76.40, -76.39, -76.38, -76.42, -76.43]  # drops into point 4, then falls
WALL = "slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon DUE TO TIME LIMIT ***"


def next_request(scan, output, direction, steps=3, attempt="5" * 32, **changes):
    return {
        "operation": "prepare_node_scan_next",
        "request": scan["request"],
        "attempt": attempt,
        "scan_attempt": scan["attempt"],
        "direction": direction,
        "steps": steps,
        "charge": 0,
        "multiplicity": 1,
        "output_sha256": output,
        "drops": [],
        **changes,
    }


def first_scan(pilot, steps, energies, **options):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    scan = {"atoms": [1, 2], "steps": steps, "step": 0.025}
    prepared = helper.node_operation(scan_request(scan=scan, hold=[]), pilot.policy)
    submit(pilot, prepared)
    output, text = finish_scan(prepared, energies, **options)
    return prepared, output, text


def finish_scan(prepared, energies, **options):
    """The scan's copied-back output and wrapper log in its submission folder."""
    submission = Path(prepared["directory"]) / "submission"
    stem = prepared["input_name"][:-4]
    text = gaussian_text.relaxed_scan(prepared["scan"]["atoms"], 0.025, energies, **options)
    (submission / (stem + ".out")).write_text(text)
    (submission / (stem + ".log")).write_text(log())
    return helper.digest(text.encode()), text


def written(prepared):
    return helper.parse_xyz((Path(prepared["directory"]) / prepared["geometry"]).read_bytes())


def same_atoms(a, b):
    return [s for s, _ in a] == [s for s, _ in b] and all(
        math.dist(p, q) < 1e-8 for (_, p), (_, q) in zip(a, b, strict=True)
    )


@linux
def test_a_scan_that_climbs_to_its_end_is_continued_outward(pilot):  # noqa: F811
    scan, output, text = first_scan(pilot, 3, RISING)
    with pytest.raises(ValueError, match="Not reversed: the scan climbs to its last"):
        helper.node_operation(next_request(scan, output, "reverse"), pilot.policy)
    with pytest.raises(ValueError, match="output changed"):
        helper.node_operation(next_request(scan, "0" * 64, "continue"), pilot.policy)
    with pytest.raises(ValueError, match="Give the direction"):
        helper.node_operation(next_request(scan, output, "sideways"), pilot.policy)
    with pytest.raises(ValueError, match="1 to 10 steps"):
        helper.node_operation(next_request(scan, output, "continue", steps=11), pilot.policy)
    following = helper.node_operation(next_request(scan, output, "continue"), pilot.policy)
    assert following["kind"] == "scan" and following["direction"] == "continue"
    assert following["scan"] == {"atoms": [1, 2], "steps": 3, "step": 0.025}
    assert following["hold"] == [] and following["constraints"] == ["B 1 2 S 3 0.025"]
    assert following["geometry"] == "guess-cont.xyz" and following["input_name"] == "guess-cont.inp"
    assert following["from_point"] == {"point": 4, "energy": -76.37}
    assert following["shape"]["shape"] == "climbs_to_end" and following["scan_job_id"] == "4321"
    last = helper.scan_points(text, SCAN_RECORD)[-1][2]
    assert same_atoms(written(following), last)
    assert following["coordinate"]["start"] == pytest.approx(
        math.dist(last[0][1], last[1][1]), abs=1e-3
    )
    # the same call answers the same scan; other arguments are refused
    again = helper.node_operation(next_request(scan, output, "continue"), pilot.policy)
    assert again == following
    with pytest.raises(ValueError, match="different arguments"):
        helper.node_operation(next_request(scan, output, "continue", steps=2), pilot.policy)
    # the request's second scan: a third is refused
    submit(pilot, following)
    with pytest.raises(ValueError, match="started its 2 relaxed scans"):
        helper.node_operation(
            next_request(scan, output, "continue", attempt="6" * 32), pilot.policy
        )


@linux
def test_a_scan_that_falls_after_a_drop_is_reversed_from_the_first_point_after_it(pilot):  # noqa: F811
    scan, output, text = first_scan(pilot, 4, AFTER_DROP, jumps=(4,))
    with pytest.raises(ValueError, match="No TS child: the scan falls after its last drop"):
        helper.node_operation(top_request(scan, output), pilot.policy)
    with pytest.raises(ValueError, match="Not continued: the scan falls after its last drop"):
        helper.node_operation(next_request(scan, output, "continue"), pilot.policy)
    reversal = helper.node_operation(next_request(scan, output, "reverse", steps=4), pilot.policy)
    assert reversal["scan"] == {"atoms": [1, 2], "steps": 4, "step": -0.025}
    assert reversal["constraints"] == ["B 1 2 S 4 -0.025"]
    assert reversal["geometry"] == "guess-rev.xyz"
    assert reversal["shape"]["parts"] == [[1, 2, 3], [4, 5]]
    assert reversal["from_point"] == {"point": 4, "energy": -76.42}
    assert same_atoms(written(reversal), helper.scan_points(text, SCAN_RECORD)[3][2])
    # a reversal that drops again gives no TS child (A202)
    submit(pilot, reversal)
    finished, _ = finish_scan(reversal, [-76.42, -76.41, -76.40, -76.43, -76.42], jumps=(4,))
    with pytest.raises(ValueError, match="the reversal drops again, into point 4"):
        helper.node_operation(top_request(reversal, finished, attempt="9" * 32), pilot.policy)
    # one that climbs to a top gives it
    finished, _ = finish_scan(reversal, [-76.42, -76.41, -76.40, -76.41, -76.42])
    child = helper.node_operation(top_request(reversal, finished, attempt="9" * 32), pilot.policy)
    assert child["top"] == {"point": 3, "energy": -76.40}


@linux
def test_a_scan_with_a_top_is_not_continued(pilot):  # noqa: F811
    scan, output, _ = first_scan(pilot, 4, CLIMB)
    for direction in ("continue", "reverse"):
        with pytest.raises(ValueError, match="has a top at point 3"):
            helper.node_operation(next_request(scan, output, direction), pilot.policy)
    with pytest.raises(ValueError, match="Choose a relaxed scan"):
        helper.node_operation(next_request(scan, output, "continue", charge=1), pilot.policy)


def _end(prepared, text, end=WALL):
    submission = Path(prepared["directory"]) / "submission"
    (submission / "guess.log").write_text(log(end=end))
    if text is not None:
        (submission / "guess.out").write_text(text)


@linux
def test_a_scan_stopped_at_its_wall_time_is_retried_with_the_steps_it_has_left(pilot):  # noqa: F811
    scan, _, _ = first_scan(pilot, 4, CLIMB)
    stopped = gaussian_text.relaxed_scan([1, 2], 0.025, CLIMB, converged=3)
    _end(scan, stopped)
    assert failure(pilot, scan)["class"] == "wall_time" and failure(pilot, scan)["retry"]
    again = retry(pilot, scan)
    assert again["kind"] == "scan" and again["retry_class"] == "wall_time"
    assert again["scan"] == {"atoms": [1, 2], "steps": 2, "step": 0.025}
    assert again["constraints"] == ["B 1 2 S 2 0.025"] and again["hold"] == []
    assert again["retry_from"] == "the scan's last converged point 3, with the 2 steps it has left"
    assert again["geometry"] == "guess.xyz"
    assert same_atoms(written(again), helper.scan_points(stopped, SCAN_RECORD)[2][2])
    steps = helper.linked_steps(again["input"])
    assert len(steps) == 4 and "Freq" not in again["input"]


@linux
def test_a_scan_with_no_converged_point_is_retried_from_its_own_xyz(pilot):  # noqa: F811
    scan, _, _ = first_scan(pilot, 4, CLIMB)
    # stopped in the middle of a printed table, before the first point converged
    stopped = gaussian_text.relaxed_scan([1, 2], 0.025, CLIMB, converged=0)
    _end(scan, stopped.rsplit("Coordinates (Angstroms)", 1)[0])
    again = retry(pilot, scan)
    assert again["scan"] == scan["scan"] and again["constraints"] == scan["constraints"]
    assert again["retry_from"] == "the scan's starting geometry, with all its steps"
    assert again["xyz_sha256"] == scan["xyz_sha256"]


# ---------- the keeper ----------

NEXT_REQUEST = {
    "request": "3" * 32,
    "attempt": "4" * 32,
    "scan_attempt": "7" * 32,
    "direction": "reverse",
    "steps": 3,
    "charge": 0,
    "multiplicity": 1,
    "output_sha256": "8" * 64,
    "drops": [],
}


def _shape(energies, jumps):
    text = gaussian_text.relaxed_scan([1, 2], 0.025, energies, jumps=jumps)
    points = helper.scan_points(text, SCAN_RECORD)
    shape = helper.scan_shape([p[1] for p in points], helper.scan_steps(points), {})
    shape["points"] = [{"point": p[0], "energy": p[1]} for p in points]
    return shape


def _next_preview(**change):
    lines = ["B 1 2 S 3 -0.025"]
    text = helper.scan_input(linked_minimum_input("guess-rev", ["O 0 0 0", "H 0 0 1", "H 0 1 0"]),
                             lines)  # fmt: skip
    shape = _shape(AFTER_DROP, (4,))
    result = {
        "kind": "scan",
        **{k: v for k, v in NEXT_REQUEST.items() if k != "steps"},
        "geometry": "guess-rev.xyz",
        "freeze_distance": None,
        "scan": {"atoms": [1, 2], "steps": 3, "step": -0.025},
        "hold": [],
        "coordinate": {"type": "bond", "start": 1.0, "end": 0.925},
        "constraints": lines,
        "scan_job_id": "4321",
        "from_point": shape["points"][3],
        "shape": shape,
        "job_file": "min-project.jd",
        "job_sha256": "1" * 64,
        "generator_sha256": "5" * 64,
        "builder": "submit_all_DFT.sh",
        "input_name": "guess-rev.inp",
        "xyz_sha256": "6" * 64,
        "state": "prepared",
        "directory": ROOT + "/node-" + NEXT_REQUEST["attempt"],
        "input": text,
        "limits": {"parent": 2, "child": 2},
    }
    for key, value in change.items():
        result[key] = value(result[key]) if callable(value) else value
    return {**result, "revision": hashlib.sha256(result["input"].encode()).hexdigest()}


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"direction": "continue"},
        {"from_point": lambda p: {**p, "point": 5}},
        {"from_point": lambda p: {**p, "energy": -76.0}},
        {"shape": lambda s: {**s, "shape": "climbs_to_end"}},
        {"shape": lambda s: {**s, "parts": [[1, 2, 3, 4, 5]]}},
        {"shape": lambda s: {**s, "points": s["points"][:4]}},
        {"scan": lambda s: {**s, "steps": 4}},
        {"scan": lambda s: {**s, "step": 0.025}},
        {"constraints": ["B 1 2 S 3 0.025"]},
        {"geometry": "guess-cont.xyz", "input_name": "guess-cont.inp"},
        {"scan_job_id": "x"},
        {"drops": [{"point": 4, "reason": "a jump"}]},
        {"input": lambda t: t + "--Link1--\n%chk=guess-rev\n# Freq\n\nx\n\n0 1\n\n"},
        {"job_file": "ts-project.jd"},
        {"extra": 1},
    ],
)
def test_keeper_checks_a_continued_or_reversed_scan(change):
    connection = responding(_next_preview(**change))
    reply = asyncio.run(saga_access.prepare_node(connection, ROOT, POLICY, NEXT_REQUEST))
    assert reply["ok"] is (not change), reply
    assert json.loads(connection.run.await_args.kwargs["input"]) == {
        "operation": "prepare_node_scan_next",
        **NEXT_REQUEST,
    }


def test_keeper_checks_a_continuation_from_the_last_point():
    rising = _shape(RISING, ())
    change = {"direction": "continue", "geometry": "guess-cont.xyz",
              "input_name": "guess-cont.inp", "shape": rising, "from_point": rising["points"][3],
              "scan": {"atoms": [1, 2], "steps": 3, "step": 0.025},
              "coordinate": {"type": "bond", "start": 1.0, "end": 1.075},
              "constraints": ["B 1 2 S 3 0.025"]}  # fmt: skip
    request = {**NEXT_REQUEST, "direction": "continue"}
    preview = _next_preview(**change)
    preview["input"] = (
        preview["input"].replace("S 3 -0.025", "S 3 0.025").replace("guess-rev", "guess-cont")
    )
    preview["revision"] = hashlib.sha256(preview["input"].encode()).hexdigest()
    reply = asyncio.run(saga_access.prepare_node(responding(preview), ROOT, POLICY, request))
    assert reply["ok"], reply
    preview["from_point"] = rising["points"][2]
    reply = asyncio.run(saga_access.prepare_node(responding(preview), ROOT, POLICY, request))
    assert not reply["ok"] and "point its direction gives" in reply["error"]


RETRY = {"retry_of": "9" * 32, "retry_class": "wall_time", "retry_evidence": "time limit",
         "retry_job_id": "4321", "retry_from": "the scan's last converged point 3"}  # fmt: skip


@pytest.mark.parametrize(
    ("change", "ok"),
    [({}, True), ({"retry_class": "cancelled"}, False), ({"scan": {"atoms": [1, 2]}}, False)],
)
def test_keeper_checks_a_scan_retry(change, ok):
    preview = {**_next_preview(), **RETRY, **change}
    preview["revision"] = hashlib.sha256(preview["input"].encode()).hexdigest()
    request = {"request": "3" * 32, "attempt": "4" * 32, "retry_of": "9" * 32}
    reply = asyncio.run(saga_access.prepare_node(responding(preview), ROOT, POLICY, request))
    assert reply["ok"] is ok, reply


def test_the_last_point_skips_a_table_cut_off_by_a_stop():
    from tests.test_saga_retry import LAST, RECORD, parent_output

    text = parent_output(opt_after=(), steps=4)
    cut = text + " Input orientation:\n ---------\n Center  Atomic\n"
    assert helper.last_point(cut, RECORD) == helper.last_point(text, RECORD)
    assert [round(x, 6) for x in helper.last_point(text, RECORD)[0][1]] == list(LAST[0][2:])
