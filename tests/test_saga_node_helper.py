"""D271: the Saga helper prepares and submits parents for one node request (T-SSH-42)."""

import ast
import gzip
import hmac
import inspect
import json
import os
import re
import sys
from pathlib import Path

import pytest

from chembook3d.parsers.gaussian import keyword_of, split_route_words
from chembook3d.remote import job_pilot
from chembook3d.remote import saga_prepare as helper
from tests import preopt_fixture
from tests.hpc_pilot_runner import NODE_GENERATOR as GENERATOR
from tests.hpc_pilot_runner import linked_minimum_input

BY = {"computer": "c" * 32, "name": "PC-A", "investigation": "e" * 32}
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Saga runs Linux")
XYZ = "3\nguess from the adjacent intermediates\nO 0 0 0\nH 0 0.757 0.587\nH 0 -0.757 0.587\n"
ATOMS = [("O", [0.0, 0.0, 0.0]), ("H", [0.0, 0.757, 0.587]), ("H", [0.0, -0.757, 0.587])]
WRAPPER = (
    b"#!/bin/sh\n"
    b'echo "$*" >> "$HOME/wrapper-calls"\n'
    b'set -- ./*; [ "$#" -le 2 ] || exit 1\n'
    b'echo "Submitted batch job 4321"\n'
)


def generated(state="0 1", stem="guess"):
    return linked_minimum_input(stem, XYZ.splitlines()[2:]).replace("0 1", state)


def test_check_node_input_accepts_the_project_minimum_and_its_state():
    helper.check_node_input(generated(), ATOMS, "guess", 0, 1)
    helper.check_node_input(generated("1 2"), ATOMS, "guess", 1, 2)
    with pytest.raises(ValueError, match="Step 1 of the generated input has charge 0 and"):
        helper.check_node_input(generated(), ATOMS, "guess", 0, 3)
    text = generated()
    third = text.split("--Link1--\n")
    third[2] = third[2].replace("0 1", "-1 2")
    with pytest.raises(ValueError, match="Step 3 .* charge -1 and multiplicity 2"):
        helper.check_node_input("--Link1--\n".join(third), ATOMS, "guess", 0, 1)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("%chk=guess\n#p HF", "%chk=other\n#p HF"),
        ("%chk=guess\n#p HF", "%oldchk=parent\n%chk=guess\n#p HF"),
        ("# Opt=Tight", "# Opt=(TS,Tight)"),
        ("# Opt=Tight", "# Opt=ModRedundant"),
        ("# Freq", "# Opt"),
        ("# SP\n\nStart", "# SP Geom=Check\n\nStart"),
        ("O 0 0 0\n", "O 0 0 0.01\n"),
        ("H 0 -0.757 0.587\n", ""),
        ("Continue\n\n0 1\n\n--", "Continue\n\n0 1\nH 0 0 0\n\n--"),
        ("--Link1--\n", "@extra\n--Link1--\n"),
    ],
)
def test_check_node_input_refuses_changed_steps(before, after):
    text = generated()
    assert before in text
    with pytest.raises(ValueError):
        helper.check_node_input(text.replace(before, after, 1), ATOMS, "guess", 0, 1)


def test_check_node_input_needs_one_optimization():
    one = generated().split("--Link1--\n")[0]
    with pytest.raises(ValueError, match="has 0 optimization steps"):
        helper.check_node_input(one, ATOMS, "guess", 0, 1)


@pytest.mark.parametrize(
    "route",
    [
        "#p B3LYP/ChkBasis Geom=Check Guess=Read Opt=(Tight, MaxCycles = 50) Int=(Grid=Ultrafine)",
        "#p Opt=(RecalcFC=5) Freq=(NoRaman)",
        "# HF/6-31G(d,p) SCF=(XQC,MaxCycle=300)",
    ],
)
def test_route_parsing_matches_the_gaussian_parser(route):
    words = helper.route_words(route)
    assert words == split_route_words(route.replace(" = ", "="))
    assert [helper.route_keyword(word) for word in words] == [keyword_of(w) for w in words]


@pytest.mark.parametrize("opt", ["Opt=Tight", "Opt", "opt=(tight,maxcycles=80)"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_freeze_matches_the_local_pilot(opt, newline):
    text = generated().replace("Opt=Tight", opt).replace("\n", newline)
    frozen = helper.freeze_distance(text, [1, 3])
    assert frozen == job_pilot._freeze_optimization_distance(text, [1, 3])
    assert f"{newline}B 1 3 F{newline}" in frozen


def test_parse_xyz_is_strict():
    assert helper.parse_xyz(XYZ.encode()) == ATOMS
    for data in (
        b"",
        b"two\n\nH 0 0 0\n",
        b"2\n\nH 0 0 0\n",
        b"1\n\nH 0 0\n",
        b"1\n\nh 0 0 0\n",
        b"1\n\nH 0 0 nan\n",
        b"1\n\nH 0 0 1e400\n",
        b"1\n\nH 0 0 0\n1\n\nH 0 0 0\n",
        b"\xff\n",
    ):
        with pytest.raises(ValueError):
            helper.parse_xyz(data)


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path.resolve() / "projects/project/operator/chembook3d-pilot"
    (root / "geometries").mkdir(parents=True)
    monkeypatch.setattr(helper, "PROJECTS", root.parents[2])
    control = helper.control_dir()
    control.mkdir(parents=True, mode=0o700)
    policy = {
        "work_root": str(root),
        "stem": "sample",
        "attempt": "1" * 32,
        "reference_sha256": "a" * 64,
    }
    helper.atomic_write(control / helper.MARKER, json.dumps(policy).encode())
    jobs = root.parent / "jobdescriptions"
    jobs.mkdir()
    (jobs / "min-project.jd").write_text("0 1 project minimum\n")
    (jobs / "ts-project.jd").write_text("0 1 project TS\n")
    generator = home / "tools/scripts/submit_all_DFT.sh"
    generator.parent.mkdir(parents=True)
    generator.write_bytes(GENERATOR)
    generator.chmod(0o700)
    wrapper = home / helper.WRAPPER
    wrapper.parent.mkdir(parents=True)
    wrapper.write_bytes(WRAPPER)
    wrapper.chmod(0o700)
    (root / "geometries/guess.xyz").write_text(XYZ)
    # D320c: these tests act as one computer on one investigation (the lease tests name theirs)
    real = helper.dispatch

    def acting(request, policy):
        leased = helper.NODE_OPERATIONS - helper.ACCOUNT_OPERATIONS
        if isinstance(request, dict) and request.get("operation") in leased:
            request = {"by": BY, **request}
        return real(request, policy)

    monkeypatch.setattr(helper, "dispatch", acting)
    return type(
        "Pilot",
        (),
        {"home": home, "root": root, "control": control, "policy": policy, "jobs": jobs},
    )


def _calls(path: Path) -> list[str]:
    """The calls a test made, without the builder's test runs at enrollment (D279e)."""
    lines = path.read_text().splitlines() if path.exists() else []
    return [line for line in lines if not line.startswith(helper.TEST_STEM + ".xyz")]


def enroll_untested(*names):
    """Enroll job descriptions without the D279e test, to reach the checks a preparation
    applies again."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(helper, "try_builder", lambda *args: None)
        return helper.enroll_jobs(*names)


def written(stem="guess"):
    """The XYZ the helper writes for the builder (D279c)."""
    return helper.xyz_text(ATOMS, stem).decode()


def built(stem="guess"):
    """The stand-in generator's five steps on the XYZ the helper writes."""
    return linked_minimum_input(stem, written(stem).splitlines()[2:])


def prepare(pilot, attempt="2" * 32, request="3" * 32, **changes):
    fields = {
        "operation": "prepare_node",
        "request": request,
        "attempt": attempt,
        "geometry": "guess.xyz",
        "charge": 0,
        "multiplicity": 1,
        "freeze": [[1, 3]],
        **changes,
    }
    fields = {k: v for k, v in fields.items() if v is not None}
    return helper.dispatch(fields, pilot.policy)


def submit(pilot, prepared, *, key=None, **changes):
    request = {
        "operation": "submit_node",
        "attempt": prepared["attempt"],
        "revision": prepared["revision"],
        **helper.RESOURCES,
        **changes,
    }
    enabled = json.loads((pilot.control / helper.NODE_MARKER).read_bytes())
    signed = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
    request["signature"] = hmac.digest(bytes.fromhex(key or enabled["key"]), signed, "sha256").hex()
    return helper.dispatch(request, pilot.policy)


def status(pilot, prepared):
    request = {"operation": "node_status", "attempt": prepared["attempt"]}
    return helper.dispatch({**request, "revision": prepared["revision"]}, pilot.policy)


def test_every_node_operation_is_routed_to_node_operation():
    """main() routes by NODE_OPERATIONS; an operation node_operation answers but the list lacks
    falls through to file_operation's refusal (prepare_node_ts_structure, 2026-12-17)."""
    source = inspect.getsource(helper.node_operation)
    named = set(re.findall(r'operation == "(\w+)"', source))
    for group in re.findall(r"operation in \(([^)]*)\)", source):
        named |= set(re.findall(r'"(\w+)"', group))
    assert "prepare_node_ts_structure" in named
    assert named <= helper.NODE_OPERATIONS, named - helper.NODE_OPERATIONS
    # Saga runs the helper with Python 3.8 (D320c added the lease without newer syntax)
    ast.parse(Path(helper.__file__).read_text("utf-8"), feature_version=(3, 8))


@linux
def test_operator_enrolls_the_project_job_descriptions(pilot):
    with pytest.raises(ValueError, match="not enrolled the project job descriptions"):
        prepare(pilot)
    jobs = helper.enroll_jobs("min-project.jd", "ts-project.jd")
    marker = pilot.control / helper.NODE_MARKER
    enabled = json.loads(marker.read_bytes())
    assert marker.stat().st_mode & 0o077 == 0
    assert enabled["jobs"] == jobs
    assert jobs["minimum"] == {
        "name": "min-project.jd",
        "sha256": helper.digest((pilot.jobs / "min-project.jd").read_bytes()),
    }
    assert enabled["limits"] == {"parent": 2, "child": 2}
    assert not set(helper.RESOURCES) & set(enabled)  # D278: set-resources, not the enrollment
    (pilot.jobs / "min-project.jd").write_text("0 1 changed minimum\n")
    assert helper.enroll_jobs("min-project.jd", "ts-project.jd") != jobs
    assert json.loads(marker.read_bytes())["key"] == enabled["key"]
    for names in (("../min-project.jd", "ts-project.jd"), ("min-project.jd", "missing.jd")):
        with pytest.raises((ValueError, OSError)):
            helper.enroll_jobs(*names)


@linux
def test_parent_is_generated_checked_frozen_and_recovered(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    prepared = prepare(pilot)
    text = prepared["input"]
    assert prepared["state"] == "prepared" and prepared["kind"] == "parent"
    assert prepared["directory"] == str(pilot.root / ("node-" + "2" * 32))
    assert prepared["input_name"] == "guess.inp" and prepared["job_file"] == "min-project.jd"
    assert prepared["revision"] == helper.digest(text.encode())
    assert prepared["xyz_sha256"] == helper.digest(written().encode())
    assert text == helper.freeze_distance(built(), [1, 3])
    assert "Opt=(Tight,ModRedundant)" in text and "\nB 1 3 F\n" in text
    # D279c: the builder gets the helper's XYZ, its stem as the comment line
    assert (Path(prepared["directory"]) / "guess.xyz").read_text() == written()
    # A lost reply: the same attempt returns the same preview without running the generator.
    assert prepare(pilot) == prepared
    assert _calls(pilot.home / "generator-calls") == ["guess.xyz"]
    with pytest.raises(ValueError, match="different arguments"):
        prepare(pilot, freeze=[[1, 2]])
    assert status(pilot, prepared)["state"] == "prepared"
    unconstrained = prepare(pilot, attempt="4" * 32, freeze=None)
    assert "ModRedundant" not in unconstrained["input"]
    assert unconstrained["freeze"] is None


@linux
@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"charge": 1, "multiplicity": 2}, "the node has charge 1 and multiplicity 2"),
        ({"geometry": "missing.xyz"}, "No such file|Missing"),
        ({"geometry": "../guess.xyz"}, "Invalid node request"),
        ({"freeze": [[1, 4]]}, "atom numbers"),
        ({"freeze": [[2, 2]]}, "Invalid freeze"),
        ({"charge": True}, "Invalid node request"),
        ({"extra": 1}, "Unexpected fields"),
        ({"request": "../" + "a" * 29}, "Invalid node request"),
    ],
)
def test_parent_preparation_refuses_wrong_state_or_arguments(pilot, change, message):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    with pytest.raises((ValueError, OSError), match=message):
        prepare(pilot, **change)
    assert not (pilot.control / ("node-" + "2" * 32 + ".done")).exists()


@linux
def test_changed_job_generator_or_geometry_is_refused(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    (pilot.jobs / "min-project.jd").write_text("0 1 perturb\n")
    with pytest.raises(ValueError, match="enroll it again"):
        prepare(pilot)
    # D279e: the test at enrollment refuses it, and a preparation checks again
    with pytest.raises(ValueError, match="min-project.jd .*coordinates do not match.*Nothing"):
        helper.enroll_jobs("min-project.jd", "ts-project.jd")
    enroll_untested("min-project.jd", "ts-project.jd")
    with pytest.raises(ValueError, match="coordinates do not match"):
        prepare(pilot)
    # A failed check leaves the attempt claimed for inspection; it is never reused.
    with pytest.raises(ValueError, match="in progress or incomplete"):
        prepare(pilot)
    (pilot.jobs / "min-project.jd").write_text("0 1 project minimum\n")
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    generator = pilot.home / "tools/scripts/submit_all_DFT.sh"
    generator.write_bytes(GENERATOR + b"# changed\n")
    with pytest.raises(ValueError, match="generator changed"):
        prepare(pilot, attempt="5" * 32)
    generator.write_bytes(GENERATOR)
    link = pilot.root / "geometries/linked.xyz"
    link.symlink_to(pilot.root / "geometries/guess.xyz")
    with pytest.raises(ValueError, match="regular file"):
        prepare(pilot, attempt="6" * 32, geometry="linked.xyz")


@linux
def test_signed_submission_runs_once_and_counts_toward_the_limit(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    first = prepare(pilot)
    with pytest.raises(ValueError, match="Invalid submission authorization"):
        submit(pilot, first, key="00" * 32)
    with pytest.raises(ValueError, match="match the prepared node attempt"):
        submit(pilot, first, revision="0" * 64)
    with pytest.raises(ValueError, match="match the prepared node attempt"):
        submit(pilot, first, cores=80)
    receipt = submit(pilot, first)
    assert receipt["state"] == "submitted" and receipt["job_id"] == "4321"
    assert receipt["request"] == "3" * 32
    assert receipt["directory"] == first["directory"] + "/submission"
    staged = Path(receipt["directory"])
    assert [p.name for p in staged.iterdir()] == ["guess.inp"]
    assert (staged / "guess.inp").read_text() == first["input"]
    # A lost reply: the same submission and its status return the recorded receipt.
    assert submit(pilot, first) == receipt
    assert status(pilot, first) == receipt
    assert _calls(pilot.home / "wrapper-calls") == ["guess.inp -n 1 -c 40 -t 24"]
    second = prepare(pilot, attempt="4" * 32)
    third = prepare(pilot, attempt="5" * 32)
    assert submit(pilot, second)["state"] == "submitted"
    with pytest.raises(ValueError, match="already started 2 constrained parents"):
        submit(pilot, third)
    with pytest.raises(ValueError, match="started its 2 constrained parents"):
        prepare(pilot, attempt="6" * 32)
    # Another node request has its own limit.
    other = prepare(pilot, attempt="6" * 32, request="7" * 32, charge=0)
    assert submit(pilot, other)["state"] == "submitted"
    assert len(_calls(pilot.home / "wrapper-calls")) == 3


@linux
def test_request_keeps_its_electronic_state(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    prepare(pilot)
    (pilot.jobs / "min-project.jd").write_text("1 2 project minimum\n")
    (pilot.jobs / "ts-project.jd").write_text("1 2 project TS\n")
    helper.enroll_jobs("min-project.jd", "ts-project.jd", test=(helper.WATER, 1, 2))
    with pytest.raises(ValueError, match="opened for charge 0 and multiplicity 1"):
        prepare(pilot, attempt="4" * 32, charge=1, multiplicity=2)
    assert prepare(pilot, attempt="4" * 32, request="5" * 32, charge=1, multiplicity=2)


@linux
def test_changed_prepared_input_or_wrapper_blocks_submission(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    prepared = prepare(pilot)
    path = Path(prepared["directory"]) / "guess.inp"
    path.write_text(prepared["input"] + "\n")
    with pytest.raises(ValueError, match="prepared input changed"):
        submit(pilot, prepared)
    path.write_text(prepared["input"])
    wrapper = pilot.home / helper.WRAPPER
    wrapper.write_bytes(WRAPPER + b"# changed\n")
    with pytest.raises(ValueError, match="wrapper has changed"):
        submit(pilot, prepared)
    assert not _calls(pilot.home / "wrapper-calls")
    assert status(pilot, prepared)["state"] == "prepared"


@linux
def test_node_enrollment_must_belong_to_this_pilot(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    marker = pilot.control / helper.NODE_MARKER
    enabled = json.loads(marker.read_bytes())
    for change in ({"minimum_attempt": "9" * 32}, {"limits": {"parent": 5, "child": 2}}):
        helper.atomic_write(marker, json.dumps({**enabled, **change}).encode())
        with pytest.raises(ValueError, match="different pilot or is invalid"):
            prepare(pilot)
    helper.atomic_write(marker, json.dumps(enabled).encode())
    os.chmod(marker, 0o640)
    with pytest.raises(ValueError, match="private"):
        prepare(pilot)


def _finish(pilot, prepared, output=b"synthetic parent output", checkpoint=b"synthetic fchk"):
    """What the wrapper copies back into the parent's submission directory."""
    submission = Path(prepared["directory"]) / "submission"
    (submission / "guess.out").write_bytes(output)
    (submission / "guess.fchk.gz").write_bytes(checkpoint)
    return helper.digest(output), helper.digest(checkpoint)


def child(pilot, parent, output, checkpoint, attempt="8" * 32, **changes):
    fields = {
        "operation": "prepare_node_child",
        "request": parent["request"],
        "attempt": attempt,
        "parent_attempt": parent["attempt"],
        "charge": 0,
        "multiplicity": 1,
        "mode_index": 1,
        "output_sha256": output,
        "checkpoint_sha256": checkpoint,
        **changes,
    }
    return helper.dispatch(fields, pilot.policy)


@linux
def test_ts_child_keeps_steps_four_and_five_and_stages_the_parent_checkpoint(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    with pytest.raises(ValueError, match="submitted parent"):
        child(pilot, parent, "0" * 64, "0" * 64)
    submit(pilot, parent)
    output, checkpoint = _finish(pilot, parent)
    prepared = child(pilot, parent, output, checkpoint)
    assert prepared["kind"] == "child" and prepared["parent_job_id"] == "4321"
    assert prepared["input_name"] == "guess-ts.inp"
    assert prepared["checkpoint_name"] == "guess-ts.fchk.gz"
    assert prepared["freeze"] == [[1, 3]] and prepared["job_file"] == "ts-project.jd"
    steps = helper.linked_steps(prepared["input"])
    assert len(steps) == 2
    assert "Opt=(RecalcFC=30,MaxCycles=150,TS,NoLinear,NoEigenTest,Tight)" in steps[0]
    assert "# Freq" in steps[1] and "ModRedundant" not in prepared["input"]
    assert prepared["input"].count("%chk=guess-ts\n") == 2
    assert child(pilot, parent, output, checkpoint) == prepared
    assert _calls(pilot.home / "generator-calls") == ["guess.xyz", "guess-ts.xyz"]
    with pytest.raises(ValueError, match="different arguments"):
        child(pilot, parent, output, checkpoint, mode_index=2)
    receipt = submit(pilot, prepared)
    assert receipt["state"] == "submitted"
    staged = Path(receipt["directory"])
    assert sorted(p.name for p in staged.iterdir()) == ["guess-ts.fchk.gz", "guess-ts.inp"]
    assert (staged / "guess-ts.fchk.gz").read_bytes() == b"synthetic fchk"
    assert (staged / "guess-ts.inp").read_text() == prepared["input"]
    assert _calls(pilot.home / "wrapper-calls")[-1] == "guess-ts.inp -n 1 -c 40 -t 24"


@linux
def test_ts_child_refuses_stale_foreign_or_unconstrained_parents(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    submit(pilot, parent)
    output, checkpoint = _finish(pilot, parent)
    with pytest.raises(ValueError, match="output changed"):
        child(pilot, parent, "0" * 64, checkpoint)
    with pytest.raises(ValueError, match="checkpoint differs"):
        child(pilot, parent, output, "0" * 64)
    with pytest.raises(ValueError, match="constrained parent of this node request"):
        child(pilot, parent, output, checkpoint, request="9" * 32)
    with pytest.raises(ValueError, match="constrained parent of this node request"):
        child(pilot, parent, output, checkpoint, multiplicity=3)
    loose = prepare(pilot, attempt="4" * 32, freeze=None)
    submit(pilot, loose)
    with pytest.raises(ValueError, match="constrained parent"):
        child(pilot, loose, output, checkpoint)
    with pytest.raises(ValueError, match="Invalid node request"):
        child(pilot, parent, output, checkpoint, attempt=parent["attempt"])
    (pilot.jobs / "ts-project.jd").write_text("0 1 project TS changed\n")
    with pytest.raises(ValueError, match="enroll it again"):
        child(pilot, parent, output, checkpoint)


@linux
def test_changed_checkpoint_blocks_child_submission_and_children_are_limited(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    submit(pilot, parent)
    output, checkpoint = _finish(pilot, parent)
    first = child(pilot, parent, output, checkpoint)
    (Path(parent["directory"]) / "submission/guess.fchk.gz").write_bytes(b"other")
    with pytest.raises(ValueError, match="changed since the TS preparation"):
        submit(pilot, first)
    assert status(pilot, first)["state"] == "prepared"
    _finish(pilot, parent)
    second = child(pilot, parent, output, checkpoint, attempt="9" * 32)
    third = child(pilot, parent, output, checkpoint, attempt="a" * 32)
    assert submit(pilot, first)["state"] == "submitted"
    assert submit(pilot, second)["state"] == "submitted"
    with pytest.raises(ValueError, match="already started 2 TS children"):
        submit(pilot, third)
    with pytest.raises(ValueError, match="started its 2 TS children"):
        child(pilot, parent, output, checkpoint, attempt="b" * 32)


# ---------- D272f: the single point of a verified geometry (T-SSH-46) ----------

SP_ATOMS = [(symbol, [x, y, z]) for symbol, _, x, y, z in preopt_fixture.WATER]


def sp_generated(state="0 1", stem="guess-sp"):
    """What the stand-in generator writes for the SP job description on the checkpoint's XYZ."""
    rows = [f"{s} {x:.10f} {y:.10f} {z:.10f}" for s, (x, y, z) in SP_ATOMS]
    first = f"%chk={stem}\n#p HF/Gen\n# SP\n\nStart\n\n{state}\n" + "\n".join(rows) + "\n\n"
    second = (
        f"%chk={stem}\n#p B3LYP/ChkBasis\n# Geom=Check Guess=Read\n# Stable=(Opt,RRHF)"
        f"\n\nContinue\n\n{state}\n\n"
    )
    return first + "--Link1--\n" + second


def test_check_sp_input_accepts_a_single_point_on_the_geometry():
    assert helper.check_sp_input(sp_generated(), SP_ATOMS, "guess-sp", 0, 1) is False
    with pytest.raises(ValueError, match="Step 1 of the generated single point has charge 0"):
        helper.check_sp_input(sp_generated(), SP_ATOMS, "guess-sp", 1, 2)


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        ("# Stable=(Opt,RRHF)", "# Opt", "not a single point"),
        ("# Stable=(Opt,RRHF)", "# Freq", "not a single point"),
        ("# SP\n", "# SP Geom=Check\n", "start from the checkpoint's coordinates"),
        ("#p HF/Gen", "#p HF/ChkBasis", "start from the checkpoint's coordinates"),
        ("O 0.0000000000", "O 0.0100000000", "do not match the verified geometry"),
        ("# Geom=Check Guess=Read", "# Guess=Read", "reuse this basis, geometry and guess"),
        ("#p B3LYP/ChkBasis", "#p B3LYP/Def2SVP", "reuse this basis, geometry and guess"),
        ("Continue\n\n0 1\n", "Continue\n\n1 2\n", "Step 2 .* charge 1 and multiplicity 2"),
        ("%chk=guess-sp\n#p B3", "%chk=other\n#p B3", "."),
        ("--Link1--\n", "@extra\n--Link1--\n", "."),
    ],
)
def test_check_sp_input_refuses_other_jobs_or_geometries(before, after, message):
    text = sp_generated()
    assert before in text
    with pytest.raises(ValueError, match=message):
        helper.check_sp_input(text.replace(before, after, 1), SP_ATOMS, "guess-sp", 0, 1)


def sp_from_checkpoint(route="#p HF/Gen\n# SP Geom=Check Guess=Read", molecule="0 1"):
    """D274: a single point whose first step reads the geometry from the staged checkpoint."""
    first = f"%chk=guess-sp\n{route}\n\nStart\n\n{molecule}\n\nH O 0\nS 1 1.0\n 1.0 1.0\n****\n\n"
    return first + "--Link1--\n" + sp_generated().split("--Link1--\n", 1)[1]


def test_check_sp_input_accepts_a_first_step_that_reads_the_staged_checkpoint():
    """D274: Geom=Check (with Guess=Read or none) and the job description's own basis set."""
    assert helper.check_sp_input(sp_from_checkpoint(), SP_ATOMS, "guess-sp", 0, 1) is True
    plain = sp_from_checkpoint("#p HF/Gen\n# SP Geom=Check")
    assert helper.check_sp_input(plain, SP_ATOMS, "guess-sp", 0, 1) is True
    rows = "\n".join(f"{s} {x:.10f} {y:.10f} {z:.10f}" for s, (x, y, z) in SP_ATOMS)
    for text in (
        sp_from_checkpoint("#p HF/ChkBasis\n# SP Geom=Check Guess=Read"),  # the TS's basis
        sp_from_checkpoint("#p HF/Gen\n# SP Guess=Read"),  # the coordinates are missing
        sp_from_checkpoint("#p HF/Gen\n# SP Geom=AllCheck"),
        sp_from_checkpoint(molecule="0 1\n" + rows),  # coordinates as well as Geom=Check
    ):
        with pytest.raises(ValueError, match="checkpoint.s coordinates|not a fresh"):
            helper.check_sp_input(text, SP_ATOMS, "guess-sp", 0, 1)
    with pytest.raises(ValueError, match="Step 1 of the generated single point has charge 0"):
        helper.check_sp_input(sp_from_checkpoint(), SP_ATOMS, "guess-sp", 1, 2)


def test_checkpoint_xyz_reads_the_verified_geometry_and_state():
    data = gzip.compress(preopt_fixture.water_fchk("4321"))
    xyz = helper.checkpoint_xyz(data, 0, 1, "Geometry of attempt a")
    atoms = helper.parse_xyz(xyz)
    assert [a[0] for a in atoms] == ["O", "H", "H"]
    for (_, found), (_, wanted) in zip(atoms, SP_ATOMS, strict=True):
        assert found == pytest.approx(wanted, abs=1e-7)
    with pytest.raises(ValueError, match="checkpoint has charge 0 and multiplicity 1"):
        helper.checkpoint_xyz(data, 1, 2, "t")
    with pytest.raises(ValueError, match="not a gzipped formatted one"):
        helper.checkpoint_xyz(preopt_fixture.water_fchk("4321"), 0, 1, "t")
    truncated = preopt_fixture.water_fchk("4321").rsplit(b"\n", 2)[0]
    with pytest.raises(ValueError, match="Truncated"):
        helper.checkpoint_xyz(gzip.compress(truncated), 0, 1, "t")
    lacking = b"\n".join(
        line for line in preopt_fixture.water_fchk("4321").splitlines() if b"Charge" not in line
    )
    with pytest.raises(ValueError, match="lacks the charge"):
        helper.checkpoint_xyz(gzip.compress(lacking), 0, 1, "t")


def sp(pilot, source, output, checkpoint, attempt="c" * 32, **changes):
    fields = {
        "operation": "prepare_node_sp",
        "request": source["request"],
        "attempt": attempt,
        "source_attempt": source["attempt"],
        "charge": 0,
        "multiplicity": 1,
        "output_sha256": output,
        "checkpoint_sha256": checkpoint,
        **changes,
    }
    return helper.dispatch(fields, pilot.policy)


def _verified_child(pilot):
    """A submitted parent and TS child whose output and checkpoint came back."""
    parent = prepare(pilot)
    submit(pilot, parent)
    output, checkpoint = _finish(pilot, parent)
    ts = child(pilot, parent, output, checkpoint)
    submit(pilot, ts)
    fchk = gzip.compress(preopt_fixture.water_fchk("4321"))
    submission = Path(ts["directory"]) / "submission"
    (submission / "guess-ts.out").write_bytes(b"synthetic TS output")
    (submission / "guess-ts.fchk.gz").write_bytes(fchk)
    return parent, ts, helper.digest(b"synthetic TS output"), helper.digest(fchk)


@linux
def test_operator_enrolls_the_single_point_job_description(pilot):
    (pilot.jobs / "sp-project.jd").write_text("0 1 project SP\n")
    jobs = helper.enroll_jobs("min-project.jd", "ts-project.jd", "sp-project.jd")
    assert jobs["sp"] == {
        "name": "sp-project.jd",
        "sha256": helper.digest((pilot.jobs / "sp-project.jd").read_bytes()),
    }
    enabled = json.loads((pilot.control / helper.NODE_MARKER).read_bytes())
    assert enabled["jobs"] == jobs and enabled["limits"] == helper.NODE_LIMITS
    assert prepare(pilot)["kind"] == "parent"  # enrolled with the SP, parents still prepare
    with pytest.raises((ValueError, OSError)):
        helper.enroll_jobs("min-project.jd", "ts-project.jd", "missing.jd")


@linux
def test_single_point_is_generated_on_the_verified_geometry_and_limited(pilot):
    (pilot.jobs / "sp-project.jd").write_text("0 1 project SP\n")
    helper.enroll_jobs("min-project.jd", "ts-project.jd", "sp-project.jd")
    parent, ts, output, checkpoint = _verified_child(pilot)
    prepared = sp(pilot, ts, output, checkpoint)
    assert prepared["kind"] == "sp" and prepared["source_job_id"] == "4321"
    assert prepared["input_name"] == "guess-ts-sp.inp"
    assert prepared["job_file"] == "sp-project.jd" and prepared["freeze"] is None
    text = prepared["input"]
    assert "Opt" not in text.replace("Stable=(Opt", "") and "Freq" not in text
    geometry = (Path(prepared["directory"]) / "guess-ts-sp.xyz").read_bytes()
    assert prepared["xyz_sha256"] == helper.digest(geometry)
    assert geometry.splitlines()[1] == b"guess-ts-sp"  # D279c: the stem, not a title
    assert sp(pilot, ts, output, checkpoint) == prepared  # a lost reply
    with pytest.raises(ValueError, match="different arguments"):
        sp(pilot, ts, output, "0" * 64)
    receipt = submit(pilot, prepared)
    assert receipt["state"] == "submitted"
    staged = Path(receipt["directory"])
    assert [p.name for p in staged.iterdir()] == ["guess-ts-sp.inp"]  # no checkpoint staged
    second = sp(pilot, ts, output, checkpoint, attempt="d" * 32)
    third = sp(pilot, ts, output, checkpoint, attempt="e" * 32)
    assert submit(pilot, second)["state"] == "submitted"
    with pytest.raises(ValueError, match="already started 2 single points"):
        submit(pilot, third)
    with pytest.raises(ValueError, match="started its 2 single points"):
        sp(pilot, ts, output, checkpoint, attempt="f" * 32)


@linux
def test_single_point_that_reads_the_checkpoint_gets_the_verified_one_staged(pilot):
    """D274: an SP job description whose first step reads Geom=Check gets the verified job's
    own checkpoint staged beside it under the single point's name, checked again at submit."""
    (pilot.jobs / "sp-project.jd").write_text("0 1 project SP checkpoint\n")
    helper.enroll_jobs("min-project.jd", "ts-project.jd", "sp-project.jd")
    parent, ts, output, checkpoint = _verified_child(pilot)
    prepared = sp(pilot, ts, output, checkpoint)
    assert prepared["checkpoint_name"] == "guess-ts-sp.fchk.gz"
    assert "Geom=Check Guess=Read" in prepared["input"].split("--Link1--")[0]
    assert sp(pilot, ts, output, checkpoint) == prepared  # a lost reply
    receipt = submit(pilot, prepared)
    assert receipt["state"] == "submitted"
    staged = Path(receipt["directory"])
    assert sorted(p.name for p in staged.iterdir()) == ["guess-ts-sp.fchk.gz", "guess-ts-sp.inp"]
    verified = Path(ts["directory"]) / "submission" / "guess-ts.fchk.gz"
    assert (staged / "guess-ts-sp.fchk.gz").read_bytes() == verified.read_bytes()
    # The verified checkpoint changed after the preparation: nothing is submitted.
    second = sp(pilot, ts, output, checkpoint, attempt="d" * 32)
    verified.write_bytes(gzip.compress(preopt_fixture.water_fchk("9999")))
    with pytest.raises(ValueError, match="checkpoint changed since the single point"):
        submit(pilot, second)


@linux
def test_single_point_refuses_unverifiable_sources_and_changed_files(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent, ts, output, checkpoint = _verified_child(pilot)
    with pytest.raises(ValueError, match="not enrolled the project single-point"):
        sp(pilot, ts, output, checkpoint)
    (pilot.jobs / "sp-project.jd").write_text("0 1 project SP\n")
    helper.enroll_jobs("min-project.jd", "ts-project.jd", "sp-project.jd")
    with pytest.raises(ValueError, match="TS child or an unconstrained minimum"):
        sp(pilot, parent, output, checkpoint)  # a constrained parent is a TS guess
    with pytest.raises(ValueError, match="TS child or an unconstrained minimum"):
        sp(pilot, ts, output, checkpoint, request="9" * 32)
    with pytest.raises(ValueError, match="TS child or an unconstrained minimum"):
        sp(pilot, ts, output, checkpoint, multiplicity=3)
    with pytest.raises(ValueError, match="verified output changed"):
        sp(pilot, ts, "0" * 64, checkpoint, attempt="1" * 31 + "2")
    with pytest.raises(ValueError, match="checkpoint differs"):
        sp(pilot, ts, output, "0" * 64, attempt="1" * 31 + "3")
    with pytest.raises(ValueError, match="Unexpected fields"):
        sp(pilot, ts, output, checkpoint, extra=1)
    with pytest.raises(ValueError, match="Invalid node request"):
        sp(pilot, ts, output, checkpoint, attempt=ts["attempt"])
    (pilot.jobs / "sp-project.jd").write_text("0 1 project SP moving\n")
    with pytest.raises(ValueError, match="enroll it again"):
        sp(pilot, ts, output, checkpoint, attempt="1" * 31 + "4")
    with pytest.raises(ValueError, match="sp-project.jd .*not a single point"):
        helper.enroll_jobs("min-project.jd", "ts-project.jd", "sp-project.jd")
    enroll_untested("min-project.jd", "ts-project.jd", "sp-project.jd")
    with pytest.raises(ValueError, match="not a single point"):
        sp(pilot, ts, output, checkpoint, attempt="1" * 31 + "5")
    (pilot.jobs / "sp-project.jd").write_text("1 2 project SP\n")
    enroll_untested("min-project.jd", "ts-project.jd", "sp-project.jd")
    with pytest.raises(ValueError, match="charge 1 and multiplicity 2"):
        sp(pilot, ts, output, checkpoint, attempt="1" * 31 + "6")


@linux
def test_single_point_of_an_unconstrained_minimum(pilot):
    (pilot.jobs / "sp-project.jd").write_text("0 1 project SP\n")
    helper.enroll_jobs("min-project.jd", "ts-project.jd", "sp-project.jd")
    minimum = prepare(pilot, freeze=None)
    submit(pilot, minimum)
    fchk = gzip.compress(preopt_fixture.water_fchk("4321"))
    output, checkpoint = _finish(pilot, minimum, checkpoint=fchk)
    prepared = sp(pilot, minimum, output, checkpoint)
    assert prepared["input_name"] == "guess-sp.inp" and prepared["source_job_id"] == "4321"


# ---------- D302, T-SSH-57: a parent freezes up to four bonds, angles or dihedrals ----------
# Hydrogen peroxide, H-O-O-H, skewed: two O-H bonds and the dihedral are well defined; a
# fifth atom on the O-O axis makes a linear angle and a dihedral with three atoms in a line,
# a sixth just off it (an O-O-F angle of 179.7°) a dihedral with three atoms nearly so.
PEROXIDE = (
    "6\nperoxide guess\nO 0 0 0\nO 1.45 0 0\nH -0.3 0.92 0\nH 1.75 0.3 0.87\nCl 3.45 0 0\n"
    "F 3.45 0.01 0\n"
)


@linux
def test_parent_freezes_two_bonds_and_a_dihedral_in_the_order_given(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    (pilot.root / "geometries/peroxide.xyz").write_text(PEROXIDE)
    freeze = [[1, 3], [2, 4], [3, 1, 2, 4]]
    prepared = prepare(pilot, geometry="peroxide.xyz", freeze=freeze)
    assert prepared["freeze"] == freeze and "freeze_distance" not in prepared
    text = prepared["input"]
    assert "Opt=(Tight,ModRedundant)" in text
    assert "\n\nB 1 3 F\nB 2 4 F\nD 3 1 2 4 F\n\n" in text
    steps = helper.linked_steps(text)
    assert [n for n, step in enumerate(steps) if " F\n" in step] == [3]  # the optimization
    assert prepare(pilot, geometry="peroxide.xyz", freeze=freeze) == prepared  # a lost reply
    with pytest.raises(ValueError, match="different arguments"):  # another order
        prepare(pilot, geometry="peroxide.xyz", freeze=[[2, 4], [1, 3], [3, 1, 2, 4]])
    angle = prepare(pilot, attempt="4" * 32, geometry="peroxide.xyz", freeze=[[3, 1, 2]])
    assert "\n\nA 3 1 2 F\n\n" in angle["input"]


@linux
@pytest.mark.parametrize(
    ("freeze", "message"),
    [
        ([[1, 3], [2, 4], [3, 1, 2, 4], [1, 2], [3, 1, 2]], "Invalid freeze: name 1 to 4"),
        ([], "Invalid freeze"),
        ([[1, 3], [3, 1]], "Name each frozen coordinate once"),
        ([[3, 1, 2, 4], [4, 2, 1, 3]], "Name each frozen coordinate once"),
        ([[1, 2, 5]], "angle must not be linear"),
        ([[3, 1, 2, 5]], "collinear"),
        ([[5, 2, 1, 3]], "collinear"),
        ([[1, 2, 3, 4, 5]], "Invalid freeze"),
        ([[1, 1]], "Invalid freeze"),
        ([[1, 7]], "atom numbers"),
        ([[3, 1, 2, 6]], "must not lie in a line"),
        ([[True, 2]], "Invalid freeze"),
        ([[1.0, 2]], "Invalid freeze"),
        ([[0, 2]], "Invalid freeze"),
        ([1, 2], "Invalid freeze"),
        ([["1", "2"]], "Invalid freeze"),
        ("B 1 2 F", "Invalid freeze"),
        (None, "Invalid freeze"),
    ],
)
def test_parent_freeze_outside_the_rules_is_refused(pilot, freeze, message):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    (pilot.root / "geometries/peroxide.xyz").write_text(PEROXIDE)
    fields = {
        "operation": "prepare_node",
        "request": "3" * 32,
        "attempt": "2" * 32,
        "geometry": "peroxide.xyz",
        "charge": 0,
        "multiplicity": 1,
        "freeze": freeze,
    }
    with pytest.raises(ValueError, match=message):
        helper.dispatch(fields, pilot.policy)
    assert not (pilot.control / ("node-" + "2" * 32 + ".done")).exists()
    assert not (pilot.root / ("node-" + "2" * 32)).exists()  # refused before the builder runs
    assert _calls(pilot.home / "generator-calls") == []


@linux
def test_the_one_pair_of_before_d302_is_refused_on_the_wire(pilot):
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    with pytest.raises(ValueError, match="Unexpected fields"):
        prepare(pilot, freeze=None, freeze_distance=[1, 3])


def _as_before_d302(pilot, prepared):
    """Rewrite a receipt as a helper before D302 stored it: its one pair as freeze_distance."""
    path = pilot.control / ("node-" + prepared["attempt"] + ".done")
    record = json.loads(path.read_bytes())
    freeze = record.pop("freeze")
    record["freeze_distance"] = freeze[0] if freeze else None
    helper.atomic_write(path, json.dumps(record).encode())


@linux
def test_a_parent_prepared_before_d302_reads_as_its_one_frozen_bond(pilot):
    """A215: a receipt with freeze_distance still submits, starts its TS child and refuses
    its single point, as the frozen bond it names."""
    (pilot.jobs / "sp-project.jd").write_text("0 1 project SP\n")
    helper.enroll_jobs("min-project.jd", "ts-project.jd", "sp-project.jd")
    parent = prepare(pilot)
    _as_before_d302(pilot, parent)
    assert helper.frozen_coordinates({"freeze_distance": [1, 3]}) == [[1, 3]]
    assert helper.frozen_coordinates({"freeze_distance": None}) is None
    assert helper.frozen_coordinates({"freeze": None, "freeze_distance": [1, 3]}) is None
    assert helper.prepared_node(pilot.control, parent["attempt"])["freeze"] == [[1, 3]]
    assert prepare(pilot) == parent  # the lost reply reads the old receipt the same way
    assert submit(pilot, parent)["state"] == "submitted"
    output, checkpoint = _finish(pilot, parent)
    ts = child(pilot, parent, output, checkpoint)
    assert ts["freeze"] == [[1, 3]] and "freeze_distance" not in ts
    with pytest.raises(ValueError, match="TS child or an unconstrained minimum"):
        sp(pilot, parent, output, checkpoint)
    loose = prepare(pilot, attempt="4" * 32, freeze=None)
    _as_before_d302(pilot, loose)
    assert status(pilot, loose)["state"] == "prepared"
    assert helper.prepared_node(pilot.control, loose["attempt"])["freeze"] is None
    with pytest.raises(ValueError, match="constrained parent"):
        child(pilot, loose, output, checkpoint, attempt="9" * 32)


# ---------- D320c-d: the Saga lease and the receipt's IDs (T-SSH-69, T-SSH-70) ----------

PC_B = {"computer": "b" * 32, "name": "PC-B", "investigation": "e" * 32}


def lease(pilot, operation, by=None, **fields):
    request = {"operation": operation, **({"by": by} if by else {}), **fields}
    if operation in ("take_lease", "release_lease"):  # the person's, signed by the keeper
        enabled = json.loads((pilot.control / helper.NODE_MARKER).read_bytes())
        payload = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
        request["signature"] = hmac.digest(bytes.fromhex(enabled["key"]), payload, "sha256").hex()
    return helper.dispatch(request, pilot.policy)


@linux
def test_one_computer_at_a_time_holds_an_investigations_lease(pilot, monkeypatch):
    """T-SSH-69, D320c: the first act takes a free lease, the holder's acts renew it, another
    computer is refused inside the submission lock until Take over (at once once lapsed, with
    `force` before), and a released lease goes to the next computer that acts."""
    clock = [1_000_000]
    monkeypatch.setattr(helper, "lease_clock", lambda: clock[0])
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    first = prepare(pilot)  # PC-A's first act takes the free lease
    [held] = lease(pilot, "lease_status", investigation="e" * 32)["leases"]
    assert held["name"] == "PC-A" and held["taken"] == held["renewed"] == clock[0]
    assert held["lapsed"] is False and held["released"] is None
    clock[0] += 3600
    assert status(pilot, first)["state"] == "prepared"  # renewed by the holder's own read
    with pytest.raises(ValueError, match=r"followed by PC-A \(last look .*Take over here"):
        helper.dispatch({**_status_request(first), "by": PC_B}, pilot.policy)
    for operation in ("renew_lease", "release_lease"):
        with pytest.raises(ValueError, match="followed by PC-A|does not hold"):
            lease(pilot, operation, PC_B)
    with pytest.raises(ValueError, match="followed by PC-A"):
        lease(pilot, "take_lease", PC_B, force=False)  # not lapsed: the warning, then force
    with pytest.raises(ValueError, match="does not name the computer"):
        helper.dispatch({**_status_request(first), "by": {**PC_B, "computer": "B"}}, pilot.policy)
    with pytest.raises(ValueError, match="Unexpected fields for take_lease"):
        helper.dispatch({"operation": "take_lease", "by": PC_B, "force": True}, pilot.policy)

    clock[0] += helper.LEASE_LAPSE  # PC-A sleeps: its lease lapses
    with pytest.raises(ValueError, match="that lease has lapsed.*Take over"):
        helper.dispatch({**_status_request(first), "by": PC_B}, pilot.policy)
    taken = lease(pilot, "take_lease", PC_B, force=False)  # lapsed: offered at once
    assert taken["lease"]["name"] == "PC-B" and taken["previous"]["name"] == "PC-A"
    with pytest.raises(ValueError, match="followed by PC-B"):
        submit(pilot, first)  # PC-A wakes up: refused before anything is staged
    assert not _calls(pilot.home / "wrapper-calls")
    assert lease(pilot, "renew_lease", PC_B)["lease"]["renewed"] == clock[0]

    # Hand over on PC-B releases; PC-A acts again only after its Take over (recovery, D320d)
    assert lease(pilot, "release_lease", PC_B)["lease"]["released"] == clock[0]
    with pytest.raises(ValueError, match="handed over by PC-B.*Take over"):
        submit(pilot, first)
    assert not _calls(pilot.home / "wrapper-calls")
    assert lease(pilot, "take_lease", BY, force=False)["previous"] is None
    assert submit(pilot, first)["state"] == "submitted"
    back = lease(pilot, "lease_status", investigation="e" * 32)["leases"][0]
    assert back["name"] == "PC-A" and back["released"] is None
    # forced past an unlapsed lease: the person's confirmed Take over
    assert lease(pilot, "take_lease", PC_B, force=True)["previous"]["name"] == "PC-A"

    # D320f: a playground's lease names it, and its parent's status shows where its jobs run
    playground = {**BY, "investigation": "f" * 32, "playground": "Try B", "parent": "e" * 32}
    lease(pilot, "renew_lease", playground)
    found = lease(pilot, "lease_status", investigation="e" * 32)["leases"]
    assert {(f["investigation"], f["playground"]) for f in found} == {
        ("e" * 32, None), ("f" * 32, "Try B")
    }  # fmt: skip
    assert len(lease(pilot, "lease_status")["leases"]) == 2  # every lease, for Stop all
    # a damaged lease is a lapsed one of an unknown computer: Take over, never through
    (pilot.control / ("lease-" + "f" * 32 + ".json")).write_text("{")
    with pytest.raises(ValueError, match="an unknown computer.*lapsed"):
        lease(pilot, "renew_lease", playground)
    assert lease(pilot, "take_lease", playground, force=False)["lease"]["name"] == "PC-A"


def _status_request(prepared):
    return {"operation": "node_status", "attempt": prepared["attempt"],
            "revision": prepared["revision"]}  # fmt: skip


@linux
def test_receipts_name_the_investigation_and_node_and_are_listed(pilot):
    """T-SSH-70, D320d: the claim and receipt keep two opaque IDs; an older receipt without
    them still reads; node_attempts lists one investigation's claimed jobs, read only."""
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    node = "d" * 32
    first = prepare(pilot)
    second = prepare(pilot, attempt="4" * 32)
    with pytest.raises(ValueError, match="does not name the computer"):
        helper.node_operation(_status_request(first), pilot.policy)
    submitted = helper.dispatch(
        {**_signed_submit(pilot, first), "by": {**BY, "node": node}}, pilot.policy
    )
    assert submitted["state"] == "submitted" and "node" not in submitted
    paths = helper.node_paths(pilot.control, first["attempt"])
    stored = json.loads(paths["receipt"].read_bytes())
    assert (stored["investigation"], stored["node"], stored["job_id"]) == ("e" * 32, node, "4321")
    assert json.loads(paths["submit_claim"].read_bytes())["node"] == node
    older = {k: stored[k] for k in ("state", "job_id", "detail")}
    helper.atomic_write(paths["receipt"], json.dumps(older).encode())
    assert helper.saved_outcome(paths["receipt"], paths["submit_claim"])["job_id"] == "4321"
    assert status(pilot, first)["job_id"] == "4321"  # older receipts stay readable
    helper.atomic_write(paths["receipt"], json.dumps(stored).encode())

    [listed] = lease(pilot, "node_attempts", investigation="e" * 32)["attempts"]
    assert listed["attempt"] == first["attempt"] and listed["node"] == node
    assert (listed["state"], listed["job_id"], listed["receipt"]) == ("submitted", "4321", True)
    assert listed["input"] == "kept" and listed["record"]["revision"] == first["revision"]
    assert listed["directory"] == first["directory"]
    assert second["attempt"] not in json.dumps(listed)  # prepared, never claimed: not listed
    assert lease(pilot, "node_attempts", investigation="f" * 32)["attempts"] == []
    (Path(first["directory"]) / "guess.inp").write_text("changed\n")
    assert lease(pilot, "node_attempts", investigation="e" * 32)["attempts"][0]["input"] == (
        "changed"
    )


@linux
def test_a_job_whose_receipt_is_missing_is_never_called_not_submitted(pilot, monkeypatch):
    """T-SSH-79, D345: the receipt cannot be written after Slurm took the job, so the answer is
    uncertain and names it; the bare claim says `under way` while it is fresh, then `claimed`;
    and nothing is submitted a second time."""
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    prepared = prepare(pilot)
    paths = helper.node_paths(pilot.control, prepared["attempt"])
    write, runs, run = helper.atomic_write, [], helper.scheduler_output

    def full(path, data):
        if path == paths["receipt"]:
            raise OSError(122, "Disk quota exceeded")
        write(path, data)

    monkeypatch.setattr(helper, "scheduler_output", lambda *a: (runs.append(a), run(*a))[1])
    monkeypatch.setattr(helper, "atomic_write", full)
    answer = submit(pilot, prepared)
    assert (answer["state"], answer["job_id"]) == ("uncertain", None)
    assert answer["detail"].startswith("Slurm accepted the job as 4321, so it may be waiting or")
    assert "could not be written (Disk quota exceeded)" in answer["detail"]
    refused = helper.without_receipt({"job_id": None, "detail": "It printed no."}, OSError("no"))
    assert refused["state"] == "uncertain" and refused["detail"].startswith("It printed no. The")
    monkeypatch.setattr(helper, "atomic_write", write)
    for age, detail in ((0, helper.UNDER_WAY), (helper.SUBMISSION_TAKES + 60, helper.CLAIMED)):
        claimed = paths["submit_claim"].stat().st_mtime - age
        os.utime(paths["submit_claim"], (claimed, claimed))
        for ask in (status, submit):
            found = ask(pilot, prepared)
            assert (found["state"], found["detail"]) == ("uncertain", detail)
    assert len(runs) == 1


def _signed_submit(pilot, prepared):
    request = {"operation": "submit_node", "attempt": prepared["attempt"],
               "revision": prepared["revision"], **helper.RESOURCES}  # fmt: skip
    enabled = json.loads((pilot.control / helper.NODE_MARKER).read_bytes())
    payload = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
    request["signature"] = hmac.digest(bytes.fromhex(enabled["key"]), payload, "sha256").hex()
    return request
