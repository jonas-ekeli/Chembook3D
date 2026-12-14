"""The Claude panel (D92): who may start a terminal, what it starts, and the terminal itself.
`tests/fake_claude.py` stands in for the `claude` CLI."""

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from chembook3d import claude_panel
from chembook3d.app import create_app

APP = "http://127.0.0.1:8765"
ORIGIN = {"origin": APP}
WS = "ws://127.0.0.1:8765"  # the test client sends WebSockets to "testserver" otherwise
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[()][A-Za-z0-9]|\r")


@pytest.fixture
def fake_claude(tmp_path, monkeypatch) -> Path:
    """A `claude` command that runs tests/fake_claude.py, written as Windows or a shell would
    find it (on Windows a .cmd file, as npm installs it)."""
    script = Path(__file__).with_name("fake_claude.py")
    folder = tmp_path / "bin"
    folder.mkdir()
    if sys.platform == "win32":
        path = folder / "claude.cmd"
        path.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        path = folder / "claude"
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        path.chmod(0o755)
    monkeypatch.setenv("CHEMBOOK3D_CLAUDE", str(path))
    return path


@pytest.fixture
def local(tmp_path):
    """A client that reaches the app as the browser on this computer does."""
    app = create_app()
    with TestClient(app, base_url=APP, client=("127.0.0.1", 50000)) as test_client:
        response = test_client.post(
            "/api/investigations", json={"folder": str(tmp_path / "inv"), "name": "Metathesis"}
        )
        assert response.status_code == 200, response.text
        yield test_client


def _token(client, resume=False, **kwargs) -> str:
    response = client.post("/api/claude/sessions", json={"resume": resume}, **kwargs)
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _read_until(ws, text: str) -> str:
    """Terminal output up to `text`, without escape sequences; fails on an early exit."""
    seen = ""
    while text not in seen:
        message = ws.receive_json()
        assert message["type"] == "output", f"ended before {text!r}: {seen!r}"
        seen += ANSI.sub("", message["data"])
    return seen


def _exit_code(ws) -> int | None:
    while True:
        message = ws.receive_json()
        if message["type"] == "exit":
            return message["code"]


def test_status_without_claude(local, monkeypatch, tmp_path):
    monkeypatch.setenv("CHEMBOOK3D_CLAUDE", str(tmp_path / "missing" / "claude"))
    status = local.get("/api/claude").json()
    assert status["available"] is False
    assert status["enabled"] is True
    assert status["install"]["docs"].startswith("https://")
    assert "claude.ai/install" in status["install"]["command"]
    response = local.post("/api/claude/sessions", json={}, headers=ORIGIN)
    assert response.status_code == 409
    assert "not installed" in response.json()["detail"]


def test_status_with_claude(local, fake_claude):
    status = local.get("/api/claude").json()
    assert status["available"] is True and status["enabled"] is True


def test_not_offered_away_from_loopback(client, fake_claude):
    """A request that did not come to 127.0.0.1 from this computer (the default test client
    is "testclient" talking to "testserver") cannot use the panel."""
    status = client.get("/api/claude").json()
    assert status["enabled"] is False
    assert "127.0.0.1" in status["reason"]
    assert client.post("/api/claude/sessions", json={}).status_code == 403


@pytest.mark.parametrize(
    "headers",
    [
        {"host": "evil.example:8765"},  # DNS rebinding: a foreign name that resolves to us
        {"origin": "https://evil.example"},  # another web site's page
        {"origin": "null"},
    ],
)
def test_foreign_pages_get_no_token(local, fake_claude, headers):
    response = local.post("/api/claude/sessions", json={}, headers=headers)
    assert response.status_code == 403


def test_needs_an_open_investigation(fake_claude):
    with TestClient(create_app(), base_url=APP, client=("127.0.0.1", 50000)) as client:
        assert client.post("/api/claude/sessions", json={}, headers=ORIGIN).status_code == 409


def _refused(client, url: str, headers: dict) -> int:
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect(url, headers=headers):
            pass
    return refused.value.code


def test_terminal_refuses_without_valid_token(local, fake_claude):
    assert _refused(local, WS + "/api/claude/terminal", ORIGIN) == 1008
    assert _refused(local, WS + "/api/claude/terminal?token=made-up", ORIGIN) == 1008
    token = _token(local, headers=ORIGIN)
    # A page from another site cannot use a token, and the token is spent by trying.
    assert _refused(
        local, f"{WS}/api/claude/terminal?token={token}", {"origin": "http://x.example"}
    )
    assert _refused(local, f"{WS}/api/claude/terminal?token={token}", ORIGIN) == 1008


def test_token_expires(local, fake_claude, monkeypatch):
    token = _token(local, headers=ORIGIN)
    later = time.monotonic() + 61
    monkeypatch.setattr("chembook3d.api.claude.time.monotonic", lambda: later)
    assert _refused(local, f"{WS}/api/claude/terminal?token={token}", ORIGIN) == 1008


def test_runs_claude_in_the_investigation_folder(local, fake_claude, config_dir, tmp_path):
    token = _token(local, headers=ORIGIN)
    url = f"{WS}/api/claude/terminal?token={token}&rows=30&cols=101"
    with local.websocket_connect(url, headers=ORIGIN) as ws:
        _read_until(ws, "Fake Claude ready")
        ws.send_text(json.dumps({"type": "input", "data": "hello notebook\r"}))
        _read_until(ws, "Fake Claude got: hello notebook")
        ws.send_text("not json")  # ignored
        ws.send_text(json.dumps({"type": "input", "data": "exit\r"}))
        assert _exit_code(ws) == 3

    work = claude_panel.workspace(tmp_path / "inv")
    assert work.parent == config_dir / "claude"
    assert work.name.startswith("inv-")
    started = json.loads((work / "fake-claude.json").read_text("utf-8"))
    assert Path(started["cwd"]).resolve() == work.resolve()
    assert (started["rows"], started["cols"]) == (30, 101)
    assert started["args"] == [
        "--mcp-config",
        "chembook3d-mcp.json",
        "--strict-mcp-config",
        "--settings",
        "chembook3d-settings.json",
        "--setting-sources",  # D312a: not the person's user settings
        "project,local",  # one value: a separate word would be the first message
        "--append-system-prompt-file",  # D312a: the guide, which a Read deny rule hides
        "CLAUDE.md",
        "--no-chrome",
        "--tools",
        "WebSearch",
        "WebFetch",
        "ToolSearch",
        "Skill",  # D294
    ]
    settings = json.loads((work / "chembook3d-settings.json").read_text("utf-8"))
    for tool in ("Bash", "PowerShell", "Monitor", "Edit", "Write", "NotebookEdit", "Read"):
        assert tool in settings["permissions"]["deny"]
    # D230: the web is open for the literature; a search is not asked about, a page is.
    assert "WebSearch" in settings["permissions"]["allow"]
    assert "WebFetch" not in settings["permissions"]["allow"]
    assert not {"WebSearch", "WebFetch"} & set(settings["permissions"]["deny"])
    assert "Metathesis" in (work / "CLAUDE.md").read_text("utf-8")
    assert not local.app.state.claude_panel.terminals


def test_continue_last_conversation(local, fake_claude, tmp_path):
    token = _token(local, resume=True, headers=ORIGIN)
    with local.websocket_connect(f"{WS}/api/claude/terminal?token={token}", headers=ORIGIN) as ws:
        _read_until(ws, "Fake Claude ready")
        ws.send_text(json.dumps({"type": "input", "data": "exit\r"}))
        assert _exit_code(ws) == 3
    work = claude_panel.workspace(tmp_path / "inv")
    started = json.loads((work / "fake-claude.json").read_text("utf-8"))
    assert started["args"][-1] == "--continue"


def test_closing_the_panel_stops_claude(local, fake_claude):
    token = _token(local, headers=ORIGIN)
    with local.websocket_connect(f"{WS}/api/claude/terminal?token={token}", headers=ORIGIN) as ws:
        _read_until(ws, "Fake Claude ready")
        (terminal,) = local.app.state.claude_panel.terminals
    deadline = time.monotonic() + 20
    while terminal.exit_code is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert terminal.exit_code is not None  # stopped, not left running
    assert not local.app.state.claude_panel.terminals


def test_terminal_stops_on_close(fake_claude, tmp_path):
    ended = threading.Event()
    output: list[str] = []

    def on_output(text):
        if text is None:
            ended.set()
        else:
            output.append(text)

    terminal = claude_panel.Terminal(
        claude_panel.command(str(fake_claude), resume=False), tmp_path, 24, 80, on_output
    )
    deadline = time.monotonic() + 20
    while "ready" not in "".join(output) and time.monotonic() < deadline:
        time.sleep(0.05)
    terminal.resize(40, 120)
    terminal.close()
    assert ended.wait(20)
    terminal.write("ignored after closing\r")


def _run_until(terminal_output: list[str], text: str, seconds: float = 20) -> bool:
    deadline = time.monotonic() + seconds
    while text not in "".join(terminal_output) and time.monotonic() < deadline:
        time.sleep(0.05)
    return text in "".join(terminal_output)


POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="the Linux and macOS terminal")


@POSIX_ONLY
def test_ctrl_c_reaches_the_program(tmp_path):
    """The terminal is the program's controlling terminal: Ctrl+C typed there interrupts it."""
    output: list[str] = []
    script = "trap 'echo interrupted; exit 3' INT; echo ready; while :; do sleep 0.1; done"
    terminal = claude_panel.Terminal(
        ["sh", "-c", script], tmp_path, 24, 80, lambda text: text and output.append(text)
    )
    try:
        assert _run_until(output, "ready")
        terminal.write("\x03")
        assert _run_until(output, "interrupted")
    finally:
        terminal.close()


@POSIX_ONLY
def test_a_missing_program_is_an_os_error(tmp_path):
    """Found before the terminal starts, so the caller's OSError handling still applies."""
    with pytest.raises(OSError):
        claude_panel.Terminal(
            [str(tmp_path / "no-such-program")], tmp_path, 24, 80, lambda text: None
        )


@POSIX_ONLY
def test_starting_runs_no_python_between_fork_and_exec(tmp_path):
    """No preexec_fn: Python code run in the child of a process with threads can deadlock, and
    a library with threads (JAX, once Sella has run in the same process, as in the TS-guess
    tests) warns at every such fork, which -W error turns into a failed test."""
    check = (
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "from chembook3d import claude_panel\n"
        "forks = []\n"
        "os.register_at_fork(before=lambda: forks.append(1))\n"
        "out = []\n"
        "t = claude_panel.Terminal(['sh', '-c', 'echo started'], Path(sys.argv[1]), 24, 80,\n"
        "                          lambda text: text and out.append(text))\n"
        "deadline = time.monotonic() + 20\n"
        "while 'started' not in ''.join(out) and time.monotonic() < deadline:\n"
        "    time.sleep(0.05)\n"
        "t.close()\n"
        "print('started' in ''.join(out), len(forks))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", check, str(tmp_path)], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["True", "0"]


@pytest.fixture(autouse=True)
def person_home(tmp_path, monkeypatch):
    """The person's home, so `prepare` never reads the real `~/.claude/settings.json`."""
    home = tmp_path / "person-home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    return home / ".claude" / "settings.json"


def test_notebook_tools_when_the_server_exists(monkeypatch, tmp_path, person_home):
    """With the chembook3d MCP server (D91) in the app, it is the only server, started with
    the app's own Python against this app, and its read tools are pre-approved."""
    server = {"type": "stdio", "command": sys.executable, "args": ["-m", "chembook3d.cli", "mcp"]}
    monkeypatch.setattr(claude_panel, "notebook_server", lambda: (dict(server), ["get_node"]))
    work = claude_panel.prepare(tmp_path / "inv", "Test", "http://127.0.0.1:8765")
    config = json.loads((work / "chembook3d-mcp.json").read_text("utf-8"))
    assert config["mcpServers"]["chembook3d"]["args"][-2:] == ["--url", "http://127.0.0.1:8765"]
    settings = json.loads((work / "chembook3d-settings.json").read_text("utf-8"))
    assert settings["permissions"]["allow"] == ["mcp__chembook3d__get_node", "WebSearch"]
    assert "model" not in settings  # no settings file of the person's
    # D312a: only the person's `model` is carried over, nothing else from their file
    person_home.write_text(
        json.dumps({"model": "opus", "permissions": {"defaultMode": "bypassPermissions"}})
    )
    work = claude_panel.prepare(tmp_path / "inv", "Test", "http://127.0.0.1:8765")
    settings = json.loads((work / "chembook3d-settings.json").read_text("utf-8"))
    assert settings["model"] == "opus"
    assert "bypassPermissions" not in json.dumps(settings)
    for unusable in ('{"model": ""}', '{"model": 3}', "[1]", "not json"):
        person_home.write_text(unusable)
        work = claude_panel.prepare(tmp_path / "inv", "Test", "http://127.0.0.1:8765")
        assert "model" not in json.loads((work / "chembook3d-settings.json").read_text("utf-8"))


def test_without_notebook_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(claude_panel, "notebook_server", lambda: None)
    work = claude_panel.prepare(tmp_path / "inv", "Test", "http://127.0.0.1:8765")
    assert json.loads((work / "chembook3d-mcp.json").read_text("utf-8")) == {"mcpServers": {}}
    settings = json.loads((work / "chembook3d-settings.json").read_text("utf-8"))
    assert settings["permissions"]["allow"] == ["WebSearch"]  # D230: the web needs no server


def test_workspace_differs_per_folder(tmp_path):
    first = claude_panel.workspace(tmp_path / "a" / "inv")
    second = claude_panel.workspace(tmp_path / "b" / "inv")
    assert first != second and first.name.startswith("inv-")


def test_only_the_web_and_the_notebook_tools_are_offered(monkeypatch):
    """T-PANEL-19 (D276): Claude Code starts with an explicit list of its own tools, none of
    which runs a command or reads a file, and the settings deny those tools by name too."""
    argv = claude_panel.command("/usr/bin/claude", resume=True)
    at = argv.index("--tools")
    assert argv[at + 1 : at + 1 + len(claude_panel.PANEL_TOOLS)] == list(claude_panel.PANEL_TOOLS)
    assert argv[-1] == "--continue"
    assert set(claude_panel.PANEL_TOOLS) == {"WebSearch", "WebFetch", "ToolSearch", "Skill"}
    shells = {"Bash", "PowerShell", "Monitor", "Read", "Glob", "Grep", "Task", "Agent"}
    assert shells <= set(claude_panel.DENIED_TOOLS)
    # D285: no Claude in Chrome, by option and by name
    assert "--no-chrome" in argv and "mcp__claude-in-chrome" in claude_panel.DENIED_TOOLS
    assert not set(claude_panel.PANEL_TOOLS) & set(claude_panel.DENIED_TOOLS)
    # Every word belongs to an option: a stray one is Claude Code's prompt, sent on every start.
    single = {"--mcp-config", "--settings", "--setting-sources", "--append-system-prompt-file"}
    stray, takes = [], 0
    for word in argv[1:]:
        if word.startswith("--"):
            takes = -1 if word == "--tools" else int(word in single)  # --tools takes several
        elif takes:
            takes -= takes > 0
        else:
            stray.append(word)
    assert not stray
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("COMSPEC", "cmd.exe")
    argv = claude_panel.command("C:/npm/claude.cmd", resume=False)
    assert argv[:3] == ["cmd.exe", "/c", "C:/npm/claude.cmd"]
    # cmd.exe splits a comma for %1 but npm's shim passes %* on as typed (D312a)
    assert [a for a in argv if "," in a] == ["project,local"]
    assert argv[argv.index("--tools") + 1 :] == list(claude_panel.PANEL_TOOLS)


def test_the_guide_tells_a_stop_to_salvage_from_a_plain_stop():
    """D303e: the panel's guide says a job stopped to salvage is never retried but its node
    goes on, while a person's plain Stop still stops the node."""
    from chembook3d import claude_panel

    assert "a stopped job is never retried and stops its node" in claude_panel.SAGA_ALLOWED
    assert "salvage snapshot" in claude_panel.SAGA_ALLOWED
    guide = claude_panel.AUTONOMY_GUIDE
    assert "saga_exception ('stop_salvage')" in guide
    assert "stopped from the panel still means: stop this node" in guide
    assert "you may suggest one (choice), but the person picks" in guide


def test_the_guide_says_when_to_ask_for_a_ts_from_a_chosen_structure():
    """D303b: the guide names the exception, the write tool first and the person's approval."""
    from chembook3d import claude_panel

    guide = claude_panel.AUTONOMY_GUIDE
    assert "- TS from a chosen structure (D303b):" in guide
    assert "saga_exception\n  ('ts_from_structure'" in guide
    assert "with write_server_file, then ask" in guide and "only the person approves it" in guide
