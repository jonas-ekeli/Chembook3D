"""D279a, d (T-SSH-53): node inputs laid out by the rule, not only Jonas's five steps, and a
pilot enrolled with `init` for node jobs alone."""

import gzip
import json
from pathlib import Path

import pytest

from chembook3d.remote import saga_access
from chembook3d.remote import saga_prepare as helper
from tests import preopt_fixture
from tests.test_saga_builder import _script
from tests.test_saga_node_helper import (  # noqa: F401
    ATOMS,
    _calls,
    _finish,
    child,
    linux,
    pilot,
    prepare,
    sp,
    submit,
    written,
)

# A builder for other layouts, by words of the job description: "onestep" writes the
# optimization and frequency on one route from the coordinates, with the basis set after the
# molecule; "twostep" a single point from the coordinates, then `Opt Freq` from the checkpoint;
# "SP" a single point alone.
LAYOUTS = b"""#!/usr/bin/env python3
import sys
from pathlib import Path
jd, name, flag = sys.argv[1:]
assert flag == "nosub"
with open(Path.home() / "layout-calls", "a") as calls:
    print(name, file=calls)
words = Path(jd).read_text().split()
state = words[0] + " " + words[1]
lines = Path(name).read_text().splitlines()
atoms = "\\n".join(lines[2 : 2 + int(lines[0])])
stem = name[:-4]
head = "%chk=" + stem + "\\n%nprocshared=4\\n"
basis = "H O 0\\nS 1 1.0\\n 1.0 1.0\\n****\\n\\n"
start = head + "#p B3LYP/Gen {}\\n\\nStart\\n\\n" + state + "\\n" + atoms + "\\n\\n" + basis
later = head + "#p B3LYP/ChkBasis Geom=Check Guess=Read {}\\n\\nContinue\\n\\n" + state + "\\n\\n"
job = "Opt=(TS,CalcFC,NoEigenTest) Freq" if "TS" in words else "Opt=Tight Freq"
if "SP" in words:
    steps = [start.format("SP")]
elif "onestep" in words:
    steps = [start.format(job)]
else:
    steps = [start.format("SP"), later.format(job)]
Path(stem + ".inp").write_text("--Link1--\\n".join(steps))
"""

ONESTEP_TS = "Opt=(TS,CalcFC,NoEigenTest) Freq"


def _keeper(pilot, check, result, request):  # noqa: F811
    """The keeper's check of a preview, with the enrolled job descriptions."""
    enabled = json.loads((pilot.control / helper.NODE_MARKER).read_bytes())
    policy = saga_access.NodePolicy(enabled["jobs"], bytes.fromhex(enabled["key"]))
    assert saga_access.resources_within(result)
    shown = {k: v for k, v in result.items() if k not in saga_access.RESOURCES}
    check(shown, str(pilot.root), policy, request)


def _child_request(parent, ts):
    keys = ("request", "attempt", "parent_attempt", "charge", "multiplicity", "mode_index",
            "output_sha256", "checkpoint_sha256")  # fmt: skip
    return {k: ts[k] for k in keys}


def _layout(pilot, words):  # noqa: F811
    """Enroll the layout builder with job descriptions of these words."""
    builder = _script(pilot.home / "bin/build.sh", LAYOUTS)
    helper.enroll_builder(str(builder))
    for kind in ("min", "ts", "sp"):
        label = {"min": "minimum", "ts": "TS", "sp": "SP"}[kind]
        (pilot.jobs / f"{kind}-{words}.jd").write_text(f"0 1 {words} {label}\n")
    return helper.enroll_jobs(f"min-{words}.jd", f"ts-{words}.jd", f"sp-{words}.jd")


def _gaussian(route):
    return "%chk=s\n#p " + route + "\n\nt\n\n0 1\n\n"


@pytest.mark.parametrize(
    ("routes", "kinds", "at"),
    [
        (["HF/Gen Opt Freq"], ["optfreq"], 0),
        (
            ["HF/Gen SP", "B3LYP/ChkBasis Geom=Check Guess=Read Opt=Tight Freq"],
            ["sp", "optfreq"],
            1,
        ),
        (["HF/Gen Opt", "B3LYP/ChkBasis Geom=Check Guess=Read Freq"], ["opt", "freq"], 0),
        (
            ["HF/Gen SP", "B Stable=Opt", "B Opt=Tight", "B Freq"],
            ["sp", "sp", "opt", "freq"],
            2,
        ),
    ],
)
def test_the_layout_rule_finds_the_optimization(routes, kinds, at):
    text = "--Link1--\n".join(_gaussian(route) for route in routes)
    assert helper.layout(text, frequency=True) == (kinds, at)
    assert helper.output_step_count(text) == len(kinds) + (kinds[-1] == "optfreq")


@pytest.mark.parametrize(
    ("routes", "message"),
    [
        (["HF/Gen SP"], "has 0 optimization steps"),
        (["HF/Gen Opt", "B Opt"], "has 2 optimization steps"),
        (["HF/Gen Opt Freq", "B Freq"], "at most one frequency"),
        (["HF/Gen Freq", "B Opt"], "single-point or stability steps, then"),
        (["HF/Gen Opt", "B Freq", "B Freq"], "at most one frequency"),
        (["HF/Gen Opt", "B SP"], "at most one frequency"),
        (["HF/Gen IRC"], "may not run IRC"),
    ],
)
def test_the_layout_rule_refuses_other_layouts(routes, message):
    text = "--Link1--\n".join(_gaussian(route) for route in routes)
    with pytest.raises(ValueError, match=message):
        helper.layout(text)


def test_a_minimum_or_ts_needs_a_frequency():
    with pytest.raises(ValueError, match="no frequency after its optimization"):
        helper.layout(_gaussian("HF/Gen Opt"), frequency=True)
    assert helper.layout(_gaussian("HF/Gen Opt"))[1] == 0  # a relaxed scan runs without one


def test_constraints_go_after_the_molecule_and_before_the_basis():
    text = _gaussian("B3LYP/Gen Opt=Tight Freq").replace(
        "0 1\n\n", "0 1\nO 0 0 0\nH 0 0 1\n\nH O 0\nS 1 1.0\n 1.0 1.0\n****\n\n"
    )
    frozen = helper.freeze_distance(text, [1, 2])
    assert frozen == (
        "%chk=s\n#p B3LYP/Gen Opt=(Tight,ModRedundant) Freq\n\nt\n\n0 1\nO 0 0 0\nH 0 0 1\n\n"
        "B 1 2 F\n\nH O 0\nS 1 1.0\n 1.0 1.0\n****\n\n"
    )
    scan = helper.constrain_optimization(text, ["B 1 2 S 4 0.1"], drop_frequency=True)
    assert "#p B3LYP/Gen Opt=(Tight,ModRedundant)\n" in scan
    assert scan.index("B 1 2 S 4 0.1") < scan.index("H O 0")
    two = text + "--Link1--\n" + _gaussian("B3LYP/ChkBasis Geom=Check Guess=Read Freq")
    assert "--Link1--" not in helper.constrain_optimization(two, ["B 1 2 F"], True)


@linux
def test_a_one_step_builder_runs_parent_scan_ts_child_and_single_point(pilot):  # noqa: F811
    _layout(pilot, "onestep")
    parent = prepare(pilot)
    assert parent["input"] == (
        "%chk=guess\n%nprocshared=4\n#p B3LYP/Gen Opt=(Tight,ModRedundant) Freq\n\nStart\n\n0 1\n"
        + "\n".join(written().splitlines()[2:])
        + "\n\nB 1 3 F\n\nH O 0\nS 1 1.0\n 1.0 1.0\n****\n\n"
    )
    scan = helper.node_operation(
        {
            "operation": "prepare_node_scan",
            "request": "4" * 32,
            "attempt": "5" * 32,
            "geometry": "guess.xyz",
            "charge": 0,
            "multiplicity": 1,
            "scan": {"atoms": [1, 2], "steps": 4, "step": 0.1},
            "hold": [],
        },
        pilot.policy,
    )
    assert "Opt=(Tight,ModRedundant)\n" in scan["input"] and "Freq" not in scan["input"]
    _keeper(pilot, saga_access.check_node_preview, parent, {
        k: parent[k] for k in ("request", "attempt", "geometry", "charge", "multiplicity",
                               "freeze_distance")
    })  # fmt: skip
    _keeper(pilot, saga_access.check_scan_preview, scan, {
        k: scan[k] for k in ("request", "attempt", "geometry", "charge", "multiplicity", "scan",
                             "hold")
    })  # fmt: skip
    submit(pilot, parent)
    # The optimization starts from coordinates, so the whole TS input runs on the parent's
    # last geometry from its checkpoint, and nothing is staged.
    fchk = gzip.compress(preopt_fixture.water_fchk("4321"))
    output, checkpoint = _finish(pilot, parent, checkpoint=fchk)
    ts = child(pilot, parent, output, checkpoint)
    assert ts["checkpoint_name"] is None
    rows = helper.parse_xyz(helper.checkpoint_xyz(fchk, 0, 1, "guess-ts"))
    assert ts["input"].startswith(
        "%chk=guess-ts\n%nprocshared=4\n#p B3LYP/Gen " + ONESTEP_TS + "\n\nStart\n\n0 1\n"
        + "\n".join(helper.xyz_text(rows, "guess-ts").decode().splitlines()[2:])
    )  # fmt: skip
    folder = Path(ts["directory"])
    assert (folder / "guess-ts.xyz").read_bytes() == helper.xyz_text(rows, "guess-ts")
    assert child(pilot, parent, output, checkpoint) == ts
    _keeper(pilot, saga_access.check_child_preview, ts, _child_request(parent, ts))
    lacking = {**ts, "input": ts["input"].replace(" Freq\n", "\n")}
    lacking["revision"] = helper.digest(lacking["input"].encode())
    with pytest.raises(ValueError, match="no frequency"):
        _keeper(pilot, saga_access.check_child_preview, lacking, _child_request(parent, ts))
    receipt = submit(pilot, ts)
    assert sorted(p.name for p in Path(receipt["directory"]).iterdir()) == ["guess-ts.inp"]
    # The single point of the TS child, as after a verified child.
    submission = folder / "submission"
    (submission / "guess-ts.out").write_bytes(b"synthetic TS output")
    (submission / "guess-ts.fchk.gz").write_bytes(fchk)
    single = sp(pilot, ts, helper.digest(b"synthetic TS output"), helper.digest(fchk))
    assert helper.linked_steps(single["input"])[0].split("\n")[2] == "#p B3LYP/Gen SP"


@linux
def test_a_two_step_builder_keeps_its_optimization_for_the_child(pilot):  # noqa: F811
    _layout(pilot, "twostep")
    parent = prepare(pilot)
    steps = helper.linked_steps(parent["input"])
    assert len(steps) == 2 and "B3LYP/Gen SP\n" in steps[0]
    assert "Geom=Check Guess=Read Opt=(Tight,ModRedundant) Freq\n" in steps[1]
    assert steps[1].rstrip("\n").endswith("0 1\n\nB 1 3 F")
    submit(pilot, parent)
    output, checkpoint = _finish(pilot, parent)
    ts = child(pilot, parent, output, checkpoint)
    assert ts["checkpoint_name"] == "guess-ts.fchk.gz"
    assert ts["input"] == (
        "%chk=guess-ts\n%nprocshared=4\n#p B3LYP/ChkBasis Geom=Check Guess=Read "
        + ONESTEP_TS + "\n\nContinue\n\n0 1\n\n"
    )  # fmt: skip
    _keeper(pilot, saga_access.check_child_preview, ts, _child_request(parent, ts))
    _keeper(pilot, saga_access.check_node_preview, parent, {
        k: parent[k] for k in ("request", "attempt", "geometry", "charge", "multiplicity",
                               "freeze_distance")
    })  # fmt: skip
    receipt = submit(pilot, ts)
    assert sorted(p.name for p in Path(receipt["directory"]).iterdir()) == [
        "guess-ts.fchk.gz",
        "guess-ts.inp",
    ]


@linux
def test_a_ts_input_without_a_frequency_is_refused_at_enrollment(pilot):  # noqa: F811
    builder = _script(
        pilot.home / "bin/build.sh",
        LAYOUTS.replace(b'NoEigenTest) Freq"', b'NoEigenTest)"'),
    )
    helper.enroll_builder(str(builder))
    (pilot.jobs / "min-twostep.jd").write_text("0 1 twostep minimum\n")
    (pilot.jobs / "ts-twostep.jd").write_text("0 1 twostep TS\n")
    with pytest.raises(ValueError, match="ts-twostep.jd .*no frequency after its optimization"):
        helper.enroll_jobs("min-twostep.jd", "ts-twostep.jd")


@linux
def test_init_enrolls_node_jobs_without_a_reference(pilot, monkeypatch):  # noqa: F811
    (pilot.control / helper.MARKER).unlink()
    monkeypatch.setattr(helper, "__file__", str(Path(helper.__file__)))
    root = helper.init(str(pilot.root))
    assert root == pilot.root
    policy = json.loads((pilot.control / helper.MARKER).read_bytes())
    assert set(policy) == helper.NODE_ONLY and policy["work_root"] == str(pilot.root)
    assert (pilot.control / helper.MARKER).stat().st_mode & 0o077 == 0
    assert (pilot.control / "saga_prepare.py").read_bytes() == Path(helper.__file__).read_bytes()
    with pytest.raises(ValueError, match="init only starts one"):
        helper.init(str(pilot.root))
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    enabled = json.loads((pilot.control / helper.NODE_MARKER).read_bytes())
    assert enabled["minimum_attempt"] == policy["attempt"]
    pilot.policy = policy  # what the keeper hands the node operations
    assert prepare(pilot)["kind"] == "parent"
    with pytest.raises(ValueError, match="enrolled for node jobs alone"):
        helper.prepare({"operation": "prepare_minimum"}, policy)


def test_a_compound_opt_freq_parent_is_read_for_its_modes(tmp_path):
    """Freq on the optimization's route prints a second, internal job step (D279d)."""
    from chembook3d.remote.preopt_modes import inspect_preoptimization
    from tests.hpc_pilot_runner import linked_minimum_input

    rows = ["O 0 0 0", "H 0.76 0.59 0", "H -0.76 0.59 0"]
    found = {}
    for compound in (False, True):
        folder = tmp_path / str(compound) / "submission"
        folder.mkdir(parents=True)
        if compound:
            text = (
                "%chk=water\n#p HF/Gen Opt=Tight Freq\n\nStart\n\n0 1\n" + "\n".join(rows)
                + "\n\nH O 0\nS 1 1.0\n 1.0 1.0\n****\n\n"
            )  # fmt: skip
        else:
            text = linked_minimum_input("water", rows)
        submitted = helper.freeze_distance(text, [1, 2])
        (folder / "water.inp").write_text(submitted, "ascii")
        preopt_fixture.write_completed_preopt(folder, "water", "123", [1, 2], compound=compound)
        found[compound] = inspect_preoptimization(
            folder, "water", "123", [1, 2], submitted_input=submitted.encode(), rule=True
        )
    assert found[True]["modes"] == found[False]["modes"] and found[True]["modes"]


@pytest.mark.parametrize("cut", [False, True])
def test_a_compound_opt_freq_output_counts_two_job_steps(tmp_path, cut):
    preopt_fixture.write_completed_preopt(tmp_path, "water", "123", [1, 2], compound=True)
    log = (tmp_path / "water.log").read_text()
    output = (tmp_path / "water.out").read_text()
    if cut:  # the internal frequency step never printed
        output = output[: output.index(" Link1:  Proceeding to internal job step")]
    record = {"input": "%chk=water\n#p HF/Gen Opt=(Tight,ModRedundant) Freq\n\nt\n\n0 1\n\n"}
    assert helper.output_step_count(record["input"]) == 2
    found = helper.classify_failure(log, "123", output, record)
    assert found == (
        ("crash", "The output stops in step 1 of 2.")
        if cut
        else ("completed", "Every step terminated normally.")
    )
