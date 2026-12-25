"""Coordinates printed in a paper found by the app and made into nodes (D343, A243). All the
material is synthetic: `tests/pdf_text.py` writes the PDFs, so no paper is copied."""

from chembook3d.services.paper_structures import find_sets
from tests.pdf_text import write_pdf

WATER = ["O 0.000000 0.000000 0.117000", "H 0.000000 0.757000 -0.471000"]
WATER += ["H 0.000000 -0.757000 -0.471000"]


FAR_WATER = [line.replace("0.000000", "2.800000", 1) for line in WATER]


def _sets(*lines: str):
    return find_sets(["\n".join(lines)], numbered=False)


def test_every_line_form_and_what_is_no_coordinate_line():
    """T-MCP-69: every way an atom is written is read; page headers inside a set, sets that
    follow each other, labels, charge and multiplicity; tables give nothing; a lost sign or a
    wrong count is a doubt."""
    forms = [
        ("C 0.000 0.000 0.000", "H 0.000 0.000 1.090"),
        ("C1 0.000 0.000 0.000", "H2 0.000 0.000 1.090"),
        ("1 C 0.000 0.000 0.000", "2 H 0.000 0.000 1.090"),
        ("C 0 0.000 0.000 0.000", "H -1 0.000 0.000 1.090"),
        ("C,0.000,0.000,0.000", "H,0,0.000,0.000,1.090"),
        ("6 0.000000 0.000000 0.000000", "1 0.000000 0.000000 1.090000"),
        ("1 6 0 0.000000 0.000000 0.000000", "2 1 0 0.000000 0.000000 1.090000"),
        ("C 0.000E+00 0.000D+00 0.000", "H 0.0E+00 \u22120.000 \u22121.090000E+00"),
        ("HETATM 1 C 0 0.000 0.000 0.000 C", "ATOM 2 H1 MOL A 1 0.000 0.000 1.090 1.00 0.00"),
        ("C 0.000 0.000 0.000 C 0.12", "H 0.000 0.000 1.090 H"),
    ]
    for lines in forms:
        (found,) = _sets("TS1", *lines)
        assert [a.element for a in found.atoms] == ["C", "H"], lines
        assert abs(found.atoms[1].z) == 1.09 and found.label == "TS1" and not found.doubts, lines

    tables = [
        "C(1) 0.1234(5) 0.5678(3) 0.9012(4) 0.021(1)",
        "C1 1234 5678 9012 33",
        "H1A 0.12345(6) 0.5 0.25",
        "1 -706.533564 0.175338 -706.832155 -707.535013",
        "2 -806.533564 0.175338 -806.832155 -807.535013",
        "C1-C2 1.402",
        "C 62.15 5.21 3.30",
    ]
    assert _sets("Table S5.", *tables) == []
    fractions = [f"C {x} 0.2500 0.1000" for x in ("0.1000", "0.1200", "0.5000", "0.7", "0.9000")]
    assert _sets("Atomic coordinates", *fractions) == []
    assert _sets("one atom only", WATER[0]) == []

    xyz = _sets(
        *("3", "water, E = -76.026760", *WATER),
        *("1", "Cl-", "Cl 0.000 0.000 0.000"),
        *("3", "-76.026760", *WATER),
        *("", "TS 2a (275.02i cm-1)", "Charge = 1 Multiplicity = 2", *WATER),
        *("TS 2a (275.02i cm-1)", "0 1", "H2O", *WATER, *FAR_WATER),
    )
    assert [(s.number, s.label, len(s.atoms), s.declared_atoms) for s in xyz] == [
        (1, "water", 3, 3),
        (2, "Cl-", 1, 1),
        (3, "", 3, 3),
        (4, "TS 2a", 3, None),
        (5, "TS 2a", 6, None),
    ]
    assert (xyz[3].charge, xyz[3].multiplicity, xyz[4].charge, xyz[4].multiplicity) == (1, 2, 0, 1)
    assert xyz[0].formula == "H2O" and xyz[0].heading == ["3", "water, E = -76.026760"]
    # Two sets with nothing between them are split by the declared count; serials restarting
    # split them without one.
    twice = _sets("3", "both", *WATER, *WATER)
    assert [len(s.atoms) for s in twice] == [3, 3] and not twice[0].doubts + twice[1].doubts
    serials = ["1 O 0.000 0.000 0.000", "2 H 0.000 0.000 0.970"]
    assert [len(s.atoms) for s in _sets("x", *serials, *serials)] == [2, 2]

    (lost,) = _sets("4", "lost", WATER[0], WATER[1], "O 0.000000 9.757000 -0.471000")
    assert "says 4 atoms above it; 3" in lost.doubts[0] and "from every other" in lost.doubts[1]
    (sign,) = _sets("4", "sign", *WATER, "H 0.000000 0.757000 -0.470000")
    assert "Atoms 2 and 4 are 0.00 Å apart" in sign.doubts[0]
    (broken,) = _sets("3", "broken", WATER[0], "H 0.000000 0.757 OOO", "x", *WATER[1:])
    assert len(broken.atoms) == 3 and "stand inside the set" in broken.doubts[0]


def test_sets_of_a_pdf_listed_and_made_nodes(open_client, tmp_path):
    """T-MCP-70: a PDF with a set across a page break and a repeated label listed page by
    page without coordinates; nodes made from the file with their source; a doubt, a changed
    file, a wrong multiplicity or an unknown set refuses the whole call."""
    pages = [
        ["Running title of the SI", "9a", "3", "H2O", *WATER[:2], "S1"],
        ["Running title of the SI", WATER[2], "9a", "3", WATER[0], WATER[1], "S2"],
        ["Running title of the SI", "H 0.000000 0.757000 -0.470000", "S3"],
    ]
    pdf = write_pdf(tmp_path / "si.pdf", pages)
    listed = open_client.get("/api/papers/structures", params={"path": str(pdf)})
    assert listed.status_code == 200, listed.text
    listed = listed.json()
    assert listed["pages"] == 3 and listed["count"] == 2 and listed["more"] is None
    first, second = listed["sets"]
    assert (first["page"], first["last_page"], first["label"], first["atoms"]) == (1, 2, "9a", 3)
    assert (second["page"], second["last_page"], second["label"]) == (2, 3, "9a")
    assert "doubts" not in first and "Å apart" in second["doubts"][0]
    assert "atoms_xyz" not in first and "0.757" not in str(listed)
    params = {"path": str(pdf), "find": "9A", "offset": 1}
    found = open_client.get("/api/papers/structures", params=params).json()
    assert found["count"] == 2 and [s["number"] for s in found["sets"]] == [2]

    def make(**body):
        body = {"path": str(pdf), "sha256": listed["sha256"], **body}
        return open_client.post("/api/papers/structures/nodes", json=body)

    refused = make(nodes=[{"set": 1, "charge": 1, "multiplicity": 1}, {"set": 2}, {"set": 7}])
    reason = refused.json()["detail"]
    assert refused.status_code == 422 and "cannot have multiplicity 1" in reason
    assert "set 2 is doubted" in reason and "page 2" in reason and "set 7 is not" in reason
    changed = make(sha256="0" * 64, nodes=[{"set": 1}])
    assert changed.status_code == 422 and "has changed" in changed.json()["detail"]
    assert open_client.get("/api/nodes").json() == []

    made = make(
        nodes=[
            {"set": 1, "role": "minimum"},
            {"set": 2, "label": "9a again", "anyway": "checked", "charge": 0, "multiplicity": 1},
            {"set": 1, "kind": "species", "label": "water"},
        ]
    )
    assert made.status_code == 201, made.text
    made = made.json()["nodes"]
    assert [(n["label"], n["set"], n["formula"]) for n in made][:2] == [
        ("9a", 1, "H2O"),
        ("9a again", 2, "H2O"),
    ]
    assert "10 electrons" in made[0]["electrons_note"] and "electrons_note" not in made[1]
    nodes = {n["id"]: n for n in open_client.get("/api/nodes?include_xyz=true").json()}
    one, two, species = (nodes[n["node_id"]] for n in made)
    assert one["status"] == "planned" and one["tags"] == ["from a paper"]
    assert one["role"] == "minimum" and "-0.75700000" in one["xyz"]
    assert one["notes"] == 'Coordinates from si.pdf, pages 1-2, set 1 ("9a"), read by the app.'
    assert "Doubt: Atoms" in two["notes"] and two["notes"].endswith("Taken anyway: checked")
    assert species["kind"] == "species" and two["pos_x"] > one["pos_x"]
    history = open_client.get("/api/history", params={"record_id": one["id"]}).json()
    assert [h["action"] for h in history] == ["create"]


def test_files_not_read(open_client, tmp_path, config_dir):
    """A Word file, an archive and the app's own folder are refused; a scan says what to do."""
    scan = write_pdf(tmp_path / "scan.pdf", ["picture"])
    answer = open_client.get("/api/papers/structures", params={"path": str(scan)}).json()
    assert answer["sets"] == [] and "no text layer" in answer["notes"][0]
    config_dir.mkdir(exist_ok=True)
    for path, reason in (
        (tmp_path / "si.docx", "save it as PDF"),
        (tmp_path / "si.zip", "unpack it first"),
        (config_dir / "a.xyz", "settings"),
    ):
        path.write_bytes(b"PK\x03\x04")
        refused = open_client.get("/api/papers/structures", params={"path": str(path)})
        assert refused.status_code == 422 and reason in refused.json()["detail"], path
