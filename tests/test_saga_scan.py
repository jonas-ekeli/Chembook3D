"""D277: a relaxed scan of a Saga node request, on the helper and the keeper (T-SSH-49)."""

import asyncio
import hashlib
import json
import math
from pathlib import Path

import pytest

from chembook3d.remote import saga_access
from chembook3d.remote import saga_prepare as helper
from tests.hpc_pilot_runner import linked_minimum_input
from tests.test_saga_node_helper import _calls, linux, pilot, prepare, submit  # noqa: F401
from tests.test_saga_node_transport import POLICY, ROOT, responding

WATER = [[0.0, 0.0, 0.0], [0.0, 0.757, 0.587], [0.0, -0.757, 0.587]]
OH = math.dist(WATER[0], WATER[1])  # 0.958 Å
HOH = math.degrees(math.acos((0.587**2 - 0.757**2) / (0.757**2 + 0.587**2)))  # 104.4°
# A dihedral of 60°: atoms 1-2-3-4 about the bond between atoms 2 and 3
CHAIN = [[1.0, 0.0, 1.0], [0.0, 0.0, 1.0], [0.0, 0.0, 0.0], [0.5, math.sqrt(3) / 2, 0.0]]


def plan(atoms, steps, step, hold=(), positions=WATER):
    return helper.scan_plan({"atoms": atoms, "steps": steps, "step": step}, list(hold), positions)


def test_bond_angle_and_dihedral_scans_write_their_lines():
    coordinate, lines = plan([1, 2], 10, 0.025, hold=[[2, 1, 3]])
    assert lines == ["B 1 2 S 10 0.025", "A 2 1 3 F"]
    assert coordinate == {"type": "bond", "start": round(OH, 4), "end": round(OH + 0.25, 4)}
    coordinate, lines = plan([2, 1, 3], 5, -5.0)
    assert lines == ["A 2 1 3 S 5 -5.0"] and coordinate["type"] == "angle"
    assert coordinate["start"] == pytest.approx(HOH, abs=1e-3)
    assert coordinate["end"] == pytest.approx(HOH - 25, abs=1e-3)
    coordinate, lines = plan([1, 2, 3, 4], 10, 30, hold=[[1, 2], [3, 4]], positions=CHAIN)
    assert lines == ["D 1 2 3 4 S 10 30.0", "B 1 2 F", "B 3 4 F"]
    assert coordinate["type"] == "dihedral"
    assert abs(coordinate["start"]) == pytest.approx(60.0, abs=1e-6)
    assert plan([1, 2, 3, 4], 6, -30.0, positions=CHAIN)[1] == ["D 1 2 3 4 S 6 -30.0"]


@pytest.mark.parametrize(
    ("atoms", "steps", "step", "hold", "message"),
    [
        ([1, 2], 11, 0.025, [], "1 to 10 steps"),
        ([1, 2], 0, 0.025, [], "1 to 10 steps"),
        ([1, 2], 10, 0.005, [], "steps of 0.01 to 0.1 Å"),
        ([1, 2], 10, -0.2, [], "steps of 0.01 to 0.1 Å"),
        ([1, 2], 10, 0.0255, [], "3 decimals"),
        ([1, 2], 10, -0.02, [], "between 0.8 and 4"),  # ends at 0.758 Å
        ([1, 2], 1, 0.1, [[1, 2]], "Name each coordinate once"),
        ([1, 2], 1, 0.1, [[2, 1]], "Name each coordinate once"),
        ([1, 2], 1, 0.1, [[1, 3], [2, 3], [2, 1, 3]], "at most 2"),
        ([1, 4], 1, 0.1, [], "distinct atom numbers"),
        ([1, 1], 1, 0.1, [], "distinct atom numbers"),
        ([1], 1, 0.1, [], "distinct atom numbers"),
        ([2, 1, 3], 10, 0.5, [], "steps of 1 to 15°"),
        ([2, 1, 3], 10, 16.0, [], "steps of 1 to 15°"),
        ([2, 1, 3], 10, 8.0, [], "between 30 and 179°"),  # ends at 184.5°
        ([2, 1, 3], 2, 2.25, [], "1 decimals for an angle"),
        ([1, 2], 10, 0.0255, [], "3 decimals for a bond"),
    ],
)
def test_scan_limits_are_refused(atoms, steps, step, hold, message):
    with pytest.raises(ValueError, match=message):
        plan(atoms, steps, step, hold)


def test_dihedral_limits_and_held_coordinates_gaussian_could_not_hold():
    with pytest.raises(ValueError, match="steps of 1 to 30°"):
        plan([1, 2, 3, 4], 10, 31.0, positions=CHAIN)
    line = [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0], [2.0, 1.0, 0.0]]
    with pytest.raises(ValueError, match="held angle must not be linear"):
        plan([3, 4], 1, 0.1, hold=[[1, 2, 3]], positions=line)
    with pytest.raises(ValueError, match="collinear"):
        plan([3, 4], 1, 0.1, hold=[[4, 1, 2, 3]], positions=line)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_scan_input_has_four_steps_and_the_lines_in_the_optimization(newline):
    text = linked_minimum_input("guess", ["O 0 0 0"]).replace("\n", newline)
    scanned = helper.scan_input(text, ["B 1 2 S 10 0.025", "A 2 1 3 F"])
    steps = helper.linked_steps(scanned)
    assert len(steps) == 4 and "Freq" not in scanned
    assert steps[:3] == helper.linked_steps(text)[:3]
    assert scanned.endswith(f"Opt=(Tight,ModRedundant){newline}{newline}Continue{newline}{newline}"
                            f"0 1{newline}{newline}B 1 2 S 10 0.025{newline}A 2 1 3 F"
                            f"{newline}{newline}")  # fmt: skip
    with pytest.raises(ValueError, match="relaxed scan requires an optimization step"):
        helper.scan_input(newline.join(steps[:1]), ["B 1 2 S 1 0.1"])


def scan_request(attempt="2" * 32, request="3" * 32, **changes):
    fields = {
        "operation": "prepare_node_scan",
        "request": request,
        "attempt": attempt,
        "geometry": "guess.xyz",
        "charge": 0,
        "multiplicity": 1,
        "scan": {"atoms": [1, 3], "steps": 10, "step": 0.025},
        "hold": [[2, 1, 3]],
        **changes,
    }
    return {k: v for k, v in fields.items() if v is not None}


@linux
def test_scan_is_generated_checked_and_counted_on_its_own(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    prepared = helper.node_operation(scan_request(), pilot.policy)
    assert prepared["kind"] == "scan" and prepared["freeze_distance"] is None
    assert prepared["constraints"] == ["B 1 3 S 10 0.025", "A 2 1 3 F"]
    assert prepared["coordinate"] == {"type": "bond", "start": 0.9579, "end": 1.2079}
    text = prepared["input"]
    assert len(helper.linked_steps(text)) == 4 and "Opt=(Tight,ModRedundant)" in text
    assert text.endswith("\nB 1 3 S 10 0.025\nA 2 1 3 F\n\n") and "Freq" not in text
    assert prepared["job_file"] == "min-project.jd" and prepared["limits"] == helper.NODE_LIMITS
    # A lost reply returns the same preview; other arguments for the attempt are refused.
    assert helper.node_operation(scan_request(), pilot.policy) == prepared
    assert _calls(pilot.home / "generator-calls") == ["guess.xyz"]
    with pytest.raises(ValueError, match="different arguments"):
        helper.node_operation(scan_request(hold=[]), pilot.policy)
    receipt = submit(pilot, prepared)
    assert receipt["state"] == "submitted"
    second = helper.node_operation(scan_request(attempt="4" * 32, hold=[]), pilot.policy)
    assert submit(pilot, second)["state"] == "submitted"
    # Two scans per request (D277c), beside its parents, which still start.
    with pytest.raises(ValueError, match="started its 2 relaxed scans"):
        helper.node_operation(scan_request(attempt="5" * 32), pilot.policy)
    parent = prepare(pilot, attempt="6" * 32)
    assert submit(pilot, parent)["state"] == "submitted"
    state = json.loads((pilot.control / ("node-request-" + "3" * 32 + ".json")).read_bytes())
    assert sorted(state["started"].values()) == ["parent", "scan", "scan"]
    # A scan gets no retry before D277c's continuation.
    (Path(receipt["directory"]) / "guess.log").write_text(
        "Starting job 4321 on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
        "slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon DUE TO TIME LIMIT ***\n"
    )
    failure = helper.node_failure(pilot.control, pilot.root, helper.prepared_node(
        pilot.control, prepared["attempt"]))  # fmt: skip
    assert failure["retry"] is False


@linux
@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"scan": {"atoms": [1, 3], "steps": 10, "step": -0.025}}, "between 0.8 and 4"),
        ({"scan": {"atoms": [1, 3], "steps": 10}}, "Invalid node request"),
        ({"scan": {"atoms": [1, 3], "steps": True, "step": 0.1}}, "Invalid node request"),
        ({"hold": None}, "Unexpected fields"),
        ({"hold": [[1, 3]]}, "Name each coordinate once"),
        ({"hold": [[1, 9]]}, "distinct atom numbers"),
        ({"charge": 1, "multiplicity": 2}, "the node has charge 1 and multiplicity 2"),
        ({"freeze_distance": [1, 3]}, "Unexpected fields"),
    ],
)
def test_scan_preparation_refuses_wrong_arguments(pilot, change, message):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    with pytest.raises(ValueError, match=message):
        helper.node_operation(scan_request(**change), pilot.policy)
    assert not (pilot.control / ("node-" + "2" * 32 + ".done")).exists()


SCAN = {"atoms": [1, 2], "steps": 10, "step": 0.025}
REQUEST = {
    "request": "3" * 32,
    "attempt": "4" * 32,
    "geometry": "guess.xyz",
    "charge": 0,
    "multiplicity": 1,
    "scan": SCAN,
    "hold": [[2, 1, 3]],
}


def _preview(**change):
    lines = ["B 1 2 S 10 0.025", "A 2 1 3 F"]
    text = linked_minimum_input("guess", ["O 0 0 0", "H 0 0 1", "H 0 1 0"])
    text = helper.scan_input(text, lines)
    result = {
        "kind": "scan",
        **REQUEST,
        "freeze_distance": None,
        "coordinate": {"type": "bond", "start": 1.0, "end": 1.25},
        "constraints": lines,
        "job_file": "min-project.jd",
        "job_sha256": "1" * 64,
        "generator_sha256": "5" * 64,
        "builder": "submit_all_DFT.sh",
        "input_name": "guess.inp",
        "xyz_sha256": "6" * 64,
        "state": "prepared",
        "directory": ROOT + "/node-" + REQUEST["attempt"],
        "input": text,
        "limits": {"parent": 2, "child": 2},
    }
    if "input" in change:
        change["input"] = change["input"](text)
    result.update(change)
    return {**result, "revision": hashlib.sha256(result["input"].encode()).hexdigest()}


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"kind": "parent"},
        {"freeze_distance": [1, 2]},
        {"hold": []},
        {"scan": {**SCAN, "step": 0.05}},
        {"coordinate": {"type": "angle", "start": 1.0, "end": 1.25}},
        {"coordinate": {"type": "bond", "start": 1.0, "end": 1.5}},
        {"coordinate": {"type": "bond", "start": 0.7, "end": 0.95}},  # starts below 0.8 Å
        {"constraints": ["B 1 2 S 10 0.025"]},
        {"input": lambda t: t.replace("A 2 1 3 F", "A 2 1 3 F\nB 2 3 F")},
        {"input": lambda t: t.replace("S 10 0.025", "S 10 0.050")},
        {"input": lambda t: t + "--Link1--\n%chk=guess\n#p B3LYP/ChkBasis\n# Freq\n\nx\n\n0 1\n\n"},
        {"input": lambda t: t.replace("# Stable", "# Opt=ModRedundant Stable")},
        {"input": lambda t: t.replace("\n0 1\n", "\n1 2\n", 1)},
        {"job_file": "ts-project.jd"},
        {"extra": 1},
    ],
)
def test_keeper_checks_the_scan_preview(change):
    connection = responding(_preview(**change))
    reply = asyncio.run(saga_access.prepare_node(connection, ROOT, POLICY, REQUEST))
    assert reply["ok"] is (not change), reply
    assert json.loads(connection.run.await_args.kwargs["input"]) == {
        "operation": "prepare_node_scan",
        **REQUEST,
    }


@pytest.mark.parametrize(
    ("scan", "start", "line"),
    [
        ({"atoms": [2, 1, 3], "steps": 4, "step": -10.0}, 104.5, "A 2 1 3 S 4 -10.0"),
        ({"atoms": [4, 1, 2, 3], "steps": 10, "step": 30.0}, -60.0, "D 4 1 2 3 S 10 30.0"),
    ],
)
def test_keeper_rebuilds_angle_and_dihedral_lines(scan, start, line):
    assert saga_access.scan_lines(scan, [[1, 2]], start) == [line, "B 1 2 F"]
