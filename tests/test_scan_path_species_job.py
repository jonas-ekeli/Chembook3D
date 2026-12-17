"""A species joining or leaving a scan path (D120, T-PATH-25, T-PATH-26): a metal that changes
shape as it gains a ligand, `pathtools.py check` on the separated end with the leftover
interaction, and the import notes. D318c ended the cloud brief that T-PATH-23 and T-PATH-24
tested; an edge with a species cannot run on this computer by the recipe. The structures are
made up: the small ruthenium alkylidene of `olefin_complex`, and RuCl2(PH3)(=CH2) with
ethylene optimised here with GFN2-xTB 6.7.1; never one of Jonas's structures."""

import json

import numpy as np
import pytest

from chembook3d import pathtools
from chembook3d.services import atom_matching, scan_path
from tests.test_overlay import xyz_text
from tests.test_pathway import edge, node
from tests.test_scan_path_species import plan
from tests.test_species import put

# RuCl2(PH3)(=CH2), its ethylene π-complex and ethylene, each optimised alone (GFN2-xTB).
RU_14E = [
    ["Ru", -0.2094, 0.0914, 0.2602],
    ["C", -0.3296, -0.2271, 2.0912],
    ["H", 0.6337, -0.3111, 2.6114],
    ["H", -1.1985, -0.3450, 2.7375],
    ["Cl", 0.3374, 2.1568, -0.1555],
    ["Cl", 0.3657, -1.7050, -0.8358],
    ["P", -2.4047, 0.0871, -0.0031],
    ["H", -3.0410, 1.2162, -0.5104],
    ["H", -3.2547, -0.1255, 1.0720],
    ["H", -2.9890, -0.8278, -0.8737],
]
RU_COMPLEX = [
    ["C", 2.2838, 0.0001, 0.6455],
    ["C", 2.1082, -0.0027, -0.6978],
    ["H", 2.5027, 0.9255, 1.1690],
    ["H", 2.4981, -0.9243, 1.1729],
    ["H", 2.1758, 0.9203, -1.2687],
    ["H", 2.1716, -0.9284, -1.2643],
    ["Ru", -0.0204, 0.0044, 0.2308],
    ["C", -0.1710, 0.0010, 2.1161],
    ["H", 0.6795, -0.0015, 2.8004],
    ["H", -1.1330, -0.0010, 2.6394],
    ["Cl", -0.1561, 2.1739, -0.4758],
    ["Cl", -0.1805, -2.1602, -0.4904],
    ["P", -2.2708, 0.0024, -0.0005],
    ["H", -3.0641, 1.0564, 0.4134],
    ["H", -3.0611, -1.0277, 0.4735],
    ["H", -2.7126, -0.0377, -1.3129],
]
ETHYLENE = [
    ["C", 2.3778, -0.0003, 0.6119],
    ["C", 2.2027, -0.0028, -0.6930],
    ["H", 2.4546, 0.9152, 1.1756],
    ["H", 2.4505, -0.9136, 1.1796],
    ["H", 2.1295, 0.9101, -1.2608],
    ["H", 2.1250, -0.9180, -1.2567],
]
ENERGIES = {"14e": -19.519891647558, "ethylene": -6.271260262119}  # Eh, GFN2-xTB


def _ru_ids(client) -> dict:
    ids = {
        "start": node(client, label="14e", xyz=xyz_text(RU_14E), charge=0, multiplicity=1)["id"],
        "end": node(client, label="π-complex", xyz=xyz_text(RU_COMPLEX), charge=0,
                    multiplicity=1)["id"],
        "ethylene": node(client, label="ethylene", kind="species", xyz=xyz_text(ETHYLENE),
                         charge=0, multiplicity=1)["id"],
    }  # fmt: skip
    ids["edge"] = edge(client, ids["start"], ids["end"])["id"]
    put(client, f"/transitions/{ids['edge']}/species",
        {"species_id": ids["ethylene"], "direction": "joins", "count": 1})  # fmt: skip
    return ids


def test_a_metal_that_changes_shape_is_matched_by_where_its_atoms_go(open_client):
    # T-PATH-25 (D120): the 14-electron complex is not the π-complex without ethylene: its
    # chlorides swing round when ethylene leaves, so keeping Ru's handedness paired them the
    # wrong way (1.9 Å). Ru, which ethylene binds to, may change shape: the chlorides now pair
    # by where they go, and the complex fits its bound pose within 0.7 Å.
    strict = atom_matching.match(RU_14E, RU_COMPLEX[6:])
    assert strict.mapping[4:6] == [5, 4] and strict.rmsd > 1.5
    loose = atom_matching.match(RU_14E, RU_COMPLEX[6:], loose={0})
    assert loose.mapping[4:6] == [4, 5] and loose.rmsd < 0.7 and loose.inverted == []
    ids = _ru_ids(open_client)
    out = plan(open_client, {"start_id": ids["start"], "end_id": ids["end"]})
    assert out["match"]["confident"] and out["match"]["doubts"] == []
    assert out["match"]["rmsd"] < 0.7
    assert out["match"]["mapping"][:10] == list(range(7, 17))


def _pulled(separated, bound, atoms, steps=12, closer=None):
    """A made-up path from the separated structure to the bound one: the species slid in
    along a straight line as the complex changes shape, the first species `closer` to the
    complex, energies falling."""
    a, b = np.array([r[1:] for r in separated]), np.array([r[1:] for r in bound])
    frames = []
    for k in range(steps):
        xyz = a + k / (steps - 1) * (b - a)
        if k == 0 and closer is not None:
            xyz[atoms] = xyz[atoms] - closer
        rows = [[r[0], *map(float, p)] for r, p in zip(bound, xyz, strict=True)]
        frames.append(pathtools.format_frame(rows, f" energy: {-25.79 - 0.0035 * k:.6f}"))
    return "".join(frames)


def test_check_judges_the_separated_end(open_client, tmp_path):
    # T-PATH-26 (D120): `check --settings` judges the separated end on the complex and on the
    # species' closest contact, and `--apart` gives the leftover interaction from the complex
    # and the species each optimised alone; the import notes name the species.
    ids = _ru_ids(open_client)
    planned = plan(open_client, {"start_id": ids["start"], "end_id": ids["end"]})
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "start.xyz").write_text(planned["species"]["separated_xyz"], encoding="utf-8")
    (inputs / "end.xyz").write_text(planned["match"]["renumbered_xyz"], encoding="utf-8")
    start = pathtools.read_xyz(str(inputs / "start.xyz"))
    end = pathtools.read_xyz(str(inputs / "end.xyz"))
    # what a cloud job's path.json held for the species (D120), written as it was
    joining = {
        "label": "ethylene",
        "direction": "joins",
        "separated": "start",
        "atoms": planned["species"]["atoms"],
        "closest": planned["species"]["closest"],
    }
    settings = {"species": joining, "active": None}
    (inputs / "path.json").write_text(json.dumps(settings), encoding="utf-8")
    atoms = [a - 1 for a in joining["atoms"]]
    path = tmp_path / "path.xyz"
    path.write_text(_pulled(start, end, atoms), encoding="utf-8")
    report = pathtools.check(
        str(path), start, end, active=settings["active"], species=joining,
        apart=[ENERGIES["14e"], ENERGIES["ethylene"]],
    )  # fmt: skip
    separated = report["separated"]
    assert separated["end"] == "start" and separated["reached"] and report["reached_start"]
    assert separated["complex_rmsd"] < 0.01
    assert separated["closest_contact"] == pytest.approx(joining["closest"], abs=0.01)
    leftover = (-25.79 - ENERGIES["14e"] - ENERGIES["ethylene"]) * pathtools.HARTREE_KCAL
    assert separated["leftover_kcal"] == pytest.approx(leftover)
    assert report["good"] and report["stray_bond_changes"] == []
    # The species too close at the start: not apart.
    line = np.array(start[atoms[0]][1:]) - np.array(start[0][1:])
    path.write_text(_pulled(start, end, atoms, closer=0.25 * line), encoding="utf-8")
    report = pathtools.check(str(path), start, end, species=joining)
    assert report["separated"]["closest_contact"] < pathtools.SEPARATED
    assert not report["reached_start"] and not report["good"]
    # Read the other way, the separated end is the end and stands in for its RMSD.
    back = tmp_path / "back.xyz"
    path.write_text(_pulled(start, end, atoms), encoding="utf-8")
    frames = pathtools.read_frames(str(path))
    back.write_text("".join(pathtools.format_frame(r, c) for c, r in reversed(frames)), "utf-8")
    leaving = dict(joining, separated="end")
    report = pathtools.check(str(back), end, start, active=settings["active"], species=leaving)
    assert report["judged_on"] == "the complex, with the species apart"
    assert report["reached_end"] and report["good"] and "reached_start" not in report

    # The command line, with the energies of each alone from their xtbopt.xyz.
    for name, rows, energy in (("c.xyz", RU_14E, ENERGIES["14e"]),
                               ("s.xyz", ETHYLENE, ENERGIES["ethylene"])):  # fmt: skip
        (tmp_path / name).write_text(
            pathtools.format_frame(rows, f" energy: {energy} gnorm: 0.0007 xtb: 6.7.1"), "utf-8"
        )
    args = ["check", str(path), str(inputs / "start.xyz"), str(inputs / "end.xyz")]
    apart = ["--apart", str(tmp_path / "c.xyz"), str(tmp_path / "s.xyz")]
    assert pathtools.main([*args, "--settings", str(inputs / "path.json"), *apart, "--json"]) == 0
    with pytest.raises(SystemExit):
        pathtools.main([*args, *apart])  # --apart needs the species from --settings

    def notes(report):
        job = {"id": "j", "scan_path": {"species": joining}}
        return scan_path._notes(job, {"path": {"species": report}}, "14e", "π-complex")

    text = notes({"closest_contact": 4.04, "leftover_kcal": -2.2})
    assert "“ethylene” joins along this path (D120)." in text
    assert "a few Å from the complex at the start end, not apart (closest contact 4.0 Å)." in text
    assert "lies 2.2 kcal/mol below the complex and “ethylene” each optimised alone." in text
    assert "each optimised alone" not in notes(None) and "ethylene" in notes(None)
    assert "ethylene" not in scan_path._notes({"id": "j"}, {"path": {}}, "A", "B")
