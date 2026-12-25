"""D91: `chembook3d mcp`, the MCP server through which Claude works in the open investigation
(T-MCP-06…10)."""

import os
import re
import socket
import sys
import threading
import time
from pathlib import Path

import anyio
import httpx
import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from chembook3d.api import live
from chembook3d.api.live import ACTIONS
from chembook3d.app import create_app
from chembook3d.mcp_server import Bridge, build_server, check_url
from chembook3d.mcp_tools import BY_NAME, READ_ONLY_TOOLS, TOOLS, input_schema, openapi
from tests.conftest import WATER

ORIGIN = {"Origin": "http://127.0.0.1:8765"}

# Requests that compute without changing anything; read tools may use them.
READ_POSTS = {
    "/api/pathways/extend",
    "/api/pathways/alternatives",
    "/api/pathways/placements",
    "/api/energies/profile",
    "/api/energies/table",
    "/api/overlay",
    "/api/atom-match",
    "/api/nodes/{node_id}/merge-preview",  # D262: changes nothing
    "/api/archive/plan",  # D315: lists the outputs' folders, changes nothing
    "/api/scan-paths/plan",
    "/api/builder/run",
    "/api/builder/picture",  # D233: draws, stores nothing
    "/api/crystals/read",  # D234: builds in memory, like build_structure
    "/api/builder/check",
    "/api/measurements",
    "/api/local/core",
    "/api/calculations/{calculation_id}/steps/trim-preview",
    "/api/steric-profiles/{profile_id}/difference",
    "/api/structures/compare",  # D263: compares, stores nothing
    "/api/structures/group",
    "/api/structures/ts-partners",  # FR-MCP-25: searches, stores nothing
}
# Changes that delete nothing and are undone at once, so they do not ask (A38).
UNASKED_DELETES = {
    "/api/groups/{group_id}/members/{node_id}",
    "/api/transitions/{transition_id}/species/{species_id}",
    "/api/imports/{token}",
    "/api/batch-imports/{token}",  # as cancel_import: only staged files are dropped
}
# Never offered to Claude (D91).
NOT_OFFERED = re.compile(
    r"^/api/(investigations?(/.*)?|sync(/.*)?|settings(/recent)?|snapshot"
    r"|playgrounds(/.*)?"  # D235: made from the start page or the switch, never by Claude (Q69)
    r"|source-files/[^/]+/(open|download)|imports|note-images(/.*)?|health"
    r"|live|selection$|view-state|confirmations(/.*)?|nodes/[^/]+/delete-preview"
    r"|calculations/[^/]+/removal"  # D259: what remove_calculation's dialog lists
    r"|groups/[^/]+/delete-preview|sub-investigations/[^/]+/delete-preview|steric-profiles/[^/]+/table\.csv"
    r"|energies/table\.csv|history/[^/]+/undo|node-merges/[^/]+/undo|turnovers/[^/]+/table\.csv|custom-bases/[^/]+/file"
    r"|page/commands/[^/]+/(claim|report|file)"  # D226: the tab's own side of what Claude asks it
    r"|claude(/(?!wait$).*)?"  # the Claude panel (D92): Claude never starts terminals; D285
    r"|remote(/.*)?"  # D122: logging in to a server is for the app's own page only
    r"|inspections(/.*)?"  # D123c: the Inspect window, the page's own like the server's
    r"|scan-editor(/.*)?"  # D135: the scan editor window, the page's own as Inspect
    r"|builder/(parts|drawing|describe|edit)"  # D139: the Edit structure window's, D144
    # D131: the IRC window's own line; a file's parts are taken off with undo_import (D224)
    r"|nodes/[^/]+/irc/(summary|files/[^/]+)"
    # D213: installing the local tools and setting their cores and memory (PUT) are the
    # settings' own; reading their state is get_local_tools (D222)
    r"|local/tools(/install|/gxtb|/mace)?"
    # D318: the conformer search's ensemble file the page opens in the CREST import preview;
    # Claude imports `ensemble_path` / the fetched file with import_file
    r"|(local/)?jobs/[^/]+/ensemble"
    # D264: the review of Claude's proposed edges is the user's; Claude never accepts its own
    r"|transitions/(accept-high|[^/]+/(accept|reject|fix))"
    # D272b: the person's Stop of an unattended Saga job is the panel's own
    r"|hpc-jobs/[^/]+/attempts/[^/]+/stop"
    # D312e: Pause, Resume and Stop all of Saga jobs are the person's, on the page only
    r"|hpc-jobs/[^/]+/(pause|resume|stop-all)"
    # D320c: the Saga lease's state, Take over and Hand over are the person's choice, on the
    # page only; the agent can neither take nor release a lease
    r"|hpc-jobs/[^/]+/lease(/take|/hand-over)?"
    # D303b: reached only through saga_exception's confirmation (ts_from_structure)
    r"|hpc-jobs/[^/]+/nodes/[^/]+/ts-from-structure"
    # D306c: the person sets and ends a standing rule on the page only; Claude may list them
    r"|saga-rules/(create|[^/]+/end)"
    # D315c: undoing an archive apply is the history's, as Undo merge is
    r"|archive/applies/[^/]+/undo"
    # D315d: the delete script's download is the page's; the agent saves it on this computer
    r"|archive/delete-script"
    # D318b: a scan path runs on this computer (send_scan_path is POST /api/scan-paths/local);
    # the cloud's Send is the dialog's own until the dialog drops it
    r"|scan-paths"
    # D343: correcting or removing what a paper reports is the person's, on the page only
    r"|reported-energies/(nodes/[^/]+/)?[^/]+"
    # D343e: the comparison's CSV is the page's download; compare_reported_energies has the rows
    r"|reported-energies/[^/]+/table\.csv"
    r"|presence(/.*)?|shutdown)$"  # D107: tabs coming and going, and the Shut down button
)


def test_every_tool_has_a_schema_and_matches_the_api():
    names = [t.name for t in TOOLS]
    assert len(names) == len(set(names))
    for spec in TOOLS:
        schema = input_schema(spec)
        assert schema["type"] == "object" and schema["additionalProperties"] is False, spec.name
        assert "$ref" not in str(schema), spec.name
        assert spec.description, spec.name
        if spec.kind == "read":
            assert spec.method == "GET" or spec.path in READ_POSTS, spec.name
        if spec.kind == "confirm":
            assert spec.name in ACTIONS and "reason" in schema["properties"]


def test_every_route_is_a_tool_or_deliberately_left_out():
    offered = {(t.method, t.path) for t in TOOLS}
    for path, operations in openapi()["paths"].items():
        for method in operations:
            if (method.upper(), path) in offered or NOT_OFFERED.match(path):
                continue
            pytest.fail(f"{method.upper()} {path} is neither a tool nor left out on purpose")


def test_every_delete_asks_the_user():
    for spec in TOOLS:
        if spec.method == "DELETE" and spec.kind != "confirm":
            assert spec.path in UNASKED_DELETES, spec.name
    assert BY_NAME["remove_coordinates"].kind == "confirm"
    assert "get_node" in READ_ONLY_TOOLS and "update_node" not in READ_ONLY_TOOLS
    assert not READ_ONLY_TOOLS & {t.name for t in TOOLS if t.kind != "read"}
    assert BY_NAME["dissolve_group"].kind == "confirm"


def test_only_an_app_on_this_computer():
    assert check_url("http://127.0.0.1:8765/") == "http://127.0.0.1:8765"
    assert check_url("http://localhost:9000") == "http://localhost:9000"
    for url in ("http://192.168.1.4:8765", "https://example.org", "file:///tmp/x"):
        with pytest.raises(ValueError):
            check_url(url)


def short_confirmations(monkeypatch, seconds: float = 0.4) -> None:
    """The app keeps a confirmation at least MIN_CONFIRM_TIMEOUT (5 s) however little Claude asks
    for; a test that leaves one unanswered lowers that floor, not its own coverage."""
    monkeypatch.setattr(live, "MIN_CONFIRM_TIMEOUT", seconds)


def _app_bridge(**kwargs) -> tuple[Bridge, httpx.AsyncClient]:
    app = create_app()
    page = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN["Origin"])
    claude = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN["Origin"])
    return Bridge(ORIGIN["Origin"], http=claude, **kwargs), page


def _json(result):
    import json

    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


def test_tools_work_through_the_app(tmp_path):
    async def run():
        bridge, page = _app_bridge()
        closed = await bridge.call("list_nodes", {})
        assert closed.is_error and "No investigation is open" in closed.content[0].text
        await page.post("/api/investigations", json={"folder": str(tmp_path / "i"), "name": "T"})

        made = _json(await bridge.call("create_node", {"label": "INT1", "xyz": WATER}))
        assert made["formula"] == "H2O"
        renamed = _json(await bridge.call("update_node", {"node_id": made["id"], "label": "A"}))
        assert renamed["label"] == "A"
        # D329: a misspelt or unknown argument is refused before anything is sent
        typo = await bridge.call("update_node", {"node_id": made["id"], "lable": "B"})
        assert typo.is_error and typo.content[0].text.startswith(
            "update_node has no argument 'lable' (did you mean 'label'?), so nothing was done. "
            "It takes: "
        )
        nested = await bridge.call(
            "build_structure", {"steps": [{"tool": "hydrogens"}, {"tool": "bond", "atom": [1]}]}
        )
        assert nested.is_error and (
            "'steps[1].atom' (did you mean 'atoms'?), so nothing was done. steps[1] takes: "
            in nested.content[0].text
        )
        for name, arguments in (  # a delete, and the request a running scan's top becomes
            ("delete_node", {"node_id": made["id"], "force": True}),
            ("prepare_saga_scan_top", {"while_running": True, "scan_atempt": "a"}),
        ):
            answer = await bridge.call(name, arguments)
            assert answer.is_error and "so nothing was done" in answer.content[0].text
        xyz = await bridge.call("get_node_xyz", {"node_id": made["id"]})
        assert xyz.content[0].text.startswith("3\n")
        empty = await bridge.call("set_coordinates", {"node_id": made["id"], "xyz": " "})
        assert empty.is_error and "remove_coordinates" in empty.content[0].text
        refused = await bridge.call("update_node", {"node_id": made["id"], "role": "nonsense"})
        assert refused.is_error and "The app refused (422)" in refused.content[0].text

        history = _json(await bridge.call("get_history", {"record_id": made["id"]}))
        assert {e["source"] for e in history} == {"claude"}

        await page.put("/api/selection", json={"nodes": [made["id"]]})
        selected = _json(await bridge.call("get_selection", {}))
        assert selected["nodes"][0]["label"] == "A"

        version = (await page.get("/api/live")).json()["version"]
        assert version >= 2  # the page's tabs are told to reload

    anyio.run(run)


def test_claude_is_told_what_this_computer_runs(tmp_path, monkeypatch):
    """T-MCP-27 (D222): the instructions send a refinement to the local tools and only what
    they do not run to a cloud job; get_local_tools says what is installed and how long each
    method takes; the import options for IRC parts and scan paths are described."""
    from chembook3d import claude_panel, mcp_server

    for text in (mcp_server.INSTRUCTIONS, claude_panel.NOTEBOOK_GUIDE):
        assert "start_local_refine" in text and "get_local_tools" in text
        assert "CREST" in text and "create_cloud_job" in text
        assert "runs no calculation" not in text and "nothing runs on this computer" not in text
    claude_panel.NOTEBOOK_GUIDE.format(name="T")  # no stray braces
    # D320b (T-SSH-71): the handover note is read and written by tools the guides name
    assert BY_NAME["read_node_handover"].kind == "read" and "read_node_handover" in READ_ONLY_TOOLS
    assert BY_NAME["write_node_handover"].kind == "write"
    assert BY_NAME["write_node_handover"].path == "/api/nodes/{node_id}/handover"
    assert "write_node_handover" in claude_panel.NOTEBOOK_GUIDE
    assert "write_node_handover" in claude_panel.AUTONOMY_GUIDE
    assert "read_node_handover" in claude_panel.AUTONOMY_GUIDE

    assert "get_local_tools" in READ_ONLY_TOOLS
    refine = input_schema(BY_NAME["start_local_refine"])["properties"]
    assert "gxtb" in refine["method"]["description"]
    for name in ("preview_import", "commit_import"):
        options = input_schema(BY_NAME[name])["properties"]
        for key in ("irc_part", "irc_direction", "path_edge_id", "on_edge_only"):
            assert options[key].get("description"), (name, key)

    monkeypatch.setenv("CHEMBOOK3D_TOOLS_DIR", str(tmp_path / "tools"))

    async def run():
        bridge, page = _app_bridge()
        await page.post("/api/investigations", json={"folder": str(tmp_path / "i"), "name": "T"})
        tools = _json(await bridge.call("get_local_tools", {"atoms": 70}))
        assert tools["installed"] is False and tools["cores"] >= 1
        methods = {m["value"]: m for m in tools["methods"]}
        assert methods["gfn2"]["estimate"]["seconds"] < methods["r2scan-3c"]["estimate"]["seconds"]
        bare = _json(await bridge.call("get_local_tools", {}))
        assert bare["methods"][0]["estimate"] is None

    anyio.run(run)


def test_a_delete_waits_for_the_users_answer(tmp_path):
    async def run():
        bridge, page = _app_bridge()
        await page.post("/api/investigations", json={"folder": str(tmp_path / "i"), "name": "T"})
        made = _json(await bridge.call("create_node", {"label": "TS1-2"}))
        answers = {}

        async def ask(key, confirm):
            async def answer():
                while not (pending := (await page.get("/api/live")).json()["confirmations"]):
                    await anyio.sleep(0.05)
                assert pending[0]["reason"] == "a duplicate"
                url = f"/api/confirmations/{pending[0]['id']}/answer"
                await page.post(url, json={"confirm": confirm}, headers=ORIGIN)

            async with anyio.create_task_group() as tasks:
                tasks.start_soon(answer)
                answers[key] = await bridge.call(
                    "delete_node", {"node_id": made["id"], "reason": "a duplicate"}
                )

        await ask("no", False)
        assert "refused" in answers["no"].content[0].text
        assert (await page.get(f"/api/nodes/{made['id']}")).status_code == 200
        await ask("yes", True)
        assert answers["yes"].content[0].text.startswith("The user confirmed; done")
        assert (await page.get(f"/api/nodes/{made['id']}")).status_code == 404

    anyio.run(run)


def test_an_unanswered_delete_changes_nothing(tmp_path, monkeypatch):
    short_confirmations(monkeypatch)

    async def run():
        bridge, page = _app_bridge(confirm_timeout=0.4)
        await page.post("/api/investigations", json={"folder": str(tmp_path / "i"), "name": "T"})
        made = _json(await bridge.call("create_node", {"label": "A"}))
        result = await bridge.call("delete_node", {"node_id": made["id"]})
        assert result.is_error and "No answer in the app" in result.content[0].text
        assert (await page.get(f"/api/nodes/{made['id']}")).status_code == 200

    anyio.run(run)


def test_what_claude_is_told_of_a_request_that_did_not_end_well():
    """An approved request still under way, or ended by a crash, is not told as unanswered or
    refused, whoever approved it."""
    rule = {"id": "r1", "use": 1, "uses_allowed": 2, "choice": "stop"}
    by_rule = "Approved on the person's standing rule r1, without the dialog, "

    def told(**state) -> str:
        reply = {"id": "c", "action": "delete_node", "summary": "Delete node A", **state}
        transport = httpx.MockTransport(lambda _request: httpx.Response(201, json=reply))
        http = httpx.AsyncClient(transport=transport, base_url=ORIGIN["Origin"])
        bridge = Bridge(ORIGIN["Origin"], http=http, confirm_timeout=-60)  # past its deadline
        result = anyio.run(bridge.call, "delete_node", {"node_id": "n"})
        assert result.is_error
        return result.content[0].text

    for approved, how in (
        ({}, "The user confirmed, "),
        ({"unasked": True}, "Not asked, "),
        ({"standing_rule": rule}, by_rule),
    ):
        text = told(status="running", **approved)
        assert text.startswith(how + "and it is still being done: Delete node A.")
        assert "check before asking again" in text and "No answer" not in text
        text = told(status="failed", crashed=True, error="Something went wrong", **approved)
        assert text.startswith(how) and text.endswith("it did not finish: Something went wrong")
    assert told(status="failed", error="no") == "The user confirmed, but the app refused: no"
    assert "No answer in the app, so nothing was changed" in told(status="expired")


def test_the_app_not_running_is_said_plainly():
    async def run():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        result = await Bridge(f"http://127.0.0.1:{port}").call("get_overview", {})
        assert result.is_error and "not running" in result.content[0].text

    anyio.run(run)


def test_the_server_lists_its_tools_with_hints():
    async def run():
        server = build_server(Bridge())
        handler = server.get_request_handler("tools/list").handler
        listed = (await handler(None, None)).tools
        hints = {t.name: t.annotations for t in listed}
        assert hints["get_node"].read_only_hint and not hints["get_node"].destructive_hint
        assert hints["delete_node"].destructive_hint
        assert server.instructions and "levelId~geometryLevelId" in server.instructions

    anyio.run(run)


@pytest.fixture
def running_app(tmp_path):
    """The real app on a free port, as `chembook3d` runs it."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(400):  # a slow CI runner
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    httpx.post(f"{url}/api/investigations", json={"folder": str(tmp_path / "i"), "name": "Demo"})
    yield url
    server.should_exit = True
    thread.join(timeout=10)


def test_claude_talks_to_the_running_app_over_stdio(running_app):
    """T-MCP-10: as Claude Code starts it, `chembook3d mcp --url …`, over stdio."""
    root = Path(__file__).resolve().parents[1]
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "chembook3d.cli", "mcp", "--url", running_app],
        cwd=str(root),
        env={**os.environ, "PYTHONPATH": str(root / "src")},
    )

    async def run():
        async with stdio_client(parameters) as (read, write), ClientSession(read, write) as client:
            started = await client.initialize()
            assert started.server_info.name == "chembook3d"
            assert "X5" in (started.instructions or "")
            listed = {t.name: t for t in (await client.list_tools()).tools}
            tools = set(listed)
            assert {"get_selection", "create_node", "delete_node", "import_file"} <= tools
            # D338: the names an import asks for are described where the import is
            choices = listed["import_saga_node_result"].input_schema["properties"]
            for name in ("basis_names", "dispersion_names"):
                assert "key" in choices[name]["description"]
            assert "open_investigation" not in tools
            result = await client.call_tool("get_investigation", {})
            assert '"name": "Demo"' in result.content[0].text
            created = await client.call_tool("create_node", {"label": "from Claude"})
            assert not created.is_error
            invalid = await client.call_tool("create_node", {"charge": "two"})
            assert invalid.is_error

    anyio.run(run)
    nodes = httpx.get(f"{running_app}/api/nodes").json()
    assert [n["label"] for n in nodes] == ["from Claude"]
