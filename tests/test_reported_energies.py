"""Energies a paper reports (D343c-e, A243, FR-MCP-33): T-EN-67, T-EN-68, T-OPS-27."""

import pytest
from sqlalchemy import select

from chembook3d.models import Calculation, HistoryEntry, Node
from chembook3d.services.records import RecordError
from chembook3d.services.reported_energies import _holds_number, parse_printed
from tests.pdf_text import write_pdf
from tests.test_energies import add_energies, energetic, svp, view  # noqa: F401
from tests.test_playground_merge import ORIGIN, _node, _ok, _state, _without_times, page  # noqa: F401

SI = [
    ["Table S2. Free energies in kcal/mol at 298 K", "INT1 0.0", "TS1 12.3", "INT2 -5.2"],
    ["TS2 124.0 and compound 7a"],
]
HEADER = {
    "citation": "A. Author, J. Test 2026",
    "doi": "10.0000/test",
    "quantity": "ΔG",
    "energy_type": "G",
    "level": "DLPNO-CCSD(T)/def2-TZVP//B3LYP-D3",
    "conditions": "298 K, THF",
    "zero": "",
}


def _value(node_id: str, name: str, printed: str | None, **more) -> dict:
    return {"node_id": node_id, "name": name, "printed": printed, **more}


def _zero(node_id: str, name: str = "INT1", **more) -> dict:
    return _value(node_id, name, "0.0", is_zero=True, page=1, **more)


def _record(client, values: list[dict], **more):
    return client.post("/api/reported-energies", json={**HEADER, "values": values, **more})


def _sets(client) -> list[dict]:
    return _ok(client.get("/api/reported-energies"))["sets"]


def _reported(client, node_id: str) -> list[dict]:
    return _ok(client.get(f"/api/nodes/{node_id}"))["reported"]


def test_a_printed_number_is_read_strictly():
    for printed, number in (
        ("\u221212,3", -12.3),
        ("\u2014\u20091.2", -1.2),
        ("+ 4.0", 4.0),
        (" .5 ", 0.5),
        ("12", 12.0),
    ):
        assert parse_printed(printed) == number
    for printed in ("23.1/24.5", "ca. 20", "1,234", "", "nan"):
        with pytest.raises(RecordError, match="put the rest in the note"):
            parse_printed(printed)
    # D346: whatever the text holds for a minus sign, the number without it is not on the page.
    for minus in (
        "-",
        "\u2014",
        "\xad",
        "\x02",
        "\ufffe",
        "\u2212\n",
        "\u2212\u00a0",
        "\u2212\u2009",
    ):
        assert _holds_number(f"TS1 {minus}1.2 kcal", "-1.2"), ascii(minus)
        assert not _holds_number(f"TS1 {minus}1.2 kcal", "1.2"), ascii(minus)
    for text in ("12\u201415", "12\xad15", "a well-\n15"):  # a range, a hyphenated word
        assert _holds_number(text, "15"), text


def test_values_are_recorded_checked_replaced_and_corrected(page, tmp_path):  # noqa: F811
    """T-EN-67: recording, refusals, the page check, replacing, the person's corrections."""
    _ok(page.post("/api/investigations", json={"folder": str(tmp_path / "inv"), "name": "R"}))
    a, b, c, d = (_node(page, label) for label in "ABCD")
    pdf = str(write_pdf(tmp_path / "si.pdf", SI))

    refused = _record(
        page,
        [
            _value(a, "INT1", "-76.4", unit="a.u."),
            _value(b, "TS1", "ca. 20"),
            _value(c, "INT2", None),
            _value("nowhere", "X", "1.0"),
            _value(d, "TS2", "1.0", unit="cal/mol"),
            _value(d, "TS2", "1.0", page=9, path=pdf),
        ],
        path=pdf,
    )
    assert refused.status_code == 422, refused.text
    said = refused.json()["detail"]
    for part in (
        "only relative energies are kept (D343c)",
        "ca. 20",
        "needs a note",
        "unknown node",
        "unit “cal/mol”",
        "the file has 2 pages",
    ):
        assert part in said, said
    for values, part in (
        ([_value(a, "INT1", "1.0"), _value(a, "INT1", "1.0")], "in this set twice"),
        ([_value(a, "INT1", "1.0")], "say in zero what the zero is"),
        ([_value(a, "INT1", "1.0", is_zero=True)], "must have the value 0"),
    ):
        assert part in _record(page, values).json()["detail"]
    assert _record(page, [_zero(a)], set_id="no such set").status_code == 404
    assert _sets(page) == []

    before = _ok(page.get("/api/energies/options"))
    done = _ok(
        _record(
            page,
            [
                _zero(a, place="Table S2"),
                _value(b, "TS1", "12.3", page=1),
                _value(c, "INT2", "-5.2", page=1),
                _value(d, "TS2", "24.0", page=2),  # only inside 124.0
            ],
            path=pdf,
        )
    )
    checks = {e["name"]: e["check"] for e in done["entries"]}
    assert checks == {"INT1": "text", "TS1": "text", "INT2": "text", "TS2": "not_in_text"}
    assert [e["name"] for e in done["not_found"]] == ["TS2"]
    [entry] = _reported(page, c)
    assert entry["value"] == -5.2 and entry["file"] == "si.pdf" and entry["place"] == ""
    assert _ok(page.get("/api/energies/options")) == before
    history = page.get(f"/api/history?record_id={c}").json()
    assert history[0]["field"] == "reported"

    # Replacing: nodes left out lose their value. A text file is searched whole.
    table = tmp_path / "energies.txt"
    table.write_text("INT1 0.0\nTS1 \u2212 51,4\n", encoding="utf-8")
    again = _ok(
        _record(
            page,
            [
                _zero(a, path=str(table)),
                _value(b, "TS1", "-51,4", unit="kJ/mol", path=str(table)),
                _value(c, "INT2", None, note="hidden by the arrow", page=1, path=pdf),
                _value(d, "TS2", "-12.3", from_picture=True),
            ],
            set_id=done["set_id"],
            path=pdf,
        )
    )
    checks = [e["check"] for e in again["entries"]]
    assert checks == ["text", "text", "not_read", "picture"]
    assert again["read_by_eye"] == ["TS2"] and again["not_found"] == []  # only the figure's
    assert again["entries"][1]["value"] == pytest.approx(-51.4 / 4.184)
    fewer = _ok(_record(page, [_zero(a), _value(b, "TS1", "12.3")], set_id=done["set_id"]))
    assert fewer["removed"] == 2 and _reported(page, c) == []
    assert [e["check"] for e in fewer["entries"]] == ["unchecked"] * 2  # no file named
    [found] = _sets(page)
    assert found["citation"] == HEADER["citation"] and len(found["entries"]) == 2

    # Only the app's own page corrects or removes.
    url = f"/api/reported-energies/nodes/{b}/{_reported(page, b)[0]['id']}"
    assert page.patch(url, json={"printed": "13.0"}).status_code == 403
    assert page.delete(url).status_code == 403
    assert page.delete(f"/api/reported-energies/{done['set_id']}").status_code == 403
    noted = {"printed": "12.3", "note": "from the table"}  # the page sends both (D346)
    noted = _ok(page.patch(url, json=noted, headers=ORIGIN))
    assert (noted["note"], noted["check"]) == ("from the table", "unchecked")
    for path in ("a\0b", "~nosuchuser/x"):
        said = _record(page, [_zero(a)], path=path).json()["detail"]
        assert "Cannot read" in said or "is not a file" in said  # the second on Windows
    fixed = _ok(page.patch(url, json={"printed": "13.0", "note": ""}, headers=ORIGIN))
    assert (fixed["value"], fixed["check"]) == (13.0, "user")
    assert page.patch(url, json={"printed": None}, headers=ORIGIN).status_code == 422
    assert page.delete(url, headers=ORIGIN).status_code == 204
    assert _reported(page, b) == []
    whole = f"/api/reported-energies/{done['set_id']}"
    assert page.delete(whole, headers=ORIGIN).status_code == 204
    assert _sets(page) == []


def test_reported_values_beside_the_own_ones(open_client, energetic):  # noqa: F811
    """T-EN-68: the own values are the canvas's relative ones, with the species balanced."""
    ex = energetic
    zero, far = ex.nodes["A-S0"], ex.nodes["A1-S2"]
    species = _ok(open_client.post("/api/nodes", json={"label": "L", "kind": "species"}))["id"]
    add_energies(open_client, species, -10.0)
    edge = next(
        t for t in _ok(open_client.get("/api/transitions")) if t["source_id"] == ex.nodes["A1-S1"]
    )
    joins = {"species_id": species, "direction": "joins", "count": 1}
    _ok(open_client.put(f"/api/transitions/{edge['id']}/species", json=joins))
    paper = _ok(open_client.post("/api/nodes", json={"label": "paper INT1"}))["id"]
    water = "1\n\nHe 0 0 0"
    apart = _ok(open_client.post("/api/nodes", json={"label": "apart", "xyz": water}))["id"]
    add_energies(open_client, apart, -3.0)
    with open_client.app.state.investigation.sessions.begin() as session:
        session.get(Node, zero).geometry = [["H", 0.0, 0.0, 0.0]]
        session.get(Node, far).role = "minimum"
        for calculation in session.query(Calculation).filter_by(node_id=far, type="frequency"):
            calculation.result.imaginary_count = 1  # a minimum has none: the value says so

    level = svp(open_client)
    shown = view(open_client, level, "G")
    done = _ok(
        _record(
            open_client,
            [
                _zero(paper),
                _zero(zero),
                _value(far, "TS1", "12.3"),
                _value(apart, "He", "3.0"),
            ],
        )
    )
    assert view(open_client, level, "G") == shown  # no energy reads what a paper reports

    url = f"/api/reported-energies/{done['set_id']}/compare"
    table = _ok(open_client.get(url))  # the app's level, the paper's type
    assert table["own_level"]["key"] == level and table["own_type"] == "G"
    assert table["paper_level"] == HEADER["level"] and table["zero_node"]["id"] == zero
    rows = {r["node_id"]: r for r in table["rows"]}
    assert "imaginary" in rows[far]["own_check"] and rows[zero]["own_check"] is None
    canvas = _ok(open_client.get(f"/api/energies/view?level={level}&type=G&reference={zero}"))
    assert canvas["relative"][far]["species"]  # balanced by the free species on the route
    for node_id in (zero, far):
        kcal = canvas["relative"][node_id]["value"] * 627.5094740631
        assert rows[node_id]["own"] == pytest.approx(kcal)
    assert rows[far]["reported"]["value"] == 12.3 and "difference" not in rows[far]
    assert rows[paper]["own"] is None and rows[paper]["own_message"] is None
    assert rows[apart]["own"] is None and "not its atoms" in rows[apart]["own_message"]
    assert table["notes"] == []

    other = _ok(open_client.get(f"{url}?type=E&zero_node_id={paper}"))
    assert all(r["own"] is None for r in other["rows"])
    said = " ".join(n["message"] for n in other["notes"])
    assert "The paper reports G; the own values are E." in said
    assert "None of these species has a value of your own" in said
    refused = open_client.get(f"{url}?level=nothing")
    assert refused.status_code == 422 and level in refused.json()["detail"]


def _correct(client, node_id: str, name: str, **changes) -> None:
    entry = next(e for e in _reported(client, node_id) if e["name"] == name)
    url = f"/api/reported-energies/nodes/{node_id}/{entry['id']}"
    _ok(client.patch(url, json=changes, headers=ORIGIN))


def _in_step(client, node_id: str, name: str) -> None:
    step = _ok(client.post("/api/steps", json={"name": name}))["id"]
    _ok(client.patch(f"/api/nodes/{node_id}", json={"step_id": step}))


def test_reported_values_go_with_merges_and_come_back(page, tmp_path):  # noqa: F811
    """T-OPS-27: a node merge and a playground merge bring them, value by value; both undos put
    them back."""
    folder = tmp_path / "Original"
    _ok(page.post("/api/investigations", json={"folder": str(folder), "name": "Original"}))
    a, b = _node(page, "A"), _node(page, "B")
    # The same set on the paper's node and the user's: merged, it is held once.
    _ok(_record(page, [_zero(a), _zero(b)]))
    _ok(_record(page, [_value(a, "TS1", "12.3")], zero="catalyst and substrates"))
    _ok(_record(page, [_value(a, "TS5", "5.0"), _value(b, "TS5", "5.5")], zero="catalyst"))
    _ok(page.patch(f"/api/nodes/{a}", json={"tags": ["from a paper", "checked"]}))
    before = _state(page)["nodes"]
    changes = _ok(page.post(f"/api/nodes/{a}/merge-preview", json={"into_id": b}))["changes"]
    (kept,) = [c for c in changes if "not taken" in c]  # A250: said, as a node holds one of a set
    assert "“A”'s reported energy TS5 5.0 kcal/mol" in kept and "own of that set, TS5 5.5" in kept
    _ok(page.post(f"/api/nodes/{a}/merge/{b}", json={"anyway": True}))
    assert [(e["name"], e["printed"]) for e in _reported(page, b)] == [
        ("INT1", "0.0"),
        ("TS5", "5.5"),
        ("TS1", "12.3"),
    ]
    # A250: the user's node keeps its coordinates, so it does not become a paper's.
    assert _ok(page.get(f"/api/nodes/{b}"))["tags"] == ["checked"]
    merged = next(e for e in page.get("/api/history").json() if e["action"] == "merge_nodes")
    _ok(page.post(f"/api/node-merges/{merged['id']}/undo"))
    assert _without_times(_state(page)["nodes"]) == _without_times(before)

    made = _ok(page.post("/api/playgrounds", json={"folder": str(folder), "name": "Try"}))
    _ok(_record(page, [_value(a, "INT9", "9.0")], zero="catalyst"))
    _correct(page, a, "TS1", printed="12.9")
    _correct(page, a, "INT1", note="from the playground")
    _correct(page, a, "TS5", note="only the playground")
    url = f"/api/reported-energies/nodes/{b}/{_reported(page, b)[0]['id']}"
    _ok(page.delete(url, headers=ORIGIN))
    _in_step(page, a, "Insertion")
    _ok(page.post("/api/sub-investigations", json={"label": "Box", "ids": [b]}))
    _ok(page.post("/api/investigations/close"))
    # Meanwhile, in the original: a second paper's set, and two of the same values.
    _ok(page.post("/api/investigations/open", json={"folder": str(folder)}))
    _ok(_record(page, [_value(a, "ROE", "1.5")], zero="catalyst", citation="B. Roe 2027"))
    _correct(page, a, "TS1", printed="13.1")
    _correct(page, a, "INT1", note="from the original")
    _in_step(page, a, "Elimination")
    before = _state(page)["nodes"]
    _ok(page.post("/api/investigations/close"))

    body = {"folder": made["folder"]}
    started = _ok(page.post("/api/playgrounds/merge/start", json=body, headers=ORIGIN))
    changes = [c for s in started["review"]["sections"] for c in s["changes"]]
    values = {c["label"].split("”")[0][17:]: c for c in changes if f"reported:{a}" in c["id"]}
    assert {name: (c["kind"], c["ticked"]) for name, c in values.items()} == {
        "INT1": ("conflict", False),
        "TS1": ("conflict", False),
        "TS5": ("changed", True),
        "INT9": ("changed", True),
    }
    (field,) = values["INT1"]["fields"]  # only the notes differ
    assert field["playground"] == "INT1 0.0 kcal/mol, note: from the playground"
    assert field["original"] == "INT1 0.0 kcal/mol, note: from the original"
    (field,) = next(c for c in changes if c["id"] == f"node:{a}")["fields"]
    assert field == {
        "field": "step",
        "base": "No step",
        "playground": "Insertion",
        "original": "Elimination",
        "conflict": True,
    }
    assert "canvas: Main canvas → Box" in [c["summary"] for c in changes]
    # The playground's side of one conflict, the original's of the other: each decides its value.
    body["ticked"] = [c["id"] for c in changes if c["ticked"]] + [values["TS1"]["id"]]
    _ok(page.post("/api/playgrounds/merge", json=body, headers=ORIGIN))
    assert [(e["name"], e["printed"], e["note"]) for e in _reported(page, a)] == [
        ("INT1", "0.0", "from the original"),
        ("TS1", "12.9", ""),
        ("TS5", "5.0", "only the playground"),
        ("ROE", "1.5", ""),
        ("INT9", "9.0", ""),
    ]
    assert [e["name"] for e in _reported(page, b)] == ["TS5"]
    entry = next(e for e in page.get("/api/history").json() if e["undo"] == "merge")
    copied = select(HistoryEntry).where(
        HistoryEntry.merge_entry_id == entry["id"], HistoryEntry.field == "reported"
    )
    with page.app.state.investigation.sessions() as session:
        assert len(list(session.scalars(copied))) == 4  # not the note that was not taken
    _ok(page.post(f"/api/playgrounds/merge/{entry['id']}/undo", headers=ORIGIN))
    assert _without_times(_state(page)["nodes"]) == _without_times(before)
