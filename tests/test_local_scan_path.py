"""A scan path between two nodes on this computer (D297, FR-LOC-24, T-LOC-61): one relaxed scan
(D218) that drives the coordinates that change together, from the start's values to the end's,
imported as a path node on the edge, as a cloud path is (D115, D121).

The scans run with the stand-in engine `stub` (harmonic bonds), as in test_local_scan.py; MACE
itself only with CHEMBOOK3D_REAL_TOOLS=1 after `install-mace` (the CI job "MACE tools").
"""

import json

import numpy as np
import pytest

from tests.test_local_jobs import (  # noqa: F401 - the fixtures
    REAL,
    finished,
    folder_of,
    no_worker_left,
    stub_tools,
    wait_for,
)

START = "3\nwater\nO 0.0 0.0 0.0\nH 0.958 0.0 0.0\nH -0.24 0.927 0.0\n"
# the first O–H pulled out to 2.0 Å: a bond that breaks along the path
END = "3\nbroken\nO 0.0 0.0 0.0\nH 2.0 0.0 0.0\nH -0.24 0.927 0.0\n"


def two_ends(client, end=END):
    ids = []
    for label, text, x in (("reactant", START, 0), ("product", end, 400)):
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


@pytest.mark.usefixtures("stub_tools")
def test_a_local_scan_path_drives_the_broken_bond_and_lands_on_the_edge(open_client):
    """T-LOC-61 (a): with nothing given, the bond that breaks is driven from the start's length
    to the end's; the result is a path node on the edge, halfway between the ends, with notes,
    and the edge shows it as a chip; the ends keep their structures."""
    if REAL:
        pytest.skip("the stand-in engine is the tests' own")
    a, b, edge_id = two_ends(open_client)
    job = start(open_client, {"start_id": a, "end_id": b, "points": 4})
    (driven,) = job["scan"]["coordinates"]
    assert driven["kind"] == "distance" and driven["atoms"] == [0, 1]
    assert (driven["start"], driven["end"]) == pytest.approx((0.958, 2.0))
    done = wait_for(open_client, job["id"], finished, timeout=120)
    folder = folder_of(open_client) / "local-jobs" / job["id"]
    assert done["status"] == "converged", (folder / "worker.log").read_text()
    stored = json.loads((folder / "job.json").read_text())
    assert stored["scan_path"]["edge_id"] == edge_id and not stored["scan_path"]["own"]
    result = json.loads((folder / "result.json").read_text())
    frames = np.array(result["frames"])
    last = result["scan"]["points"][-1]
    assert np.linalg.norm(frames[last["frame"]][0] - frames[last["frame"]][1]) == pytest.approx(
        2.0, abs=2e-3
    )

    imported = open_client.post(f"/api/local/jobs/{job['id']}/import")
    assert imported.status_code == 200, imported.text
    node_id = imported.json()["imported"]["node_id"]
    canvas = open_client.get("/api/canvas").json()
    node = next(n for n in canvas["nodes"] if n["id"] == node_id)
    assert node["label"] == "Path reactant to product"
    assert node["path_edge_id"] == edge_id and node["on_edge_only"] and node["on_edge"]
    assert node["role"] == "unspecified" and node["status"] == "planned"
    assert node["pos_x"] == pytest.approx(200) and node["pos_y"] == pytest.approx(100)
    full = open_client.get(f"/api/nodes/{node_id}").json()
    assert "D297" in full["notes"] and "distance 1–2 0.96 Å → 2.00 Å" in full["notes"]
    (edge,) = canvas["transitions"]
    (path,) = edge["scan_paths"]
    assert path["node_id"] == node_id and path["calculation_id"]
    (calc,) = open_client.get(f"/api/nodes/{node_id}/calculations").json()
    assert "scan B(1,2)" in calc["constraints"]
    assert open_client.get(f"/api/nodes/{a}/calculations").json() == []
    assert open_client.get(f"/api/nodes/{b}/calculations").json() == []


@pytest.mark.usefixtures("stub_tools")
def test_own_coordinates_and_fixed_ones(open_client):
    """T-LOC-61 (b): the user's coordinates are driven as given instead of the bonds, and the
    ones to keep fixed are held at every point."""
    a, b, _ = two_ends(open_client)
    job = start(
        open_client,
        {
            "start_id": a,
            "end_id": b,
            "points": 3,
            "drive": [{"atoms": [2, 1], "from": 1.0, "to": 1.5}],
            "constrain": [{"atoms": [1, 3]}],
        },
    )
    (driven,) = job["scan"]["coordinates"]
    assert driven["atoms"] == [1, 0] and (driven["start"], driven["end"]) == (1.0, 1.5)
    (held,) = job["constraints"]["distances"]
    assert held["atoms"] == [0, 2] and held["value"] == pytest.approx(0.9575, abs=1e-3)
    wait_for(open_client, job["id"], finished, timeout=120)


@pytest.mark.usefixtures("stub_tools")
def test_what_a_local_scan_path_refuses(open_client, monkeypatch):
    """T-LOC-61 (c): two ends with nothing to drive, staged coordinates, more than four
    coordinates, a method other than MACE, and MACE when it is not installed."""
    a, b, _ = two_ends(open_client, end=START.replace("water", "same"))
    assert (
        "Nothing changes between the ends"
        in start(open_client, {"start_id": a, "end_id": b}, 422)["detail"]
    )
    a, b, _ = two_ends(open_client)
    five = [[1, 2], [1, 3], [2, 3], [2, 1, 3], [1, 2, 3]]
    many = start(
        open_client,
        {"start_id": a, "end_id": b, "drive": [{"atoms": x, "to": 1.0} for x in five[:3]]},
    )
    assert len(many["scan"]["coordinates"]) == 3
    wait_for(open_client, many["id"], finished, timeout=120)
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
    assert (
        "runs with mace-omol"
        in start(open_client, {"start_id": a, "end_id": b, "method": "gfn2"}, 422)["detail"]
    )
    monkeypatch.delenv("CHEMBOOK3D_MACE_PYTHON", raising=False)
    monkeypatch.setenv("CHEMBOOK3D_MACE_MODEL", "/nowhere/model")
    missing = start(open_client, {"start_id": a, "end_id": b, "method": "mace-omol"}, 422)
    assert "MACE-OMOL-0 is not installed" in missing["detail"]
