"""D303b (part 3): a TS child from a structure the agent chose, prepared by the Saga helper as
the person approved it, checked by the keeper and verified on its named bonds."""

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from chembook3d.api import hpc_jobs
from chembook3d.models import Role
from chembook3d.remote import saga_access, saga_verify
from chembook3d.remote import saga_prepare as helper
from tests import preopt_fixture
from tests.test_saga_node_helper import (  # noqa: F401
    _calls,
    _finish,
    child,
    linux,
    pilot,
    prepare,
    status,
    submit,
)
from tests.test_saga_node_transport import POLICY, ROOT, responding
from tests.test_saga_scan import scan_request
from tests.test_saga_scan_top import finish_scan, top_request

CHOSEN = "3\nfrom the node's geometry\nO 0 0 0\nH 0 0.757 0.587\nH 0 -0.957 0.687\n"
EXCEPTION = {
    "rule": "ts_from_structure",
    "reason": "No mode of the parent passed D269; the node's own geometry is a better guess.",
    "confirmation": "d" * 32,
    "at": "2026-12-04T10:00:00Z",
}
SOURCE = "node TS1's geometry, hydrogen 3 moved towards the oxygen"


def write_chosen(pilot, name="ts-guess.xyz", text=CHOSEN):  # noqa: F811
    (pilot.root / "geometries" / name).write_text(text)
    return helper.digest(text.encode())


def structure(pilot, attempt="8" * 32, request="3" * 32, **changes):  # noqa: F811
    fields = {
        "operation": "prepare_node_ts_structure",
        "request": request,
        "attempt": attempt,
        "geometry": "ts-guess.xyz",
        "charge": 0,
        "multiplicity": 1,
        "bonds": [[1, 3]],
        "source": SOURCE,
        "xyz_sha256": helper.digest(CHOSEN.encode()),
        "exception": EXCEPTION,
        **changes,
    }
    fields = {k: v for k, v in fields.items() if v is not None}
    return helper.dispatch(fields, pilot.policy)


@linux
def test_ts_child_from_a_chosen_structure_runs_all_steps_unconstrained(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    digest = write_chosen(pilot)
    prepared = structure(pilot, bonds=[[1, 3], [2, 3]])
    assert prepared["kind"] == "child" and prepared["freeze"] == [[1, 3], [2, 3]]
    assert prepared["structure"] == {"xyz": "ts-guess.xyz", "sha256": digest, "source": SOURCE}
    assert prepared["exception"] == EXCEPTION and prepared["job_file"] == "ts-project.jd"
    assert prepared["input_name"] == "ts-guess.inp"
    steps = helper.linked_steps(prepared["input"])
    assert len(steps) == 5 and "TS" in steps[3]
    # verdict bonds, not constraints: no ModRedundant and no frozen line in the input
    assert "ModRedundant" not in prepared["input"]
    assert saga_access.constraint_lines(prepared["input"]) == []
    # the receipt on Saga holds the exception, the source and the freeze (D303f, A216)
    stored = helper.prepared_node(pilot.control, prepared["attempt"])
    assert stored["exception"] == EXCEPTION and stored["structure"]["source"] == SOURCE
    assert stored["freeze"] == [[1, 3], [2, 3]] and "checkpoint_name" not in stored
    # the helper's own copy of the geometry, the agent's file untouched
    written = helper.parse_xyz((Path(prepared["directory"]) / "ts-guess.xyz").read_bytes())
    assert [a[0] for a in written] == ["O", "H", "H"]
    assert (pilot.root / "geometries/ts-guess.xyz").read_text() == CHOSEN
    assert _calls(pilot.home / "generator-calls") == ["ts-guess.xyz"]
    # repeated, it is recovered; changed, refused
    assert structure(pilot, bonds=[[1, 3], [2, 3]]) == prepared
    with pytest.raises(ValueError, match="different arguments"):
        structure(pilot, bonds=[[1, 3]])
    with pytest.raises(ValueError, match="different arguments"):
        structure(pilot, bonds=[[1, 3], [2, 3]], source="another frame")
    # Submitted without a checkpoint: the first step starts from the chosen coordinates.
    receipt = submit(pilot, prepared)
    assert [p.name for p in Path(receipt["directory"]).iterdir()] == ["ts-guess.inp"]
    # It opened the node request, as a parent would, with the node's state.
    state = json.loads((pilot.control / ("node-request-" + "3" * 32 + ".json")).read_text())
    assert (state["charge"], state["multiplicity"]) == (0, 1)
    assert state["started"] == {"8" * 32: "child"}


@linux
@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"geometry": "../ts-guess.xyz"}, "Invalid node request"),
        ({"geometry": "ts-guess.txt"}, "Invalid node request"),
        ({"geometry": "missing.xyz"}, "No such file|Missing"),
        ({"xyz_sha256": "0" * 64}, "not the structure the person approved"),
        ({"bonds": []}, "Invalid freeze"),
        ({"bonds": [[1, 2], [1, 3], [2, 3], [1, 2, 3], [3, 2]]}, "bonds, each by two atom"),
        ({"bonds": [[1, 2], [2, 1]]}, "each frozen coordinate once"),
        ({"bonds": [[1, 1]]}, "Invalid freeze"),
        ({"bonds": [[1, 4]]}, "atom numbers"),
        ({"bonds": [[1, 2, 3]]}, "each by two atom numbers"),
        ({"charge": 1, "multiplicity": 2}, "the node has charge 1 and multiplicity 2"),
        ({"charge": True}, "Invalid node request"),
        ({"source": " "}, "Invalid node request"),
        ({"source": "x" * 201}, "Invalid node request"),
        ({"source": "a\nb"}, "Invalid node request"),
        ({"exception": None}, "Unexpected fields"),
        ({"exception": {**EXCEPTION, "rule": "stop_salvage"}}, "Invalid exception record"),
        ({"exception": {**EXCEPTION, "confirmation": "x"}}, "Invalid exception record"),
        ({"extra": 1}, "Unexpected fields"),
    ],
)
def test_ts_child_from_a_chosen_structure_refuses(pilot, change, message):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    write_chosen(pilot)
    with pytest.raises((ValueError, OSError), match=message):
        structure(pilot, **change)
    assert not (pilot.control / ("node-" + "8" * 32 + ".done")).exists()


@linux
def test_ts_child_from_a_chosen_structure_refuses_links_and_bad_files(pilot):  # noqa: F811
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    write_chosen(pilot)
    link = pilot.root / "geometries/linked.xyz"
    link.symlink_to(pilot.root / "geometries/ts-guess.xyz")
    with pytest.raises(ValueError, match="regular file"):
        structure(pilot, geometry="linked.xyz")
    short = write_chosen(pilot, "short.xyz", "5\nmissing two atoms\n" + CHOSEN.split("\n", 2)[2])
    with pytest.raises(ValueError, match="atom count does not match"):
        structure(pilot, attempt="9" * 32, geometry="short.xyz", xyz_sha256=short)
    odd = write_chosen(pilot, "odd.xyz", CHOSEN.replace("H 0 -0.957", "h 0 -0.957"))
    with pytest.raises(ValueError, match="element symbol"):
        structure(pilot, attempt="a" * 32, geometry="odd.xyz", xyz_sha256=odd)


@linux
def test_ts_child_from_a_chosen_structure_keeps_the_requests_state(pilot):  # noqa: F811
    """D271a: the request a parent opened keeps its charge and multiplicity."""
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    parent = prepare(pilot)
    submit(pilot, parent)
    write_chosen(pilot)
    with pytest.raises(ValueError, match="opened for charge 0 and multiplicity 1"):
        structure(pilot, charge=1, multiplicity=2)
    assert structure(pilot)["request"] == parent["request"]


@linux
def test_a_third_ts_child_of_any_kind_is_refused(pilot):  # noqa: F811
    """D271c, D277c, D303b: a TS child of a parent, one from a scan's top and one from a chosen
    structure share the request's 2 TS children, at preparation and at submission."""
    helper.enroll_jobs("min-project.jd", "ts-project.jd")
    write_chosen(pilot)
    scan = helper.dispatch(
        scan_request(scan={"atoms": [1, 2], "steps": 4, "step": 0.025}, hold=[]), pilot.policy
    )
    submit(pilot, scan)
    output, _ = finish_scan(scan)
    top = helper.dispatch(top_request(scan, output, attempt="b" * 32), pilot.policy)
    chosen = structure(pilot, request=scan["request"])
    late = structure(pilot, attempt="c" * 32, request=scan["request"])
    parent = prepare(pilot, attempt="d" * 32, request=scan["request"])
    submit(pilot, parent)
    parent_output, checkpoint = _finish(pilot, parent)
    assert submit(pilot, top)["state"] == "submitted"
    assert submit(pilot, chosen)["state"] == "submitted"
    with pytest.raises(ValueError, match="already started 2 TS children"):
        submit(pilot, late)
    assert status(pilot, late)["state"] == "prepared"
    with pytest.raises(ValueError, match="started its 2 TS children"):
        child(pilot, parent, parent_output, checkpoint, attempt="e" * 32)
    with pytest.raises(ValueError, match="started its 2 TS children"):
        structure(pilot, attempt="f" * 32, request=scan["request"])


# ---------- the keeper's side (saga_access) ----------

REQUEST = {
    "request": "3" * 32,
    "attempt": "4" * 32,
    "geometry": "ts-guess.xyz",
    "charge": 0,
    "multiplicity": 1,
    "bonds": [[1, 3]],
    "source": SOURCE,
    "xyz_sha256": "8" * 64,
    "exception": EXCEPTION,
}


def _preview(**change):
    inp = "--Link1--\n".join(
        f"%chk=ts-guess\n#p B3LYP/Gen\n# {job}\n\nt\n\n0 1\n" + ("O 0 0 0\n" if n == 0 else "")
        for n, job in enumerate(["SP", "SP Geom=Check", "Stable", "Opt=(TS,CalcFC)", "Freq"])
    )
    result = {
        "kind": "child",
        **{k: REQUEST[k] for k in ("request", "attempt", "geometry", "charge", "multiplicity")},
        "freeze": [[1, 3]],
        "structure": {"xyz": "ts-guess.xyz", "sha256": "8" * 64, "source": SOURCE},
        "exception": EXCEPTION,
        "job_file": "ts-project.jd",
        "job_sha256": "2" * 64,
        "generator_sha256": "5" * 64,
        "builder": "submit_all_DFT.sh",
        "input_name": "ts-guess.inp",
        "xyz_sha256": "6" * 64,
        "state": "prepared",
        "directory": ROOT + "/node-" + REQUEST["attempt"],
        "input": inp,
        "limits": {"parent": 2, "child": 2},
    }
    if "input" in change:
        change["input"] = change["input"](inp)
    result.update(change)
    return {**result, "revision": hashlib.sha256(result["input"].encode()).hexdigest()}


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"freeze": [[1, 2]]},
        {"freeze": None},
        {"structure": {"xyz": "ts-guess.xyz", "sha256": "9" * 64, "source": SOURCE}},
        {"structure": {"xyz": "ts-guess.xyz", "sha256": "8" * 64, "source": "other"}},
        {"exception": {**EXCEPTION, "reason": "other"}},
        {"geometry": "guess.xyz", "input_name": "guess.inp"},
        {"job_file": "min-project.jd"},
        {"builder": "../x"},
        {"input": lambda t: t + "B 1 3 F\n\n"},
        {"input": lambda t: t.replace("Opt=(TS,CalcFC)", "Opt=(TS,CalcFC,ModRedundant)")},
        {"input": lambda t: t.replace("Opt=(TS,CalcFC)", "Opt=(CalcFC)")},
        {"input": lambda t: t.replace("\n\n0 1\nO", "\n\n1 2\nO", 1)},
        {"input": lambda t: t.rsplit("--Link1--\n", 1)[0]},
        {"extra": 1},
    ],
)
def test_keeper_checks_the_ts_child_from_a_chosen_structure(change):
    connection = responding(_preview(**change))
    reply = asyncio.run(saga_access.prepare_node(connection, ROOT, POLICY, REQUEST))
    assert reply["ok"] is (not change), reply
    assert json.loads(connection.run.await_args.kwargs["input"]) == {
        "operation": "prepare_node_ts_structure",
        **REQUEST,
    }


def test_keeper_refuses_a_mixed_request_and_checks_a_retry():
    connection = responding(_preview())
    mixed = {**REQUEST, "scan_attempt": "7" * 32}
    reply = asyncio.run(saga_access.prepare_node(connection, ROOT, POLICY, mixed))
    assert not reply["ok"]
    connection.run.assert_not_awaited()
    retried = {
        **_preview(attempt="5" * 32, directory=ROOT + "/node-" + "5" * 32),
        "retry_of": REQUEST["attempt"],
        "retry_class": "wall_time",
        "retry_evidence": "DUE TO TIME LIMIT",
        "retry_job_id": "4321",
        "retry_from": "the optimization step's last point",
    }
    wire = {"request": REQUEST["request"], "attempt": "5" * 32, "retry_of": REQUEST["attempt"]}
    reply = asyncio.run(saga_access.prepare_node(responding(retried), ROOT, POLICY, wire))
    assert reply["ok"], reply
    constrained = {**retried, "input": retried["input"] + "B 1 3 F\n\n"}
    constrained["revision"] = hashlib.sha256(constrained["input"].encode()).hexdigest()
    reply = asyncio.run(saga_access.prepare_node(responding(constrained), ROOT, POLICY, wire))
    assert not reply["ok"]


# ---------- the verdict (D272d, D302d) ----------

CHILD_INPUT = "%chk=a\n# Opt\n\nt\n\n0 1\n\n--Link1--\n%chk=a\n# Freq\n\nt\n\n0 1\n\n"


def test_the_verdict_checks_the_named_bonds_as_frozen_ones():
    record = {"kind": "child", "input": CHILD_INPUT, "freeze": [[1, 3], [1, 2]],
              "structure": {"xyz": "ts-guess.xyz", "sha256": "8" * 64, "source": SOURCE},
              "exception": EXCEPTION}  # fmt: skip
    along = preopt_fixture.ts_child_text([1, 2]).encode()
    verdict = saga_verify.verify(record, along)
    assert verdict["verified"], verdict["reason"]
    assert [b["atoms"] for b in verdict["bonds"]] == [[1, 3], [1, 2]]
    assert all(b["frozen"] for b in verdict["bonds"]) and verdict["met_by"] == [[1, 2]]
    loose = preopt_fixture.ts_child_text([1, 2], relevant=False).encode()
    refused = saga_verify.verify(record, loose)
    assert not refused["verified"] and "moves no frozen bond enough" in refused["reason"]
    alone = saga_verify.verify({**record, "freeze": [[1, 2]]}, loose)
    assert not alone["verified"] and "does not move atoms 1 and 2 enough" in alone["reason"]


# ---------- the app's dialog and record ----------


def _body(**changes):
    params = {
        "server_id": "saga",
        "node_id": "n1",
        "exception": "ts_from_structure",
        "xyz": "ts-guess.xyz",
        "xyz_text": CHOSEN,
        "source": SOURCE,
        "seed": {"source": "node TS1", "reason": "no parent mode passed D269"},
        "ts_bonds": [[1, 3]],
        **changes,
    }
    return {k: v for k, v in params.items() if v is not None}


NODE = SimpleNamespace(id="n1", label="TS1", charge=0, multiplicity=1, role=Role.TRANSITION_STATE)


def test_the_dialog_shows_the_rule_the_structure_and_the_bonds():
    body, _ = hpc_jobs._exception_params(_body(bonds=[{"atoms": [1, 2], "change": "breaks"}]))
    summary = hpc_jobs._structure_summary("saga", NODE, body)
    assert "Rule set aside: A TS child needs a finished constrained parent" in summary
    assert f"which Claude chose from: {SOURCE}" in summary
    assert "ts-guess.xyz in the pilot's geometries/" in summary
    assert f"SHA-256 {helper.digest(CHOSEN.encode())}" in summary
    assert "atoms 1 (O) and 3 (H), 1.178 Å" in summary
    assert "one of the node request's 2 TS children (D271c)" in summary
    assert "follows the usual rule (D272b) and the standing budget applies" in summary
    assert "atoms 1 and 2 breaks" in summary
    # CRLF as the write tool stores it: the same file, the same digest
    crlf, _ = hpc_jobs._exception_params(_body(xyz_text=CHOSEN.replace("\n", "\r\n")))
    assert hpc_jobs._structure_bytes(crlf) == CHOSEN.encode()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"ts_bonds": []}, "Invalid exception request"),
        ({"ts_bonds": [[1, 2], [1, 3], [2, 3], [2, 1], [3, 1]]}, "Invalid exception request"),
        ({"ts_bonds": [[1, 2], [2, 1]]}, "Name each bond once"),
        ({"ts_bonds": [[2, 2]]}, "two distinct atoms"),
        ({"ts_bonds": [[1, 2, 3]]}, "Invalid exception request"),
        ({"ts_bonds": [[1, 4]]}, "Atom 4 is not in ts-guess.xyz"),
        ({"bonds": [{"atoms": [1, 5]}]}, "Atom 5 of a further bond"),
        ({"xyz": "../x.xyz"}, "Invalid exception request"),
        ({"xyz_text": "2\nbad\nO 0 0 0\n"}, "xyz_text: Expected an element"),
        ({"source": "x" * 201}, "Invalid exception request"),
        ({"seed": None}, "takes xyz, xyz_text, source, seed and ts_bonds"),
        ({"choice": "stop"}, "no choice or drops"),
        ({"attempt": "7" * 32}, "for ts_from_structure, the node instead"),
        ({"node_id": None}, "for ts_from_structure, the node instead"),
    ],
)
def test_the_dialog_refuses(changes, message):
    with pytest.raises(HTTPException, match=message):
        body, _ = hpc_jobs._exception_params(_body(**changes))
        hpc_jobs._structure_summary("saga", NODE, body)


def test_a_request_saga_counts_full_is_replaced_once(monkeypatch):
    """D271c, D289: a job sent into a continued request that Saga counts full goes once more
    into a new request; into a request the caller named, or for any other error, it does not."""
    opened, sent, errors = {"target": ["host", 22, "me"]}, [], []
    full = "holds its 2 parents (D271c)."

    async def call(op, *, request, **rest):
        sent.append((op, dict(request), rest))
        if errors:
            raise hpc_jobs.client.KeeperError(errors.pop())
        return {"result": {}}

    monkeypatch.setattr(hpc_jobs.client, "call", call)
    monkeypatch.setattr(hpc_jobs.saga_lease, "acting", lambda record: {"computer": "c"})

    def prepare_in(continued, error):
        sent.clear()
        errors[:] = [error]
        wire = {"request": "a" * 32, "attempt": "b" * 32}
        return wire, asyncio.run(hpc_jobs._prepare_in_request("saga", opened, wire, continued))

    wire, (_reply, continued) = prepare_in(True, full)
    assert not continued and wire["request"] != "a" * 32 and wire["attempt"] == "b" * 32
    first, second = sent
    assert first[1]["request"] == "a" * 32 and second[1] == wire
    assert first[0] == second[0] == "saga_prepare_node" and first[2] == second[2]
    for error, continued, message in (
        (full, False, "D271c"),
        ("Saga did not answer.", True, "did not answer"),
        ("Unknown operation saga_prepare_node", True, "older keeper"),
    ):
        with pytest.raises(HTTPException, match=message):
            prepare_in(continued, error)
        assert len(sent) == 1


def test_the_dialog_needs_a_transition_state_with_its_state():
    body, _ = hpc_jobs._exception_params(_body())
    for node, message in (
        (SimpleNamespace(**{**vars(NODE), "role": Role.MINIMUM}), "not a transition state"),
        (SimpleNamespace(**{**vars(NODE), "charge": None}), "charge and multiplicity first"),
        (None, "Unknown node"),
    ):
        with pytest.raises(HTTPException, match=message):
            hpc_jobs._structure_summary("saga", node, body)
    # the other exceptions take none of these fields
    with pytest.raises(HTTPException, match="go only with ts_from_structure"):
        hpc_jobs._exception_params(
            {
                "server_id": "saga",
                "attempt": "7" * 32,
                "exception": "stop_salvage",
                "xyz": "ts-guess.xyz",
            }
        )


def test_the_review_and_notes_start_with_the_exception_and_name_the_structure():
    record = {
        "pilot": hpc_jobs._SAGA_NODE,
        "kind": "child",
        "target": ["saga.sigma2.no", 22, "jonas"],
        "server_id": "saga",
        "node_id": "n1",
        "node_label": "TS1",
        "charge": 0,
        "multiplicity": 1,
        "nodes": 1,
        "cores": 40,
        "hours": 24,
        "request_id": "3" * 32,
        "limits": {"parent": 2, "child": 2},
        "seed": {
            "source": "node TS1",
            "reason": "r",
            "calculation_id": None,
            "neighbours": [],
            "atom_mapping": None,
        },
        "freeze": [[1, 3]],
        "named_bonds": [{"atoms": [1, 3], "elements": ["O", "H"], "length": 1.178}],
        "bonds": [],
        "structure": {"xyz": "ts-guess.xyz", "sha256": "8" * 64, "source": SOURCE},
        "exception": EXCEPTION,
        "input_name": "ts-guess.inp",
        "job_file": "ts-project.jd",
        "job_sha256": "2" * 64,
        "directory": ROOT + "/node-" + "4" * 32 + "/submission",
        "revision": "9" * 64,
    }
    lead = "Exception approved by the person (D303) at 2026-12-04T10:00:00Z"
    summary = hpc_jobs._summary(record)
    assert summary.startswith(lead)
    assert f"which Claude chose from: {SOURCE}; its named bonds B(1,3)" in summary
    assert "atoms 1 (O) and 3 (H), 1.178 Å" in summary
    assert "all its steps (D303b)" in summary
    notes = hpc_jobs._provenance("4" * 32, "4322", record)
    assert notes.startswith(lead)
    assert "from a structure Claude chose, ts-guess.xyz" in notes
    assert "named bonds B(1,3)" in notes
