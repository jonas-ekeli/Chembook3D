"""Coordinates printed in a paper found by the app and made into nodes (D343, A243). All the
material is synthetic: `tests/pdf_text.py` writes the PDFs, so no paper is copied."""

import re

from chembook3d.services import paper_doubts
from chembook3d.services.paper_structures import find_sets, read
from tests.pdf_text import write_pdf

WATER = ["O 0.000000 0.000000 0.117000", "H 0.000000 0.757000 -0.471000"]
WATER += ["H 0.000000 -0.757000 -0.471000"]


FAR_AWAY = ["C 40.000000 0.000000 0.000000", "C 41.400000 0.000000 0.000000"]
FAR_WATER = [line.replace("0.000000", "2.800000", 1) for line in WATER]


# Seven atoms in a chain, 1.4 Å apart.
CHAIN = [f"{element} {1.4 * n:.6f} -0.500000 0.300000" for n, element in enumerate("CCOCNCC")]
SERIALS = [f"{n} {line}" for n, line in enumerate(CHAIN, start=1)]


def _sets(*lines: str):
    return find_sets(["\n".join(lines)], numbered=False)


def _paged(*pages: list[str]):
    return find_sets(["\n".join(page) for page in pages], numbered=True)


def _said(found) -> str:
    return " ".join(found.doubts)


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


def test_a_damaged_line_is_read_in_one_way_or_doubted():
    """T-MCP-69 (D346): a sign or column that can be read in one way only is; else both pieces
    of the set are doubted, and so are lost numbers, stray counts, bohr and guessed elements."""
    readable = ["C 1.4 - 0.500000 0.300000", "C 1.400000-0.500000 0.300000"]
    readable += [f"C 1.4 {dash}0.500000 0.3" for dash in "\u2014\xad\x02\ufffe"]
    readable += ["C 1.400000 0.300000 -\n0.500000", "H12A 1.4 -0.500000 0.300000"]
    readable += ["C 1,400000 -0,500000 0,300000"]
    for line in readable:
        (found,) = _sets("TS1", CHAIN[0], line, *CHAIN[2:])
        assert not found.doubts and -0.5 in (found.atoms[1].y, found.atoms[1].z), line

    lost = ["C 4.20 -0.50 0.30", "C 4.2 -0.500000 OOO", "C1S 4.2 -0.500000 0.300000"]
    lost += [f"{CHAIN[3]} {CHAIN[3]}", "ATOM 4 ?? 4.200 -0.500 0.300"]
    for line in lost:
        first, second = _sets("TS1", *CHAIN[:3], line, *CHAIN[4:])
        assert "below the set looks like an atom" in _said(first), line
        assert "above the set looks like an atom" in _said(second) and not second.label, line
    (origin,) = _sets("TS1", "C 0 0 0", *CHAIN[1:])
    assert "“C 0 0 0”" in _said(origin) and origin.label == "TS1"
    (joined,) = _sets("intermediate 3 Ru 0.1000 0.2000 1.9000", *CHAIN)
    assert "above the set" in _said(joined) and joined.label == "intermediate 3"
    energies = ["Zero-point correction= 0.829533", *["E = -76.026760"] * 3]
    assert "above the set" in _said(_sets("TS1", CHAIN[0], *energies, *CHAIN[1:])[0])
    for after in ("TS2", "0 1", "C, 62.15; H, 5.21; N, 3.30", "At 298.15 K, 1 atm"):
        assert not _sets("TS1", *CHAIN, after)[0].doubts, after

    (gap,) = _sets("TS1", *SERIALS[:3], *SERIALS[4:])
    assert "go from 3 to 5" in _said(gap)
    (late,) = _sets("TS1", *SERIALS[2:])
    assert "begin at 3" in _said(late)
    per_element = ["C1 0.0 0.0 0.000", "C2 0.0 0.0 1.400", "H1 0.0 1.0 0.000", "H2 0.0 1.0 1.400"]
    (one,) = _sets("TS1", *per_element)
    assert len(one.atoms) == 4 and not one.doubts

    # A number above that is no atom count neither cuts the set nor hides behind a multiple.
    for number, atoms in (("5", 7), ("3", 6), ("1", 7)):
        (whole,) = _sets(number, "S1", *CHAIN[:atoms])
        assert f"says {number} atoms" in _said(whole) and len(whole.atoms) == atoms
    (counted,) = _sets("7", "3", *CHAIN)  # the title is a compound's number
    assert counted.declared_atoms == 7 and not counted.doubts
    frames = _sets("3", "both", *WATER, *WATER, *WATER)
    assert [len(s.atoms) for s in frames] == [3, 3, 3] and not any(s.doubts for s in frames)

    bohr = [f"H {2.06 * n:.4f} {2.0 * (n % 2):.4f} 0.0000" for n in range(3)]
    bohr = [f"C {2.06 * n:.4f} 0.0000 1.9000" for n in range(3)] + bohr
    hydride = ["Al 0.0 0.0 0.000", "H 0.0 0.0 1.600", "H 1.6 0.0 0.000", "H 0.0 1.6 0.000"]
    assert "bohr" in _said(_sets("TS1", *bohr)[0]) and not _sets("AlH3", *hydride)[0].doubts
    for heading, doubted in (
        ("Coordinates (bohr)", True),
        ("Cartesian coordinates in a.u.", True),
        ("Coordinates (Å) and energies (a.u.)", False),
    ):
        assert ("in bohr" in _said(_sets(heading, *CHAIN)[0])) == doubted, heading
    names = [f"ATOM {n} {name} A 1 {n * 1.4:.3f} 0 0.000" for n, name in enumerate(["N", "CA"], 1)]
    names = [line.replace(" 0 ", " 0.000 ") for line in names]
    assert "read from the atoms' names" in _said(_sets("x", *names)[0])

    for lines, state in (
        (["total charge 0.35 e", "0 1"], (0, 1)),
        (["charge 0.35 on Ru"], (None, None)),
        (["charge: 1-", "Multiplicity: 2"], (-1, 2)),
        (["Charge 2+, multiplicity 1"], (2, 1)),
        (["\u22121 1"], (-1, 1)),
        (["charge = 3", *["text"] * 6], (None, None)),
    ):
        (found,) = _sets(*lines, *CHAIN)
        assert (found.charge, found.multiplicity) == state, lines


def test_titles_and_page_breaks(tmp_path, monkeypatch):
    """T-MCP-70 (D346): a title at a page's top is no running header, however it is numbered; a
    set that a page may have broken is doubted on both sides."""
    pages = [[f"TS{n}", "Charge = 0 Multiplicity = 1", *CHAIN, f"S{n + 3}"] for n in range(1, 6)]
    found = _paged(*pages)
    assert [s.label for s in found] == [f"TS{n}" for n in range(1, 6)]
    assert all((s.charge, s.multiplicity) == (0, 1) and not s.doubts for s in found)
    untitled = _paged(*([*CHAIN, f"S{n}"] for n in range(1, 4)))  # nothing between them
    assert len(untitled) == 3 and all("page break" in _said(s) for s in untitled)

    # Header and footer that follow the page number, or are the same: one set, no doubt.
    header = ["J. Test 2026, page {}", "Supporting Information"]
    text = [[header[0].format(n), header[1], "words", f"S{n}"] for n in range(1, 5)]
    halves = [["TS1", *CHAIN[:4]], CHAIN[4:]]
    split = [[header[0].format(n), header[1], *half, f"S{n}"] for n, half in enumerate(halves, 5)]
    (whole,) = _paged(*text, *split)
    assert (whole.label, len(whole.atoms), whole.doubts) == ("TS1", 7, [])
    (apart,) = _paged(*text, split[0], [*split[1][:2], *FAR_AWAY, "S6"])
    assert "Å from those before" in _said(apart)

    for foot, top in (
        ([], ["Atom X Y Z"]),
        ([], ["Table S1 (continued)", "Atom X Y Z"]),
        (["Supporting Information"], []),
        (["S1"], ["Author et al."]),
        (["1"], []),
    ):
        first, second = _paged(["TS1", *CHAIN[:4], *foot], [*top, *CHAIN[4:]])
        assert "go on in set 2" in _said(first) and "rest of set 1" in _said(second), (foot, top)
    first, second = _paged(
        ["TS1", *SERIALS[:4]], ["A new title", "of", "the", "table", *SERIALS[4:]]
    )
    assert "numbers go on from 4 to 5" in _said(first)
    first, second = _paged(["TS1", *CHAIN], ["TS2", *CHAIN])
    assert not first.doubts + second.doubts

    below = tmp_path / "below.txt"
    below.write_text("\n".join(["Coordinates", *CHAIN, "TS1", *CHAIN, "TS2"]), encoding="utf-8")
    assert "below their coordinates" in read(below).notes[0]
    below.write_text("\n".join(["TS1", *CHAIN, "TS2", *CHAIN, "References"]), encoding="utf-8")
    assert read(below).notes == []
    monkeypatch.setattr(paper_doubts, "MAX_ATOMS", 5)
    below.write_text("\n".join(["x " + "1" * 60_000, *CHAIN]), encoding="utf-8")
    assert "too many" in _said(read(below).sets[0])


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
    for path in ("a\0b", "~nosuchuser/x"):  # D346
        refused = open_client.get("/api/papers/structures", params={"path": path})
        assert refused.status_code == 422, path
        assert re.search("Cannot read|is not a file", refused.json()["detail"]), path  # Windows
    odd = tmp_path / "odd.txt"
    odd.write_text("\n".join(["\u00b2", *WATER]), encoding="utf-8")
    answer = open_client.get("/api/papers/structures", params={"path": str(odd)})
    assert answer.json()["count"] == 1
