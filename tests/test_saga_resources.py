"""D278 (T-SSH-51): the operator's node job settings on Saga, set with `set-resources`, pinned by
each preparation, signed with its submission and charged to the standing budget."""

import json
import time

import pytest

from chembook3d.remote import saga_prepare as helper
from tests.test_saga_budget import slurm, stamp  # noqa: F401
from tests.test_saga_node_helper import _calls, linux, pilot, prepare, submit  # noqa: F401
from tests.test_saga_retry import _ended, parent_output, retry
from tests.test_saga_scan import scan_request

DEFAULT = {"nodes": 1, "cores": 40, "hours": 24}


def values(found):
    return {k: found[k] for k in helper.RESOURCES}


def calls(pilot):  # noqa: F811
    return _calls(pilot.home / "wrapper-calls")


@linux
@pytest.mark.parametrize(
    "args",
    [
        ("0", "40", "24"),
        ("5", "40", "24"),
        ("1", "0", "24"),
        ("1", "65", "24"),
        ("1", "40", "0"),
        ("1", "40", "169"),
        ("1", "40"),
        ("1", "40", "24", "2"),
        ("1", "40.5", "24"),
        ("one", "40", "24"),
        ("scan", "1", "40"),
        ("scan", "1", "40", "200"),
        ("ts", "1", "40", "24"),
        ("parent", "defaults"),
    ],
)
def test_set_resources_refuses_values_outside_its_bounds(pilot, args):  # noqa: F811
    with pytest.raises(ValueError):
        helper.set_resources(*args)
    assert not (pilot.control / helper.RESOURCES_FILE).exists()


@linux
def test_one_set_for_every_job_and_a_kinds_own(pilot):  # noqa: F811
    shown = helper.set_resources()  # nothing set: every kind 1/40/24
    assert shown["in_force"] == {kind: DEFAULT for kind in helper.NODE_KINDS}
    assert not (pilot.control / helper.RESOURCES_FILE).exists()
    assert "parent: 1 node(s), 40 cores per node, 24 h, 960 core-hours" in helper.resources_text(
        shown
    )
    found = helper.set_resources("1", "20", "12")
    assert found["default"] == {"nodes": 1, "cores": 20, "hours": 12}
    found = helper.set_resources("scan", "2", "32", "48")
    assert found["in_force"]["scan"] == {"nodes": 2, "cores": 32, "hours": 48}
    assert found["in_force"]["parent"] == {"nodes": 1, "cores": 20, "hours": 12}
    path = pilot.control / helper.RESOURCES_FILE
    assert path.stat().st_mode & 0o777 == 0o600
    assert "scan: 2 node(s), 32 cores per node, 48 h, 3072 core-hours (its own)" in (
        helper.resources_text(helper.set_resources())
    )
    found = helper.set_resources("scan", "default")
    assert found["kinds"] == {} and found["in_force"]["scan"] == found["default"]
    # A file someone edited by hand past the bounds is refused, not used.
    path.write_text(json.dumps({"default": {"nodes": 9, "cores": 40, "hours": 24}, "kinds": {}}))
    with pytest.raises(ValueError, match="run set-resources again"):
        helper.set_resources()


@linux
def test_preparations_pin_the_values_in_force_and_submit_with_them(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    before = prepare(pilot)  # prepared with the defaults
    assert values(before) == DEFAULT
    helper.set_resources("1", "20", "48")
    after = prepare(pilot, attempt="4" * 32)
    assert values(after) == {"nodes": 1, "cores": 20, "hours": 48}
    assert values(prepare(pilot)) == DEFAULT  # a lost reply: still its own values
    stored = helper.prepared_node(pilot.control, after["attempt"])
    assert values(stored) == values(after)
    # A submission must carry the values its preparation pinned.
    with pytest.raises(ValueError, match="prepared node attempt and resources"):
        submit(pilot, after)  # signed with 1/40/24
    with pytest.raises(ValueError, match="prepared node attempt and resources"):
        submit(pilot, before, cores=20, hours=48)
    assert not calls(pilot)
    receipt = submit(pilot, after, cores=20, hours=48)
    assert receipt["state"] == "submitted" and values(receipt) == values(after)
    assert submit(pilot, before)["state"] == "submitted"
    assert calls(pilot) == ["guess.inp -n 1 -c 20 -t 48", "guess.inp -n 1 -c 40 -t 24"]
    status = {"operation": "node_status", "attempt": after["attempt"],
              "revision": after["revision"]}  # fmt: skip
    assert values(helper.node_operation(status, pilot.policy)) == values(after)


@linux
def test_a_kinds_own_values_and_an_enrollment_from_before(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    # An enrollment written before D278 pinned 1/40/24 and stays valid.
    marker = pilot.control / helper.NODE_MARKER
    enabled = json.loads(marker.read_bytes())
    helper.atomic_write(marker, json.dumps({**enabled, **DEFAULT}).encode())
    helper.set_resources("scan", "1", "40", "48")
    scan = helper.node_operation(scan_request(), pilot.policy)
    parent = prepare(pilot, attempt="4" * 32)
    assert values(scan) == {"nodes": 1, "cores": 40, "hours": 48} and values(parent) == DEFAULT
    assert submit(pilot, scan, hours=48)["state"] == "submitted"
    assert calls(pilot) == ["guess.inp -n 1 -c 40 -t 48"]
    helper.atomic_write(marker, json.dumps({**enabled, "cores": 20}).encode())
    with pytest.raises(ValueError, match="different pilot or is invalid"):
        prepare(pilot, attempt="5" * 32)


@linux
def test_a_retry_takes_the_values_in_force_when_it_is_prepared(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    submit(pilot, parent)
    wall = "slurmstepd: *** JOB 4321 ON c1-2 CANCELLED AT noon DUE TO TIME LIMIT ***"
    _ended(pilot, parent, parent_output(), end=wall)
    helper.set_resources("parent", "1", "40", "72")  # longer, after the wall-time stop
    again = retry(pilot, parent)
    assert again["retry_class"] == "wall_time" and values(again) == {**DEFAULT, "hours": 72}
    assert values(helper.prepared_node(pilot.control, parent["attempt"])) == DEFAULT
    assert submit(pilot, again, hours=72)["state"] == "submitted"
    assert calls(pilot)[-1] == "guess.inp -n 1 -c 40 -t 72"


@linux
def test_the_budget_charges_each_job_its_own_values(pilot, slurm):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    helper.set_resources("1", "20", "24")  # 480 core-hours
    helper.set_resources("scan", "1", "40", "48")  # 1920 core-hours, the largest
    with pytest.raises(ValueError, match="at least 1920 core-hours"):
        helper.set_budget(4, 1919)
    helper.set_budget(4, 2600)
    found = helper.node_operation({"operation": "node_budget"}, pilot.policy)
    assert found["budget"]["allocation"] == 1920
    assert found["resources"]["parent"] == {"nodes": 1, "cores": 20, "hours": 24}
    assert found["resources"]["scan"] == {"nodes": 1, "cores": 40, "hours": 48}
    parent = prepare(pilot)
    submit(pilot, parent, cores=20)
    scan = helper.node_operation(scan_request(attempt="4" * 32), pilot.policy)
    submit(pilot, scan, hours=48)
    budget = helper.node_operation({"operation": "node_budget"}, pilot.policy)["budget"]
    assert budget["spent"] == 480 + 1920 and budget["left"] == 200
    charges = json.loads((pilot.control / helper.BUDGET_FILE).read_bytes())["ledger"][1:]
    assert [values(line) for line in charges] == [
        {"nodes": 1, "cores": 20, "hours": 24},
        {"nodes": 1, "cores": 40, "hours": 48},
    ]
    # Another 20-core job no longer fits: 2400 held, and it would hold 480 more of 2600.
    third = prepare(pilot, attempt="5" * 32)
    with pytest.raises(ValueError, match=r"this job holds 480 \(1 x 20 cores x 24 h\)"):
        submit(pilot, third, cores=20)
    # Ended jobs count their nodes x cores times their elapsed hours, rounded up.
    since = helper.parse_local(helper.read_budget(pilot.control)["renewed"])
    now = time.time()

    def line(attempt, **resources):
        return {"type": "charge", "at": stamp(now), "attempt": attempt, **resources}

    twenty = line(parent["attempt"], nodes=1, cores=20, hours=24)
    slurm["sacct"] = f"COMPLETED|{stamp(since)}|{stamp(since + 7800)}\n"  # 2 h 10 min
    assert helper.line_charge(pilot.control, pilot.root, twenty, since) == (60, False)
    long = line(scan["attempt"], nodes=1, cores=40, hours=48)
    slurm["sacct"] = f"COMPLETED|{stamp(since)}|{stamp(since + 40 * 3600)}\n"
    assert helper.line_charge(pilot.control, pilot.root, long, since) == (1600, False)
    slurm["sacct"] = f"TIMEOUT|{stamp(since)}|{stamp(since + 49 * 3600)}\n"
    long = line(scan["attempt"], nodes=1, cores=40, hours=48)
    assert helper.line_charge(pilot.control, pilot.root, long, since) == (1920, False)
    # A charge from before D278 has 1/40/24 in its line, as it always had.
    slurm["sacct"] = f"RUNNING|{stamp(since)}|Unknown\n"
    assert helper.line_charge(pilot.control, pilot.root, line(parent["attempt"]), since) == (
        960,
        True,
    )
    # Setting a job past the budget says how to raise it.
    found = helper.set_resources("scan", "2", "40", "48")
    assert "below the largest allocation, 3840" in found["note"]
    assert "set-budget 4 3840" in found["note"]  # its jobs at once stay as they were
