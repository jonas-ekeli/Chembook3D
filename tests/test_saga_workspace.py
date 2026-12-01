"""D281 (T-SSH-54): the operator names the Saga work folder and moves node jobs to a new one
with `init NEW_FOLDER --switch`."""

import json
from pathlib import Path

import pytest

from chembook3d.remote import saga_access
from chembook3d.remote import saga_prepare as helper
from tests.test_saga_budget import slurm, stamp  # noqa: F401
from tests.test_saga_node_helper import XYZ, linux, pilot, prepare, submit  # noqa: F401


def _workspace(pilot, name):  # noqa: F811
    folder = pilot.root.parent / name
    folder.mkdir()
    return folder


@linux
def test_init_takes_a_freely_named_empty_folder_only(pilot, monkeypatch):  # noqa: F811
    (pilot.control / helper.MARKER).unlink()
    monkeypatch.setattr(helper, "__file__", str(Path(helper.__file__)))
    with pytest.raises(ValueError, match="work folder itself"):
        helper.init(str(_workspace(pilot, "ru.cycle")))
    busy = _workspace(pilot, "results")
    (busy / "run1.out").write_text("the operator's own file\n")
    with pytest.raises(ValueError, match="new, empty folder: results already holds files"):
        helper.init(str(busy))
    root = helper.init(str(_workspace(pilot, "ru-cycle")))
    assert root.name == "ru-cycle" and (root / "geometries").is_dir()
    policy = json.loads((pilot.control / helper.MARKER).read_bytes())
    assert policy["work_root"] == str(root) and policy["node_only"] is True
    with pytest.raises(ValueError, match="init NEW_FOLDER --switch"):
        helper.init(str(_workspace(pilot, "another")))


@linux
def test_switch_waits_for_running_jobs_then_moves_the_enrollment(pilot, slurm):  # noqa: F811
    assert helper.BUDGET_FILE in helper.WORKSPACE_FILES
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    helper.set_budget()
    parent = prepare(pilot)
    assert submit(pilot, parent)["state"] == "submitted"
    target = _workspace(pilot, "ru-cycle")
    with pytest.raises(ValueError, match="still queued or running"):
        helper.switch(str(target))
    with pytest.raises(ValueError, match="enrolled now"):
        helper.switch(str(pilot.root))
    start = helper.parse_local(helper.read_budget(pilot.control)["renewed"])
    slurm["sacct"] = f"COMPLETED|{stamp(start)}|{stamp(start + 600)}\n"
    old_marker = (pilot.control / helper.NODE_MARKER).read_bytes()
    moved = helper.switch(str(target))
    assert moved["new"] == str(target) and moved["old"] == str(pilot.root)
    # The old folder and its results stay; its enrollment files are kept, not deleted.
    assert (pilot.root / ("node-" + parent["attempt"])).is_dir()
    retired = Path(moved["retired"])
    assert retired.name == "retired-" + pilot.policy["attempt"]
    assert (retired / helper.NODE_MARKER).read_bytes() == old_marker
    assert (retired / helper.BUDGET_FILE).exists() and (retired / helper.MARKER).exists()
    assert helper.read_budget(pilot.control) is None
    policy = json.loads((pilot.control / helper.MARKER).read_bytes())
    assert set(policy) == helper.NODE_ONLY and policy["work_root"] == str(target)
    # The builder stays enrolled; the job descriptions are enrolled again for the new folder.
    kept = json.loads((pilot.control / helper.NODE_MARKER).read_bytes())
    assert set(kept) == {"generator_sha256"}
    with pytest.raises(ValueError, match="not enrolled the project job descriptions"):
        helper.node_operation({"operation": "node_budget"}, policy)
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    (target / "geometries/guess.xyz").write_text(XYZ)
    pilot.policy = policy
    again = prepare(pilot, attempt="5" * 32, request="6" * 32)
    assert again["directory"] == str(target / ("node-" + "5" * 32))


@linux
def test_switch_needs_a_new_empty_folder(pilot):  # noqa: F811
    busy = _workspace(pilot, "results")
    (busy / "run1.out").write_text("the operator's own file\n")
    with pytest.raises(ValueError, match="already holds files"):
        helper.switch(str(busy))
    assert json.loads((pilot.control / helper.MARKER).read_bytes()) == pilot.policy


def test_the_keeper_and_app_accept_any_folder_name_the_helper_does():
    pattern = saga_access.WORKSPACE
    assert helper.WORKSPACE_NAME.pattern == pattern
    for name in ("chembook3d-pilot", "ru-cycle", "Ru_CAAC_2026"):
        assert helper.WORKSPACE_NAME.fullmatch(name)
    for name in ("ru.cycle", "-lead", "a/b", ""):
        assert not helper.WORKSPACE_NAME.fullmatch(name)
