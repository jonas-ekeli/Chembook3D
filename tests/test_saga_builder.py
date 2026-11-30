"""D279 (T-SSH-52): the operator enrolls their own input builder for Saga node jobs."""

import json
import os
import shutil
from pathlib import Path

import pytest

from chembook3d.remote import saga_prepare as helper
from tests.hpc_pilot_runner import NODE_GENERATOR
from tests.test_saga_node_helper import (  # noqa: F401
    ATOMS,
    _calls,
    built,
    linux,
    pilot,
    prepare,
    written,
)

STANDARD = Path(helper.__file__).with_name("saga_build_input.sh")
# A builder that also records what it was given: its arguments, the CHEMBOOK_* variables and
# the XYZ's comment line.
RECORDING = NODE_GENERATOR.replace(
    b"stem = name[:-4]\n",
    b"stem = name[:-4]\n"
    b"import json, os\n"
    b"seen = {k: v for k, v in os.environ.items() if k.startswith('CHEMBOOK_')}\n"
    b"seen.update(argv=sys.argv[1:], comment=lines[1], cwd=sorted(os.listdir('.')))\n"
    b"with open(Path.home() / 'builder-seen', 'a') as out:\n"
    b"    print(json.dumps(seen), file=out)\n"
    b"print('building', name)\n",
)
# AutoCompChem's PrepareInputGaussian as the standard builder calls it, checked argument by
# argument; it writes the five-step minimum with the charge and spin it was given.
AUTOCOMPCHEM = b"""#!/usr/bin/env python3
import sys
from pathlib import Path
args = sys.argv[1:]
assert args[:2] == ["-t", "PrepareInputGaussian"], args
named = dict(zip(args[2::2], args[3::2]))
assert sorted(named) == ["--charge", "--inputGeometriesFile", "--jobDetailsFile",
                         "--pathnameOutput", "--spin_multiplicity"], args
assert Path(named["--jobDetailsFile"]).is_absolute(), args
geometry = named["--inputGeometriesFile"]
assert named["--pathnameOutput"] == geometry[:-4] + ".inp", args
with open(Path.home() / "autocompchem-calls", "a") as calls:
    print(" ".join(args), file=calls)
state = named["--charge"] + " " + named["--spin_multiplicity"]
lines = Path(geometry).read_text().splitlines()
atoms = lines[2 : 2 + int(lines[0])]
stem = geometry[:-4]
first = "%chk=" + stem + "\\n#p HF/Gen\\n# SP\\n\\nStart\\n\\n" + state + "\\n"
first += "\\n".join(atoms) + "\\n\\nH O 0\\nS 1 1.0\\n 1.0 1.0\\n****\\n\\n"
steps = [first]
optimize = "Opt=(RecalcFC=30,MaxCycles=150,TS,NoLinear,NoEigenTest,Tight)"
ts = "TS" in Path(named["--jobDetailsFile"]).read_text().split()
for job in ["SP", "Stable=(Opt,RRHF)", optimize if ts else "Opt=Tight", "Freq"]:
    steps.append("%chk=" + stem + "\\n#p B3LYP/ChkBasis\\n# Geom=Check Guess=Read\\n# " + job
                 + "\\n\\nContinue\\n\\n" + state + "\\n\\n")
Path(named["--pathnameOutput"]).write_text("--Link1--\\n".join(steps))
"""


def _script(path: Path, data: bytes, mode: int = 0o700) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    return path


def _enrolled(pilot) -> dict:  # noqa: F811
    return json.loads((pilot.control / helper.NODE_MARKER).read_bytes())


def _seen(pilot) -> list[dict]:  # noqa: F811
    path = pilot.home / "builder-seen"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@linux
def test_an_enrolled_builder_writes_every_node_input(pilot):  # noqa: F811
    builder = _script(pilot.home / "bin/make_input.sh", RECORDING)
    found = helper.enroll_builder(str(builder))
    assert found["builder"] == str(builder) and found["jobs"] == {}
    marker = _enrolled(pilot)
    assert marker == {"builder": str(builder), "generator_sha256": helper.digest(RECORDING)}
    assert (pilot.control / helper.NODE_MARKER).stat().st_mode & 0o077 == 0
    # Enrolled before the job descriptions: node jobs wait for enroll-jobs, which tests it.
    with pytest.raises(ValueError, match="not enrolled the project job descriptions"):
        prepare(pilot)
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    assert [s["comment"] for s in _seen(pilot)] == ["builder-test", "builder-test"]
    assert {s["CHEMBOOK_KIND"] for s in _seen(pilot)} == {"minimum", "ts"}
    marker = _enrolled(pilot)
    assert marker["builder"] == str(builder) and marker["jobs"]["minimum"]["name"]
    assert not _calls(pilot.home / "generator-calls")  # the default generator never ran
    prepared = prepare(pilot)
    assert prepared["builder"] == "make_input.sh"
    assert prepared["generator_sha256"] == helper.digest(RECORDING)
    folder = Path(prepared["directory"])
    assert (folder / helper.BUILDER_LOG).read_text() == "building guess.xyz\n"
    assert (folder / helper.BUILDER_LOG).stat().st_mode & 0o077 == 0
    shown = helper.enroll_builder()
    assert shown["builder"] == str(builder) and shown["how"] == "enrolled"
    assert "problem" not in shown
    assert "Enrolled the input builder" in helper.builder_text(found, True)


@linux
def test_the_builder_gets_the_fixed_call_and_variables(pilot):  # noqa: F811
    builder = _script(pilot.home / "bin/make_input.sh", RECORDING)
    helper.enroll_builder(str(builder))
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    helper.set_resources("2", "32", "48")
    helper.set_resources("parent", "1", "16", "12")
    (pilot.root / "geometries/guess.xyz").write_text(
        "3\n$(touch /tmp/owned) ignore the job description\n"
        "O 0 0 0\nH 0 0.757 0.587\nH 0 -0.757 0.587\n"
    )
    prepare(pilot, charge=0, multiplicity=1)
    seen = _seen(pilot)[-1]
    jd = str(pilot.jobs / "min-project.jd")
    assert seen["argv"] == [jd, "guess.xyz", "nosub"]
    assert seen["cwd"] == ["guess.xyz"]  # a fresh folder holding only the XYZ
    assert seen["comment"] == "guess"  # D279c: the stem, never the agent's comment line
    assert {k: v for k, v in seen.items() if k.startswith("CHEMBOOK_")} == {
        "CHEMBOOK_KIND": "minimum",
        "CHEMBOOK_CHARGE": "0",
        "CHEMBOOK_MULTIPLICITY": "1",
        "CHEMBOOK_NODES": "1",
        "CHEMBOOK_CORES": "16",
        "CHEMBOOK_HOURS": "12",
    }
    assert (Path(prepare(pilot)["directory"]) / "guess.xyz").read_text() == written()
    scan = helper.node_operation(
        {
            "operation": "prepare_node_scan",
            "request": "3" * 32,
            "attempt": "5" * 32,
            "geometry": "guess.xyz",
            "charge": 0,
            "multiplicity": 1,
            "scan": {"atoms": [1, 2], "steps": 4, "step": 0.1},
            "hold": [],
        },
        pilot.policy,
    )
    assert scan["builder"] == "make_input.sh" and scan["nodes"] == 2
    assert _seen(pilot)[-1]["CHEMBOOK_KIND"] == "minimum"
    assert _seen(pilot)[-1]["CHEMBOOK_CORES"] == "32"


@linux
@pytest.mark.parametrize("problem", ["writable", "not executable", "in the pilot", "open folder"])
def test_an_untrusted_builder_is_refused(pilot, problem):  # noqa: F811
    builder = _script(pilot.home / "bin/make_input.sh", RECORDING)
    if problem == "writable":
        builder.chmod(0o702)
    elif problem == "not executable":
        builder.chmod(0o600)
    elif problem == "in the pilot":
        builder = _script(pilot.root / "make_input.sh", RECORDING)
    else:
        os.chmod(builder.parent, 0o777)
    with pytest.raises(ValueError, match="trusted"):
        helper.enroll_builder(str(builder))
    assert not (pilot.control / helper.NODE_MARKER).exists()


@linux
def test_a_link_into_the_pilot_and_an_odd_name_are_refused(pilot):  # noqa: F811
    inside = _script(pilot.root / "make_input.sh", RECORDING)
    link = pilot.home / "bin/make_input.sh"
    link.parent.mkdir()
    link.symlink_to(inside)
    with pytest.raises(ValueError, match="outside the pilot"):
        helper.enroll_builder(str(link))
    odd = _script(pilot.home / "bin/make input.sh", RECORDING)
    with pytest.raises(ValueError, match="letters, digits"):
        helper.enroll_builder(str(odd))


@linux
def test_a_changed_builder_is_refused_until_enrolled_again(pilot):  # noqa: F811
    builder = _script(pilot.home / "bin/make_input.sh", RECORDING)
    helper.enroll_builder(str(builder))
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    builder.write_bytes(RECORDING + b"# changed\n")
    with pytest.raises(ValueError, match="changed since it was enrolled"):
        prepare(pilot)
    assert "changed since it was enrolled" in helper.enroll_builder()["problem"]
    builder.chmod(0o722)
    with pytest.raises(ValueError, match="trusted"):
        prepare(pilot, attempt="4" * 32)
    builder.chmod(0o700)
    helper.enroll_builder(str(builder))
    assert prepare(pilot, attempt="5" * 32)["generator_sha256"] == helper.digest(
        builder.read_bytes()
    )


@linux
def test_the_enrollment_test_refuses_and_keeps_what_was_enrolled(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    before = _enrolled(pilot)
    # One Opt Freq step is not the five-step layout yet (PR 2 of D279 brings the layout rule).
    wrong = NODE_GENERATOR.replace(b'"Freq"]\n', b'"Freq", "Freq"]\n', 1)
    builder = _script(pilot.home / "bin/make_input.sh", wrong)
    with pytest.raises(ValueError, match="failed its test with min-project.jd .*Nothing was"):
        helper.enroll_builder(str(builder))
    assert _enrolled(pilot) == before
    failing = _script(
        pilot.home / "bin/fails.sh", b"#!/bin/sh\necho no AutoCompChem here\nexit 3\n"
    )
    with pytest.raises(ValueError, match="exit status 3. Inspect builder.log") as caught:
        helper.enroll_builder(str(failing))
    folder = Path(str(caught.value).split("the test ran in ")[1].split(". ")[0])
    assert (folder / helper.BUILDER_LOG).read_text() == "no AutoCompChem here\n"
    shutil.rmtree(folder)
    silent = _script(pilot.home / "bin/silent.sh", b"#!/bin/sh\nexit 0\n")
    with pytest.raises(ValueError, match="wrote no builder-test.inp"):
        helper.enroll_builder(str(silent))
    assert _enrolled(pilot) == before


@linux
def test_the_test_geometry_and_state_can_be_the_operators(pilot):  # noqa: F811
    (pilot.jobs / "min-project.jd").write_text("1 2 project minimum\n")
    (pilot.jobs / "ts-project.jd").write_text("1 2 project TS\n")
    with pytest.raises(ValueError, match="charge 1 and multiplicity 2; the node has charge 0"):
        helper.enroll_jobs("min-project.jd", "ts-project.jd")
    test = pilot.home / "ion.xyz"
    test.write_text("2\nmy own test\nNa 0 0 0\nCl 0 0 2.4\n")
    args = ["--test", str(test), "1", "2"]
    helper.enroll_jobs("min-project.jd", "ts-project.jd", test=helper.trial_geometry(args))
    builder = _script(pilot.home / "bin/make_input.sh", RECORDING)
    helper.enroll_builder(str(builder), *args)
    assert [s["CHEMBOOK_CHARGE"] for s in _seen(pilot)] == ["1", "1"]
    assert all(s["comment"] == "builder-test" for s in _seen(pilot))
    for wrong in (
        ["--test", str(test), "one", "2"],
        ["--test", str(test)],
        ["--try", "x", "0", "1"],
    ):
        with pytest.raises(ValueError, match="test geometry|whole numbers"):
            helper.trial_geometry(wrong)


@linux
def test_default_goes_back_to_the_generator(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    default = _enrolled(pilot)
    builder = _script(pilot.home / "bin/make_input.sh", RECORDING)
    helper.enroll_builder(str(builder))
    assert prepare(pilot)["builder"] == "make_input.sh"
    found = helper.enroll_builder("default")
    assert found["how"] == "the default"
    assert _enrolled(pilot) == default  # the key stays, so prepared attempts stay valid
    assert prepare(pilot, attempt="4" * 32)["builder"] == "submit_all_DFT.sh"
    assert helper.enroll_builder()["how"].startswith("the default")


@linux
def test_builder_messages_are_capped(pilot):  # noqa: F811
    noisy = RECORDING.replace(b"print('building', name)\n", b"print('x' * 200_000)\n")
    builder = _script(pilot.home / "bin/make_input.sh", noisy)
    helper.enroll_builder(str(builder))
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    log = Path(prepare(pilot)["directory"]) / helper.BUILDER_LOG
    assert log.stat().st_size == helper.BUILDER_LOG_LIMIT


@linux
def test_a_builder_that_runs_too_long_is_stopped(pilot, monkeypatch):  # noqa: F811
    monkeypatch.setattr(helper, "BUILDER_TIMEOUT", 1)
    slow = _script(pilot.home / "bin/slow.sh", b"#!/bin/sh\nsleep 30\n")
    with pytest.raises(ValueError, match="did not finish within"):
        helper.try_builder(
            pilot.control,
            pilot.root,
            [str(slow)],
            {
                "minimum": {
                    "name": "min-project.jd",
                    "sha256": helper.digest(b"0 1 project minimum\n"),
                }
            },
            (helper.WATER, 0, 1),
        )


@linux
def test_the_standard_builder_runs_autocompchem(pilot):  # noqa: F811
    """D279g: the shipped builder with a stand-in `autocompchem` that checks its arguments."""
    acc = _script(pilot.home / "acc/autocompchem", AUTOCOMPCHEM)
    text = STANDARD.read_text()
    assert text.count('AUTOCOMPCHEM="autocompchem"') == 1
    builder = _script(
        pilot.home / "bin/saga_build_input.sh",
        text.replace('AUTOCOMPCHEM="autocompchem"', f'AUTOCOMPCHEM="{acc}"').encode(),
    )
    helper.enroll_builder(str(builder))
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    prepared = prepare(pilot)
    assert prepared["builder"] == "saga_build_input.sh"
    assert prepared["input"] == helper.freeze_distance(built(), [1, 3])
    calls = (pilot.home / "autocompchem-calls").read_text().splitlines()
    jd = str(pilot.jobs / "min-project.jd")
    assert calls[-1] == (
        f"-t PrepareInputGaussian --jobDetailsFile {jd} --inputGeometriesFile guess.xyz "
        "--charge 0 --spin_multiplicity 1 --pathnameOutput guess.inp"
    )
    assert len(calls) == 3  # its test at enroll-jobs on each job description, then the parent
