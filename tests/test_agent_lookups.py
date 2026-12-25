"""D282: what Claude needs to work on its own in a long investigation: a record by its name,
a record's edges, answers short enough to read whole, and a node's Saga attempts
(T-MCP-59…64, T-PANEL-23; D291, D293, D296)."""

import json
import secrets
import time

import anyio
import httpx

from chembook3d import mcp_server, saga_records
from chembook3d.api import hpc_jobs
from chembook3d.app import create_app
from chembook3d.mcp_server import MAX_ANSWER, Bridge, _fitted, _shortened_inputs, short_input
from chembook3d.mcp_tools import BY_NAME
from chembook3d.models import Calculation
from chembook3d.remote import servers
from chembook3d.services.lookup import folded
from tests.conftest import WATER

ORIGIN = "http://127.0.0.1:8765"


def node(client, label: str, **fields) -> str:
    response = client.post("/api/nodes", json={"label": label, "xyz": WATER, **fields})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def edge(client, source: str, target: str) -> str:
    response = client.post("/api/transitions", json={"source_id": source, "target_id": target})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def find(client, name: str) -> dict:
    response = client.get("/api/lookup/nodes", params={"name": name})
    assert response.status_code == 200, response.text
    return response.json()


def test_a_node_is_found_by_its_name_however_it_is_typed(open_client):
    """T-MCP-59: case, dashes, spaces and Greek letters spelled out do not matter; exact
    matches come first, then the names it starts, then those it is part of; groups too."""
    one = node(open_client, "Ru-π-com-bridge-1")
    two = node(open_client, "Ru-π-com-bridge-2")
    cyclo = node(open_client, "Ru-cycloadd-bridge", role="transition_state")
    node(open_client, "INT1")
    assert folded("Ru-π-com-Bridge 1") == "rupicombridge1"

    for typed in ("ru pi com bridge 1", "RU-Π-COM-BRIDGE-1", "Ru-π-com-bridge-1"):
        found = find(open_client, typed)["found"]
        assert [(f["id"], f["match"]) for f in found] == [(one, "exact")], typed

    found = find(open_client, "ru-pi-com")["found"]
    assert [f["id"] for f in found] == [one, two]
    assert {f["match"] for f in found} == {"start"}

    (hit,) = find(open_client, "cycloadd")["found"]
    assert hit["id"] == cyclo and hit["match"] == "part" and hit["role"] == "transition_state"
    assert hit["type"] == "node" and hit["calculation_count"] == 0 and hit["group"] is None

    bridge = find(open_client, "bridge")["found"]
    assert [f["id"] for f in bridge] == [one, two, cyclo]

    grouped = open_client.post(
        "/api/groups/reconnect", json={"member_ids": [one, two], "label": "π-complexes"}
    )
    assert grouped.status_code == 201, grouped.text
    found = find(open_client, "pi complexes")["found"]
    assert [(f["type"], f["label"]) for f in found] == [("group", "π-complexes")]
    member = find(open_client, "bridge-1")["found"][0]
    assert member["group"]["label"] == "π-complexes"

    nothing = find(open_client, "zzz")
    assert nothing["found"] == [] and "shorter part" in nothing["note"]
    assert open_client.get("/api/lookup/nodes", params={"name": ""}).status_code == 422


def test_many_matches_say_how_many_more(open_client):
    for n in range(55):
        node(open_client, f"conformer {n}")
    found = find(open_client, "conformer")
    assert len(found["found"]) == 50 and found["more"].startswith("5 more")


def test_a_ts_nodes_neighbours_in_a_few_lines(open_client):
    """T-MCP-60: a TS node's two edges with the minima at their other ends, an edge into the
    group a node is a member of, and an unknown id."""
    before = node(open_client, "Ru-π-com-bridge-1", role="minimum")
    ts = node(open_client, "Ru-cycloadd-bridge", role="transition_state")
    after = node(open_client, "Ru-MCB-bridge", role="minimum")
    other = node(open_client, "Ru-MCB-bridge rot", role="minimum")
    first = edge(open_client, before, ts)
    second = edge(open_client, ts, after)

    found = open_client.get(f"/api/lookup/neighbours/{ts}").json()
    assert found["record"] == {
        "id": ts,
        "type": "node",
        "label": "Ru-cycloadd-bridge",
        "role": "transition_state",
        "group_id": None,
    }
    lines = [(e["transition_id"], e["direction"], e["other"]["id"]) for e in found["edges"]]
    assert lines == [(first, "in", before), (second, "out", after)]
    assert found["edges"][0]["other"]["role"] == "minimum"
    assert not any(e["through_group"] for e in found["edges"])

    grouped = open_client.post(
        "/api/groups/reconnect", json={"member_ids": [after, other], "label": "MCBs"}
    )
    assert grouped.status_code == 201, grouped.text
    group = grouped.json()["id"]
    to_group = edge(open_client, ts, group)
    found = open_client.get(f"/api/lookup/neighbours/{other}").json()
    assert [(e["transition_id"], e["direction"], e["other"]["id"], e["through_group"])
            for e in found["edges"]] == [(to_group, "in", ts, True)]  # fmt: skip
    found = open_client.get(f"/api/lookup/neighbours/{ts}").json()
    assert found["edges"][-1]["other"]["type"] == "group"
    assert found["edges"][-1]["other"]["id"] == group
    by_group = open_client.get(f"/api/lookup/neighbours/{group}").json()
    assert by_group["record"]["type"] == "group" and len(by_group["edges"]) == 1

    missing = open_client.get(f"/api/lookup/neighbours/{'0' * 32}")
    assert missing.status_code == 404 and "find_nodes" in missing.json()["detail"]


def test_no_answer_is_too_long_to_read():
    """T-MCP-61: a long text is cut first and the ids around it stay; a long list keeps its
    first items and says how many were left out; a short answer is untouched."""
    small = {"id": "a" * 32, "text": "x" * 2000}
    assert _fitted(small) == (small, None)

    attempt = secrets.token_hex(16)
    answer = {"attempt": attempt, "input": "%CHK=x\n" + "C 0 0 0\n" * 10_000, "cores": 40}
    fitted, note = _fitted(answer)
    assert fitted["attempt"] == attempt and fitted["cores"] == 40
    assert fitted["input"].startswith("[80,007 characters left out")
    assert "input" in note and "find_nodes" in note
    assert answer["input"].startswith("%CHK")  # the app's answer itself is not changed

    edges = [{"id": f"{n:032x}", "notes": "n" * 300} for n in range(400)]
    fitted, note = _fitted(edges)
    assert len(json.dumps(fitted)) <= MAX_ANSWER + 2000
    assert fitted[0] == edges[0] and fitted[-1].endswith("more left out so the answer fits")
    kept = len(fitted) - 1
    assert f"{400 - kept} of 400 items" in note

    text, note = _fitted("y" * (MAX_ANSWER + 10))
    assert len(text) < MAX_ANSWER + 100 and "10 more characters" in text and note


def _energy_view() -> dict:
    ids = [f"{n:032x}" for n in range(600)]
    warnings = ["W-TEMP", "W-GEOM"]
    return {
        "level": "l",
        "type": "G_qh",
        "values": {i: {"value": -1234.5, "label": f"node {i}", "warnings": warnings} for i in ids},
        "edges": {i: {"value": 3.2, "notes": ["a", "b", "c"]} for i in ids[:400]},
        "relative": {i: {"value": 1.0} for i in ids},
        "notes": [{"code": "W-TEMP", "text": "t" * 200}] * 5,
    }


def test_a_long_answer_is_always_cut_in_time():
    """T-MCP-64 (D296): before, a list down to one item and its note was cut again forever."""
    started = time.monotonic()
    view, note = _fitted(_energy_view())
    assert set(view) == {"level", "type", "values", "edges", "relative", "notes"}
    assert len(json.dumps(view, separators=(",", ":"))) <= MAX_ANSWER + 2000
    for key, had in (("values", 600), ("edges", 400), ("relative", 600)):
        left = view[key]["left out"]
        assert left.endswith("more left out so the answer fits")
        assert f"of {had} entries of {key}" in note and len(view[key]) > 2
        assert left.startswith(f"... {had - (len(view[key]) - 1)} more")

    first_too_long = [{"cells": ["y" * 900] * 60}, {"b": 1}]
    cut, note = _fitted(first_too_long)
    assert len(cut) == 2 and len(cut[0]["cells"]) < 60 and "1 of 2 items" in note

    texts = {f"k{n}": "z" * 999 for n in range(60)}
    text, note = _fitted(texts)
    assert text.startswith('{\n"k0"') and len(text) < MAX_ANSWER + 100
    assert "the end of the answer" in note
    assert time.monotonic() - started < 10


def test_a_long_answer_holds_up_no_other_call(monkeypatch):
    """T-MCP-64: the energy view is cut in a worker thread while get_selection answers."""
    real = mcp_server._fitted

    def slow(value):
        if isinstance(value, dict) and "values" in value:
            time.sleep(1.0)
        return real(value)

    monkeypatch.setattr(mcp_server, "_fitted", slow)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/energies/view":
            return httpx.Response(200, json=_energy_view())
        return httpx.Response(200, json={"node_ids": ["a" * 32]})

    async def run():
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=ORIGIN)
        bridge = Bridge(ORIGIN, http=http)
        done: list[str] = []

        async def call(name: str) -> None:
            result = await bridge.call(name, {})
            assert not result.is_error
            done.append(name)

        async with anyio.create_task_group() as group:
            group.start_soon(call, "get_energy_view")
            await anyio.sleep(0.2)
            group.start_soon(call, "get_selection")
        assert done == ["get_selection", "get_energy_view"]

    anyio.run(run)


def test_a_job_input_keeps_its_start_and_route_lines():
    steps = []
    for n in range(3):
        steps += [f"%CHK=job{n}", "#P", f"# OPT FREQ step {n}", "", "title", "", "0 1"]
        steps += ["C 0.0 0.0 0.0"] * 400 + ["", "basis line"] * 200
        steps.append("--Link1--")
    text = "\n".join(steps)
    short = short_input(text)
    assert short.startswith("%CHK=job0\n#P\n# OPT FREQ step 0")
    assert "# OPT FREQ step 2" in short and "--Link1--" in short and "basis line" not in short
    assert f"{len(text):,} characters in all" in short and len(short) < 2000
    assert short_input("#P HF\n\n0 1\nH 0 0 0\n") == "#P HF\n\n0 1\nH 0 0 0\n"


def _record(folder, investigation: str, node_id: str, **fields) -> str:
    """D320a: a node attempt's file in the investigation's `saga/` folder."""
    attempt = secrets.token_hex(16)
    record = {
        "pilot": "saga_node",
        "node_id": node_id,
        "node_label": "Ru-MCB-bridge",
        "request_id": "1" * 32,
        "input_name": "ru-mcb-bridge-sp.inp",
        "input": "%CHK=x\n" + "C 0 0 0\n" * 5000,
        **fields,
    }
    saga_records.put(
        folder,
        attempt,
        {
            "saga": {"host": "saga.example", "user": "me"},
            "investigation_id": investigation,
            "prepared_at": f"2026-12-02T06:00:0{len(saga_records.attempts(folder))}Z",
            "prepared": record,
        },
    )
    return attempt


def test_a_nodes_saga_attempts_with_their_state(tmp_path, monkeypatch):
    """T-MCP-62: prepared, submitted and imported attempts of one node, none of another
    investigation's; through the MCP bridge the list is short and names what to submit."""
    monkeypatch.setattr(hpc_jobs, "_target", lambda server_id: ["saga.example", 22, "me"])
    servers.save([servers.Server("saga", "Saga", "saga.example", 22, "me")])

    async def run():
        app = create_app()
        page = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)
        bridge = Bridge(
            ORIGIN,
            http=httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN),
        )
        await page.post("/api/investigations", json={"folder": str(tmp_path / "i"), "name": "T"})
        uuid = app.state.investigation.info().uuid
        made = await page.post("/api/nodes", json={"label": "Ru-MCB-bridge", "xyz": WATER})
        node_id = made.json()["id"]

        folder = app.state.investigation.folder
        parent = _record(folder, uuid, node_id, kind="parent")
        sp = _record(folder, uuid, node_id, kind="sp", source_attempt=parent)
        running = _record(folder, uuid, node_id, kind="sp", source_attempt=parent)
        _record(folder, "f" * 32, node_id, kind="sp")  # another investigation's
        _record(folder, uuid, "2" * 32, kind="parent")  # another node's

        def watched(data):
            watch = {"job_id": "21514186", "state": "submitted"}
            return {**data, "watch": {**watch, "submitted": "2026-12-02T06:03:37+00:00"}}

        saga_records.change(folder, running, watched)
        # D320a: imported is read from the database, where the import's notes say so
        verdict = {"verified": True, "reason": "verified minimum"}
        saga_records.change(folder, parent, lambda data: {**data, "verification": verdict})
        with app.state.investigation.sessions.begin() as db:
            db.add(
                Calculation(
                    node_id=node_id,
                    notes=f"Saga node calculation (D271). Parent attempt {parent} (Slurm job 1).",
                )
            )

        result = await bridge.call("list_saga_node_attempts", {"server_id": "saga",
                                                               "node_id": node_id})  # fmt: skip
        assert not result.is_error, result.content[0].text
        answer = json.loads(result.content[0].text)
        states = {r["attempt"]: r["state"] for r in answer["attempts"]}
        assert states == {parent: "imported", sp: "prepared", running: "submitted"}
        row = next(r for r in answer["attempts"] if r["attempt"] == running)
        assert row["job_id"] == "21514186" and row["source_attempt"] == parent
        assert next(r for r in answer["attempts"] if r["attempt"] == parent)["verified"]
        assert "input" not in row
        assert "1 prepared and never submitted" in answer["next"]
        # D338: two preparations within one second keep their order in the request
        now = "2026-12-02T06:00:01Z"
        for attempt, place in ((sp, 2), (running, 1)):
            saga_records.change(
                folder, attempt, lambda data, place=place: {**data, "prepared_at": now,
                                                            "place": place},
            )  # fmt: skip
        listed = hpc_jobs._node_attempts(app.state.investigation, "saga", node_id)
        assert [r["attempt"] for r in listed] == [parent, running, sp]

        # D338: what a wrong TS child leaves, by the request's submitted jobs
        child = {"request_id": "1" * 32, "folder": str(folder), "parent_attempt": parent,
                 "mode_index": 1}  # fmt: skip
        allowed = hpc_jobs._ts_follow_up(child)
        assert "2 TS child, 2 constrained parent and 2 relaxed scan" in allowed
        assert f"parent attempt {parent} than mode 1" in allowed
        for _ in range(2):
            made = _record(folder, uuid, node_id, kind="child")
            saga_records.change(folder, made, watched)
        allowed = hpc_jobs._ts_follow_up(child)
        assert "no TS child left" in allowed and "report the reason" in allowed
        for made, data in saga_records.attempts(folder):
            if data["prepared"].get("kind") == "child":
                saga_records.remove(folder, made)

        everything = await page.get("/api/hpc-jobs/saga/node-attempts")
        assert len(everything.json()["attempts"]) == 4

        # A222: Claude's default leaves the imported attempts out and says how many
        short = json.loads(
            (await bridge.call("list_saga_node_attempts", {"server_id": "saga"})).content[0].text
        )
        assert len(short["attempts"]) == 3 and "imported" not in {
            r["state"] for r in short["attempts"]
        }
        assert short["left_out"].startswith("1 imported")
        full = await bridge.call("list_saga_node_attempts", {"server_id": "saga", "compact": False})
        assert len(json.loads(full.content[0].text)["attempts"]) == 4

        # a prepare tool's answer keeps its attempt and only the input's start
        record = saga_records.load(folder, sp)["prepared"]
        spec = BY_NAME["prepare_saga_node_sp"]
        shown = _shortened_inputs(spec, {"attempt": sp, "input": record["input"]})
        assert shown["attempt"] == sp and shown["input"].startswith("%CHK=x\nC 0 0 0")
        assert len(shown["input"]) < 1000 and "40,007 characters in all" in shown["input"]
        other = BY_NAME["get_cloud_job"]
        assert _shortened_inputs(other, {"input": record["input"]})["input"] == record["input"]

    anyio.run(run)


def test_claude_is_told_how_to_find_things_and_every_way_to_a_ts(monkeypatch):
    """T-PANEL-20 (D282, D284): both guides name the lookups and say never to ask the person
    for what a tool finds; the panel's guide lists the ways to a TS guess; the panel's Claude
    Code may read an answer of MAX_ANSWER characters."""
    from chembook3d import claude_panel
    from chembook3d.mcp_server import INSTRUCTIONS

    guide = claude_panel.NOTEBOOK_GUIDE
    for name in ("find_nodes", "get_neighbours", "list_saga_node_attempts"):
        assert name in guide and name in claude_panel.AUTONOMY_GUIDE
    assert "find_nodes" in INSTRUCTIONS and "get_neighbours" in INSTRUCTIONS
    assert "Never ask the person for what a tool can find" in claude_panel.AUTONOMY_GUIDE
    flat = " ".join(guide.split())
    assert "never stop because one of them lacks something" in flat
    assert "`start_local_refine` with transition true and method mace-omol" in flat
    assert "`start_local_ts_guess` with ts_id" in flat
    assert "(`prepare_saga_node_parent` freeze, up to four bonds, angles or dihedrals)" in flat
    assert "(the person's atoms 62 and 63 are 61 and 62)" in flat
    monkeypatch.delenv("MAX_MCP_OUTPUT_TOKENS", raising=False)
    tokens = int(claude_panel.environment()["MAX_MCP_OUTPUT_TOKENS"])
    assert tokens * 1.6 >= MAX_ANSWER


def test_claude_waits_for_its_jobs(tmp_path, monkeypatch):
    """T-PANEL-21 (D285): wait_for_jobs answers at once with nothing running, waits for a
    Saga job of Claude's until the watcher says it ended, refuses 0 and 31 minutes; the tool
    is a read tool and the panel gives it time enough."""
    from chembook3d import claude_panel, keep_going, saga_watch
    from chembook3d.mcp_tools import PANEL_ALLOWED

    monkeypatch.setattr(keep_going, "LOCAL_EVERY", 0.05)
    states = iter(["submitted", "submitted", "ended"])

    def jobs(folder):
        state = next(states, "ended")
        status = "Ru-MCB-bridge single point ended: completed" if state == "ended" else state
        job = {"id": "a" * 32, "name": "Ru-MCB-bridge single point", "status": status}
        return [{**job, "started_by": "claude"}]

    async def run():
        app = create_app()
        bridge = Bridge(
            ORIGIN,
            http=httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN),
        )
        page = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)
        await page.post("/api/investigations", json={"folder": str(tmp_path / "i"), "name": "T"})
        nothing = json.loads((await bridge.call("wait_for_jobs", {"minutes": 1})).content[0].text)
        assert nothing["running"] == [] and "Nothing you started" in nothing["next"]
        monkeypatch.setattr(saga_watch, "jobs", jobs)
        waited = await bridge.call("wait_for_jobs", {"minutes": 1})
        answer = json.loads(waited.content[0].text)
        assert answer["ended"] == ["Ru-MCB-bridge single point ended: completed"]
        assert answer["running"] == []
        assert "go on" in answer["next"]
        for minutes in (0, 31):
            refused = await bridge.call("wait_for_jobs", {"minutes": minutes})
            assert refused.is_error and "1 to 30 minutes" in refused.content[0].text

    anyio.run(run)
    assert "wait_for_jobs" in PANEL_ALLOWED
    monkeypatch.delenv("MCP_TOOL_TIMEOUT", raising=False)
    assert int(claude_panel.environment()["MCP_TOOL_TIMEOUT"]) > 30 * 60 * 1000
    assert "Never build a timer of your own" in claude_panel.AUTONOMY_GUIDE


def test_the_guides_follow_the_persons_request_and_pass_on_warnings():
    """T-PANEL-23 (D288, D290, D292, D293): the panel's guide sets a node's role before its
    Saga parent, reads the frozen pair's note, puts bare XYZ names in the geometries folder and
    keeps the operator's test jobs off nodes; working alone, the person's named method and the
    single point are not questions, and every warning is named in the summary."""
    from chembook3d import claude_panel
    from chembook3d.mcp_tools import BY_NAME as TOOLS

    guide = " ".join(claude_panel.NOTEBOOK_GUIDE.split())
    assert "set the role first with update_node" in guide and "(`frozen`, D292, D302)" in guide
    assert "a bare name such as guess.xyz goes there (D290)" in guide
    assert "without asking whether it is wanted (D293)" in guide
    alone = " ".join(claude_panel.AUTONOMY_GUIDE.split())
    assert "is the one you use, even when you would pick another" in alone
    assert "name each one in your next message and in your summary" in alone
    for test_job in ("prepare_saga_minimum", "prepare_saga_ts"):
        assert "for a node" in TOOLS[test_job].description
    assert "bare name such as guess.xyz" in TOOLS["write_server_file"].description


def test_a_gone_node_says_why(open_client):
    """T-MCP-63 (D291): an id from the history of a deleted node, or of one merged into
    another, says so instead of a bare 'not found'."""
    from chembook3d.models import HistoryEntry

    gone = node(open_client, "old guess")
    assert open_client.delete(f"/api/nodes/{gone}").status_code in (200, 204)
    answer = open_client.get(f"/api/nodes/{gone}")
    assert answer.status_code == 404 and "It was deleted (" in answer.json()["detail"]
    assert f"get_history with record_id {gone}" in answer.json()["detail"]
    measured = open_client.post(
        "/api/measurements",
        json={"node_ids": [gone], "measurements": [{"kind": "distance", "atoms": [1, 2]}]},
    )
    assert measured.status_code == 404 and "It was deleted" in measured.text, measured.text

    kept = node(open_client, "kept")
    with open_client.app.state.investigation.sessions.begin() as db:
        db.add(
            HistoryEntry(
                record_type="node",
                record_id=kept,
                action="merge_nodes",
                new_value={"from_id": "a" * 32, "into_label": "kept"},
            )
        )
    answer = open_client.get(f"/api/nodes/{'a' * 32}")
    assert answer.status_code == 404
    assert f"It was merged into “kept” ({kept})" in answer.json()["detail"]
    assert open_client.get(f"/api/nodes/{'b' * 32}").json()["detail"] == "Node not found."
