"""A CREST conformer search of a node (D318d, A233, FR-LOC-26, T-LOC-63). The worker runs a
stand-in `crest` that writes a small ensemble and logs the headings the real one prints; the
real CREST is not needed (the trial of 2026-12-17 ran the release with g-xTB by hand)."""

import json
import sys
from pathlib import Path

import pytest

from chembook3d import local_tools
from tests.test_import import TS, commit, fixture, named, upload
from tests.test_local_gxtb import fake_gxtb  # noqa: F401 - the fixture
from tests.test_local_jobs import (  # noqa: F401 - the fixtures
    finished,
    folder_of,
    no_worker_left,
    stub_tools,
    wait_for,
)

# The stand-in crest: tests/fake_crest.py, started through a launcher script.
POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="CREST runs on Linux only")


@pytest.fixture
def fake_crest(tmp_path, monkeypatch, stub_tools):  # noqa: F811
    program = tmp_path / "crest"
    script = Path(__file__).with_name("fake_crest.py")
    program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    program.chmod(0o755)
    monkeypatch.setenv("CHEMBOOK3D_CREST", str(program))
    return program


@pytest.fixture
def ts(open_client) -> dict:
    """A TS node whose frequency job was run in THF (the solvent ALPB knows as `thf`)."""
    plan = upload(open_client, TS, fixture(TS))
    node_id = commit(open_client, plan, **named(plan))["node_id"]
    return open_client.get(f"/api/nodes/{node_id}").json()


def start(client, node_id, **body):
    return client.post("/api/conformer-search", json={"node_id": node_id, **body})


def log_of(client, job_id) -> str:
    folder = folder_of(client) / "local-jobs" / job_id / "crest"
    return (folder / "crest.out").read_text(encoding="utf-8")


@POSIX_ONLY
def test_conformer_search_runs_crest_and_opens_the_ensemble_in_the_import_preview(
    open_client,
    ts,
    fake_crest,
    fake_gxtb,  # noqa: F811
):
    # T-LOC-63: GFN2-xTB with the node's solvent, then g-xTB through a TOML level
    client = open_client
    plan = client.get("/api/conformer-search/plan", params={"node_id": ts["id"]}).json()
    assert [(w["value"], w["available"]) for w in plan["where"]] == [
        ("local", True),
        ("cloud", False),
    ]
    gfn2, gxtb = plan["levels"]
    assert gfn2["solvent"] == "thf" and "ALPB(thf)" in gfn2["solvent_note"]
    assert gxtb["solvent"] is None and gxtb["local_available"] and plan["window"] == 6

    started = start(client, ts["id"], where="local", window=4.5)
    assert started.status_code == 200, started.text
    job_id = started.json()["job"]["id"]
    assert started.json()["where"] == "local"
    job = wait_for(client, job_id, finished)
    assert job["status"] == "converged", job
    # nothing is imported by itself: the ensemble is offered
    assert job["nothing_to_import"] and not job["importable"] and not job.get("imported")
    assert client.post(f"/api/local/jobs/{job_id}/import").status_code == 422
    command = [line for line in log_of(client, job_id).splitlines() if line.startswith(" $ crest")][
        0
    ]
    uhf = ts["multiplicity"] - 1
    assert (
        f"--gfn2 --alpb thf --chrg {ts['charge']} --uhf {uhf} --ewin 4.5 -T {job['cores']}"
        in command
    )
    kept = sorted(p.name for p in (folder_of(client) / "local-jobs" / job_id / "crest").iterdir())
    assert kept == ["crest.energies", "crest.out", "crest_conformers.xyz", "start.xyz"]
    assert job["result"]["conformer_search"]["conformers"] == 3
    assert job["ensemble_path"].endswith("crest_conformers.xyz")
    # the preview of FR-IMP-10 lists the three conformers
    ensemble = client.get(f"/api/local/jobs/{job_id}/ensemble")
    assert ensemble.status_code == 200
    preview = upload(client, "TS CREST.xyz", ensemble.text)
    assert len(preview["ensemble"]["conformers"]) == 3

    # g-xTB: gas phase, CREST's TOML level runs the g-xTB build's xtb with --gxtb
    job_id = start(client, ts["id"], level="gxtb").json()["job"]["id"]
    assert wait_for(client, job_id, finished)["status"] == "converged"
    command = [line for line in log_of(client, job_id).splitlines() if line.startswith(" $ crest")][
        0
    ]
    assert "--input gxtb.toml" in command and "--gfn2" not in command and "--alpb" not in command
    assert "--ewin 6 " in command
    toml = (folder_of(client) / "local-jobs" / job_id / "crest" / "gxtb.toml").read_text()
    assert 'flags = "--gxtb"' in toml and json.dumps(str(fake_gxtb)) in toml
    assert "[[calculation.level]]" in toml and 'method = "xtb"' in toml


@POSIX_ONLY
def test_a_node_without_a_known_solvent_runs_in_gas_phase_and_cancel_stops_crest(
    open_client,
    fake_crest,
    monkeypatch,  # noqa: F811
):
    client = open_client
    from tests.conftest import WATER

    node = client.post("/api/nodes", json={"label": "water", "xyz": WATER}).json()["id"]
    plan = client.get("/api/conformer-search/plan", params={"node_id": node}).json()
    assert plan["levels"][0]["solvent"] is None
    assert "no implicit solvent" in plan["levels"][0]["solvent_note"]
    assert not plan["levels"][1]["local_available"]  # g-xTB is not installed
    assert "g-xTB is not installed" in plan["levels"][1]["local_reason"]
    assert start(client, node, level="gxtb").status_code == 422
    assert start(client, node, window=0).status_code == 422
    monkeypatch.setenv("FAKE_CREST_HANG", "1")
    job_id = start(client, node).json()["job"]["id"]
    job = wait_for(client, job_id, lambda j: (j["progress"]["phase"] or "").startswith("Metadyn"))
    assert job["progress"]["phase"].startswith("Metadynamics, iteration 1")
    assert "--alpb" not in log_of(client, job_id)
    cancelled = client.post(f"/api/local/jobs/{job_id}/cancel")
    assert cancelled.status_code == 200
    assert wait_for(client, job_id, finished)["status"] == "cancelled"


def test_crest_is_refused_on_native_windows_with_the_cloud_offered(
    open_client,
    ts,
    fake_crest,
    monkeypatch,  # noqa: F811
):
    # T-LOC-63, Q168: the platform is patched
    monkeypatch.setattr(local_tools, "on_windows", lambda: True)
    plan = open_client.get("/api/conformer-search/plan", params={"node_id": ts["id"]}).json()
    local = plan["where"][0]
    assert not local["available"] and "WSL" in local["reason"] and "cloud" in local["reason"]
    assert not any(level["local_available"] for level in plan["levels"])
    refused = start(open_client, ts["id"], where="local")
    assert refused.status_code == 422
    assert "native Windows" in refused.text and "where=cloud" in refused.text
    status = open_client.get("/api/local/tools").json()["crest"]
    assert status["available"] is False and status["supported"] is False
    assert open_client.get("/api/local/jobs").json() == []


def test_tools_installed_before_crest_say_it_is_missing(open_client, ts, stub_tools, monkeypatch):  # noqa: F811
    monkeypatch.delenv("CHEMBOOK3D_CREST", raising=False)
    monkeypatch.setattr(local_tools, "on_windows", lambda: False)
    monkeypatch.setattr(local_tools, "conda_platform", lambda: "linux-64")
    status = open_client.get("/api/local/tools").json()["crest"]
    assert not status["available"] and "update the tools" in status["reason"]
    refused = start(open_client, ts["id"])
    assert refused.status_code == 422 and "do not include CREST" in refused.text
    # a release that crashes with g-xTB greys it with the reason (A233-4)
    monkeypatch.setattr(local_tools, "CREST_GXTB_BLOCKED", "CREST 9 crashes in its ANCopt printout")
    levels = local_tools.crest_status()["levels"]
    assert levels[1]["reason"] == status["reason"]


def test_the_lock_file_of_linux_has_crest_and_windows_has_not():
    assert "crest-3.0.2" in local_tools.package_list("linux-64").read_text()
    assert "crest" not in local_tools.package_list("win-64").read_text()
