"""Calculations on this computer (D213, FR-LOC, T-LOC-01..05).

The worker runs with the test's own Python (CHEMBOOK3D_LOCAL_PYTHON) and the "stub" method
(CHEMBOOK3D_LOCAL_STUB): harmonic bonds, optimized by the real geomeTRIC (a dev dependency), so
no tools environment is needed. `test_real_tools_refine_water` uses the installed tools and runs
only with CHEMBOOK3D_REAL_TOOLS=1 (the CI job "Local tools").
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chembook3d import local_jobs, local_tools
from chembook3d.app import create_app
from chembook3d.parsers import local_result
from chembook3d.services import imports
from tests.conftest import WATER

REAL = os.environ.get("CHEMBOOK3D_REAL_TOOLS") == "1"


@pytest.fixture
def stub_tools(monkeypatch):
    """With CHEMBOOK3D_REAL_TOOLS the stub runs in the installed tools' Python."""
    if not REAL:
        monkeypatch.setenv("CHEMBOOK3D_LOCAL_PYTHON", sys.executable)
        monkeypatch.setenv("CHEMBOOK3D_TOOLS_DIR", os.environ["CHEMBOOK3D_CONFIG_DIR"])
    monkeypatch.setenv("CHEMBOOK3D_LOCAL_STUB", "1")


@pytest.fixture(autouse=True)
def no_worker_left():
    """Each test ends every worker it started."""
    yield
    for process in local_jobs._started:
        try:
            process.wait(10)  # a finished job's process ends just after its result.json
        except subprocess.TimeoutExpired:
            pass
    left = [p for p in local_jobs._started if p.poll() is None]
    for process in left:
        process.kill()
        process.wait()
    local_jobs._started.clear()
    assert not left, "a worker was still running"


@pytest.fixture
def no_tools(monkeypatch, config_dir):
    monkeypatch.setenv("CHEMBOOK3D_TOOLS_DIR", str(config_dir / "tools"))
    monkeypatch.delenv("CHEMBOOK3D_LOCAL_PYTHON", raising=False)


@pytest.fixture
def water(open_client):
    response = open_client.post("/api/nodes", json={"label": "water", "xyz": WATER})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def wait_for(client, job_id, done, timeout=60.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/local/jobs/{job_id}").json()
        if done(job):
            return job
        time.sleep(0.2)
    raise AssertionError(f"job stayed {job['status']}: {job}")


def finished(job):
    return not job["active"]


def folder_of(client) -> Path:
    return Path(client.get("/api/investigation").json()["folder"])


def test_tools_status_before_install(client, no_tools):
    status = client.get("/api/local/tools").json()
    assert status["installed"] is False
    assert status["cores"] >= 1 and status["memory_mb"] >= 500
    assert status["install"]["state"] == "idle"


def test_cores_and_memory_are_saved(client, no_tools):
    status = client.put("/api/local/tools", json={"cores": 1, "memory_mb": 1500}).json()
    assert (status["cores"], status["memory_mb"]) == (1, 1500)
    status = client.put("/api/local/tools", json={"cores": None, "memory_mb": None}).json()
    assert status["cores"] == status["default_cores"]


def test_a_refine_needs_the_tools(open_client, water, no_tools):
    response = open_client.post("/api/local/jobs", json={"node_id": water})
    assert response.status_code == 422
    assert "Install the local tools" in response.json()["detail"]


def test_other_web_pages_cannot_start_or_install(open_client, water, stub_tools):
    bad = {"origin": "https://example.com"}
    assert (
        open_client.post("/api/local/jobs", json={"node_id": water}, headers=bad).status_code == 403
    )
    assert open_client.post("/api/local/tools/install", headers=bad).status_code == 403


def test_refine_runs_detached_and_imports_onto_the_node(
    open_client, water, stub_tools, monkeypatch
):
    """T-LOC-02: the job folder, progress, the result and its import."""
    job = open_client.post("/api/local/jobs", json={"node_id": water, "method": "stub"}).json()
    assert job["status"] in ("starting", "queued", "running", "converged")
    folder = folder_of(open_client) / "local-jobs" / job["id"]
    assert (folder / "job.json").is_file() and (folder / "worker.py").is_file()
    done = wait_for(open_client, job["id"], finished)
    assert done["status"] == "converged", (folder / "worker.log").read_text()
    assert done["progress"]["cycle"] >= 2 and done["importable"]
    result = json.loads((folder / "result.json").read_text())
    assert len(result["frames"]) == result["cycles"] == len(result["energies"])

    # On Windows a poll reading job.json makes replacing it fail for a moment.
    replace, refused = os.replace, []

    def refuse_once(source, target):
        if not refused and Path(target) == folder / "job.json":
            refused.append(target)
            raise PermissionError("job.json is open")
        replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(local_jobs.os, "replace", refuse_once)
        imported = open_client.post(f"/api/local/jobs/{job['id']}/import")
    assert len(refused) == 1
    assert imported.status_code == 200, imported.text
    info = imported.json()["imported"]
    assert info["node_id"] == water and not info["derived"]  # a node without calculations
    calcs = open_client.get(f"/api/nodes/{water}/calculations").json()
    assert len(calcs) == 1 and calcs[0]["program"] == "stub"
    node = open_client.get(f"/api/nodes/{water}").json()
    oxygen = [float(v) for v in node["xyz"].splitlines()[2].split()[1:]]
    assert max(abs(a - b) for a, b in zip(oxygen, result["coordinates"][0], strict=True)) < 1e-5
    again = open_client.post(f"/api/local/jobs/{job['id']}/import")
    assert again.status_code == 422  # once only
    listed = open_client.get("/api/local/jobs").json()
    assert listed[0]["imported"]["present"] is True and not listed[0]["importable"]
    assert listed[0]["progress"]["energies"]
    # A222: Claude's compact list leaves imported jobs out and never carries the histories
    compact = open_client.get("/api/local/jobs?compact=true").json()
    assert compact["jobs"] == [] and compact["left_out"].startswith("1 imported")


def test_a_test_job_can_set_its_own_stub_delay(open_client, water, stub_tools, monkeypatch):
    """The UI tests' per-job override of CHEMBOOK3D_LOCAL_STUB_DELAY: honoured for a test
    method, never for a real one, and out of the OpenAPI schema (so not offered to Claude)."""
    monkeypatch.setenv("CHEMBOOK3D_LOCAL_STUB_DELAY", "0.01")
    root = folder_of(open_client) / "local-jobs"

    def delay(job_id):
        return json.loads((root / job_id / "job.json").read_text()).get("stub_delay_s")

    plain = open_client.post("/api/local/jobs", json={"node_id": water, "method": "stub"}).json()
    assert delay(plain["id"]) == 0.01
    wait_for(open_client, plain["id"], finished)
    own = open_client.post(
        "/api/local/jobs", json={"node_id": water, "method": "stub", "stub_delay_s": 0.5}
    ).json()
    assert delay(own["id"]) == 0.5
    open_client.post(f"/api/local/jobs/{own['id']}/cancel")
    too_long = {"node_id": water, "method": "stub", "stub_delay_s": 60}
    assert open_client.post("/api/local/jobs", json=too_long).status_code == 422
    schema = open_client.get("/openapi.json").json()["components"]["schemas"]["RefineIn"]
    assert "stub_delay_s" not in schema["properties"]
    # Without CHEMBOOK3D_LOCAL_STUB the test methods are not offered at all.
    monkeypatch.delenv("CHEMBOOK3D_LOCAL_STUB")
    refused = open_client.post(
        "/api/local/jobs", json={"node_id": water, "method": "stub", "stub_delay_s": 0.5}
    )
    assert refused.status_code == 422
    # A real method ignores it (the job is made directly: the tools are not installed here).
    real = next(m for m in ("gfn2", "b97-3c") if m in local_jobs.methods())
    ignored = open_client.post(
        "/api/local/jobs", json={"node_id": water, "method": real, "stub_delay_s": 0.5}
    ).json()
    assert delay(ignored["id"]) is None
    open_client.post(f"/api/local/jobs/{ignored['id']}/cancel")


def test_cancel_stops_the_process(open_client, water, stub_tools, monkeypatch):
    """T-LOC-03"""
    monkeypatch.setenv("CHEMBOOK3D_LOCAL_STUB_DELAY", "1")
    job = open_client.post("/api/local/jobs", json={"node_id": water, "method": "stub"}).json()
    wait_for(open_client, job["id"], lambda j: j["status"] == "running" and j["progress"]["cycle"])
    folder = folder_of(open_client) / "local-jobs" / job["id"]
    pid = json.loads((folder / "progress.json").read_text())["pid"]
    scratch = [folder / "scratch", folder / "gxtb-run"]
    for path in scratch:
        path.mkdir(exist_ok=True)
        (path / "left.dat").write_text("x")
    cancelled = open_client.post(f"/api/local/jobs/{job['id']}/cancel").json()
    assert cancelled["status"] == "cancelled"
    assert not local_jobs._running(pid)
    assert not any(path.exists() for path in scratch)  # the killed worker could not remove them
    assert open_client.post(f"/api/local/jobs/{job['id']}/import").status_code == 422

    # Cancelled before the worker wrote anything: it is held back until the cancel is in. A single
    # point, since nothing in its computation looks for the cancel file.
    spawn, held = local_jobs._spawn, []
    with monkeypatch.context() as patch:
        patch.setattr(local_jobs, "_spawn", held.append)
        body = {"node_ids": [water], "level": "stub"}
        early = open_client.post("/api/local/single-points", json=body).json()[0]
    open_client.post(f"/api/local/jobs/{early['id']}/cancel")
    assert not (held[0] / "progress.json").exists()
    spawn(held[0])
    done = wait_for(open_client, early["id"], lambda j: "result" in j)
    assert (done["result"]["state"], done["result"]["cycles"]) == ("cancelled", 0)


def test_jobs_wait_for_each_other(open_client, water, stub_tools, monkeypatch):
    """T-LOC-03, FR-LOC-03: one local job at a time on this computer."""
    monkeypatch.setenv("CHEMBOOK3D_LOCAL_STUB_DELAY", "0.5")
    first = open_client.post("/api/local/jobs", json={"node_id": water, "method": "stub"}).json()
    wait_for(open_client, first["id"], lambda j: j["status"] == "running")
    second = open_client.post("/api/local/jobs", json={"node_id": water, "method": "stub"}).json()
    assert second["id"] != first["id"]
    wait_for(open_client, second["id"], lambda j: j["status"] == "queued")
    open_client.post(f"/api/local/jobs/{first['id']}/cancel")
    wait_for(open_client, second["id"], lambda j: j["status"] == "running")
    open_client.post(f"/api/local/jobs/{second['id']}/cancel")


def test_a_job_whose_process_ended_without_a_result_is_stopped(open_client, water, stub_tools):
    folder = folder_of(open_client)
    path = local_jobs.jobs_dir(folder) / "2026-01-01-gone"
    path.mkdir(parents=True)
    (path / "job.json").write_text(
        json.dumps(
            {
                "id": path.name,
                "node_id": water,
                "node_label": "water",
                "method": "stub",
                "created": "2026-01-01T00:00:00Z",
                "elements": ["O"],
                "coordinates": [[0, 0, 0]],
            }
        )
    )
    (path / "progress.json").write_text(
        json.dumps({"state": "running", "pid": 999999, "heartbeat_at": "2026-01-01T00:01:00Z"})
    )
    job = open_client.get(f"/api/local/jobs/{path.name}").json()
    assert job["status"] == "stopped" and not job["active"]
    assert open_client.post(f"/api/local/jobs/{path.name}/cancel").json()["status"] == "stopped"


def test_a_busy_job_whose_heartbeat_lags_is_still_running(open_client, water, stub_tools):
    """T-LOC-42 (D241): Psi4's long steps hold up the heartbeat thread for minutes. While the
    worker's own process runs, the job is running (and can be cancelled); a process that got
    the same id later does not count."""
    folder = folder_of(open_client)
    busy = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=True,
        **(
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            if sys.platform == "win32"
            else {}
        ),  # type: ignore[attr-defined]
    )
    try:
        written = local_jobs._now()  # the worker writes after its process started
        old = "2026-01-01T00:01:00Z"
        for name, queued_at in (("2026-01-01-busy", written), ("2026-01-01-reused", old)):
            path = local_jobs.jobs_dir(folder) / name
            path.mkdir(parents=True)
            job = {
                "id": name,
                "node_id": water,
                "node_label": "water",
                "method": "stub",
                "created": old,
                "elements": ["O"],
                "coordinates": [[0, 0, 0]],
            }
            (path / "job.json").write_text(json.dumps(job))
            progress = {
                "state": "running",
                "pid": busy.pid,
                "queued_at": queued_at,
                "heartbeat_at": old,  # long before ALIVE_S
            }
            (path / "progress.json").write_text(json.dumps(progress))
        job = open_client.get("/api/local/jobs/2026-01-01-busy").json()
        assert job["status"] == "running" and job["active"]
        # The id names a process that started after this worker first wrote: not the worker.
        reused = open_client.get("/api/local/jobs/2026-01-01-reused").json()
        assert reused["status"] == "stopped" and not reused["active"]

        cancelled = open_client.post("/api/local/jobs/2026-01-01-busy/cancel").json()
        assert cancelled["status"] == "cancelled"
        assert busy.wait(10) is not None
        gone = open_client.get("/api/local/jobs/2026-01-01-busy").json()
        assert gone["status"] == "cancelled" and not gone["active"]
    finally:
        if busy.poll() is None:
            busy.kill()
            busy.wait(10)


def test_constraints_are_checked_and_held(open_client, water, stub_tools):
    bad = open_client.post(
        "/api/local/jobs",
        json={
            "node_id": water,
            "method": "stub",
            "constraints": {"distances": [{"atoms": [0, 7]}]},
        },
    )
    assert bad.status_code == 422
    job = open_client.post(
        "/api/local/jobs",
        json={
            "node_id": water,
            "method": "stub",
            "constraints": {"frozen": [0], "distances": [{"atoms": [0, 1], "value": 1.0}]},
        },
    ).json()
    done = wait_for(open_client, job["id"], finished)
    assert done["status"] == "converged"
    result = json.loads(
        (folder_of(open_client) / "local-jobs" / job["id"] / "result.json").read_text()
    )
    o, h = result["coordinates"][0], result["coordinates"][1]
    assert abs(sum((a - b) ** 2 for a, b in zip(o, h, strict=True)) ** 0.5 - 1.0) < 1e-3
    parsed = local_result.parse(json.dumps(result))
    assert parsed.steps[0].constraints == ["1 frozen atom", "constrained B(1,2)"]


def test_the_result_parses_as_an_optimization():
    """T-LOC-04: result.json read as one optimization step with every structure."""
    text = json.dumps(
        {
            "format": local_result.FORMAT,
            "program": "tblite",
            "level": "GFN2-xTB",
            "method": "gfn2",
            "charge": 0,
            "multiplicity": 1,
            "state": "not_converged",
            "elements": ["H", "H"],
            "frames": [[[0, 0, 0], [0, 0, 0.8]], [[0, 0, 0], [0, 0, 0.74]]],
            "energies": [-0.9, -1.0],
            "energy": -1.0,
            "versions": {"tblite": "0.8.0"},
        },
        indent=1,
    )
    parsed = imports.read_file(text, "r.json")
    step = parsed.steps[0]
    assert (parsed.program, parsed.version, step.route.method) == ("tblite", "0.8.0", "GFN2-xTB")
    assert step.job_type == "optimization" and step.optimization_converged is False
    assert len(step.geometries) == 2 and step.geometry_energies == [-0.9, -1.0]
    assert step.termination == "normal" and not step.missing


def test_install_builds_a_new_environment_and_swaps_it_in(tmp_path, monkeypatch):
    """T-LOC-01, with a stand-in for micromamba and the tools' check."""
    monkeypatch.setenv("CHEMBOOK3D_TOOLS_DIR", str(tmp_path / "tools"))
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        prefix = Path(argv[argv.index("-p") + 1])
        prefix.mkdir(parents=True)

        class Done:
            returncode = 0

        return Done()

    monkeypatch.setattr(local_tools, "micromamba", lambda conda: ["micromamba"])
    monkeypatch.setattr(local_tools.subprocess, "run", fake_run)
    monkeypatch.setattr(local_tools, "check", lambda env: {"psi4": "1.11"})
    lock = tmp_path / "list.txt"
    lock.write_text("@EXPLICIT\n")
    marker = local_tools.install("linux-64", lock)
    assert marker["versions"] == {"psi4": "1.11"}
    assert (tmp_path / "tools" / "env" / local_tools.MARKER).is_file()
    assert not (tmp_path / "tools" / "env-new").exists()
    assert calls[0][calls[0].index("--file") + 1] == str(lock)


def test_the_package_lists_are_pinned():
    """Every package of each platform's list is a conda-forge URL with its MD5."""
    for conda in ("win-64", "linux-64"):
        lines = local_tools.package_list(conda).read_text().splitlines()
        assert "@EXPLICIT" in lines
        packages = [line for line in lines if line.startswith("https://")]
        assert packages and all(
            line.startswith("https://conda.anaconda.org/conda-forge/") and "#" in line
            for line in packages
        )
        names = " ".join(packages)
        for wanted in ("psi4-1.11", "tblite-python", "geometric-1.1", "gcp-correction", "dftd4"):
            assert wanted in names, (conda, wanted)


def test_methods_come_with_time_estimates_that_learn(open_client, water, stub_tools, no_tools):
    """T-LOC-06: an estimate per method for the node's atoms, replaced by this computer's own
    time once a job has run."""
    open_client.put("/api/local/tools", json={"cores": 4, "memory_mb": 2000})
    methods = open_client.get("/api/local/tools?atoms=70").json()["methods"]
    by = {m["value"]: m for m in methods}
    assert {"gfn2", "b97-3c", "r2scan-3c"} <= set(by)
    assert by["r2scan-3c"]["estimate"]["seconds"] > by["b97-3c"]["estimate"]["seconds"]
    assert by["b97-3c"]["estimate"]["seconds"] > by["gfn2"]["estimate"]["seconds"] * 100
    assert not by["gfn2"]["estimate"]["measured"]
    assert open_client.get("/api/local/tools").json()["methods"][0]["estimate"] is None
    local_jobs.calibrate(
        {"cycles": 10, "elapsed_s": 50.0}, {"method": "gfn2", "elements": ["C"] * 70, "cores": 4}
    )
    gfn2 = open_client.get("/api/local/tools?atoms=70").json()["methods"][0]
    assert gfn2["estimate"]["measured"] and gfn2["estimate"]["seconds_per_step"] == 5.0


@pytest.mark.skipif(not REAL, reason="needs the installed local tools (CHEMBOOK3D_REAL_TOOLS=1)")
def test_real_tools_refine_water_with_dft(open_client, water, monkeypatch):
    """T-LOC-05: a B97-3c refine with Psi4, holding the O-H distance."""
    monkeypatch.delenv("CHEMBOOK3D_LOCAL_PYTHON", raising=False)
    monkeypatch.setenv("CHEMBOOK3D_LOCAL_STUB", "1")
    job = open_client.post(
        "/api/local/jobs",
        json={
            "node_id": water,
            "method": "b97-3c",
            "constraints": {"distances": [{"atoms": [0, 1], "value": 0.95}]},
        },
    ).json()
    done = wait_for(open_client, job["id"], finished, timeout=600)
    assert done["status"] == "converged", done["result"]["error"]
    assert -76.5 < done["result"]["energy"] < -76.3  # B97-3c water, hartree
    # D220: psi4.out prints what scf_progress reads (each step's SCF iterations, then the gradient)
    out = (folder_of(open_client) / "local-jobs" / job["id"] / "psi4.out").read_text()
    assert "==> Iterations <==" in out and "Energy and wave function converged" in out
    assert local_jobs._SCF_ITERATION.findall(out) and "-Total Gradient:" in out
    assert open_client.post(f"/api/local/jobs/{job['id']}/import").status_code == 200
    calcs = open_client.get(f"/api/nodes/{water}/calculations").json()
    assert calcs[0]["program"] == "Psi4" and calcs[0]["constraints"] == ["constrained B(1,2)"]


@pytest.mark.skipif(not REAL, reason="needs the installed local tools (CHEMBOOK3D_REAL_TOOLS=1)")
def test_real_tools_refine_water(open_client, water, monkeypatch):
    """T-LOC-05: a GFN2-xTB refine with the real tools."""
    monkeypatch.delenv("CHEMBOOK3D_LOCAL_PYTHON", raising=False)
    # CHEMBOOK3D_TOOLS_DIR names the installed tools (python -m chembook3d.local_tools install)
    assert local_tools.worker_python() is not None, "install the tools first"
    job = open_client.post("/api/local/jobs", json={"node_id": water, "method": "gfn2"}).json()
    done = wait_for(open_client, job["id"], finished, timeout=300)
    assert done["status"] == "converged", done
    assert -5.08 < done["result"]["energy"] < -5.06  # GFN2-xTB water, hartree
    assert open_client.post(f"/api/local/jobs/{job['id']}/import").status_code == 200
    calcs = open_client.get(f"/api/nodes/{water}/calculations").json()
    assert calcs[0]["program"] == "tblite"


APP = "http://127.0.0.1:8765"
PAGE = {"origin": APP}  # the app's own page: the Inspect window is page only


@pytest.fixture
def page(tmp_path):
    with TestClient(create_app(), base_url=APP, client=("127.0.0.1", 50000)) as test_client:
        body = {"folder": str(tmp_path / "inv"), "name": "Test"}
        assert test_client.post("/api/investigations", json=body).status_code == 200
        yield test_client


def test_a_running_job_is_inspected(page, stub_tools, monkeypatch):
    """T-LOC-26 (D220): a running job's steps so far, each after the first with the criteria
    geomeTRIC judged it by; Refresh reads more; the finished job reads its result."""
    open_client = page
    monkeypatch.setenv("CHEMBOOK3D_LOCAL_STUB_DELAY", "0.5")
    water = open_client.post("/api/nodes", json={"label": "water", "xyz": WATER}).json()["id"]
    job = open_client.post("/api/local/jobs", json={"node_id": water, "method": "stub"}).json()
    wait_for(open_client, job["id"], lambda j: j["progress"]["cycle"] >= 3 or not j["active"])
    body = {"path": job["node_label"], "job": job["id"]}
    response = open_client.post("/api/inspections", json=body, headers=PAGE)
    assert response.status_code == 200, response.text
    shown = response.json()
    assert shown["path"] == f"local-jobs/{job['id']}" and shown["program"] == "stub"
    assert shown["job"]["id"] == job["id"]
    step = shown["steps"][0]
    assert step["job_type"] == "optimization" and len(step["frames"]) >= 3
    if shown["job"]["active"]:
        assert step["optimization_converged"] is None and step["termination"] == "abnormal"
    assert step["frames"][0]["criteria"] == []
    names = [c["name"] for c in step["frames"][1]["criteria"]]
    assert names == [
        "Energy change",
        "RMS gradient",
        "Maximum gradient",
        "RMS displacement",
        "Maximum displacement",
    ]
    assert step["frames"][1]["criteria"][1]["threshold"] == 3e-4  # geomeTRIC's GAU set
    assert all(f["energy"] is not None for f in step["frames"])
    refused = open_client.post(f"/api/inspections/{shown['id']}/import", json={}, headers=PAGE)
    assert refused.status_code == 422  # imported from Local jobs

    done = wait_for(open_client, job["id"], finished)
    assert done["status"] == "converged"
    again = open_client.post(f"/api/inspections/{shown['id']}/refresh", headers=PAGE).json()
    final = again["steps"][0]
    assert again["job"]["status"] == "converged" and final["optimization_converged"] is True
    assert final["termination"] == "normal" and final["frames"][-1]["converged"]
    assert len(final["frames"]) >= len(step["frames"])
    met = final["frames"][-1]["criteria"]
    assert met and met[1]["converged"] is True  # the RMS gradient is met at the end
    body["job"] = "2026-01-01-none"
    missing = open_client.post("/api/inspections", json=body, headers=PAGE)
    assert missing.status_code == 404


def test_a_half_written_trajectory_is_read_to_its_last_whole_frame(tmp_path):
    """T-LOC-26: the frame the worker is writing is left out, as is a criteria line."""
    frame = "2\ncycle {n} energy -1.{n}\nH 0 0 0\nH 0 0 0.7{n}\n"
    path = tmp_path / "trajectory.xyz"
    path.write_text(frame.format(n=1) + frame.format(n=2) + "2\ncycle 3 energy -1.3\nH 0 0")
    frames, energies, points = local_jobs._trajectory(path, 2)
    assert energies == [-1.1, -1.2] and frames[1][1] == [0.0, 0.0, 0.72]
    assert points == [None, None]
    judged = tmp_path / "criteria.jsonl"
    judged.write_text('{"frame": 1, "criteria": [["RMS gradient", 1e-3, 3e-4, "Eh/bohr"]]}\n{"fr')
    assert local_jobs._criteria(judged, 2) == [[], [["RMS gradient", 1e-3, 3e-4, "Eh/bohr"]]]


PSI4_OUT = """
   ==> Iterations <==

                        Total Energy        Delta E     RMS |[F,P]|

   @DF-RKS iter SAD:   -75.50772041125475   -7.55077e+01   0.00000e+00
   @DF-RKS iter   1:   -75.95376270516553   -4.46041e-01   3.03235e-02 DIIS/ADIIS
   @DF-RKS iter   2:   -76.00706051432137   -5.32978e-02   2.54458e-02 DIIS/ADIIS
"""


def test_how_far_a_dft_step_has_got(tmp_path):
    """T-LOC-27, D220: the SCF iteration of the step Psi4 is computing, read from psi4.out."""
    out = tmp_path / "psi4.out"
    assert local_jobs.scf_progress(out) is None  # not started
    out.write_text("Psi4 header\n" * 50000 + PSI4_OUT)  # more than the tail read
    assert local_jobs.scf_progress(out) == {
        "iteration": 2,
        "delta_e": -5.32978e-02,
        "converged": False,
    }
    with out.open("a") as fh:
        fh.write("\n  Energy and wave function converged.\n\n  ==> Post-Iterations <==\n")
    assert local_jobs.scf_progress(out)["converged"] is True
    with out.open("a") as fh:
        fh.write("\n  -Total Gradient:\n     Atom            X                  Y   \n")
    assert local_jobs.scf_progress(out) is None  # the step is done
    with out.open("a") as fh:  # the next step's SCF starts
        fh.write(PSI4_OUT.replace("iter   2:", "iter   2x").split("iter   2x")[0])
    assert local_jobs.scf_progress(out)["iteration"] == 1
