"""A TS guess between two minima on this computer (D238, FR-LOC-13, T-LOC-34..36): both ends
optimized, an IDPP band, Sella's saddle search from its top and a partial-Hessian mode check,
imported as a new TS node halfway between the ends.

The normal run uses the test's Python as the MACE environment's (ASE and Sella are development
dependencies) with the double-well test engine `stub-saddle`: its O–H bond has minima at 1.60
and 2.20 bohr and its barrier top at 1.90 bohr. The real model runs only with
CHEMBOOK3D_REAL_TOOLS=1 after `install-mace` (the CI job "MACE tools").
"""

import json
import sys

import numpy as np
import pytest

from chembook3d import local_jobs, local_tools, local_worker
from tests.test_local_jobs import (  # noqa: F401 - the fixtures
    REAL,
    finished,
    folder_of,
    no_worker_left,
    stub_tools,
    wait_for,
)
from tests.test_local_mace import stub_mace  # noqa: F401 - the fixture

BOHR = local_worker.BOHR_TO_ANGSTROM
START = "3\nwater\nO 0.0 0.0 0.0\nH 0.958 0.0 0.0\nH -0.24 0.927 0.0\n"
# the same water with its first O–H at 2.2 bohr, the other minimum of the test engine
END = f"3\nstretched\nO 0.0 0.0 0.0\nH {2.2 * BOHR:.6f} 0.0 0.0\nH -0.24 0.927 0.0\n"


def two_ends(client, edge=True):
    ids = []
    for label, xyz, x in (("reactant", START, 0), ("product", END, 400)):
        body = {
            "label": label,
            "xyz": xyz,
            "pos_x": x,
            "pos_y": 100,
            "charge": 0,
            "multiplicity": 1,
        }
        ids.append(client.post("/api/nodes", json=body).json()["id"])
    if edge:
        made = client.post("/api/transitions", json={"source_id": ids[0], "target_id": ids[1]})
        assert made.status_code in (200, 201), made.text
    return ids


def test_band_maxima_are_counted():
    """T-LOC-34: a band's maxima count when they stand 1 kcal/mol above their valleys."""
    assert local_worker.humps([0, 3, 6, 3, 1]) == [2]
    assert local_worker.humps([0, 5, 2, 6, 0]) == [1, 3]
    assert local_worker.humps([0, 5, 4.5, 6, 0]) == [3]  # a shoulder is not a second maximum
    assert local_worker.humps([0, 1, 2, 3, 4]) == []


def test_partial_mode_check_finds_the_saddle_mode():
    """T-LOC-34: the Hessian of a region (the O–H bond, the other H held) of the double well at
    its top has one imaginary mode, on that bond; a region that is the
    whole molecule gets translations and rotations projected out."""
    start = np.array([[0.0, 0.0, 0.0], [0.958, 0.0, 0.0], [-0.24, 0.927, 0.0]]) / BOHR
    engine = local_worker._saddle(start, 0.0)
    top = start.copy()
    top[1, 0] = 1.05 * start[1, 0]
    symbols = ["O", "H", "H"]
    check = local_worker.partial_mode_check(symbols, top, engine, [0, 1], [0, 1])
    assert len(check["imaginary"]) == 1 and check["on_reacting"]
    assert check["atoms"][0] == 1 and check["partial"]  # the light H moves most
    assert check["mode"][2] == [0.0, 0.0, 0.0]  # held
    whole = local_worker.partial_mode_check(symbols, top, engine, [0, 1, 2], [0, 1])
    assert len(whole["imaginary"]) == 1 and not whole["partial"]


@pytest.mark.usefixtures("stub_tools", "stub_mace")
def test_ts_guess_between_two_minima(open_client):
    """T-LOC-35: a TS guess along an edge: both ends optimized, the band's top refined to the
    saddle, the mode on the O–H bond; imported as a TS node halfway between the ends with
    notes; the ends keep their structures."""
    if REAL:
        pytest.skip("the double-well engine is the tests' own")
    start_id, end_id = two_ends(open_client)
    status = open_client.get("/api/local/tools?atoms=3").json()
    assert status["ts_guess"]["seconds"] > 0
    job = open_client.post(
        "/api/local/ts-guess",
        json={"start_id": start_id, "end_id": end_id, "method": "stub-saddle"},
    ).json()
    assert job["kind"] == "ts_guess" and "end" not in job["ts_guess"]
    done = wait_for(open_client, job["id"], finished, timeout=300)
    folder = folder_of(open_client) / "local-jobs" / job["id"]
    assert done["status"] == "converged", (folder / "worker.log").read_text() + (
        folder / "worker.err"
    ).read_text()
    result = json.loads((folder / "result.json").read_text())
    saddle = np.array(result["coordinates"]) / BOHR
    assert np.linalg.norm(saddle[0] - saddle[1]) == pytest.approx(1.90, abs=0.02)
    found = result["ts_guess"]
    assert found["ends"]["start"]["converged"] and found["ends"]["end"]["converged"]
    assert len(found["band"]["kcal"]) == local_worker.TS_IMAGES + 2
    assert found["mode_check"]["imaginary"] and found["mode_check"]["on_reacting"]
    stretched = found["mode_check"]["stretch"]  # the O–H bond, more than the other O–H
    assert stretched["changing"] > stretched["other"]
    assert result["transition"] and result["ts_check"]["end"]["mode"]
    for name in ("band.xyz", "start-minimum.xyz", "end-minimum.xyz", "trajectory.xyz"):
        assert (folder / name).is_file(), name
    assert done["result"]["ts_guess"]["band"]["kcal"]

    imported = open_client.post(f"/api/local/jobs/{job['id']}/import")
    assert imported.status_code == 200, imported.text
    node_id = imported.json()["imported"]["node_id"]
    node = open_client.get(f"/api/nodes/{node_id}").json()
    assert node["role"] == "transition_state" and node["status"] == "planned"
    assert node["label"] == "TS guess reactant to product"
    assert node["pos_x"] == pytest.approx(200) and node["pos_y"] == pytest.approx(100)
    assert "IDPP band" in node["notes"] and "Mode check" in node["notes"]
    canvas = open_client.get("/api/canvas").json()
    assert not [t for t in canvas["transitions"] if node_id in (t["source_id"], t["target_id"])]
    calcs = open_client.get(f"/api/nodes/{node_id}/calculations").json()
    assert calcs and "stub-saddle" in json.dumps(calcs[0])
    reactant = open_client.get(f"/api/nodes/{start_id}/calculations").json()
    assert reactant == []  # the ends are not changed
    assert_mode_check_kept(open_client, calcs, found["mode_check"])


def assert_mode_check_kept(client, calcs, check):
    """T-LOC-43: the saddle's check is on the TS guess's calculation (D242): its imaginary
    wavenumbers and region, its mode to animate, and no frequencies, so no frequency job, ZPE
    or G comes from it."""
    assert len(calcs) == 1 and calcs[0]["type"] != "frequency"
    result = calcs[0]["result"]
    assert result["frequencies"] == [] and result["imaginary_count"] is None
    assert result["zpe"] is None and result["g"] is None
    found = result["mode_check"]
    assert found["imaginary"] == check["imaginary"] and found["region"] == check["region"]
    assert found["has_mode"] and found["on_reacting"] is True and "mode" not in found
    modes = client.get(f"/api/calculations/{calcs[0]['id']}/modes").json()
    assert modes["frequencies"] == [check["imaginary"][0]] and modes["order"] == [0]
    assert modes["modes"] == [check["mode"]]


class _Quiet:
    def update(self, **_):
        pass


# Sella's internal coordinates make an empty ASE Atoms, which sets an array's shape: NumPy 2.5
# deprecates that (ASE's code, not ours; the worker runs it outside pytest's -W error)
@pytest.mark.filterwarnings("ignore:Setting the shape on a NumPy array:DeprecationWarning")
def test_an_end_whose_bonds_change_keeps_the_node(tmp_path):
    """T-LOC-44: an end the method does not keep as a minimum (here its O–H bond pulled to
    1.6 Å, no longer a bond) is flagged with the bond that changed, and the node's own structure
    stands for that end; an end that keeps its bonds is optimized as before (D244)."""
    target = 1.6 / BOHR
    water = np.array([[0.0, 0.0, 0.0], [0.958, 0.0, 0.0], [-0.24, 0.927, 0.0]])
    other = float(np.linalg.norm(water[2])) / BOHR

    def engine(x):
        x = np.asarray(x, float).reshape(-1, 3)
        e, g = 0.0, np.zeros_like(x)
        for j, r0 in ((1, target), (2, other)):
            d = x[j] - x[0]
            r = float(np.linalg.norm(d))
            e += 0.5 * (r - r0) ** 2
            g[j] += (r - r0) * d / r
            g[0] -= (r - r0) * d / r
        return e, g

    stretched = water.copy()
    stretched[1, 0] = 1.6
    job = {
        "coordinates": water.tolist(),
        "ts_guess": {
            "end": stretched.tolist(),
            "method_label": "test",
            "formed": [],
            "broken": [[0, 1]],
            "reacting": [0, 1],
        },
    }
    found = local_worker.ts_guess(
        job, engine, ["O", "H", "H"], tmp_path, _Quiet(), lambda: False, lambda *_: None
    )
    start, end = found["ends"]["start"], found["ends"]["end"]
    assert start["kept_node"] and start["changed_bonds"] == ["-O1–H2"]
    assert np.allclose(start["coordinates"], water) and start["rmsd_from_node"] == 0.0
    assert "kept_node" not in end
    assert any("start's test minimum changed its bonds (-O1–H2)" in w for w in found["warnings"])
    assert found["bonds"][0]["start"] == pytest.approx(0.958, abs=1e-3)


def test_changed_bonds_are_named():
    """T-LOC-44: bonds gained and lost between two structures, atoms counted from 1."""
    water = [[0.0, 0.0, 0.0], [0.958, 0.0, 0.0], [-0.24, 0.927, 0.0]]
    apart = [[0.0, 0.0, 0.0], [2.5, 0.0, 0.0], [-0.24, 0.927, 0.0]]
    symbols = ["O", "H", "H"]
    assert local_worker.changed_bonds(symbols, water, water) == []
    assert local_worker.changed_bonds(symbols, water, apart) == ["-O1–H2"]
    assert local_worker.changed_bonds(symbols, apart, water) == ["+O1–H2"]


def test_a_plateau_is_no_maximum():
    """T-LOC-45: the corrected frame needs a maximum that stands CLEAR_KCAL above both
    neighbours; a plateau that spans more than FLAT_KCAL gets the warning (D244)."""
    kcal = 1 / local_worker.HARTREE_TO_KCAL

    def frames(values):
        return [
            {"value": 2.0 + 0.1 * k, "converged": True, "single_point": v * kcal}
            for k, v in enumerate(values)
        ]

    warnings: list[str] = []
    assert local_worker.pick_frame(frames([0, 0.9, 1.2, 1.08, 1.0]), warnings) == 2
    assert len(warnings) == 1 and "only 0.12 kcal/mol" in warnings[0]
    warnings = []
    assert local_worker.pick_frame(frames([0, 0.6, 1.3, 0.7, 0.2]), warnings) == 2
    assert warnings == []
    warnings = []
    local_worker.pick_frame(frames([0, 0.1, 0.2]), warnings)
    assert "too flat" in warnings[0]


def test_forming_bond_follows_the_mode():
    """T-LOC-37: of the bonds that change, the correction holds the one the saddle's mode
    stretches most, else the one that changes most between the ends (D239)."""
    x = np.array([[0.0, 0.0, 0.0], [2.0, 0.0, 0.0], [0.0, 2.0, 0.0]])
    bonds = [
        {"atoms": [0, 1], "start": 1.5, "saddle": 2.0, "end": 2.8},
        {"atoms": [0, 2], "start": 2.9, "saddle": 2.0, "end": 1.4},
    ]
    along_y = np.zeros((3, 3))
    along_y[2, 1] = 1.0
    assert local_worker.forming_bond(bonds, x, along_y)["atoms"] == [0, 2]
    assert local_worker.forming_bond(bonds, x, None)["atoms"] == [0, 2]  # 1.5 Å against 1.3
    bonds[0]["end"] = 3.5
    assert local_worker.forming_bond(bonds, x, None)["atoms"] == [0, 1]


@pytest.mark.usefixtures("stub_tools", "stub_mace")
def test_corrected_ts_guess_is_a_second_node(open_client):
    """T-LOC-38: a TS guess with the correction (D239; stand-in single points peaking past
    the saddle): the O–H bond held from the saddle toward the longer end, 0.1 Å apart and not
    past that end; the highest single point picked with a warning when it is the last frame;
    imported as a second TS node below the raw one, held at that length, with notes on the
    single points; the raw guess stays the job's import."""
    if REAL:
        pytest.skip("the double-well engine is the tests' own")
    start_id, end_id = two_ends(open_client)
    status = open_client.get("/api/local/tools?atoms=3").json()
    assert status["ts_guess"]["correction_seconds"] > 0
    job = open_client.post(
        "/api/local/ts-guess",
        json={"start_id": start_id, "end_id": end_id, "method": "stub-saddle", "correct": True},
    ).json()
    done = wait_for(open_client, job["id"], finished, timeout=300)
    folder = folder_of(open_client) / "local-jobs" / job["id"]
    assert done["status"] == "converged", (folder / "worker.err").read_text()
    found = done["result"]["ts_guess"]["correction"]
    assert found["bond"] == [0, 1] and found["level"] == "PBE-D3M(BJ)/def2-SVP"
    values = [f["value"] for f in found["frames"]]
    end = 2.2 * BOHR
    assert values[0] == pytest.approx(1.90 * BOHR, abs=0.02)
    assert all(
        b - a == pytest.approx(0.1, abs=1e-3) for a, b in zip(values, values[1:], strict=False)
    )
    assert values[-1] <= end < values[-1] + 0.1
    assert found["picked"] == len(values) - 1 and "last frame" in found["warnings"][0]
    assert "coordinates" not in found

    imported = open_client.post(f"/api/local/jobs/{job['id']}/import").json()["imported"]
    raw = open_client.get(f"/api/nodes/{imported['node_id']}").json()
    assert raw["label"] == "TS guess reactant to product" and "PBE" in raw["notes"]
    node = open_client.get(f"/api/nodes/{imported['corrected_node_id']}").json()
    assert node["label"] == "TS guess reactant to product, PBE-corrected"
    assert node["role"] == "transition_state" and node["status"] == "planned"
    assert node["pos_x"] == pytest.approx(200) and node["pos_y"] == pytest.approx(240)
    assert "Single points" in node["notes"] and "last frame" in node["notes"]
    xyz = np.array([[float(v) for v in line.split()[1:4]] for line in node["xyz"].splitlines()[2:]])
    assert np.linalg.norm(xyz[0] - xyz[1]) == pytest.approx(values[-1], abs=1e-3)
    calcs = open_client.get(f"/api/nodes/{node['id']}/calculations").json()
    assert "constrained" in json.dumps(calcs[0])
    # D242: the check stays with the raw saddle; the held frame has none
    assert calcs[0]["result"]["mode_check"] is None and "mode check" in node["notes"]
    raw_calcs = open_client.get(f"/api/nodes/{raw['id']}/calculations").json()
    assert raw_calcs[0]["result"]["mode_check"]["imaginary"]
    again = open_client.get(f"/api/local/jobs/{job['id']}").json()
    assert again["imported"]["node_id"] == raw["id"]


@pytest.mark.usefixtures("stub_tools", "stub_mace")
def test_ts_guess_is_refused(open_client, monkeypatch):
    """T-LOC-36: without an edge, with another method, or without MACE installed."""
    start_id, end_id = two_ends(open_client, edge=False)
    body = {"start_id": start_id, "end_id": end_id, "method": "stub-saddle"}
    response = open_client.post("/api/local/ts-guess", json=body)
    assert response.status_code == 422 and "runs along an edge" in response.text
    open_client.post("/api/transitions", json={"source_id": start_id, "target_id": end_id})
    response = open_client.post("/api/local/ts-guess", json={**body, "method": "gfn2"})
    assert response.status_code == 422 and "mace-omol" in response.text
    monkeypatch.delenv("CHEMBOOK3D_MACE_PYTHON", raising=False)
    monkeypatch.delenv("CHEMBOOK3D_MACE_MODEL", raising=False)
    monkeypatch.setenv("CHEMBOOK3D_TOOLS_DIR", str(folder_of(open_client) / "no-tools"))
    if local_tools.mace_python() is None:
        response = open_client.post("/api/local/ts-guess", json=body)
        assert response.status_code == 422 and "Install MACE-OMOL-0 first" in response.text
    assert sys.executable  # the fixtures' Python stays the tools' one
    assert "stub-saddle" in local_jobs.TS_GUESS_TEST_METHODS


MIDDLE = f"3\nts\nO 0.0 0.0 0.0\nH {1.9 * BOHR:.6f} 0.0 0.0\nH -0.24 0.927 0.0\n"


def ts_between(client, xyz=MIDDLE, sides=2):
    """A TS node drawn between the two ends: reactant → TS → product."""
    start_id, end_id = two_ends(client, edge=False)
    body = {"label": "TS", "xyz": xyz, "role": "transition_state", "pos_x": 200, "pos_y": 0}
    ts_id = client.post("/api/nodes", json=body).json()["id"]
    for source, target in ((start_id, ts_id), (ts_id, end_id))[:sides]:
        made = client.post("/api/transitions", json={"source_id": source, "target_id": target})
        assert made.status_code in (200, 201), made.text
    return start_id, ts_id, end_id


@pytest.mark.usefixtures("stub_tools", "stub_mace")
def test_ts_guess_from_a_ts_node(open_client):
    """T-LOC-59 (D283): a TS guess started from the TS node drawn between two minima runs
    between them and becomes that node's geometry, with the notes on its calculation; no new
    node is made and the ends keep their structures."""
    if REAL:
        pytest.skip("the double-well engine is the tests' own")
    start_id, ts_id, end_id = ts_between(open_client)
    nodes_before = len(open_client.get("/api/nodes").json())
    job = open_client.post(
        "/api/local/ts-guess", json={"ts_id": ts_id, "method": "stub-saddle"}
    ).json()
    spec = (
        job["ts_guess"]
        if "ts_guess" in job
        else local_jobs.read_job(folder_of(open_client), job["id"])["ts_guess"]
    )
    assert (spec["start_id"], spec["end_id"]) == (start_id, end_id)
    assert spec["ts_id"] == ts_id and spec["into_ts"] is True
    done = wait_for(open_client, job["id"], finished, timeout=300)
    assert done["status"] == "converged"

    imported = open_client.post(f"/api/local/jobs/{job['id']}/import")
    assert imported.status_code == 200, imported.text
    assert imported.json()["imported"]["node_id"] == ts_id
    assert len(open_client.get("/api/nodes").json()) == nodes_before
    node = open_client.get(f"/api/nodes/{ts_id}").json()
    assert node["role"] == "transition_state" and node["label"] == "TS"
    rows = np.array(
        [[float(v) for v in line.split()[1:4]] for line in node["xyz"].splitlines()[2:]]
    )
    assert np.linalg.norm(rows[0] - rows[1]) / BOHR == pytest.approx(1.90, abs=0.02)
    calcs = open_client.get(f"/api/nodes/{ts_id}/calculations").json()
    assert len(calcs) == 1 and "IDPP band" in calcs[0]["notes"]
    assert open_client.get(f"/api/nodes/{start_id}/calculations").json() == []


@pytest.mark.usefixtures("stub_tools", "stub_mace")
def test_ts_guess_from_a_ts_node_is_refused(open_client):
    """T-LOC-60 (D283): a minimum's id, a TS node with one side, ends that are not its
    neighbours, a start without an end, and nothing named are refused; a TS node numbered
    otherwise than the start gets a new node instead."""
    if REAL:
        pytest.skip("the double-well engine is the tests' own")
    start_id, ts_id, end_id = ts_between(open_client, sides=1)
    body = {"method": "stub-saddle"}
    refused = open_client.post("/api/local/ts-guess", json={**body, "ts_id": start_id})
    assert refused.status_code == 422 and "is not a transition state node" in refused.text
    refused = open_client.post("/api/local/ts-guess", json={**body, "ts_id": ts_id})
    assert refused.status_code == 422 and "one structure joined to it on each side" in refused.text
    assert "“reactant”" in refused.text and "Name start_id and end_id" in refused.text
    refused = open_client.post(
        "/api/local/ts-guess",
        json={**body, "ts_id": ts_id, "start_id": start_id, "end_id": end_id},
    )
    assert refused.status_code == 422 and "“product” is not joined to “TS”" in refused.text
    refused = open_client.post("/api/local/ts-guess", json={**body, "start_id": start_id})
    assert refused.status_code == 422 and "ts_id" in refused.text
    refused = open_client.post("/api/local/ts-guess", json=body)
    assert refused.status_code == 422

    swapped = "3\nts\nH 1.0 0.0 0.0\nO 0.0 0.0 0.0\nH -0.24 0.927 0.0\n"
    _, other_ts, _ = ts_between(open_client, xyz=swapped)
    job = open_client.post("/api/local/ts-guess", json={**body, "ts_id": other_ts}).json()
    spec = local_jobs.read_job(folder_of(open_client), job["id"])["ts_guess"]
    assert spec["ts_id"] == other_ts and spec["into_ts"] is False
    wait_for(open_client, job["id"], finished, timeout=300)
