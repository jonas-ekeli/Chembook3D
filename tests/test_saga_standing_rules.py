"""D306, T-SSH-65: the person's standing rules for one Saga exception, a running scan's top
past a clear top (05 §9, "Standing approvals for exceptions"; A223). All outputs are synthetic
(tests/gaussian_text.py)."""

import asyncio
import json
import sys
import threading
from datetime import UTC, datetime, timedelta

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient

from chembook3d import standing_rules
from chembook3d.app import create_app
from chembook3d.mcp_server import Bridge
from chembook3d.mcp_tools import BY_NAME, READ_ONLY_TOOLS
from chembook3d.remote import saga_prepare
from tests import gaussian_text
from tests.fake_ssh_server import enable_saga_node
from tests.test_remote import (  # noqa: F401
    APP,
    ORIGIN,
    SAGA_WORK,
    _enroll_saga,
    _review_saga_node,
    _salvage_scancel,
    at_work,
    home,
    local,
    own_temp,
    saga,
)

ENERGIES = [-76.40, -76.39, -76.38, -76.385, -76.39]
FOLDER = "/somewhere/inv"


def _points(energies):
    return list(enumerate(energies, start=1))


# ---------- the clear top, read by the app itself (D306a) ----------


@pytest.mark.parametrize(
    ("energies", "top"),
    [
        (ENERGIES, 3),
        ([-1.0, -0.9, -0.8, -0.85, -0.9, -0.7], None),  # a later point higher: no clear top
        ([-1.0, -0.9, -0.8, -0.85], None),  # one falling point only
        ([-0.8, -0.85, -0.9, -0.95], None),  # the top at the first point
        ([-1.0, -0.8, -0.85, -0.84], None),  # the second point after does not fall
        ([-1.0, -0.8, -0.8, -0.85, -0.9], None),  # two equal highest points
        ([-1.0, -0.8, -0.85, -0.9, -0.95], 2),
    ],
)
def test_clear_top_needs_two_falling_points_after_the_highest(energies, top):
    assert standing_rules.clear_top(_points(energies)) == top


def test_clear_top_needs_points_in_order_without_a_gap():
    assert standing_rules.clear_top([(1, -1.0), (2, -0.8), (4, -0.85), (5, -0.9)]) is None


def test_scan_points_counts_only_converged_points():
    running = gaussian_text.relaxed_scan([1, 2], 0.05, ENERGIES, converged=4, terminate=False)
    points = standing_rules.scan_points(running.encode())
    assert [p for p, _ in points] == [1, 2, 3, 4]
    assert standing_rules.clear_top(points) is None
    running = gaussian_text.relaxed_scan([1, 2], 0.05, ENERGIES, converged=5, terminate=False)
    points = standing_rules.scan_points(running.encode())
    assert standing_rules.clear_top(points) == 3
    assert standing_rules.scan_points(b"not an output") == []


# ---------- the rule record (D306d-e) ----------


def test_a_rule_has_its_defaults_and_limits(config_dir):
    rule = standing_rules.create("inv-1", FOLDER)
    assert rule["kind"] == "scan_top_clear" and rule["choice"] == "stop"
    assert rule["created_by"] == "the person" and rule["uses_allowed"] == 2
    assert rule["uses"] == [] and rule["ended_at"] is None and rule["state"] == "active"
    made = datetime.strptime(rule["created_at"], "%Y-%m-%dT%H:%M:%SZ")
    ends = datetime.strptime(rule["expires_at"], "%Y-%m-%dT%H:%M:%SZ")
    assert ends - made == timedelta(hours=24)
    with pytest.raises(standing_rules.RuleError, match="active already"):
        standing_rules.create("inv-1", FOLDER, choice="keep_running")
    for bad in ({"hours": 0}, {"hours": 7 * 24 + 1}, {"uses": 0}, {"uses": 11},
                {"choice": "keep"}):  # fmt: skip
        with pytest.raises(standing_rules.RuleError):
            standing_rules.create("inv-2", FOLDER, **bad)
    # per investigation, and only in its own folder
    assert standing_rules.rules("inv-2", FOLDER) == []
    assert standing_rules.rules("inv-1", "/a/copy/of/inv") == []
    assert standing_rules.claim("inv-1", "/a/copy/of/inv", {"confirmation": "c"}) is None
    ended = standing_rules.end("inv-1", FOLDER, rule["id"])
    assert ended["state"] == "ended" and ended["ended_by"] == "the person"
    assert standing_rules.claim("inv-1", FOLDER, {"confirmation": "c"}) is None


def test_a_rule_expires_and_its_uses_run_out(config_dir, monkeypatch):
    rule = standing_rules.create("inv-1", FOLDER, hours=1, uses=2)
    first, n = standing_rules.claim("inv-1", FOLDER, {"confirmation": "a"})
    assert first["id"] == rule["id"] and n == 1
    standing_rules.record_use("inv-1", FOLDER, rule["id"], "a", done="TS child prepared")
    # a use given back counts no use
    assert standing_rules.claim("inv-1", FOLDER, {"confirmation": "b"})[1] == 2
    standing_rules.release("inv-1", FOLDER, rule["id"], "b")
    assert standing_rules.claim("inv-1", FOLDER, {"confirmation": "c"})[1] == 2
    standing_rules.record_use("inv-1", FOLDER, rule["id"], "c", done="done")
    assert standing_rules.claim("inv-1", FOLDER, {"confirmation": "d"}) is None
    [listed] = standing_rules.rules("inv-1", FOLDER)
    assert listed["state"] == "used_up" and [u["use"] for u in listed["uses"]] == [1, 2]
    # a used use is never given back
    standing_rules.release("inv-1", FOLDER, rule["id"], "a")
    assert len(standing_rules.rules("inv-1", FOLDER)[0]["uses"]) == 2

    standing_rules.create("inv-1", FOLDER, hours=1)  # the used-up one is no longer active
    later = datetime.now(UTC) + timedelta(hours=1, seconds=1)
    monkeypatch.setattr(standing_rules, "_now", lambda: later)
    assert standing_rules.claim("inv-1", FOLDER, {"confirmation": "e"}) is None
    assert standing_rules.rules("inv-1", FOLDER)[0]["state"] == "expired"


def test_two_asks_cannot_both_take_the_last_use(config_dir):
    standing_rules.create("inv-1", FOLDER, uses=1)
    barrier = threading.Barrier(8)
    got = []

    def ask(n):
        barrier.wait()
        got.append(standing_rules.claim("inv-1", FOLDER, {"confirmation": f"c{n}"}))

    threads = [threading.Thread(target=ask, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(1 for g in got if g is not None) == 1
    assert len(standing_rules.rules("inv-1", FOLDER)[0]["uses"]) == 1


# ---------- the routes: set and end on the page only (D306c) ----------


@pytest.fixture
def page():
    with TestClient(create_app(), base_url=APP, client=("127.0.0.1", 50000)) as test_client:
        yield test_client


def test_only_the_page_sets_or_ends_a_rule(page, tmp_path):
    from chembook3d.api.live import AGENT, CLIENT_HEADER

    made = page.post("/api/investigations", json={"folder": str(tmp_path / "inv"), "name": "R"})
    assert made.status_code == 200, made.text
    as_claude = {**ORIGIN, CLIENT_HEADER: AGENT}
    for headers in ({}, as_claude):
        response = page.post("/api/saga-rules/create", json={}, headers=headers)
        assert response.status_code == 403, response.text
    assert page.get("/api/saga-rules").json()["rules"] == []
    response = page.post(
        "/api/saga-rules/create", json={"choice": "keep_running", "hours": 2, "uses": 3},
        headers=ORIGIN,
    )  # fmt: skip
    assert response.status_code == 201, response.text
    rule = response.json()
    assert (rule["choice"], rule["uses_allowed"]) == ("keep_running", 3)
    too_many = page.post("/api/saga-rules/create", json={"uses": 11}, headers=ORIGIN)
    assert too_many.status_code == 422
    for headers in ({}, as_claude):
        response = page.post(f"/api/saga-rules/{rule['id']}/end", headers=headers)
        assert response.status_code == 403
    # Claude reads them (no origin, as the MCP server asks)
    listed = page.get("/api/saga-rules", headers={CLIENT_HEADER: AGENT}).json()
    assert [r["id"] for r in listed["rules"]] == [rule["id"]]
    assert listed["limits"]["max_uses"] == standing_rules.MAX_USES
    response = page.post(f"/api/saga-rules/{rule['id']}/end", headers=ORIGIN)
    assert response.json()["state"] == "ended"
    assert page.post("/api/saga-rules/nope/end", headers=ORIGIN).status_code == 404


def test_claude_can_list_rules_but_has_no_way_to_set_one():
    from chembook3d.api.live import ACTIONS
    from chembook3d.mcp_tools import TOOLS

    assert "list_saga_standing_rules" in READ_ONLY_TOOLS
    assert BY_NAME["list_saga_standing_rules"].path == "/api/saga-rules"
    assert not [t for t in TOOLS if t.path.startswith("/api/saga-rules/")]
    assert not [a for a in ACTIONS.values() if "saga-rules" in a.path]
    assert ACTIONS["saga_exception"].own is None  # D303a, D306g


def test_a_playground_starts_with_no_rules_and_does_not_carry_them(page, tmp_path, monkeypatch):
    """D306d: rules belong to one investigation; a playground made from it has none, turning a
    playground into its own investigation forgets the playground's, and the read-only copy
    holds none."""
    from chembook3d import playgrounds
    from chembook3d.api import snapshot

    monkeypatch.setattr(playgrounds, "send2trash", lambda path: None)
    original = tmp_path / "Ru"
    made = page.post("/api/investigations", json={"folder": str(original), "name": "Ru"})
    assert made.status_code == 200, made.text
    kept = page.post("/api/saga-rules/create", json={}, headers=ORIGIN).json()
    template = tmp_path / "viewer.html"
    template.write_text(
        f"<title>{snapshot.TITLE_MARK}</title><script>{snapshot.DATA_MARK}</script>", "utf-8"
    )
    monkeypatch.setattr(snapshot, "template_path", lambda: template)
    copy = page.post("/api/snapshot", json={}, headers=ORIGIN)
    assert copy.status_code == 200, copy.text
    assert kept["id"] not in copy.text and "scan_top_clear" not in copy.text
    assert page.post("/api/investigations/close").status_code == 200

    response = page.post(
        "/api/playgrounds", json={"folder": str(original), "name": "P1"}, headers=ORIGIN
    )
    assert response.status_code == 200, response.text
    assert page.get("/api/saga-rules").json()["rules"] == []
    own = page.post("/api/saga-rules/create", json={"uses": 1}, headers=ORIGIN).json()
    assert [r["id"] for r in page.get("/api/saga-rules").json()["rules"]] == [own["id"]]
    folder = (original / "playgrounds" / "P1").resolve()
    target = tmp_path / "Study"
    done = page.post(
        "/api/playgrounds/detach",
        json={"folder": str(folder), "target": str(target), "name": "Study"},
        headers=ORIGIN,
    )
    assert done.status_code == 200, done.text
    assert page.get("/api/saga-rules").json()["rules"] == []
    page.post("/api/investigations/close")
    assert page.post("/api/investigations/open", json={"folder": str(original)}).is_success
    assert [r["id"] for r in page.get("/api/saga-rules").json()["rules"]] == [kept["id"]]


def test_the_helper_takes_the_rule_as_an_exception_unchanged():
    """D306f: no new helper: the exception the helper records names the rule (its ID as the
    confirmation, and who set it and when in the reason), within the helper's own checks."""
    from chembook3d.api import hpc_jobs

    standing = {"id": "a" * 32, "use": 1, "uses_allowed": 2, "created_at": "2026-12-04T13:00:00Z",
                "created_by": "the person", "choice": "stop"}  # fmt: skip
    exception = {"rule": "scan_top_running", "reason": "x" * 1000, "confirmation": "a" * 32,
                 "at": "2026-12-04T14:00:00Z", "standing_rule": standing}  # fmt: skip
    wire = hpc_jobs.wire_exception(exception)
    saga_prepare.exception_shape(wire, ("scan_top_running",))
    assert wire["reason"].startswith(f"Standing rule {'a' * 32} (D306), set by the person at ")
    assert len(wire["reason"]) == 1000 and wire["confirmation"] == "a" * 32
    plain = {k: v for k, v in exception.items() if k != "standing_rule"}
    assert hpc_jobs.wire_exception(plain) == plain


# ---------- on Saga: the rule in use (D306a-b, f) ----------


async def _running_scan(http, bridge, saga, monkeypatch, tmp_path, converged):  # noqa: F811
    work = _enroll_saga(saga, install_helper=True)
    enable_saga_node(saga, SAGA_WORK, monkeypatch)
    response = await http.post(
        "/api/nodes", json={"label": "TS1", "charge": 0, "multiplicity": 1}, headers=ORIGIN
    )
    ts1 = response.json()["id"]
    (work / "geometries/guess.xyz").write_text(
        "3\nwater guess\nO 0 0 0\nH 0 0.757 0.587\nH 0 -0.757 0.587\n"
    )
    seed = {"source": "the parent's last point", "reason": "no mode passed D269"}
    answer = await bridge.call(
        "prepare_saga_node_scan",
        {"server_id": "saga", "node_id": ts1, "geometry": "guess.xyz",
         "scan": {"atoms": [1, 2], "steps": 4, "step": 0.05}, "hold": [], "seed": seed},
    )  # fmt: skip
    assert not answer.is_error, answer.content
    scan = json.loads(answer.content[0].text)
    status, _ = await _review_saga_node(http, bridge, scan, True, [])
    assert status == "done"
    scratch = tmp_path.resolve() / "scratch"
    run = scratch / "72412-guess"
    run.mkdir(parents=True)
    output = run / "guess.out"
    output.write_text(
        gaussian_text.relaxed_scan([1, 2], 0.05, ENERGIES, converged=converged, terminate=False),
        encoding="ascii",
    )
    stage = saga.root / scan["directory"].lstrip("/") / "submission"
    (stage / "guess.log").write_text(
        "Starting job 72412 on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
        f"JobName: guess\nWork space: {run}\nRunning Gaussian\n",
        encoding="ascii",
    )
    saga_prepare.enroll_scratch(str(scratch))
    salvage = saga.root / scan["directory"].lstrip("/").removesuffix("/submission") / "salvage"
    return ts1, scan, output, salvage


def _uses(at_work):  # noqa: F811
    investigation = at_work.app.state.investigation
    [rule] = [
        r
        for r in standing_rules.rules(investigation.info().uuid, investigation.folder)
        if r["state"] != "ended"
    ]
    return rule


async def _ask_top(bridge, scan):
    return await bridge.call(
        "prepare_saga_scan_top",
        {"server_id": "saga", "scan_attempt": scan["attempt"], "while_running": True,
         "reason": "The scan passed its top at point 3."},
    )  # fmt: skip


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_a_rule_takes_a_clear_top_without_the_dialog(at_work, saga, monkeypatch, tmp_path):  # noqa: F811
    """T-SSH-65: with a rule that keeps the scan running, no top before two falling points
    (nothing written on Saga, no use counted); then the top without the dialog, recorded with
    the rule in the review, the notes, the node's history, the helper's receipt and the rule's
    uses; the panel's notice. An ended rule shows the dialog again, and a stop to salvage
    always asks."""
    from chembook3d.api import hpc_jobs

    monkeypatch.setattr(saga_prepare, "slurm", lambda command: "RUNNING\n")

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)
            ts1, scan, output, salvage = await _running_scan(
                http, bridge, saga, monkeypatch, tmp_path, converged=4
            )
            response = await http.post(
                "/api/saga-rules/create", json={"choice": "keep_running"}, headers=ORIGIN
            )
            rule = response.json()
            # one falling point after the highest: not a clear top
            answer = await _ask_top(bridge, scan)
            assert answer.is_error
            assert answer.content[0].text == (
                f"Rule {rule['id']}: the scan has not clearly passed its top (needs two falling "
                "points after the highest); ask the person or wait."
            )
            assert (await http.get("/api/live")).json()["confirmations"] == []
            assert not salvage.exists() and _uses(at_work)["uses"] == []
            # an unexpected error gives the use back too, and is not told as a refusal

            async def lost(*_args, **_kwargs):
                raise OSError("the disk is gone")

            with monkeypatch.context() as broken:
                broken.setattr(hpc_jobs, "_read_running", lost)
                answer = await _ask_top(bridge, scan)
            assert answer.is_error and "the disk is gone" in answer.content[0].text
            assert "it did not finish" in answer.content[0].text
            assert _uses(at_work)["uses"] == []

            running = gaussian_text.relaxed_scan(
                [1, 2], 0.05, ENERGIES, converged=5, terminate=False
            )
            output.write_text(running, encoding="ascii")
            answer = await _ask_top(bridge, scan)
            assert not answer.is_error, answer.content
            text = answer.content[0].text
            assert text.startswith(
                f"Approved on the person's standing rule {rule['id']} (use 1 of 2"
            )
            child = json.loads(text.split("\n", 1)[1])
            assert child["top"] == {"point": 3, "energy": -76.38}
            assert child["snapshot"]["name"] == "guess-1.out" and "salvaged" not in child
            assert child["exception"]["confirmation"] == rule["id"]
            assert child["exception"]["standing_rule"]["use"] == 1
            assert output.read_text() == running  # the scan keeps running

            investigation = at_work.app.state.investigation
            info = investigation.info()
            record, _ = hpc_jobs._record("saga", child["attempt"], investigation.folder, info.uuid)
            lead = f"Exception approved on standing rule {rule['id']} (D306), set by the person at "
            assert hpc_jobs._summary(record).startswith(lead)
            assert "use 1 of 2" in hpc_jobs._summary(record)
            assert "the scan kept running" in hpc_jobs._summary(record)
            assert hpc_jobs._provenance(child["attempt"], "72413", record).startswith(lead)
            [receipt] = list(saga.root.rglob(f"node-{child['attempt']}.done"))
            on_saga = json.loads(receipt.read_text())["exception"]
            assert on_saga["confirmation"] == rule["id"]
            assert on_saga["reason"].startswith(f"Standing rule {rule['id']} (D306), set by")
            history = (await http.get("/api/history", params={"record_id": ts1})).json()
            [entry] = [e for e in history if e["action"] == "saga_exception"]
            assert entry["new_value"]["standing_rule"]["id"] == rule["id"]
            assert entry["new_value"]["prepared"] == child["attempt"]
            [use] = _uses(at_work)["uses"]
            assert use["state"] == "used" and use["prepared"] == child["attempt"]
            assert use["node_label"] == "TS1" and "the scan keeps running" in use["done"]
            listed = await bridge.call("list_saga_standing_rules", {})
            assert child["attempt"] in listed.content[0].text
            notice = (await http.get("/api/claude/autonomy")).json()["rule_notice"]
            assert notice.startswith(f"Standing rule {rule['id'][:8]} approved a scan top for TS1")

            # the person ends it: the dialog again
            await http.post(f"/api/saga-rules/{rule['id']}/end", headers=ORIGIN)
            task = asyncio.create_task(_ask_top(bridge, scan))
            try:
                dialog = await _dialog(http, task)
                assert dialog["standing_rule"] is None
                await http.post(
                    f"/api/confirmations/{dialog['id']}/answer", json={"confirm": False},
                    headers=ORIGIN,
                )  # fmt: skip
                assert "refused" in (await task).content[0].text
            finally:
                task.cancel()
            # a stop to salvage is never on a rule
            await http.post("/api/saga-rules/create", json={}, headers=ORIGIN)
            task = asyncio.create_task(
                bridge.call(
                    "saga_exception",
                    {
                        "server_id": "saga",
                        "attempt": scan["attempt"],
                        "exception": "stop_salvage",
                        "reason": "r",
                    },
                )  # fmt: skip
            )
            try:
                dialog = await _dialog(http, task)
                await http.post(
                    f"/api/confirmations/{dialog['id']}/answer", json={"confirm": False},
                    headers=ORIGIN,
                )  # fmt: skip
                await task
            finally:
                task.cancel()
            assert _uses(at_work)["uses"] == []

    anyio.run(exercise)


async def _dialog(http, task):
    with anyio.fail_after(10):
        while not (pending := (await http.get("/api/live")).json()["confirmations"]):
            assert not task.done(), (await task).content
            await asyncio.sleep(0.02)
    [dialog] = pending
    return dialog


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_a_stopping_rule_stops_after_the_top(at_work, saga, monkeypatch, tmp_path):  # noqa: F811
    """D306b: the rule's choice "stop" (the default): the top from the checked snapshot, then
    the signed stop to salvage; Claude's suggestion to keep it running does not decide."""
    from chembook3d.api import hpc_jobs

    monkeypatch.setattr(saga_prepare, "slurm", lambda command: "RUNNING\n")

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)
            ts1, scan, output, salvage = await _running_scan(
                http, bridge, saga, monkeypatch, tmp_path, converged=5
            )
            calls = _salvage_scancel(tmp_path, monkeypatch, output)
            rule = (await http.post("/api/saga-rules/create", json={}, headers=ORIGIN)).json()
            assert rule["choice"] == "stop"
            answer = await bridge.call(
                "prepare_saga_scan_top",
                {"server_id": "saga", "scan_attempt": scan["attempt"], "while_running": True,
                 "choice": "keep_running", "reason": "Past its top."},
            )  # fmt: skip
            assert not answer.is_error, answer.content
            assert "'stop'), without the dialog" in answer.content[0].text
            child = json.loads(answer.content[0].text.split("\n", 1)[1])
            assert calls.read_text() == "72412\n"
            assert child["snapshot"]["name"] == "guess-1.out"
            assert child["snapshot"]["purpose"] == "scan_top"
            assert [s["name"] for s in child["salvaged"]["snapshots"]][0] == "guess-2.out"
            assert child["top"]["point"] == 3
            investigation = at_work.app.state.investigation
            info = investigation.info()
            record, _ = hpc_jobs._record("saga", child["attempt"], investigation.folder, info.uuid)
            summary = hpc_jobs._summary(record)
            assert summary.startswith(f"Exception approved on standing rule {rule['id']}")
            assert f"stopped to salvage on standing rule {rule['id']} (D306)" in summary
            assert "the scan was then stopped to salvage" in summary
            [use] = _uses(at_work)["uses"]
            assert "the scan was stopped to salvage" in use["done"]
            assert (salvage / "guess-1.out").is_file()

    anyio.run(exercise)


def test_the_panel_and_tool_text_name_the_rules():
    from chembook3d import claude_panel
    from chembook3d.mcp_tools import CONFIRM_DESCRIPTIONS

    assert "standing rule" in CONFIRM_DESCRIPTIONS["saga_exception"]
    assert "list_saga_standing_rules" in claude_panel.AUTONOMY_GUIDE
