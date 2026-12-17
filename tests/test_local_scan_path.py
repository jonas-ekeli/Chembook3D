"""A scan path between two nodes on this computer (D297, D318b; FR-LOC-24, FR-LOC-25,
T-LOC-61, T-LOC-62): the worker runs the fixed recipe (downhill from a TS end's imaginary mode,
then concerted, staged and reversed relaxed scans), checks each try by the gate of D114, D116
and D118 and keeps the first that passes, else the closest as missed; it is imported as a path
node on the edge, as a cloud path is (D115, D121).

The scans run with the stand-in engine `stub`, whose springs pull every distance toward the
end's on a scan path (so a scan to the end's values reaches the end); `stub_spoil` spoils the
named strategies' paths with a jump. GFN2-xTB and MACE themselves only with
CHEMBOOK3D_REAL_TOOLS=1 (the CI jobs "Local tools" and "MACE tools").
"""

import json

import numpy as np
import pytest

from tests.test_local_follow_mode import TS, import_ts, shifted, xyz_of
from tests.test_local_jobs import (  # noqa: F401 - the fixtures
    REAL,
    finished,
    folder_of,
    no_worker_left,
    stub_tools,
    wait_for,
)
from tests.test_local_mace import stub_mace  # noqa: F401 - the fixture

START = "3\nwater\nO 0.0 0.0 0.0\nH 0.958 0.0 0.0\nH -0.24 0.927 0.0\n"
# the first O–H pulled out to 2.0 Å: a bond that breaks along the path
END = "3\nbroken\nO 0.0 0.0 0.0\nH 2.0 0.0 0.0\nH -0.24 0.927 0.0\n"
# FOOF: an O–F bond breaks and the O–O bond turns by 100° (D118), so the recipe drives a
# distance and a dihedral and can stage them
FOOF = "4\nfoof\nO 0 0 0\nO 1.45 0 0\nF -0.3675 1.3716 0\nF 1.8175 1.3716 0\n"
FOOF_END = "4\nturned\nO 0 0 0\nO 1.45 0 0\nF -0.5176 1.9319 0\nF 1.8175 -0.2382 1.3508\n"


def two_ends(client, start=START, end=END, labels=("reactant", "product")):
    ids = []
    for label, text, x in ((labels[0], start, 0), (labels[1], end, 400)):
        body = {
            "label": label,
            "xyz": text,
            "pos_x": x,
            "pos_y": 100,
            "charge": 0,
            "multiplicity": 1,
        }
        made = client.post("/api/nodes", json=body)
        assert made.status_code == 201, made.text
        ids.append(made.json()["id"])
    edge = client.post("/api/transitions", json={"source_id": ids[0], "target_id": ids[1]})
    assert edge.status_code == 201, edge.text
    return ids[0], ids[1], edge.json()["id"]


def start(client, body, status=200):
    response = client.post("/api/scan-paths/local", json={"method": "stub", **body})
    assert response.status_code == status, response.text
    return response.json()


def run(client, job):
    """The finished job, its job.json and result.json."""
    done = wait_for(client, job["id"], finished, timeout=120)
    folder = folder_of(client) / "local-jobs" / job["id"]
    assert done["status"] in ("converged", "not_converged"), (folder / "worker.log").read_text()
    stored = json.loads((folder / "job.json").read_text())
    return done, stored, json.loads((folder / "result.json").read_text())


def import_path(client, job_id):
    imported = client.post(f"/api/local/jobs/{job_id}/import")
    assert imported.status_code == 200, imported.text
    node_id = imported.json()["imported"]["node_id"]
    return node_id, client.get(f"/api/nodes/{node_id}").json()["notes"]


def chip(client, node_id):
    """The edge's chip for the path node (D121)."""
    canvas = client.get("/api/canvas").json()
    return next(
        p for e in canvas["transitions"] for p in e["scan_paths"] if p["node_id"] == node_id
    )


@pytest.mark.usefixtures("stub_tools")
def test_a_local_scan_path_drives_the_broken_bond_and_lands_on_the_edge(open_client):
    """T-LOC-61 (a), T-LOC-62 (a): with nothing given, the bond that breaks is driven from the
    start's length to the end's; the concerted scan passes the gate, so it is the one try;
    the result is a path node on the edge, halfway between the ends, with notes, and the edge
    shows it as a chip that passed; the ends keep their structures."""
    if REAL:
        pytest.skip("the stand-in engine is the tests' own")
    a, b, edge_id = two_ends(open_client)
    job = start(open_client, {"start_id": a, "end_id": b, "points": 4})
    (driven,) = job["scan"]["coordinates"]
    assert driven["kind"] == "distance" and driven["atoms"] == [0, 1]
    assert (driven["start"], driven["end"]) == pytest.approx((0.958, 2.0))
    # one kind of coordinate: no staged scan; no TS: no downhill
    assert [s["name"] for s in job["recipe"]["strategies"]] == ["concerted", "reversed"]
    assert 0 < job["recipe"]["estimate"]["seconds"] <= job["recipe"]["budget_s"] == 3600
    done, stored, result = run(open_client, job)
    assert done["status"] == "converged"
    assert stored["scan_path"]["edge_id"] == edge_id and not stored["scan_path"]["own"]
    (tried,) = result["recipe"]["tries"]
    assert tried["strategy"] == "concerted" and tried["passed"] and tried["points"] == 4
    assert done["result"]["recipe"]["gate"] == result["path"]["gate"] == "passed"
    frames = np.array(result["frames"])
    last = result["scan"]["points"][-1]
    assert np.linalg.norm(frames[last["frame"]][0] - frames[last["frame"]][1]) == pytest.approx(
        2.0, abs=2e-3
    )

    node_id, notes = import_path(open_client, job["id"])
    canvas = open_client.get("/api/canvas").json()
    node = next(n for n in canvas["nodes"] if n["id"] == node_id)
    assert node["label"] == "Path reactant to product"
    assert node["path_edge_id"] == edge_id and node["on_edge_only"] and node["on_edge"]
    assert node["role"] == "unspecified" and node["status"] == "planned"
    assert node["pos_x"] == pytest.approx(200) and node["pos_y"] == pytest.approx(100)
    assert "D297" in notes and "distance 1–2 0.96 Å → 2.00 Å" in notes
    assert "the concerted scan is imported; it passed" in notes
    assert "1. Concerted scan: passed" in notes
    (edge,) = canvas["transitions"]
    (path,) = edge["scan_paths"]
    assert path["node_id"] == node_id and path["calculation_id"]
    assert path["gate"] == "passed" and path["reached_end"] is True
    (calc,) = open_client.get(f"/api/nodes/{node_id}/calculations").json()
    assert "scan B(1,2)" in calc["constraints"]
    assert open_client.get(f"/api/nodes/{a}/calculations").json() == []
    assert open_client.get(f"/api/nodes/{b}/calculations").json() == []


@pytest.mark.usefixtures("stub_tools")
def test_own_coordinates_and_fixed_ones_and_a_path_that_misses(open_client):
    """T-LOC-61 (b): the user's coordinates are driven as given instead of the bonds, and the
    ones to keep fixed are held at every point. T-LOC-62 (c): when no try passes (each spoiled
    with a jump here), the closest, the one that ends nearest its end, is imported as missed
    with the reasons in its notes and on its chip."""
    a, b, _ = two_ends(open_client)
    job = start(
        open_client,
        {
            "start_id": a,
            "end_id": b,
            "points": 3,
            "drive": [{"atoms": [2, 1], "from": 1.0, "to": 1.5}],
            "constrain": [{"atoms": [1, 3]}],
            "stub_spoil": ["concerted", "reversed"],
        },
    )
    (driven,) = job["scan"]["coordinates"]
    assert driven["atoms"] == [1, 0] and (driven["start"], driven["end"]) == (1.0, 1.5)
    (held,) = job["constraints"]["distances"]
    assert held["atoms"] == [0, 2] and held["value"] == pytest.approx(0.9575, abs=1e-3)
    done, _, result = run(open_client, job)
    assert done["status"] == "not_converged"
    tries = result["recipe"]["tries"]
    assert [t["strategy"] for t in tries] == ["concerted", "reversed"]
    assert not any(t["passed"] for t in tries) and result["recipe"]["gate"] == "missed"
    # the concerted scan ends at 1.5 Å, nearer the end than the reversed one at the start
    # the closest: the one that ends nearer its end, here the reversed scan at the start
    rmsd = [t["gate"]["active_end_rmsd"] for t in tries]
    assert result["recipe"]["picked"] == rmsd.index(min(rmsd)) == 1
    assert all(t["gate"]["largest_jump"] > 0.5 for t in tries)
    frames = np.array(result["frames"])
    for k in (0, len(frames) - 1):  # held where not spoiled
        assert np.linalg.norm(frames[k][0] - frames[k][2]) == pytest.approx(0.9575, abs=0.01)

    node_id, notes = import_path(open_client, job["id"])
    assert "so the closest, the reversed concerted scan, is imported as missed: a jump" in notes
    assert "bond 1–3 broken at structure 2" in notes
    assert "constrained distance 1–3 let go" in notes
    assert "1. Concerted scan: missed (a jump of 0.7" in notes
    assert "Driven (your coordinates): distance 2–1 1.00 Å → 1.50 Å" in notes
    assert chip(open_client, node_id)["gate"] == "missed"


@pytest.mark.usefixtures("stub_tools")
def test_a_concerted_scan_that_jumps_then_a_staged_one(open_client):
    """T-LOC-62 (b): a bond that breaks and a bond that turns by 100° (D118) are driven; the
    concerted scan jumps more than 0.5 Å, so the staged one (the bond, then the dihedral,
    carrying what the bond reached) runs next, passes and is imported, named in the notes."""
    a, b, _ = two_ends(open_client, FOOF, FOOF_END)
    job = start(open_client, {"start_id": a, "end_id": b, "points": 5, "stub_spoil": ["concerted"]})
    rows = {(r["why"], tuple(r["atoms"])) for r in job["scan_path"]["driven"]}
    assert rows == {("bond", (1, 3)), ("turn", (3, 1, 2, 4))}
    names = [s["name"] for s in job["recipe"]["strategies"]]
    assert names == ["concerted", "staged", "reversed", "reversed-staged"]
    staged = job["recipe"]["strategies"][1]["stages"]
    assert [[c["kind"] for c in stage] for stage in staged] == [["distance"], ["dihedral"]]
    done, _, result = run(open_client, job)
    assert done["status"] == "converged"
    concerted, second = result["recipe"]["tries"]
    assert not concerted["passed"] and concerted["gate"]["largest_jump"] > 0.5
    assert second["strategy"] == "staged" and second["passed"] and second["points"] == 10
    assert result["recipe"]["picked"] == 1 and result["path"]["strategy"] == "staged"
    _, notes = import_path(open_client, job["id"])
    assert "the staged scan is imported; it passed" in notes
    assert "1. Concerted scan: missed (a jump of" in notes and "2. Staged scan: passed" in notes
    assert "dihedral 3–1–2–4" in notes


@pytest.mark.usefixtures("stub_tools")
def test_a_ts_end_goes_downhill_first(open_client):
    """T-LOC-62 (d): the start is a TS with an imaginary mode along C1–C2; the recipe pushes it
    along the mode toward the end and relaxes it first, and that path, from the TS down to the
    end where the C–C bond has formed, passes."""
    ts_id, _ = import_ts(open_client)
    end = open_client.post(
        "/api/nodes",
        json={"label": "bound", "xyz": xyz_of(shifted(-0.5)), "charge": 0, "multiplicity": 1},
    ).json()["id"]
    assert (
        open_client.post(
            "/api/transitions", json={"source_id": ts_id, "target_id": end}
        ).status_code
        == 201
    )
    job = start(open_client, {"start_id": ts_id, "end_id": end, "points": 4})
    downhill = job["recipe"]["strategies"][0]
    assert downhill["name"] == "downhill" and downhill["ts"] == "start"
    assert downhill["wavenumber"] < 0 and len(downhill["mode"]) == len(TS)
    done, _, result = run(open_client, job)
    assert done["status"] == "converged"
    (tried,) = result["recipe"]["tries"]
    assert tried["strategy"] == "downhill" and tried["passed"]
    frames = np.array(result["frames"])
    ts = np.array([a[2:] for a in TS])
    assert np.abs(frames[0] - ts).max() < 1e-4  # the path starts at the TS
    assert np.linalg.norm(frames[-1][0] - frames[-1][1]) == pytest.approx(1.5, abs=0.02)
    _, notes = import_path(open_client, job["id"])
    assert "the downhill from the ts is imported; it passed" in notes


@pytest.mark.usefixtures("stub_tools", "stub_mace")
def test_the_methods_and_what_a_local_scan_path_refuses(open_client, monkeypatch):
    """T-LOC-61 (c): two ends with nothing to drive, more than four coordinates of the user's
    and a method the recipe does not run. T-LOC-62 (e): GFN2-xTB runs (the default), g-xTB is
    refused without its program with the reason, and MACE-OMOL-0 runs (its stand-in here);
    the tools' status tells the dialog the same."""
    a, b, _ = two_ends(open_client, end=START.replace("water", "same"))
    assert (
        "Nothing changes between the ends"
        in start(open_client, {"start_id": a, "end_id": b}, 422)["detail"]
    )
    a, b, _ = two_ends(open_client)
    five = [[1, 2], [1, 3], [2, 3], [2, 1, 3], [1, 2, 3]]
    over = start(
        open_client,
        {
            "start_id": a,
            "end_id": b,
            "drive": [{"atoms": x, "to": 1.0 if len(x) == 2 else 100.0} for x in five],
        },
        422,
    )
    assert "at most 4 coordinates" in over["detail"]
    other = start(open_client, {"start_id": a, "end_id": b, "method": "b97-3c"}, 422)
    assert "runs with gfn2 (GFN2-xTB), gxtb (g-xTB), mace-omol" in other["detail"]
    monkeypatch.delenv("CHEMBOOK3D_GXTB", raising=False)
    refused = start(open_client, {"start_id": a, "end_id": b, "method": "gxtb"}, 422)
    assert "g-xTB is not installed" in refused["detail"]
    assert "Settings, Local calculations" in refused["detail"]
    status = open_client.get("/api/local/tools?atoms=3").json()["scan_path"]
    by = {m["value"]: m for m in status["methods"]}
    assert status["default"] == "gfn2" and status["points"] == 15
    assert by["gfn2"]["available"] and by["gfn2"]["estimate"]["seconds"] <= 3600
    assert not by["gxtb"]["available"] and "g-xTB is not installed" in by["gxtb"]["reason"]
    assert by["mace-omol"]["available"] and by["mace-omol"]["reason"] is None

    # the default method: GFN2-xTB (tblite is the tools' own; the job is stopped here)
    body = {"start_id": a, "end_id": b, "points": 3}
    response = open_client.post("/api/scan-paths/local", json=body)
    assert response.status_code == 200, response.text
    gfn2 = response.json()
    assert gfn2["method"] == "gfn2" and gfn2["level"] == "GFN2-xTB" and gfn2["recipe"]
    open_client.post(f"/api/local/jobs/{gfn2['id']}/cancel")
    accepted = start(open_client, {**body, "method": "mace-omol"})
    open_client.post(f"/api/local/jobs/{accepted['id']}/cancel")
    # MACE-OMOL-0's stand-in runs the recipe in the MACE environment's place
    mace = start(open_client, {**body, "method": "mace-stub"})
    done, _, result = run(open_client, mace)
    assert done["status"] == "converged" and result["recipe"]["strategy"] == "concerted"
    assert open_client.post(f"/api/local/jobs/{mace['id']}/import").status_code == 200
    monkeypatch.delenv("CHEMBOOK3D_MACE_PYTHON", raising=False)
    monkeypatch.setenv("CHEMBOOK3D_MACE_MODEL", "/nowhere/model")
    missing = start(open_client, {"start_id": a, "end_id": b, "method": "mace-omol"}, 422)
    assert "MACE-OMOL-0 is not installed" in missing["detail"]
