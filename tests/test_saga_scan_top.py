"""D277b: the top of a Saga scan, its sudden drops and the TS child from it (T-SSH-49)."""

import asyncio
import hashlib
import json
import math
import re
from pathlib import Path

import pytest

from chembook3d import standing_rules
from chembook3d.remote import saga_access, saga_verify
from chembook3d.remote import saga_prepare as helper
from tests import gaussian_text, preopt_fixture
from tests.test_saga_node_helper import _calls, linux, pilot, submit  # noqa: F401
from tests.test_saga_node_transport import POLICY, ROOT, responding
from tests.test_saga_scan import scan_request

FIXTURE = Path(__file__).parent / "fixtures/gaussian/dvb_scan_relaxed.log"
ONE_STEP = {"input": "%chk=a\n# Opt=ModRedundant\n\nt\n\n0 1\n\n"}
SCAN_RECORD = {"input": "\n--Link1--\n".join(["# SP\n\nt\n\n0 1\n"] * 3 + ["# Opt\n\nt\n\n0 1\n"])}
CLIMB = [-76.40, -76.39, -76.38, -76.385, -76.39]  # a top at point 3


def shape_of(energies, jumps=(), named=None):
    """The shape of a synthetic water scan of the O-H bond, 0.05 Å per step."""
    text = gaussian_text.relaxed_scan([1, 2], 0.05, energies, jumps=jumps)
    points = helper.scan_points(text, SCAN_RECORD)
    return helper.scan_shape([p[1] for p in points], helper.scan_steps(points), named or {})


def test_points_of_a_real_relaxed_scan():
    points = helper.scan_points(FIXTURE.read_text(), ONE_STEP)
    assert [p[0] for p in points] == list(range(1, 14))
    assert points[0][1] == pytest.approx(-382.308266559)
    assert len(points[0][2]) == 20 and points[0][2][0][0] == "C"
    steps = helper.scan_steps(points)
    assert len(steps) == 12 and all(s["rmsd"] > 0 for s in steps)
    # The summary Gaussian prints rounds each energy to 5 decimals, after adding -382.
    summary = [-0.30827, -0.30695, -0.30265, -0.29955, -0.30260]
    assert [round(p[1] + 382, 5) for p in points[:5]] == summary


def test_points_of_a_scan_that_stopped_and_their_orientation():
    text = gaussian_text.relaxed_scan([1, 2], 0.05, CLIMB, converged=3)
    points = helper.scan_points(text, SCAN_RECORD)
    assert [p[0] for p in points] == [1, 2, 3]
    assert [p[1] for p in points] == CLIMB[:3]
    distance = math.dist(points[2][2][0][1], points[2][2][1][1])
    start = math.dist(gaussian_text.WATER[0][2:], gaussian_text.WATER[1][2:])
    assert distance == pytest.approx(start + 0.1, abs=1e-6)
    standard = text.replace("Input orientation:", "Standard orientation:")
    assert helper.scan_points(standard, SCAN_RECORD) == points
    # A point that starts converged (often point 1) ends on negligible forces instead.
    negligible = text.replace(
        " Optimization completed.", " Optimization completed on the basis of negligible forces."
    )
    assert helper.scan_points(negligible, SCAN_RECORD) == points
    cut = helper.converged_part(negligible.encode())
    assert cut.endswith(b"negligible forces.\n") and cut.count(b"forces.\n") == 3
    assert standing_rules.converged_part(negligible.encode()) == cut
    with pytest.raises(ValueError, match="no scan step"):
        helper.scan_points(text.split(" Entering Link 1")[0], SCAN_RECORD)
    swapped = text.replace("on scan point     2", "on scan point     9")
    assert swapped != text
    with pytest.raises(ValueError, match="not in order from point 1"):
        helper.scan_points(swapped, SCAN_RECORD)


def test_aligned_rmsd_ignores_rotation_and_translation():
    first = [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.5, 0.0], [0.3, 0.2, 1.1]]
    turn = math.radians(37)
    second = [
        [math.cos(turn) * x - math.sin(turn) * y + 2, math.sin(turn) * x + math.cos(turn) * y, z]
        for x, y, z in first
    ]
    assert helper.aligned_rmsd(first, second) == pytest.approx(0.0, abs=1e-6)
    moved = [p[:] for p in first]
    moved[3][2] += 0.4
    assert 0.1 < helper.aligned_rmsd(first, moved) < 0.2


@pytest.mark.parametrize(
    ("energies", "jumps", "named", "top", "shape", "parts"),
    [
        (CLIMB, (), {}, 3, "top", [[1, 2, 3, 4, 5]]),
        ([-76.40, -76.39, -76.38, -76.37], (), {}, None, "climbs_to_end", [[1, 2, 3, 4]]),
        ([-76.38, -76.39, -76.40], (), {}, None, "falls_from_start", [[1, 2, 3]]),
        # climb, a sudden drop into point 4, a climb to a top at 6, then down
        ([-76.40, -76.39, -76.38, -76.41, -76.40, -76.395, -76.40], (4,), {}, 6, "top",
         [[1, 2, 3], [4, 5, 6, 7]]),
        # the same climb before the drop, then on up to the end: continue outward
        ([-76.40, -76.39, -76.38, -76.41, -76.40, -76.39], (4,), {}, None, "climbs_to_end",
         [[1, 2, 3], [4, 5, 6]]),
        # after the drop it falls: reverse from point 4
        ([-76.40, -76.39, -76.38, -76.41, -76.42, -76.43], (4,), {}, None, "falls_after_drop",
         [[1, 2, 3], [4, 5, 6]]),
        # the agent names a smooth step as a drop: the top at 3 is then at the end of its part
        (CLIMB, (), {4: "the ring closes"}, None, "falls_after_drop", [[1, 2, 3], [4, 5]]),
    ],
)  # fmt: skip
def test_drops_split_the_scan_and_the_top_lies_inside_one_part(
    energies, jumps, named, top, shape, parts
):
    found = shape_of(energies, jumps, named)
    assert (found["top"], found["shape"], found["parts"]) == (top, shape, parts)
    for step in found["steps"]:
        assert step["drop"] == (step["to"] in jumps or step["to"] in named)
    if jumps:
        [drop] = [s for s in found["steps"] if s["drop"]]
        assert drop["rmsd"] >= helper.DROP_FACTOR * drop["median_others"]
        assert drop["named"] is None and drop["energy_change"] < 0


def test_a_jump_where_the_energy_rises_is_no_drop_and_a_named_one_must_fall():
    rising = shape_of([-76.40, -76.39, -76.38, -76.37, -76.38], jumps=(3,))
    assert not any(s["drop"] for s in rising["steps"]) and rising["top"] == 4
    with pytest.raises(ValueError, match="energy does not fall in the step to point 2"):
        shape_of(CLIMB, named={2: "looks odd"})
    with pytest.raises(ValueError, match="point after it"):
        shape_of(CLIMB, named={9: "beyond the scan"})


def finish_scan(prepared, energies=CLIMB, **options):
    """The scan's copied-back output and wrapper log in its submission folder."""
    submission = Path(prepared["directory"]) / "submission"
    text = gaussian_text.relaxed_scan(prepared["scan"]["atoms"], 0.025, energies, **options)
    (submission / "guess.out").write_text(text)
    (submission / "guess.log").write_text(
        "Starting job 4321 on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
        "Job exited normally.\nJob 4321 completed at noon\n"
    )
    return helper.digest(text.encode()), text


def top_request(scan, output, attempt="8" * 32, **changes):
    return {
        "operation": "prepare_node_scan_top",
        "request": scan["request"],
        "attempt": attempt,
        "scan_attempt": scan["attempt"],
        "charge": 0,
        "multiplicity": 1,
        "output_sha256": output,
        "drops": [],
        **changes,
    }


@linux
def test_ts_child_starts_all_five_steps_from_the_top(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    scan = helper.node_operation(scan_request(scan={"atoms": [1, 2], "steps": 4, "step": 0.025},
                                              hold=[]), pilot.policy)  # fmt: skip
    with pytest.raises(ValueError, match="submitted scan"):
        helper.node_operation(top_request(scan, "0" * 64), pilot.policy)
    submit(pilot, scan)
    output, text = finish_scan(scan)
    with pytest.raises(ValueError, match="output changed"):
        helper.node_operation(top_request(scan, "0" * 64), pilot.policy)
    child = helper.node_operation(top_request(scan, output), pilot.policy)
    assert child["kind"] == "child" and child["scan_attempt"] == scan["attempt"]
    assert child["geometry"] == "guess-top.xyz" and child["input_name"] == "guess-top.inp"
    assert child["freeze"] == [[1, 2]] and child["coordinate_atoms"] == [1, 2]
    assert child["top"] == {"point": 3, "energy": -76.38} and child["scan_job_id"] == "4321"
    assert child["job_file"] == "ts-project.jd" and child["shape"]["shape"] == "top"
    steps = helper.linked_steps(child["input"])
    assert len(steps) == 5 and "TS" in steps[3] and "ModRedundant" not in child["input"]
    top = helper.scan_points(text, SCAN_RECORD)[2][2]
    written = helper.parse_xyz((Path(child["directory"]) / "guess-top.xyz").read_bytes())
    assert [a[0] for a in written] == [a[0] for a in top]
    assert all(math.dist(a[1], b[1]) < 1e-8 for a, b in zip(written, top, strict=True))
    assert helper.node_operation(top_request(scan, output), pilot.policy) == child
    assert _calls(pilot.home / "generator-calls") == ["guess.xyz", "guess-top.xyz"]
    with pytest.raises(ValueError, match="different arguments"):
        helper.node_operation(
            top_request(scan, output, drops=[{"point": 4, "reason": "a jump"}]), pilot.policy
        )
    # Submitted without a checkpoint: the first step starts from the top's coordinates.
    receipt = submit(pilot, child)
    staged = Path(receipt["directory"])
    assert [p.name for p in staged.iterdir()] == ["guess-top.inp"]
    # One of the request's two TS children (D277c).
    second = helper.node_operation(top_request(scan, output, attempt="9" * 32), pilot.policy)
    submit(pilot, second)
    with pytest.raises(ValueError, match="started its 2 TS children"):
        helper.node_operation(top_request(scan, output, attempt="a" * 32), pilot.policy)


@linux
def test_no_child_without_a_top(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    scan = helper.node_operation(scan_request(scan={"atoms": [1, 2], "steps": 3, "step": 0.025},
                                              hold=[]), pilot.policy)  # fmt: skip
    submit(pilot, scan)
    output, _ = finish_scan(scan, [-76.40, -76.39, -76.38, -76.37])
    with pytest.raises(ValueError, match="climbs to its last converged point.*points 1-4"):
        helper.node_operation(top_request(scan, output), pilot.policy)
    with pytest.raises(ValueError, match="Choose a relaxed scan"):
        helper.node_operation(top_request(scan, output, charge=1), pilot.policy)
    with pytest.raises(ValueError, match="named drops"):
        helper.node_operation(
            top_request(scan, output, drops=[{"point": 1, "reason": "x"}]), pilot.policy
        )
    assert not (pilot.control / ("node-" + "8" * 32 + ".done")).exists()


def _top_preview(**change):
    text = gaussian_text.relaxed_scan([1, 2], 0.025, CLIMB)
    points = helper.scan_points(text, SCAN_RECORD)
    shape = helper.scan_shape([p[1] for p in points], helper.scan_steps(points), {})
    shape["points"] = [{"point": p[0], "energy": p[1]} for p in points]
    inp = "--Link1--\n".join(
        f"%chk=guess-top\n#p B3LYP/Gen\n# {job}\n\nt\n\n0 1\n" + ("O 0 0 0\n" if n == 0 else "")
        for n, job in enumerate(["SP", "SP Geom=Check", "Stable", "Opt=(TS,CalcFC)", "Freq"])
    )
    result = {
        "kind": "child",
        **TOP_REQUEST,
        "geometry": "guess-top.xyz",
        "freeze": [[1, 2]],
        "coordinate_atoms": [1, 2],
        "scan_job_id": "4321",
        "top": {"point": 3, "energy": -76.38},
        "shape": shape,
        "job_file": "ts-project.jd",
        "job_sha256": "2" * 64,
        "generator_sha256": "5" * 64,
        "builder": "submit_all_DFT.sh",
        "input_name": "guess-top.inp",
        "xyz_sha256": "6" * 64,
        "state": "prepared",
        "directory": ROOT + "/node-" + TOP_REQUEST["attempt"],
        "input": inp,
        "limits": {"parent": 2, "child": 2},
    }
    if "input" in change:
        change["input"] = change["input"](inp)
    if "shape" in change:
        change["shape"] = change["shape"](json.loads(json.dumps(shape)))
    result.update(change)
    return {**result, "revision": hashlib.sha256(result["input"].encode()).hexdigest()}


TOP_REQUEST = {
    "request": "3" * 32,
    "attempt": "4" * 32,
    "scan_attempt": "7" * 32,
    "charge": 0,
    "multiplicity": 1,
    "output_sha256": "8" * 64,
    "drops": [],
}


def _named_drop(shape):
    shape["steps"][-1].update(drop=True, named="said so")
    return shape


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"top": {"point": 2, "energy": -76.39}},
        {"top": {"point": 3, "energy": -76.0}},
        {"shape": lambda s: {**s, "top": 4}},
        {"shape": lambda s: {**s, "parts": [[1, 2], [3, 4, 5]]}},
        {"shape": _named_drop},
        {"shape": lambda s: {**s, "points": s["points"][:4]}},
        {"freeze": None},
        {"coordinate_atoms": [2, 1, 3]},
        {"geometry": "guess.xyz", "input_name": "guess.inp"},
        {"job_file": "min-project.jd"},
        {"input": lambda t: t + "B 1 2 F\n\n"},
        {"input": lambda t: t.replace("Opt=(TS,CalcFC)", "Opt=(CalcFC)")},
        {"input": lambda t: t.replace("# SP\n", "# SP Opt=(TS)\n", 1)},
        {"input": lambda t: t.replace("# SP\n", "# SP Geom=Check\n", 1)},
        {"input": lambda t: t.rsplit("--Link1--\n", 1)[0]},
        {"extra": 1},
    ],
)
def test_keeper_checks_the_ts_child_from_a_scan(change):
    connection = responding(_top_preview(**change))
    reply = asyncio.run(saga_access.prepare_node(connection, ROOT, POLICY, TOP_REQUEST))
    assert reply["ok"] is (not change), reply
    assert json.loads(connection.run.await_args.kwargs["input"]) == {
        "operation": "prepare_node_scan_top",
        **TOP_REQUEST,
    }


# preopt_fixture.WATER lies in the xy plane with the oxygen at the origin; these imaginary
# displacements close the H-O-H angle (a scissor) or move every atom the same way.
SCISSOR = [(0.0, 0.0, 0.0), (-0.18, 0.23, 0.0), (0.18, 0.23, 0.0)]
SHIFT = [(0.0, 0.0, 0.3), (0.0, 0.0, 0.3), (0.0, 0.0, 0.3)]
CHILD_INPUT = "%chk=a\n# Opt\n\nt\n\n0 1\n\n--Link1--\n%chk=a\n# Freq\n\nt\n\n0 1\n\n"
ANGLE_CHILD = {"kind": "child", "input": CHILD_INPUT, "freeze": None,
               "coordinate_atoms": [2, 1, 3], "scan_attempt": "7" * 32}  # fmt: skip


def test_a_child_from_an_angle_scan_needs_a_mode_that_changes_the_angle():
    verdict = saga_verify.verify(
        ANGLE_CHILD, preopt_fixture.ts_child_text([1, 2], rows=SCISSOR).encode()
    )
    assert verdict["verified"], verdict["reason"]
    assert verdict["coordinate"]["type"] == "angle" and verdict["coordinate"]["resolved"]
    assert "no bond named, so only this rule applies" in verdict["reason"]
    assert verdict["bonds"] == []
    shifted = saga_verify.verify(
        ANGLE_CHILD, preopt_fixture.ts_child_text([1, 2], rows=SHIFT).encode()
    )
    assert not shifted["verified"]
    assert re.search(r"does not change the angle of atoms 2, 1 and 3", shifted["reason"])
    # Named bonds are checked as for other children: these two do not change together.
    named = [{"atoms": [1, 2], "change": "breaks"}, {"atoms": [1, 3], "change": "forms"}]
    both = saga_verify.verify(
        ANGLE_CHILD, preopt_fixture.ts_child_text([1, 2], rows=SCISSOR).encode(), named
    )
    assert not both["verified"]
