"""SSH servers such as Saga (D122): saved servers, logging in with password and code through
the keeper, the terminal, and coming back after a restart. `tests/fake_ssh_server.py` stands
in for Saga; the keeper runs as the separate process it is in the app."""

import asyncio
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

import anyio
import asyncssh
import httpx
import pytest
from fastapi.testclient import TestClient

from chembook3d import keep_going, saga_records
from chembook3d import settings as app_settings
from chembook3d.app import create_app
from chembook3d.mcp_server import Bridge
from chembook3d.mcp_tools import BY_NAME, PANEL_ALLOWED, READ_ONLY_TOOLS, TOOLS, input_schema
from chembook3d.models import Calculation, LevelOfTheory
from chembook3d.parsers import orca
from chembook3d.remote import client, job_pilot, keeper, saga_access, saga_prepare, servers
from chembook3d.services import archive_script
from tests import gaussian_text, preopt_fixture
from tests.fake_ssh_server import (
    CODE,
    HOME,
    PASSWORD,
    SAGA_TS_MARKER,
    USER,
    FakeSaga,
    FakeXServer,
    enable_job_pilot,
    enable_saga_minimum,
    enable_saga_node,
    enable_saga_ts,
    free_display,
)
from tests.hpc_pilot_runner import linked_minimum_input
from tests.preopt_fixture import write_completed_preopt

APP = "http://127.0.0.1:8765"
ORIGIN = {"origin": APP}
WS = "ws://127.0.0.1:8765"
# OSC sequences end with BEL or ST (ESC \): Ubuntu 26.04's login files print systemd's
# ST-ended OSC 3008 shell context around each command, and matching on to the next BEL ate the
# output between them.
ANSI = re.compile(
    r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Za-z0-9]|\r"
)


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """The user's home folder, so the real ~/.ssh/known_hosts is not read."""
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    monkeypatch.setenv("USERPROFILE", str(path))
    return path


@pytest.fixture(autouse=True)
def own_temp(tmp_path, monkeypatch):
    """Each test gets its own temp folder: the tests count the app's chembook3d-remote-* and
    chembook3d-read-* copies there, and tests running in parallel would see each other's."""
    path = tmp_path / "temp"
    path.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(path))
    return path


@pytest.fixture
def saga(tmp_path):
    fake = FakeSaga(tmp_path / "saga").start()
    (fake.root / "cluster" / "work" / "ru-caac").mkdir(parents=True)
    yield fake
    fake.stop()


def _app(**kwargs) -> TestClient:
    return TestClient(create_app(), base_url=APP, client=("127.0.0.1", 50000), **kwargs)


@pytest.fixture
def local(home, config_dir):
    with _app() as test_client:
        yield test_client
    client.stop_quietly()  # the keeper outlives the app on purpose; not the test


def _point_at(local, saga, username=USER, **x11) -> str:
    response = local.put(
        "/api/remote/servers",
        json={
            "servers": [
                {
                    "id": "saga",
                    "name": "Saga",
                    "host": "127.0.0.1",
                    "port": saga.port,
                    "username": username,
                    **x11,
                }
            ]
        },
        headers=ORIGIN,
    )
    assert response.status_code == 200, response.text
    return "saga"


def _step(response) -> dict:
    assert response.status_code == 200, response.text
    step = response.json()
    assert step["kind"] != "waiting", step  # the fake server answers at once
    return step


def _log_in(local, saga, code=CODE) -> dict:
    """Log in through every step, trusting the fake server's key; the last step."""
    step = _step(local.post("/api/remote/servers/saga/login", json={}, headers=ORIGIN))
    if step["kind"] == "host_key":
        step = _step(local.post(f"/api/remote/logins/{step['login']}/trust", headers=ORIGIN))
    assert step["kind"] == "prompts", step
    assert step["prompts"] == [{"text": "Password: ", "echo": False}]
    step = _step(
        local.post(
            f"/api/remote/logins/{step['login']}/answer",
            json={"answers": [PASSWORD]},
            headers=ORIGIN,
        )
    )
    assert step["prompts"] == [{"text": "Verification code: ", "echo": False}]
    return _step(
        local.post(
            f"/api/remote/logins/{step['login']}/answer", json={"answers": [code]}, headers=ORIGIN
        )
    )


def _status(local) -> dict:
    return next(s for s in local.get("/api/remote").json()["servers"] if s["id"] == "saga")


def _terminal(local):
    token = local.post("/api/remote/terminals", json={"server": "saga"}, headers=ORIGIN).json()[
        "token"
    ]
    return local.websocket_connect(f"{WS}/api/remote/terminal?token={token}&rows=30&cols=100")


def _receive_json(ws, seconds: float) -> dict:
    """The next message, or a TimeoutError after `seconds`: the test client's own receive waits
    for ever, which hung a CI job until its 30-minute limit with nothing said."""

    async def receive() -> dict:
        with anyio.fail_after(seconds):
            return await ws._send_rx.receive()

    message = ws.portal.call(receive)
    ws._raise_on_close(message)
    return json.loads(message["text"])


def _read_until(ws, check) -> tuple[str, list[dict]]:
    """Output (without escape sequences) and other messages until `check(text, messages)`;
    after 20 s without it, fails showing what came."""
    seen, messages = "", []
    deadline = time.monotonic() + 20
    while not check(seen, messages):
        left = deadline - time.monotonic()
        try:
            message = _receive_json(ws, max(left, 0.01))
        except TimeoutError:
            pytest.fail(f"not seen within 20 s; output {seen!r}, messages {messages!r}")
        if message["type"] == "output":
            seen += ANSI.sub("", message["data"])
        else:
            messages.append(message)
    return seen, messages


def _files_containing(folder: Path, secret: str) -> list[Path]:
    return [
        path
        for path in folder.rglob("*")
        if path.is_file() and secret.encode() in path.read_bytes()
    ]


# ---------- T-SSH-01 saved servers ----------


def test_saga_is_the_first_server_and_nothing_secret_is_saved(local, config_dir):
    status = local.get("/api/remote").json()
    assert status["enabled"] is True
    assert status["servers"] == [
        {
            **{"id": "saga", "name": "Saga", "host": "saga.sigma2.no", "port": 22},
            **{"username": "", "connected": False, "since": None, "cwd": None, "tracked": False},
            **{"shell": None, "lost": None, "inspect": False},
            **{"x11": False, "x11_display": "localhost:0.0", "shell_x11": None, "x11_ready": None},
            **{"claude_writes": False, "claude_written": []},
        }
    ]
    servers = [
        {
            "id": "saga",
            "name": "Saga",
            "host": "login-1.saga.sigma2.no",
            "port": 22,
            "username": "jonas",
        },
        {"name": "Betzy", "host": "betzy.sigma2.no", "username": "jonas"},
    ]
    saved = local.put("/api/remote/servers", json={"servers": servers}, headers=ORIGIN).json()
    assert [(s["name"], s["host"], s["port"]) for s in saved] == [
        ("Saga", "login-1.saga.sigma2.no", 22),
        ("Betzy", "betzy.sigma2.no", 22),
    ]
    assert saved[0]["id"] == "saga" and saved[1]["id"]
    on_disk = json.loads((config_dir / "remote" / "servers.json").read_text(encoding="utf-8"))
    assert set(on_disk["servers"][0]) == {
        *{"id", "name", "host", "port", "username", "x11", "x11_display"}
    }

    for bad, why in (
        ({"name": "Saga", "host": "saga sigma2", "username": "x"}, "host name"),
        ({"name": "Saga", "host": "saga.sigma2.no", "port": 0}, "port"),
        ({"name": "Saga", "host": "saga.sigma2.no", "username": "jo nas"}, "user name"),
        ({"name": "", "host": "saga.sigma2.no"}, "name"),
        ({"name": "Saga", "host": "saga.sigma2.no", "x11_display": "Xming"}, "X11 display"),
    ):
        response = local.put("/api/remote/servers", json={"servers": [bad]}, headers=ORIGIN)
        assert response.status_code == 422 and why in response.json()["detail"], response.text
    twice = [{"name": "Saga", "host": "a.no"}, {"name": "saga", "host": "b.no"}]
    assert (
        local.put("/api/remote/servers", json={"servers": twice}, headers=ORIGIN).status_code == 422
    )


# ---------- T-SSH-05 only the app's own page ----------


def test_only_the_apps_own_page_can_log_in(local, home):
    # D312c: a page on this computer at another port is not the app's own either.
    for headers in ({}, {"origin": "https://evil.example"}, {"origin": "http://127.0.0.1:5173"}):
        assert (
            local.post("/api/remote/servers/saga/login", json={}, headers=headers).status_code
            == 403
        )
        assert (
            local.put("/api/remote/servers", json={"servers": []}, headers=headers).status_code
            == 403
        )
        assert (
            local.post(
                "/api/remote/terminals", json={"server": "saga"}, headers=headers
            ).status_code
            == 403
        )
        assert local.post("/api/remote/servers/saga/logout", headers=headers).status_code == 403
    with _app() as other:
        other.base_url = "http://evil.example"
        assert other.get("/api/remote").json()["enabled"] is False
    with TestClient(create_app(), base_url=APP, client=("10.0.0.2", 50000)) as elsewhere:
        response = elsewhere.post("/api/remote/servers/saga/login", json={}, headers=ORIGIN)
        assert response.status_code == 403
    # A terminal needs a token, spent by any attempt.
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with local.websocket_connect(f"{WS}/api/remote/terminal?token=made-up") as ws:
            ws.receive_json()


def test_a_user_name_is_needed(local, saga):
    _point_at(local, saga, username="")
    response = local.post("/api/remote/servers/saga/login", json={}, headers=ORIGIN)
    assert response.status_code == 422 and "user name" in response.json()["detail"]


# ---------- T-SSH-02, T-SSH-03, T-SSH-04 log in, terminal, restart ----------


def test_log_in_use_the_terminal_and_find_it_again_after_a_restart(local, saga, config_dir, home):
    _point_at(local, saga, username="")
    step = _step(
        local.post("/api/remote/servers/saga/login", json={"username": USER}, headers=ORIGIN)
    )
    assert _status(local)["username"] == USER  # saved with the server
    assert step["kind"] == "host_key"
    assert step["fingerprint"] == saga.key.get_fingerprint("sha256")
    assert step["algorithm"] == "ssh-ed25519"
    step = _step(local.post(f"/api/remote/logins/{step['login']}/trust", headers=ORIGIN))
    trusted = (config_dir / "remote" / "known_hosts").read_text(encoding="utf-8")
    assert trusted == f"[127.0.0.1]:{saga.port} ssh-ed25519 {saga.public_key}\n"
    assert step["kind"] == "prompts" and step["prompts"][0]["echo"] is False
    step = _step(
        local.post(
            f"/api/remote/logins/{step['login']}/answer",
            json={"answers": [PASSWORD]},
            headers=ORIGIN,
        )
    )
    step = _step(
        local.post(
            f"/api/remote/logins/{step['login']}/answer", json={"answers": [CODE]}, headers=ORIGIN
        )
    )
    assert step["kind"] == "connected"
    assert saga.record.answers == [[PASSWORD], [CODE]] and saga.record.logins == 1
    # The keeper sends its shell command; the fake shell ignores it but reports a directory.
    # The fake server records it when its session task runs, which can come just after the
    # keeper has its channel and reports the login (seen under coverage, which is slower).
    deadline = time.monotonic() + 10
    while not saga.record.commands and time.monotonic() < deadline:
        time.sleep(0.05)
    assert saga.record.commands == [keeper.SHELL_COMMAND]

    status = _status(local)
    assert status["connected"] and status["shell"] == "running" and status["since"]
    with _terminal(local) as ws:
        seen, messages = _read_until(ws, lambda text, m: "$ " in text)
        assert "Welcome to the fake Saga." in seen
        ws.send_json({"type": "input", "data": "cd /cluster/work/ru-caac\r"})
        _read_until(ws, lambda text, m: {"type": "cwd", "path": "/cluster/work/ru-caac"} in m)
    assert _status(local)["cwd"] == "/cluster/work/ru-caac"

    # The app restarts: the keeper still holds the shell, its output and its directory.
    local.__exit__(None, None, None)
    with _app() as again:
        status = next(s for s in again.get("/api/remote").json()["servers"] if s["id"] == "saga")
        assert status["connected"] and status["cwd"] == "/cluster/work/ru-caac"
        with _terminal(again) as ws:
            hello = ws.receive_json()
            assert hello == {"type": "hello", "cwd": "/cluster/work/ru-caac", "tracked": True}
            seen, _ = _read_until(ws, lambda text, m: "ru-caac$ " in text)
            assert "Welcome to the fake Saga." in seen  # shown again
            ws.send_json({"type": "input", "data": "pwd\r"})
            _read_until(ws, lambda text, m: "\n/cluster/work/ru-caac\n" in text)
        assert saga.record.logins == 1  # no new login

        # The password and the code were never written anywhere.
        for secret in (PASSWORD, CODE):
            assert _files_containing(config_dir, secret) == []
            assert _files_containing(home, secret) == []

        assert again.post("/api/remote/servers/saga/logout", headers=ORIGIN).status_code == 200
        status = next(s for s in again.get("/api/remote").json()["servers"] if s["id"] == "saga")
        assert not status["connected"] and status["lost"] is None


def test_a_refused_login_is_not_tried_again(local, saga):
    _point_at(local, saga)
    step = _log_in(local, saga, code="000000")
    assert step["kind"] == "failed" and "refused the login" in step["message"]
    assert saga.record.answers == [[PASSWORD], ["000000"]]
    assert saga.record.logins == 0 and len(saga.connections) == 2  # the host key, then the login

    # A wrong password: the server asks for it again, which ends the login as refused.
    step = _step(local.post("/api/remote/servers/saga/login", json={}, headers=ORIGIN))
    step = _step(
        local.post(
            f"/api/remote/logins/{step['login']}/answer",
            json={"answers": ["wrong"]},
            headers=ORIGIN,
        )
    )
    assert step["kind"] == "failed" and "refused the login" in step["message"]
    assert saga.record.answers[-1] == ["wrong"] and len(saga.record.answers) == 3
    # What is tested is that nothing happens: no new attempt to connect within a second. There
    # is no event to wait for instead, so this sleep is the time watched.
    time.sleep(1)
    assert len(saga.connections) == 3 and saga.record.logins == 0
    assert not _status(local)["connected"]


def test_a_changed_host_key_is_refused(local, saga, home):
    _point_at(local, saga)
    other = asyncssh.generate_private_key("ssh-ed25519").export_public_key("openssh").decode()
    (home / ".ssh").mkdir()
    (home / ".ssh" / "known_hosts").write_text(
        f"[127.0.0.1]:{saga.port} {' '.join(other.split()[:2])}\n", encoding="utf-8"
    )
    step = _step(local.post("/api/remote/servers/saga/login", json={}, headers=ORIGIN))
    assert step["kind"] == "failed" and "not the one trusted before" in step["message"]
    assert saga.record.answers == []


def test_a_key_the_user_already_trusts_needs_no_question(local, saga, home):
    _point_at(local, saga)
    (home / ".ssh").mkdir()
    (home / ".ssh" / "known_hosts").write_text(
        f"[127.0.0.1]:{saga.port} ssh-ed25519 {saga.public_key}\n", encoding="utf-8"
    )
    step = _step(local.post("/api/remote/servers/saga/login", json={}, headers=ORIGIN))
    assert step["kind"] == "prompts"
    assert local.delete(f"/api/remote/logins/{step['login']}", headers=ORIGIN).status_code == 200
    assert saga.record.answers == []


def test_asking_for_the_next_step_of_a_login_that_ended(local, saga, home):
    """The page asks for a login's next step (POST /api/remote/logins/{id}/next) after a
    "waiting" answer; a login cancelled meanwhile, or never started, says to log in again."""
    _point_at(local, saga)
    (home / ".ssh").mkdir()
    (home / ".ssh" / "known_hosts").write_text(
        f"[127.0.0.1]:{saga.port} ssh-ed25519 {saga.public_key}\n", encoding="utf-8"
    )
    step = _step(local.post("/api/remote/servers/saga/login", json={}, headers=ORIGIN))
    url = f"/api/remote/logins/{step['login']}/next"
    assert local.post(url).status_code == 403  # only the app's own page
    assert local.delete(f"/api/remote/logins/{step['login']}", headers=ORIGIN).status_code == 200
    for path in (url, "/api/remote/logins/made-up/next"):
        response = local.post(path, headers=ORIGIN)
        assert response.status_code == 409 and "Log in again" in response.json()["detail"]
    assert saga.record.answers == []


def test_a_lost_connection_is_reported_and_not_logged_in_again(local, saga):
    _point_at(local, saga)
    assert _log_in(local, saga)["kind"] == "connected"
    with _terminal(local) as ws:
        _read_until(ws, lambda text, m: "$ " in text)
        saga.drop_connections()
        _, messages = _read_until(ws, lambda text, m: any(x["type"] == "exit" for x in m))
        assert "connection to Saga was lost" in messages[-1]["message"]
    status = _status(local)
    assert not status["connected"] and "Log in again" in status["lost"]
    # What is tested is that nothing happens: no new login within a second. There is no event
    # to wait for instead, so this sleep is the time watched.
    time.sleep(1)
    assert saga.record.logins == 1


def test_a_shell_that_ends_can_be_started_again(local, saga):
    _point_at(local, saga)
    assert _log_in(local, saga)["kind"] == "connected"
    with _terminal(local) as ws:
        _read_until(ws, lambda text, m: "$ " in text)
        ws.send_json({"type": "input", "data": "exit\r"})
        _, messages = _read_until(ws, lambda text, m: any(x["type"] == "exit" for x in m))
        assert "has ended" in messages[-1]["message"]
    assert _status(local)["shell"] == "ended" and _status(local)["connected"]
    assert local.post("/api/remote/servers/saga/shell", json={}, headers=ORIGIN).status_code == 200
    with _terminal(local) as ws:
        _read_until(ws, lambda text, m: "$ " in text)
    assert saga.record.logins == 1 and len(saga.record.commands) == 2


@pytest.mark.skipif(sys.platform == "win32", reason="the real bash runs on Linux")
def test_bash_reports_its_directory_after_each_command(local, tmp_path):
    fake = FakeSaga(tmp_path / "real", real_shell=True).start()
    try:
        _point_at(local, fake)
        assert _log_in(local, fake)["kind"] == "connected"
        work = tmp_path / "work dir"
        work.mkdir()
        with _terminal(local) as ws:
            # The shell is tracked once it has said where it is: in a "cwd" message, or in the
            # "hello" when its first prompt came before the terminal attached (no cwd follows).
            _read_until(
                ws,
                lambda text, m: any(
                    x["type"] == "cwd" or (x["type"] == "hello" and x.get("cwd")) for x in m
                ),
            )
            ws.send_json({"type": "input", "data": f"cd '{work}'\r"})
            _read_until(ws, lambda text, m: {"type": "cwd", "path": str(work)} in m)
            ws.send_json({"type": "input", "data": "echo $0 $-\r"})
            seen, _ = _read_until(
                ws, lambda text, m: "bash " in text and "i" in text.split("bash ")[-1]
            )
            # D123c: `inspect FILE` asks the app to open the file, by its full path.
            (work / "TS 1.out").write_text("output\n")
            ws.send_json({"type": "input", "data": "inspect 'TS 1.out' missing.log\r"})
            text, _ = _read_until(
                ws,
                lambda text, m: (
                    {"type": "inspect", "paths": [f"{work}/TS 1.out"]} in m
                    and "inspect: missing.log: no such file" in text
                ),
            )
            # D129: a wildcard's files go to the app as one list, in bash's order.
            (work / "b.log").write_text("output\n")
            (work / "a.log").write_text("output\n")
            (work / "c.log").mkdir()
            ws.send_json({"type": "input", "data": "inspect *.log\r"})
            text, _ = _read_until(
                ws,
                lambda text, m: (
                    {"type": "inspect", "paths": [f"{work}/a.log", f"{work}/b.log"]} in m
                    and "inspect: c.log: is a folder" in text
                ),
            )
            ws.send_json({"type": "input", "data": "inspect\r"})
            _read_until(ws, lambda text, m: "usage: inspect FILE" in text)
        status = _status(local)
        assert status["cwd"] == str(work) and status["tracked"] is True and status["inspect"]
    finally:
        fake.stop()


# ---------- T-SSH-09 X11 forwarding ----------


def _xclient(local) -> str:
    """Run an X program in the terminal; what it printed."""
    with _terminal(local) as ws:
        _read_until(ws, lambda text, m: "$ " in text)
        ws.send_json({"type": "input", "data": "xclient\r"})
        text, _ = _read_until(ws, lambda text, m: re.search(r"xclient: .*\n", text))
    return re.search(r"xclient: (.*)\n", text).group(1)


def test_x11_windows_reach_the_x_server_on_this_computer(local, saga):
    xming = FakeXServer()
    try:
        _point_at(local, saga, x11=True, x11_display=xming.display)
        assert _log_in(local, saga)["kind"] == "connected"
        status = _status(local)
        assert status["shell_x11"] == xming.display and status["x11_ready"] is True
        assert saga.record.displays[0]  # the server was asked to forward
        assert _xclient(local) == "fake X server"
        # The X server sees the keeper's own cookie, not the one the server handed out.
        assert len(xming.cookies) == 1 and len(xming.cookies[0]) == 16

        # Turned off: the running shell keeps it until a new shell takes its place.
        _point_at(local, saga, x11=False, x11_display=xming.display)
        assert _status(local)["shell_x11"] == xming.display
        response = local.post(
            "/api/remote/servers/saga/shell", json={"restart": True}, headers=ORIGIN
        )
        assert response.status_code == 200, response.text
        status = _status(local)
        assert status["shell"] == "running" and status["shell_x11"] is None
        assert status["x11_ready"] is None and saga.record.displays[-1] is None
        assert _xclient(local) == "cannot open display"

        # And on again, in a new shell, without a new login.
        _point_at(local, saga, x11=True, x11_display=xming.display)
        local.post("/api/remote/servers/saga/shell", json={"restart": True}, headers=ORIGIN)
        assert _xclient(local) == "fake X server"
        assert saga.record.logins == 1 and len(saga.record.commands) == 3
    finally:
        xming.stop()


def test_no_x_server_is_reported(local, saga):
    with free_display() as display:
        _point_at(local, saga, x11=True, x11_display=display)
        assert _log_in(local, saga)["kind"] == "connected"
        status = _status(local)
        assert status["shell"] == "running" and status["x11_ready"] is False


def test_a_server_refusing_x11_still_gives_a_shell(local, tmp_path):
    fake = FakeSaga(tmp_path / "no-x11", x11=False).start()
    try:
        _point_at(local, fake, x11=True)
        assert _log_in(local, fake)["kind"] == "connected"
        assert _status(local)["shell"] == "running"
        assert fake.record.displays == [None]
        assert _xclient(local) == "cannot open display"
    finally:
        fake.stop()


# ---------- the keeper on its own ----------


def test_the_directory_report_split_over_pieces():
    shell = keeper.Shell(process=None, tracked=True)  # type: ignore[arg-type]
    for piece in (b"out\x1b]13", b"37;CurrentDir=/clu", b"ster/work\x07prompt$ "):
        shell.feed(piece)
    assert shell.cwd == "/cluster/work"
    shell.feed("\x1b]1337;CurrentDir=/a\x07x\x1b]1337;CurrentDir=/b ø\x07".encode())
    assert shell.cwd == "/b ø"
    assert shell.replay().startswith("out\x1b]1337")
    # D123c, D129: the files one `inspect` names go on together when the prompt is back, before
    # the directory.
    viewer: asyncio.Queue = asyncio.Queue()
    shell.viewers.add(viewer)
    for piece in (
        b"\x1b]1337;Inspect=/w/a.out\x07\x1b]1337;Insp",
        b"ect=/w/b.out\x07\x1b]1337;CurrentDir=/w\x07$ ",
    ):
        shell.feed(piece)
    messages = [viewer.get_nowait() for _ in range(viewer.qsize())]
    assert [m for m in messages if m["type"] != "output"] == [
        {"type": "inspect", "paths": ["/w/a.out", "/w/b.out"]},
        {"type": "cwd", "path": "/w"},
    ]
    # D315b: the archive script names its report the same way.
    shell.feed(b"\x1b]1337;ArchiveReport=/w/a.report.tsv\x07\x1b]1337;CurrentDir=/w\x07$ ")
    messages = [viewer.get_nowait() for _ in range(viewer.qsize())]
    assert [m for m in messages if m["type"] != "output"] == [
        {"type": "archive_report", "paths": ["/w/a.report.tsv"]}
    ]


def test_files_to_inspect_without_a_prompt_after_them_go_on_after_a_pause(monkeypatch):
    # D129: a command that prints no prompt after it (a script) still opens its files.
    monkeypatch.setattr(keeper, "INSPECT_WAIT", 0.05)

    async def run() -> list[dict]:
        shell = keeper.Shell(process=None, tracked=True)  # type: ignore[arg-type]
        viewer: asyncio.Queue = asyncio.Queue()
        shell.viewers.add(viewer)
        # No await between the two: a slow computer could reach the pause's end there.
        shell.feed(b"\x1b]1337;Inspect=/w/a.out\x07")
        shell.feed(b"\x1b]1337;Inspect=/w/b.out\x07")
        assert viewer.qsize() == 2  # only the output so far
        messages = [await asyncio.wait_for(viewer.get(), 10) for _ in range(3)]
        shell.feed(b"\x1b]1337;Inspect=/w/c.out\x07")
        shell.end("closed")
        return messages + [viewer.get_nowait() for _ in range(viewer.qsize())]

    messages = [m for m in asyncio.run(run()) if m["type"] != "output"]
    assert messages == [
        {"type": "inspect", "paths": ["/w/a.out", "/w/b.out"]},
        {"type": "inspect", "paths": ["/w/c.out"]},
        {"type": "exit", "message": "closed"},
    ]


def test_the_keeper_logs_out_after_the_idle_time_and_ends_when_empty(
    saga, config_dir, home, monkeypatch
):
    monkeypatch.setattr(keeper, "WATCH_EVERY", 0.1)
    folder = config_dir / "remote"
    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=lambda: loop.run_until_complete(keeper.serve(folder, grace=1.0, idle=1.0)),
        daemon=True,
    )
    thread.start()
    deadline = time.monotonic() + 10
    while not (folder / keeper.KEEPER_FILE).exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    if sys.platform != "win32":
        assert (folder / keeper.KEEPER_FILE).stat().st_mode & 0o777 == 0o600

    async def log_in() -> dict:
        server = {
            "id": "saga",
            "name": "Saga",
            "host": "127.0.0.1",
            "port": saga.port,
            "username": USER,
        }
        step = await client.call("login", server=server)
        step = await client.call("trust", login=step["login"])
        step = await client.call("answer", login=step["login"], answers=[PASSWORD])
        return await client.call("answer", login=step["login"], answers=[CODE])

    assert asyncio.run(log_in())["kind"] == "connected"
    logged_in = time.monotonic()
    deadline = logged_in + 10
    while asyncio.run(client.status())["sessions"]:  # logged out: nothing typed for 1 s
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert time.monotonic() - logged_in >= 1.0  # not before the idle time
    thread.join(10)  # and then ended, with nothing left to hold
    assert not thread.is_alive()
    assert not (folder / keeper.KEEPER_FILE).exists()
    loop.close()


def test_the_login_time_is_the_apps_setting_read_at_each_check(saga, config_dir, home, monkeypatch):
    """D278e, T-SSH-50: without --idle the keeper reads `idle_hours` from the app's settings at
    each check, so a shorter time set after the login logs it out with no restart."""
    monkeypatch.setattr(keeper, "WATCH_EVERY", 0.1)
    monkeypatch.setattr(keeper, "HOUR", 0.5)  # an "hour" of half a second
    config_dir.mkdir(parents=True, exist_ok=True)
    settings_file = config_dir / app_settings.SETTINGS_FILE
    settings_file.write_text(json.dumps({"idle_hours": 72}), encoding="utf-8")  # 36 s
    folder = config_dir / "remote"
    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=lambda: loop.run_until_complete(keeper.serve(folder, grace=1.0)), daemon=True
    )
    thread.start()
    deadline = time.monotonic() + 10
    while not (folder / keeper.KEEPER_FILE).exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)

    async def log_in() -> dict:
        server = {"id": "saga", "name": "Saga", "host": "127.0.0.1", "port": saga.port}
        step = await client.call("login", server=server | {"username": USER})
        step = await client.call("trust", login=step["login"])
        step = await client.call("answer", login=step["login"], answers=[PASSWORD])
        return await client.call("answer", login=step["login"], answers=[CODE])

    assert asyncio.run(log_in())["kind"] == "connected"
    time.sleep(1.5)  # three "hours" without use: still logged in at 72
    assert asyncio.run(client.status())["sessions"]
    settings_file.write_text(json.dumps({"idle_hours": 1}), encoding="utf-8")
    deadline = time.monotonic() + 10
    while asyncio.run(client.status())["sessions"]:  # now past one "hour": logged out
        assert time.monotonic() < deadline
        time.sleep(0.05)
    thread.join(10)
    assert not thread.is_alive()
    loop.close()


def test_the_login_time_setting_is_kept_within_its_bounds(local, config_dir):
    """D278e, T-SSH-50: 1-72 h, by default 24 (A69); the page refuses other values, a settings
    file is clamped, and no MCP tool offers the route (tests/test_mcp.py NOT_OFFERED)."""
    assert local.get("/api/settings").json()["idle_hours"] == 24
    assert app_settings.idle_hours(config_dir) == 24  # no settings file yet
    config_dir.mkdir(parents=True, exist_ok=True)
    for hours in (0, 73):
        assert local.put("/api/settings", json={"idle_hours": hours}).status_code == 422
    answer = local.put("/api/settings", json={"idle_hours": 48}).json()
    assert (answer["idle_hours"], answer["idle_hours_range"]) == (48, [1, 72])
    assert app_settings.idle_hours(config_dir) == 48
    local.put("/api/settings", json={"theme": "dark"})  # another setting keeps it
    assert app_settings.idle_hours(config_dir) == 48
    for saved, read in ((500, 72), (0.2, 1), (6.4, 6), ("12", 24), (True, 24), (None, 24)):
        (config_dir / app_settings.SETTINGS_FILE).write_text(
            json.dumps({"idle_hours": saved}), encoding="utf-8"
        )
        assert app_settings.idle_hours(config_dir) == read
        assert local.get("/api/settings").json()["idle_hours"] == read
    (config_dir / app_settings.SETTINGS_FILE).write_text("[1, 2]", encoding="utf-8")
    assert app_settings.idle_hours(config_dir) == 24


def test_a_wrong_token_gets_nothing(saga, config_dir, home):
    folder = config_dir / "remote"
    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=lambda: loop.run_until_complete(keeper.serve(folder)), daemon=True
    )
    thread.start()
    deadline = time.monotonic() + 10
    while not (folder / keeper.KEEPER_FILE).exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    info = json.loads((folder / keeper.KEEPER_FILE).read_text(encoding="utf-8"))

    async def ask(token: str) -> bytes:
        reader, writer = await asyncio.open_connection("127.0.0.1", info["port"])
        writer.write(json.dumps({"token": token, "op": "status"}).encode() + b"\n")
        await writer.drain()
        line = await reader.readline()
        writer.close()
        await writer.wait_closed()
        return line

    assert asyncio.run(ask("wrong")) == b""
    assert json.loads(asyncio.run(ask(info["token"])))["ok"] is True
    asyncio.run(client.call("quit"))
    thread.join(10)
    loop.close()


# ---------- T-SSH-07 import from the terminal's directory ----------

FIXTURES = Path(__file__).parent / "fixtures" / "gaussian"
TS = "aminationTS-full-unfrz-c1.log"
TS_SP = "aminationTS-full-unfrz-c1_sp_tzpop.log"
WORK = "/cluster/work/ru-caac"


@pytest.fixture
def at_work(local, saga, tmp_path):
    """Logged in to the fake Saga with an investigation open and the shell in WORK, which
    holds two outputs, an input and a subdirectory."""
    work = saga.root / WORK.lstrip("/")
    for name in (TS, TS_SP):
        (work / name).write_bytes((FIXTURES / name).read_bytes())
    (work / "job.gjf").write_text("#P B3LYP/6-31G(d) Opt\n\njob\n\n0 1\n", encoding="utf-8")
    (work / "old").mkdir()
    response = local.post(
        "/api/investigations", json={"folder": str(tmp_path / "inv"), "name": "Ru"}
    )
    assert response.status_code == 200, response.text
    _point_at(local, saga)
    assert _log_in(local, saga)["kind"] == "connected"
    with _terminal(local) as ws:
        _read_until(ws, lambda text, m: "$ " in text)
        ws.send_json({"type": "input", "data": f"cd {WORK}\r"})
        _read_until(ws, lambda text, m: {"type": "cwd", "path": WORK} in m)
    return local


def _copies() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("chembook3d-remote-*")}


def test_the_directory_is_listed_with_its_outputs(at_work):
    listing = at_work.get("/api/remote/servers/saga/files").json()
    assert listing["path"] == WORK
    # Directories first, then by name.
    assert [(e["name"], e["kind"], e["output"]) for e in listing["entries"]] == [
        ("old", "directory", False),
        (TS, "file", True),
        (TS_SP, "file", True),
        ("job.gjf", "file", False),
    ]
    ts = next(e for e in listing["entries"] if e["name"] == TS)
    assert ts["size"] == (FIXTURES / TS).stat().st_size and ts["modified"]
    other = at_work.get("/api/remote/servers/saga/files", params={"path": "/cluster/work"}).json()
    assert [e["name"] for e in other["entries"]] == ["ru-caac"]


def test_one_output_is_imported_with_the_server_as_its_origin(at_work, config_dir):
    before = _copies()
    plan = at_work.post(
        "/api/remote/servers/saga/import", json={"paths": [f"{WORK}/{TS}"]}, headers=ORIGIN
    ).json()
    assert plan["origin"] == {"device": "Saga", "path": f"saga:{WORK}/{TS}", "name": TS}
    assert _copies() == before  # the copy is removed once staged
    response = at_work.post(f"/api/imports/{plan['token']}/commit", json={})
    assert response.status_code == 200, response.text
    node_id = response.json()["node_id"]
    source = at_work.get(f"/api/nodes/{node_id}/calculations").json()[0]["source_file"]
    assert (source["origin_device"], source["origin_path"]) == ("Saga", f"saga:{WORK}/{TS}")
    download = at_work.get(f"/api/source-files/{source['id']}/download")
    assert download.content == (FIXTURES / TS).read_bytes()
    # The next import from this computer still offers this computer's name.
    settings = json.loads((config_dir / "settings.json").read_text(encoding="utf-8"))
    assert settings.get("last_device", "") != "Saga"


def test_several_outputs_go_through_the_batch_import(at_work):
    paths = [f"{WORK}/{name}" for name in (TS, TS_SP, "job.gjf")]
    response = at_work.post(
        "/api/remote/servers/saga/batch-import", json={"paths": paths}, headers=ORIGIN
    )
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["folder"] == f"saga:{WORK}" and plan["origin_device"] == "Saga"
    assert sorted(r["path"] for r in plan["rows"]) == sorted([TS, TS_SP])
    assert plan["other_count"] == 1  # the input
    result = at_work.post(f"/api/batch-imports/{plan['token']}/commit", json={})
    assert result.status_code == 200, result.text
    assert result.json()["imported"] == 2
    nodes = at_work.get("/api/canvas").json()["nodes"]
    origins = {
        c["source_file"]["origin_path"]
        for n in nodes
        for c in at_work.get(f"/api/nodes/{n['id']}/calculations").json()
    }
    assert origins == {f"saga:{WORK}/{TS}", f"saga:{WORK}/{TS_SP}"}


def test_import_refusals(at_work, local):
    one = {"paths": [f"{WORK}/missing.log"]}
    response = at_work.post("/api/remote/servers/saga/import", json=one, headers=ORIGIN)
    assert response.status_code == 422 and "Could not copy from Saga" in response.json()["detail"]
    two = {"paths": [f"{WORK}/{TS}", f"{WORK}/{TS_SP}"]}
    response = at_work.post("/api/remote/servers/saga/import", json=two, headers=ORIGIN)
    assert response.status_code == 422 and "batch import" in response.json()["detail"]
    assert at_work.post("/api/remote/servers/saga/import", json=one).status_code == 403
    at_work.post("/api/remote/servers/saga/logout", headers=ORIGIN)
    assert at_work.get("/api/remote/servers/saga/files").status_code == 409


# ---------- T-SSH-21 an IRC from the server (D134) ----------

ORCA_IRC = Path(__file__).parent / "fixtures" / "orca" / "irc"
IRC_NAMES = ("output.out", "orca_IRC_F_trj.xyz", "orca_IRC_B_trj.xyz")


def test_an_orca_irc_comes_down_with_its_trajectories(at_work, saga):
    work = saga.root / WORK.lstrip("/") / "irc"
    work.mkdir()
    for name in IRC_NAMES:
        (work / name).write_bytes((ORCA_IRC / name).read_bytes())
    text = (ORCA_IRC / "output.out").read_text(encoding="utf-8")
    start = orca.parse(text).steps[0].geometries[0]
    xyz = f"{len(start)}\n\n" + "\n".join(f"{a.element} {a.x} {a.y} {a.z}" for a in start)
    body = {"label": "TS", "xyz": xyz, "role": "transition_state", "charge": 1, "multiplicity": 1}
    ts = at_work.post("/api/nodes", json=body).json()["id"]

    # Only the output is chosen; its trajectories come down with it.
    one = {"paths": [f"{WORK}/irc/output.out"], "node_id": ts}
    plan = at_work.post("/api/remote/servers/saga/import", json=one, headers=ORIGIN).json()
    assert [t["node_id"] for t in plan["irc_targets"]] == [ts]
    options = {"target_node_id": ts, "irc_part": "path"}
    response = at_work.post(f"/api/imports/{plan['token']}/preview", json=options)
    assert response.status_code == 200 and response.json()["blockers"] == []
    response = at_work.post(f"/api/imports/{plan['token']}/commit", json=options)
    assert response.status_code == 200, response.text
    found = at_work.get(f"/api/nodes/{ts}/irc").json()
    assert {s["direction"]: s["points"] for s in found["sides"]} == {"forward": 49, "reverse": 73}
    assert found["parts"][0]["file"] == "output.out"


# ---------- T-SSH-10 inspect a file on the server (D123c) ----------


def test_a_file_on_the_server_is_inspected_from_the_terminal(at_work, saga):
    with _terminal(at_work) as ws:
        _read_until(ws, lambda text, m: "$ " in text)
        ws.send_json({"type": "input", "data": f"inspect {TS}\r"})
        _, messages = _read_until(ws, lambda text, m: any(x["type"] == "inspect" for x in m))
    path = next(m["paths"] for m in messages if m["type"] == "inspect")[0]
    assert path == f"{WORK}/{TS}"

    before = _copies()
    remote = saga.root / path.lstrip("/")
    full = remote.read_text(encoding="utf-8")
    lines = full.splitlines(keepends=True)
    remote.write_text("".join(lines[: len(lines) // 3]), encoding="utf-8")  # still running
    body = {"server": "saga", "path": path}
    response = at_work.post("/api/inspections", json=body, headers=ORIGIN)
    assert response.status_code == 200, response.text
    shown = response.json()
    assert (shown["name"], shown["path"]) == (TS, f"saga:{path}")
    assert (shown["server"], shown["server_name"]) == ("saga", "Saga")
    assert len(shown["steps"]) == 1 and shown["steps"][0]["termination"] == "abnormal"
    assert len(_copies() - before) == 1  # kept while the window is open

    remote.write_text(full, encoding="utf-8")
    again = at_work.post(f"/api/inspections/{shown['id']}/refresh", headers=ORIGIN).json()
    assert len(again["steps"]) == 2 and again["steps"][1]["imaginary"] == 1
    assert len(_copies() - before) == 1  # the new copy in place of the old

    plan = at_work.post(f"/api/inspections/{shown['id']}/import", json={}, headers=ORIGIN).json()
    assert plan["origin"] == {"device": "Saga", "path": f"saga:{path}", "name": TS}
    assert at_work.get("/api/canvas").json()["nodes"] == []
    at_work.delete(f"/api/inspections/{shown['id']}", headers=ORIGIN)
    assert _copies() == before
    # Nothing was changed on the server.
    assert remote.read_text(encoding="utf-8") == full


def test_inspecting_a_missing_server_file(at_work):
    body = {"server": "saga", "path": f"{WORK}/missing.log"}
    response = at_work.post("/api/inspections", json=body, headers=ORIGIN)
    assert response.status_code == 422 and "Could not copy from Saga" in response.json()["detail"]


# ---------- T-SSH-08 send a node's structure to the terminal's directory ----------

WATER = "3\nwater\nO 0.000 0.000 0.117\nH 0.000 0.757 -0.467\nH 0.000 -0.757 -0.467\n"


def _node(local, label: str, coordinates: str | None = WATER) -> str:
    node_id = local.post("/api/nodes", json={"label": label}).json()["id"]
    if coordinates:
        response = local.put(f"/api/nodes/{node_id}/geometry", json={"xyz": coordinates})
        assert response.status_code == 200, response.text
    return node_id


def test_a_structure_is_sent_and_a_file_there_is_replaced_only_when_asked(at_work, saga):
    node_id = _node(at_work, "Ru–CAAC TS1: syn")  # an en dash, a colon Windows refuses
    send = {"node_id": node_id}
    answer = at_work.post("/api/remote/servers/saga/send", json=send, headers=ORIGIN).json()
    path = f"{WORK}/Ru–CAAC TS1_ syn.xyz"
    assert answer == {"path": path, "sent": True, "exists": False}
    written = saga.root / path.lstrip("/")
    expected = at_work.get(f"/api/nodes/{node_id}/xyz").text
    assert written.read_text(encoding="utf-8") == expected

    # The same name again: nothing is written until the person says yes.
    written.write_text("their own file\n", encoding="utf-8")
    answer = at_work.post("/api/remote/servers/saga/send", json=send, headers=ORIGIN).json()
    assert answer == {"path": path, "sent": False, "exists": True}
    assert written.read_text(encoding="utf-8") == "their own file\n"
    replace = {**send, "replace": True}
    answer = at_work.post("/api/remote/servers/saga/send", json=replace, headers=ORIGIN).json()
    assert answer == {"path": path, "sent": True, "exists": True}
    assert written.read_text(encoding="utf-8") == expected
    # Everything else in the directory is as it was.
    assert sorted(p.name for p in written.parent.iterdir()) == sorted(
        [TS, TS_SP, "job.gjf", "old", written.name]
    )


def test_send_refusals(at_work, saga):
    bare = _node(at_work, "no coordinates", None)
    response = at_work.post("/api/remote/servers/saga/send", json={"node_id": bare}, headers=ORIGIN)
    assert response.status_code == 422 and "no coordinates" in response.json()["detail"]
    (saga.root / WORK.lstrip("/") / "old.xyz").mkdir()
    folder = _node(at_work, "old")
    response = at_work.post(
        "/api/remote/servers/saga/send", json={"node_id": folder, "replace": True}, headers=ORIGIN
    )
    assert response.status_code == 409 and "is a directory" in response.json()["detail"]
    send = {"node_id": _node(at_work, "water")}
    assert at_work.post("/api/remote/servers/saga/send", json=send).status_code == 403
    at_work.post("/api/remote/servers/saga/logout", headers=ORIGIN)
    response = at_work.post("/api/remote/servers/saga/send", json=send, headers=ORIGIN)
    assert response.status_code == 409 and "Not logged in" in response.json()["detail"]
    assert not (saga.root / WORK.lstrip("/") / "water.xyz").exists()


# ---------- T-SSH-11..14 Claude reads files in the terminal's directory (D124) ----------


def _reads() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("chembook3d-read-*")}


def _text(response) -> str:
    assert response.status_code == 200, response.text
    return response.text


def test_claude_sees_the_servers_and_the_files_in_the_terminals_directory(at_work, saga):
    # No Origin, as Claude's MCP server sends.
    listed = at_work.get("/api/server-files").json()["servers"]
    assert listed == [
        {
            **{"id": "saga", "name": "Saga", "host": "127.0.0.1", "username": USER},
            **{"logged_in": True, "cwd": WORK, "readable": True, "reason": None},
            "writes": False,
            "pilot_directory": None,  # not an enrolled Saga pilot
            "geometries": None,
        }
    ]
    files = at_work.get("/api/server-files/saga/files").json()
    assert files["path"] == WORK
    assert [(e["name"], e["kind"]) for e in files["entries"]] == [
        ("old", "directory"),
        (TS, "file"),
        (TS_SP, "file"),
        ("job.gjf", "file"),
    ]
    below = at_work.get("/api/server-files/saga/files", params={"path": "old"}).json()
    assert (below["path"], below["entries"]) == (f"{WORK}/old", [])
    for outside in ("..", "/cluster/work", "old/../..", "/"):
        response = at_work.get("/api/server-files/saga/files", params={"path": outside})
        assert response.status_code == 409, outside
        assert "outside the terminal's current directory" in response.json()["detail"]
    foreign = {"origin": "https://evil.example"}
    assert at_work.get("/api/server-files/saga/files", headers=foreign).status_code == 403
    text = at_work.get("/api/server-files/saga/read", params={"path": "job.gjf"})
    assert text.is_success and "#P B3LYP/6-31G(d) Opt" in text.text
    assert f"{WORK}/old" in saga.record.sftp_paths
    assert f"{WORK}/job.gjf" in saga.record.sftp_paths
    assert saga.record.saga_file_requests == []


def test_claude_reads_pages_the_end_and_searches_without_changing_anything(at_work, saga):
    work = saga.root / WORK.lstrip("/")
    lines = [f"line {n:06d} of a long output" for n in range(1, 100_001)]
    for n in (500, 501, 70_000, 99_990):
        lines[n - 1] = f" Error termination via Lnk1e at line {n}"
    big = work / "big.log"
    big.write_bytes(("\n".join(lines) + "\n").encode())  # \n on Windows too, as on Saga
    assert big.stat().st_size > keeper.MAX_READ
    before = _reads()

    first = _text(at_work.get("/api/server-files/saga/read", params={"path": "big.log"}))
    shown = first.splitlines()
    assert re.match(rf"saga:{WORK}/big\.log \(2\.\d MB, modified 20\d\d-", shown[0])
    assert shown[1] == "Lines 1-400; the file goes on: start=401."
    assert shown[2] == "      1\tline 000001 of a long output" and len(shown) == 402
    assert _reads() == before  # read from the start of the file, not copied

    deep = at_work.get(
        "/api/server-files/saga/read", params={"path": "big.log", "start": 99_995, "lines": 50}
    )
    shown = _text(deep).splitlines()
    assert shown[1] == "Lines 99995-100000 of 100000."
    assert shown[-1] == " 100000\tline 100000 of a long output"
    assert len(_reads() - before) == 1  # one copy, kept

    end = _text(at_work.get("/api/server-files/saga/read", params={"path": "big.log", "tail": 3}))
    assert end.splitlines()[1:] == [
        "Last 3 lines (line numbers unknown without reading the whole file):",
        "line 099998 of a long output",
        "line 099999 of a long output",
        "line 100000 of a long output",
    ]

    params = {"path": "big.log", "search": "error TERMINATION", "context": 1}
    found = _text(at_work.get("/api/server-files/saga/read", params=params)).splitlines()
    assert found[1] == 'Search for "error TERMINATION": 4 matching lines in lines 1-100000.'
    assert found[2:7] == [
        "    499\tline 000499 of a long output",
        "    500\t Error termination via Lnk1e at line 500",
        "    501\t Error termination via Lnk1e at line 501",
        "    502\tline 000502 of a long output",
        "--",
    ]
    assert len(_reads() - before) == 1  # the same copy again
    params = {"path": "big.log", "search": r"line (7|9)\d+$", "regex": True, "context": 0}
    params |= {"last": True, "ignore_case": False}
    found = _text(at_work.get("/api/server-files/saga/read", params=params)).splitlines()
    assert found[1].endswith("2 matching lines in lines 1-100000.")
    assert found[2:] == [
        "  70000\t Error termination via Lnk1e at line 70000",
        "--",
        "  99990\t Error termination via Lnk1e at line 99990",
    ]

    small = at_work.get("/api/server-files/saga/read", params={"path": "job.gjf", "tail": 2})
    assert _text(small).splitlines()[1:] == ["Last 2 lines of 5:", "      4\t", "      5\t0 1"]

    # A grown file is copied again; the copies go at log out.
    big.write_bytes(("\n".join(lines[:10]) + "\n").encode())
    again = at_work.get("/api/server-files/saga/read", params={"path": "big.log", "search": "x"})
    assert "no match in lines 1-10" in _text(again)
    assert len(_reads() - before) == 1  # small enough to read without a copy; the old one stays
    at_work.post("/api/remote/servers/saga/logout", headers=ORIGIN)
    assert _reads() == before
    assert sorted(p.name for p in work.iterdir()) == sorted(
        [TS, TS_SP, "job.gjf", "old", "big.log"]
    )


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need extra rights on Windows")
def test_a_link_out_of_the_directory_is_not_followed_and_cd_moves_what_is_readable(at_work, saga):
    home = saga.root / "cluster" / "home" / USER
    home.mkdir(parents=True, exist_ok=True)
    (home / "secret.txt").write_text("not for Claude\n", encoding="utf-8")
    work = saga.root / WORK.lstrip("/")
    (work / "secret.txt").symlink_to(home / "secret.txt")
    (work / "ts.log").symlink_to(work / TS)
    (work / "away").symlink_to(home, target_is_directory=True)

    listed = at_work.get("/api/server-files/saga/files").json()["entries"]
    kinds = {e["name"]: e["kind"] for e in listed}
    assert (kinds["secret.txt"], kinds["away"], kinds["ts.log"]) == ("outside", "outside", "file")
    for path in ("secret.txt", "away/secret.txt", f"{WORK}/away/secret.txt"):
        response = at_work.get("/api/server-files/saga/read", params={"path": path})
        assert response.status_code == 409, path
        assert f"/cluster/home/{USER}" in response.json()["detail"]
    assert "not for Claude" not in at_work.get("/api/server-files/saga/files?path=away").text
    inside = at_work.get("/api/server-files/saga/read", params={"path": "ts.log", "lines": 1})
    assert _text(inside).startswith(f"saga:{WORK}/{TS} (")  # by the path it resolves to

    with _terminal(at_work) as ws:
        _read_until(ws, lambda text, m: "$ " in text)
        ws.send_json({"type": "input", "data": f"cd /cluster/home/{USER}\r"})
        _read_until(ws, lambda text, m: {"type": "cwd", "path": f"/cluster/home/{USER}"} in m)
    secret = at_work.get("/api/server-files/saga/read", params={"path": "secret.txt"})
    assert "not for Claude" in _text(secret)
    response = at_work.get("/api/server-files/saga/read", params={"path": f"{WORK}/{TS}"})
    assert response.status_code == 409


def test_an_output_is_summarised_and_its_structures_read(at_work, saga):
    summary = at_work.get("/api/server-files/saga/summary", params={"path": TS})
    assert summary.status_code == 200, summary.text
    found = summary.json()
    assert (found["path"], found["program"]) == (f"saga:{WORK}/{TS}", "Gaussian")
    steps = found["steps"]
    assert [s["job_type"] for s in steps] == ["ts_optimization", "frequency"]
    assert steps[0]["optimization_converged"] is True
    assert steps[1]["imaginary"] == 1 and steps[1]["imaginary_frequencies"][0] < 0
    rows = steps[0]["structure_list"]
    assert len(rows) == steps[0]["structures"] > 1 and rows[-1]["converged"] is True
    assert rows[-1]["criteria"]["Maximum force"][1:] == [1.5e-05, True] and rows[-1]["energy"] < 0

    last = _text(at_work.get("/api/server-files/saga/structure", params={"path": TS}))
    head = last.splitlines()
    assert int(head[0]) == steps[-1]["atoms"]
    assert head[1].startswith(f"saga:{WORK}/{TS} step 2 structure 1 of 1 E=-")
    first = at_work.get("/api/server-files/saga/structure", params={"path": TS, "step": 1})
    assert _text(first).splitlines()[1].endswith(" converged")
    params = {"path": TS, "step": 1, "frame": 1}
    one = _text(at_work.get("/api/server-files/saga/structure", params=params)).splitlines()
    assert one[1].startswith(f"saga:{WORK}/{TS} step 1 structure 1 of {steps[0]['structures']}")
    for bad in ({"step": 7}, {"step": 1, "frame": 999}):
        response = at_work.get("/api/server-files/saga/structure", params={"path": TS, **bad})
        assert response.status_code == 422, bad
    copied = _reads()
    at_work.post("/api/remote/servers/saga/logout", headers=ORIGIN)
    assert not copied & _reads()


def test_what_claude_cannot_read(at_work, saga, monkeypatch):
    work = saga.root / WORK.lstrip("/")
    (work / "data.chk").write_bytes(b"\x00\x01binary" * 100)
    read = "/api/server-files/saga/read"
    for params, status, why in (
        ({"path": "data.chk"}, 422, "not a text file"),
        ({"path": "missing.log"}, 409, "Saga"),
        ({"path": "old"}, 409, "is a directory"),
        ({"path": "job.gjf", "start": 9}, 422, "has 5 lines"),
        ({"path": "job.gjf", "search": "(", "regex": True}, 422, "regular expression"),
    ):
        response = at_work.get(read, params=params)
        assert response.status_code == status and why in response.json()["detail"], params
    response = at_work.get("/api/server-files/saga/summary", params={"path": "job.gjf"})
    assert response.status_code == 422
    assert at_work.get("/api/server-files/betzy/files").status_code == 404

    with monkeypatch.context() as patched:  # a keeper from before D124
        patched.setattr("chembook3d.api.server_files.READER_PROTOCOL", keeper.PROTOCOL + 1)
        response = at_work.get("/api/server-files/saga/files")
    assert response.status_code == 409 and "logs out and logs in again" in response.json()["detail"]

    at_work.post("/api/remote/servers/saga/logout", headers=ORIGIN)
    status = at_work.get("/api/server-files").json()["servers"][0]
    assert (status["logged_in"], status["readable"]) == (False, False)
    response = at_work.get(read, params={"path": "job.gjf"})
    assert response.status_code == 409
    assert "Claude cannot log in" in response.json()["detail"]


def test_claudes_tools_read_the_server_and_are_allowed_without_asking(at_work):
    tools = {
        "list_servers",
        "check_server_job",
        "list_server_files",
        "read_server_file",
        "summarize_server_file",
        "get_server_structure",
    }
    assert tools <= READ_ONLY_TOOLS and all(BY_NAME[t].method == "GET" for t in tools)

    async def run():
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=at_work.app), base_url=APP)
        async with http:
            bridge = Bridge(APP, http=http)
            servers = await bridge.call("list_servers", {})
            assert not servers.is_error and f'"cwd": "{WORK}"' in servers.content[0].text
            tail = await bridge.call(
                "read_server_file", {"server_id": "saga", "path": "job.gjf", "tail": 1}
            )
            assert tail.content[0].text.splitlines()[-1] == "      5\t0 1"
            xyz = await bridge.call("get_server_structure", {"server_id": "saga", "path": TS})
            assert xyz.content[0].text.splitlines()[1].startswith(f"saga:{WORK}/{TS} step 2")
            away = await bridge.call("list_server_files", {"server_id": "saga", "path": ".."})
            assert away.is_error and "outside the terminal's current directory" in (
                away.content[0].text
            )

    anyio.run(run)


def test_check_server_job_through_mcp(at_work, saga):
    # D266: synthetic wrapper records for two separate attempts with the same name.
    work = saga.root / WORK.lstrip("/")
    url = "/api/server-files/saga/jobs/"
    copied = work / "trial.out"
    copied.write_bytes((FIXTURES / TS).read_bytes())
    log = work / "trial.log"

    def start(job_id):
        return (
            f"Starting job {job_id} on test-node on Saga at Mon Jan 01 12:00:00 CET 2024\n"
            f"JobName: trial\nWork space: {WORK}/{job_id}-trial\n"
            "Looking for formatted checkpoint files (*.fchk) ...\n"
            "Running command: g16 < trial.inp > trial.out\n"
        )

    assert at_work.get(url + "301").json()["state"] == "unknown"
    log.write_text(
        start("301")
        + "Checking normal termination:\n -> trial.out \n    normally terminated\n"
        + "Copying './trial.out' to submission folder...\nJobState=RUNNING\n"
        + "Job exited normally.\nJob 301 completed at noon\n",
        encoding="utf-8",
    )

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            result = await Bridge(APP, http=http).call(
                "check_server_job", {"server_id": "saga", "job_id": "301"}
            )
            assert not result.is_error, result.content
            return json.loads(result.content[0].text)

    completed = anyio.run(check)
    assert completed["state"] == "completed" and completed["wrapper_termination"] == "normal"
    assert completed["output_path"] == f"{WORK}/trial.out"
    assert completed["steps"][0]["optimization_converged"]
    assert completed["steps"][1]["imaginary_frequencies_cm1"][0] < 0
    os.utime(copied, (1, 1))
    stale = at_work.get(url + "301").json()
    assert stale["steps"] is None and "modification time" in stale["output_note"]
    assert at_work.get(url + "302").json()["state"] == "unknown"
    log.write_text(start("302"), encoding="utf-8")
    assert at_work.get(url + "302").json()["steps"] is None
    log.write_text(
        start("302")
        + "[12:01] error: *** JOB 302 ON test-node CANCELLED AT noon DUE to SIGNAL Terminated ***\n"
        + "Job was cancelled.\n302  40  72s  0\n302.batch Signal 15\nJob 302 completed at noon\n",
        encoding="utf-8",
    )
    cancelled = at_work.get(url + "302").json()
    assert cancelled["state"] == "cancelled" and cancelled["steps"] is None
    assert not cancelled["copy_announced"] and cancelled["output_path"] is None
    assert cancelled["run_directory"] == f"{WORK}/302-trial"
    run = work / "302-trial"
    run.mkdir()
    (run / "trial.out").write_bytes(copied.read_bytes())
    assert at_work.get(url + "302").json()["output_path"] == f"{WORK}/302-trial/trial.out"
    assert at_work.get(url + "301", params={"path": "trial.log"}).json()["state"] == "unknown"
    assert at_work.get(url + "302", params={"path": ".."}).status_code == 409
    assert at_work.get(url + "302", headers={"origin": "https://other.test"}).status_code == 403

    assert at_work.post("/api/remote/servers/saga/logout", headers=ORIGIN).is_success
    assert at_work.get(url + "302").status_code == 409
    assert _log_in(at_work, saga)["kind"] == "connected"
    with _terminal(at_work) as ws:
        _read_until(ws, lambda text, m: "$ " in text)
        ws.send_json({"type": "input", "data": f"cd {WORK}\r"})
        _read_until(ws, lambda text, m: {"type": "cwd", "path": WORK} in m)
    assert at_work.get(url + "302").json()["state"] == "cancelled"


def test_user_can_export_and_import_outside_the_pilot_area(at_work, saga, config_dir):
    enable_job_pilot(saga, config_dir, "saga")
    assert _allow(at_work).is_success
    assert _write(at_work, "manual.xyz").status_code == 409
    node = _node(at_work, "manual")
    sent = at_work.post("/api/remote/servers/saga/send", json={"node_id": node}, headers=ORIGIN)
    assert sent.json() == {"path": f"{WORK}/manual.xyz", "sent": True, "exists": False}
    plan = at_work.post(
        "/api/remote/servers/saga/import", json={"paths": [f"{WORK}/{TS}"]}, headers=ORIGIN
    )
    assert plan.is_success
    imported = at_work.post(f"/api/imports/{plan.json()['token']}/commit", json={})
    assert imported.is_success and imported.json()["node_id"]


def test_missing_job_subsystem_never_falls_back_to_shell(at_work, saga, config_dir):
    enable_job_pilot(saga, config_dir, "saga")
    pilot = saga.job_pilot
    saga.job_pilot = None  # client configured, helper unavailable on the server
    before = len(saga.record.commands)
    response = at_work.post(
        "/api/hpc-jobs/saga/prepare",
        json={"geometry": "water.xyz", "job_file": "minimum.jd", "cores": 1, "hours": 1},
    )
    assert response.status_code == 409
    assert saga.record.commands[before:] == [None]  # one subsystem request, no exec fallback
    assert saga.record.logins == 1 and not (pilot.state / "attempts.sqlite").exists()


def test_saga_probe_reuses_the_keepers_login(at_work, saga, capsys):
    from chembook3d.cli import main
    from chembook3d.remote import probe

    before = len(saga.record.commands)
    with pytest.raises(client.KeeperError, match="only a server ID"):
        asyncio.run(client.call("saga_probe", server="saga", path="custom.py"))
    assert len(saga.record.commands) == before
    dest = saga.root / HOME.lstrip("/") / ".local/lib/chembook3d/hpc_capability_probe.py"
    for install in (False, True):
        if install:
            dest.parent.mkdir(parents=True)
            dest.write_text("raise RuntimeError('unreviewed file')", encoding="ascii")
        with pytest.raises(SystemExit) as failure:
            main(["saga-probe"])
        assert failure.value.code == 1 and "Install the branch's probe" in capsys.readouterr().err
    source = Path(__file__).resolve().parents[1] / "scripts/hpc_capability_probe.py"
    dest.write_bytes(source.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    main(["saga-probe"])
    assert json.loads(capsys.readouterr().out) == probe.REPLY
    assert saga.record.logins == 1 and saga.record.commands[before:] == [probe.COMMAND] * 3


SAGA_WORK = f"/cluster/projects/nn0000k/{USER}/chembook3d-pilot"
SAGA_CONTROL = ".local/lib/chembook3d"
SAGA_MARKER = f"{SAGA_CONTROL}/{saga_prepare.MARKER}"


def _enroll_saga(saga, *, install_helper=False) -> Path:
    # The fixture's SFTP home is its root, and the launcher uses the SSH account's HOME.
    for login_home in (saga.root, saga.root / HOME.lstrip("/")):
        manifest = login_home / SAGA_MARKER
        manifest.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(
            os.open(manifest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
            "w",
            encoding="utf-8",
        ) as stream:
            json.dump({"work_root": SAGA_WORK}, stream)
    work = saga.root / SAGA_WORK.lstrip("/")
    (work / "geometries").mkdir(parents=True)
    if install_helper:
        (saga.saga_control / "saga_prepare.py").write_bytes(
            Path(saga_prepare.__file__).read_bytes()
        )
    return work


def test_saga_preparation_uses_only_the_fixed_command_on_the_existing_login(at_work, saga):
    tool = BY_NAME["prepare_saga_minimum"]
    schema = input_schema(tool)
    assert set(schema["properties"]) == {"server_id"}
    assert schema["required"] == ["server_id"]
    assert tool.kind == "write"
    before = len(saga.record.commands)

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)
            args = {"server_id": "saga"}
            assert (await bridge.call(tool.name, args)).is_error  # no operator installation
            assert saga.record.commands[before:] == []
            work = _enroll_saga(saga)
            assert (await bridge.call(tool.name, {**args, "path": "water.xyz"})).is_error
            with pytest.raises(client.KeeperError):
                await client.call("saga_prepare_minimum", server="saga", path="water.xyz")
            assert saga.record.commands[before:] == []

            # The launcher is available, but the installed helper is not.
            assert (await bridge.call(tool.name, args)).is_error
            assert saga.record.commands[before:] == [saga_access.COMMAND]

            input_text = (
                "#p HF/STO-3G Opt\n\nWater\n\n0 1\nO 0 0 0\nH 0.76 0.59 0\nH -0.76 0.59 0\n\n"
            )
            digest = hashlib.sha256(input_text.encode()).hexdigest()
            directory = "prepare-0123456789abcdef0123456789abcdef"
            prepared = {
                "state": "prepared",
                "directory": f"{SAGA_WORK}/{directory}",
                "input_name": "water.inp",
                "input": input_text,
                "sha256": digest,
                "reference_sha256": digest,
            }
            (work / directory).mkdir()
            (work / directory / "water.inp").write_bytes(input_text.encode())
            saga.saga_prepare_reply = {
                "ok": True,
                "result": {**prepared, "reference_sha256": "0" * 64},
            }
            assert (await bridge.call(tool.name, args)).is_error
            saga.saga_prepare_reply = {"ok": True, "result": prepared}
            answer = await bridge.call(tool.name, args)
            assert not answer.is_error, answer.content
            assert json.loads(answer.content[0].text) == prepared

    anyio.run(exercise)
    assert saga.record.commands[before:] == [saga_access.COMMAND] * 3
    assert saga.record.saga_prepare_requests == [b'{"operation":"prepare_minimum"}\n'] * 3
    assert saga.record.answers == [[PASSWORD], [CODE]]
    assert saga.record.logins == 1


@pytest.mark.parametrize("drop_reply", [False, True])
def test_enrolled_saga_minimum_requires_review_and_recovers_one_receipt(
    at_work, saga, monkeypatch, drop_reply
):
    preview = linked_minimum_input("sample", ["H 0 0 0", "H 0 0 0.74"])
    revision = hashlib.sha256(preview.encode()).hexdigest()
    enable_saga_minimum(saga, SAGA_WORK, preview, monkeypatch)
    marker = json.loads((saga.saga_control / ".submit-minimum.json").read_bytes())
    attempt = marker["attempt"]
    stage_path = f"{SAGA_WORK}/prepare-{attempt}/submission"
    stage = saga.root / stage_path.lstrip("/")
    saga.drop_submit_reply = drop_reply
    before = len(saga.record.commands)
    ids = {"server_id": "saga", "attempt": attempt}
    resources = {"nodes": 1, "cores": 40, "hours": 24}

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)
            for _ in range(2):
                prepared = await bridge.call("prepare_saga_minimum", {"server_id": "saga"})
                assert not prepared.is_error, prepared.content
                job = json.loads(prepared.content[0].text)
                assert job["submission_enabled"] and job["attempt"] == attempt
                assert job["input"] == preview
                assert job["revision"] == job["reference_sha256"] == revision
                assert {field: job[field] for field in resources} == resources
                assert marker["key"] not in prepared.content[0].text
            url = f"/api/hpc-jobs/saga/attempts/{attempt}/submit"
            assert (await http.post(url, headers=ORIGIN)).status_code == 403
            extra = {"action": "submit_prepared_job", "params": {**ids, "cores": 4}}
            assert (await http.post("/api/confirmations", json=extra)).status_code == 422
            if drop_reply:
                # The general "Work on its own" setting still requires this specific review.
                autonomy = await http.put("/api/claude/autonomy", json={"on": True}, headers=ORIGIN)
                assert autonomy.is_success and autonomy.json()["on"]

            async def decide(choice):
                task = asyncio.create_task(bridge.call("submit_prepared_job", ids))
                try:
                    with anyio.fail_after(10):
                        while True:
                            pending = (await http.get("/api/live")).json()["confirmations"]
                            if pending:
                                break
                            if task.done():
                                pytest.fail(str((await task).content))
                            await asyncio.sleep(0.02)
                    [dialog] = pending
                    assert dialog["preview"] == preview
                    for item in ("sample.inp", stage_path, revision, "1 node, 40 cores, 24 h"):
                        assert item in dialog["summary"], dialog["summary"]
                    answer = f"/api/confirmations/{dialog['id']}/answer"
                    body = {"confirm": choice != "refuse"}
                    for headers in ({}, {**ORIGIN, "X-Chembook-Client": "claude"}):
                        assert (
                            await http.post(answer, json=body, headers=headers)
                        ).status_code == 403
                    if choice == "change target":
                        saved = servers.load()
                        servers.save([servers.Server("saga", "Saga", "127.0.0.1", 1, USER)])
                    try:
                        action = await http.post(answer, json=body, headers=ORIGIN)
                    finally:
                        if choice == "change target":
                            servers.save(saved)
                    assert action.is_success, action.text
                    return action.json()["status"], await task
                finally:
                    task.cancel()

            for choice, expected in (("refuse", "refused"), ("change target", "failed")):
                status, _ = await decide(choice)
                assert status == expected
                assert not any(
                    r["operation"] == "submit_minimum" for r in saga.record.saga_minimum_requests
                )
                assert not stage.exists()
            initial = await bridge.call("get_prepared_job", ids)
            assert (
                not initial.is_error and json.loads(initial.content[0].text)["state"] == "prepared"
            )
            status, submitted = await decide("confirm")
            assert status == ("failed" if drop_reply else "done"), submitted.content
            assert submitted.is_error == drop_reply
            assert ("after reconnecting" in submitted.content[0].text) == drop_reply  # D342
            assert ("it did not finish" in submitted.content[0].text) == drop_reply
            assert "the app refused" not in submitted.content[0].text
            follow_up = {"server_id": "saga", "job_id": "72410", "path": stage_path}
            for repeat in (False, True):
                if repeat:
                    status, submitted = await decide("confirm")
                    assert status == "done" and not submitted.is_error
                found = await bridge.call("get_prepared_job", ids)
                assert not found.is_error, found.content
                result = json.loads(found.content[0].text)
                assert result["state"] == "submitted" and result["revision"] == revision
                assert result["follow_up"] == follow_up
            checked = await bridge.call("check_server_job", follow_up)
            assert (
                not checked.is_error and json.loads(checked.content[0].text)["state"] == "started"
            )

    anyio.run(exercise)
    payload = {"operation": "submit_minimum", "attempt": attempt, "revision": revision, **resources}
    signed = {**payload, "signature": job_pilot.signature(bytes.fromhex(marker["key"]), payload)}
    submissions = [
        r for r in saga.record.saga_minimum_requests if r["operation"] == "submit_minimum"
    ]
    assert submissions == [signed, signed]
    reads = [r for r in saga.record.saga_minimum_requests if r["operation"] == "minimum_status"]
    assert reads == [{"operation": "minimum_status", "attempt": attempt, "revision": revision}] * 3
    assert (stage / "scheduler-calls.txt").read_text().splitlines() == [
        "sample.inp -n 1 -c 40 -t 24"
    ]
    assert (stage / "sample.inp").read_bytes() == preview.encode()
    assert saga.record.logins == 1 and set(saga.record.commands[before:]) == {saga_access.COMMAND}


def _assert_only_enrollment_sftp(saga, start, *markers):
    assert {p.lstrip("/") for p in saga.record.sftp_paths[start:]} <= {
        ".",
        SAGA_MARKER,
        SAGA_WORK.lstrip("/"),
        *(f"{SAGA_CONTROL}/{marker}" for marker in markers),
    }


async def _review_saga_ts(http, bridge, job, confirm):
    params = {"server_id": "saga", "attempt": job["attempt"]}
    task = asyncio.create_task(bridge.call("submit_prepared_job", params))
    try:
        with anyio.fail_after(10):
            while not (pending := (await http.get("/api/live")).json()["confirmations"]):
                if task.done():
                    pytest.fail(str((await task).content))
                await asyncio.sleep(0.02)
        [dialog] = pending
        assert dialog["preview"] == job["input"]
        review = job["review"]
        first, second = review["freeze_distance"]
        for value in (
            review["input_name"],
            f"Parent {review['parent_stem']} (Slurm job {review['parent_job_id']})",
            review["checkpoint_name"],
            review["output_sha256"],
            job["revision"],
            job["checkpoint_sha256"],
            job["review_sha256"],
            job["directory"] + "/submission",
            "1 node, 40 cores, 24 h",
            f"Mode {review['mode_index']} ({review['frequency_cm1']:g} cm⁻¹)",
            f"atoms {first} and {second}",
            f"bond projection {review['bond_projection']:g}",
            f"{USER}@127.0.0.1",
        ):
            assert value in dialog["summary"], dialog["summary"]
        answer = f"/api/confirmations/{dialog['id']}/answer"
        for headers in ({}, {**ORIGIN, "X-Chembook-Client": "claude"}):
            assert (
                await http.post(answer, json={"confirm": confirm}, headers=headers)
            ).status_code == 403
        response = await http.post(answer, json={"confirm": confirm}, headers=ORIGIN)
        assert response.is_success, response.text
        return response.json()["status"], await task
    finally:
        task.cancel()


def test_enrolled_saga_ts_requires_review_and_recovers_one_receipt(
    at_work, saga, monkeypatch, tmp_path
):
    tool = BY_NAME["prepare_saga_ts"]
    schema = input_schema(tool)
    assert set(schema["properties"]) == {"server_id"}
    assert schema["required"] == ["server_id"]
    assert tool.kind == "write"
    before_exec, before_sftp = len(saga.record.commands), len(saga.record.sftp_paths)

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)
            server = {"server_id": "saga"}

            async def result(name, **params):
                answer = await bridge.call(name, {**server, **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            assert (await bridge.call(tool.name, server)).is_error
            work = _enroll_saga(saga, install_helper=True)
            assert (await bridge.call(tool.name, server)).is_error
            assert saga.record.commands[before_exec:] == []
            marker, review = enable_saga_ts(saga, SAGA_WORK, monkeypatch)
            attempt = marker["attempt"]
            identity = {
                k: marker[k] for k in ("attempt", "revision", "checkpoint_sha256", "review_sha256")
            }
            resources = {"nodes": 1, "cores": 40, "hours": 24}
            stage_path = f"{SAGA_WORK}/ts-{attempt}/submission"
            stage = work / f"ts-{attempt}" / "submission"
            ids = {**server, "attempt": attempt}
            assert (
                await bridge.call(tool.name, {**server, "checkpoint": "other.fchk.gz"})
            ).is_error
            assert (
                await http.post("/api/hpc-jobs/saga/prepare-ts", json={"cores": 4}, headers=ORIGIN)
            ).status_code == 422
            assert saga.record.saga_ts_requests == []

            child = await result(tool.name)
            assert child == await result(tool.name)
            assert child["state"] == "prepared" and child["submission_enabled"] is True
            assert child["directory"] + "/submission" == stage_path
            assert child["review"] == review
            assert {key: child[key] for key in identity} == identity
            assert {key: child[key] for key in resources} == resources
            assert hashlib.sha256(child["input"].encode()).hexdigest() == child["revision"]
            assert marker["key"] not in json.dumps(child)
            assert "key_id" not in child
            assert not stage.exists()

            other = await http.post(
                "/api/investigations", json={"folder": str(tmp_path / "other"), "name": "Other"}
            )
            assert other.is_success, other.text
            assert (await bridge.call("get_prepared_job", ids)).is_error
            assert (await bridge.call("submit_prepared_job", ids)).is_error
            assert (await bridge.call(tool.name, server)).is_error
            reopened = await http.post(
                "/api/investigations/open", json={"folder": str(tmp_path / "inv")}
            )
            assert reopened.is_success, reopened.text

            # Neither a live shell nor the TS enrollment widens the agent's file permissions.
            assert (await bridge.call("list_server_files", {**server, "path": WORK})).is_error
            marker_remote = f"{HOME}/{SAGA_CONTROL}/{SAGA_TS_MARKER}"
            assert (
                await bridge.call("read_server_file", {**server, "path": marker_remote})
            ).is_error
            assert _allow(at_work).is_success
            assert _write(at_work, f"{SAGA_WORK}/ts-{attempt}/other.xyz", WATER).status_code == 409
            inbox = f"{SAGA_WORK}/geometries/other.xyz"
            assert _write(at_work, inbox, WATER).is_success
            assert _write(at_work, inbox, WATER).status_code == 409

            url = f"/api/hpc-jobs/saga/attempts/{attempt}/submit"
            assert (await http.post(url, headers=ORIGIN)).status_code == 403
            assert (
                await http.post(
                    "/api/confirmations",
                    json={"action": "submit_prepared_job", "params": {**ids, "cores": 4}},
                )
            ).status_code == 422
            with pytest.raises(client.KeeperError):
                await client.call(
                    "saga_ts_job",
                    server="saga",
                    target=["127.0.0.1", saga.port, USER],
                    key_id=hashlib.sha256(bytes.fromhex(marker["key"])).hexdigest(),
                    directory=stage_path,
                    request={
                        "operation": "submit_ts",
                        **identity,
                        **resources,
                        "checkpoint_sha256": "0" * 64,
                    },
                )
            autonomy = await http.put("/api/claude/autonomy", json={"on": True}, headers=ORIGIN)
            assert autonomy.is_success and autonomy.json()["on"]
            status, _ = await _review_saga_ts(http, bridge, child, False)
            assert status == "refused"
            assert all(r["operation"] != "submit_ts" for r in saga.record.saga_ts_requests)
            assert not stage.exists()
            assert (await result("get_prepared_job", attempt=attempt))["state"] == "prepared"

            saga.drop_submit_reply = True
            status, reply = await _review_saga_ts(http, bridge, child, True)
            assert status == "failed" and reply.is_error
            receipt = await result("get_prepared_job", attempt=attempt)
            assert receipt["state"] == "submitted" and receipt["job_id"] == "72411"
            assert {key: receipt[key] for key in identity} == identity
            assert {key: receipt[key] for key in resources} == resources
            assert receipt["follow_up"] == {**server, "job_id": "72411", "path": stage_path}
            status, reply = await _review_saga_ts(http, bridge, child, True)
            assert status == "done" and not reply.is_error
            assert await result("get_prepared_job", attempt=attempt) == receipt
            reported = await result("check_server_job", job_id="72411", path=stage_path)
            assert reported["state"] == "started"

            assert (await bridge.call(tool.name, server)).is_error

            prepare = {"operation": "prepare_ts", **identity}
            reads = {"operation": "ts_status", **identity}
            submit = {"operation": "submit_ts", **identity, **resources}
            signed = {
                **submit,
                "signature": job_pilot.signature(bytes.fromhex(marker["key"]), submit),
            }
            assert saga.record.saga_ts_requests == [
                prepare,
                prepare,
                prepare,
                reads,
                signed,
                reads,
                signed,
                reads,
                prepare,
            ]
            assert (stage / "scheduler-calls.txt").read_text().splitlines() == [
                "water-ts.inp -n 1 -c 40 -t 24"
            ]
            assert (stage / review["input_name"]).read_bytes() == child["input"].encode()
            assert (stage / review["checkpoint_name"]).read_bytes() == (
                work / "synthetic-parent/water.fchk.gz"
            ).read_bytes()

    anyio.run(exercise)
    assert saga.record.logins == 1 and saga.record.answers == [[PASSWORD], [CODE]]
    assert set(saga.record.commands[before_exec:]) == {saga_access.COMMAND}
    assert saga.record.saga_minimum_requests == []
    _assert_only_enrollment_sftp(
        saga,
        before_sftp,
        saga_access.SUBMISSION_MARKER,
        SAGA_TS_MARKER,
        saga_access.NODE_SUBMISSION_MARKER,
    )


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_replaced_saga_ts_bundle_keeps_old_attempts_readable_but_unsubmittable(
    at_work, saga, monkeypatch
):
    """D270: the operator's `enroll-ts --replace` retires an attempt to status only."""
    tool = BY_NAME["prepare_saga_ts"]

    def replace(changes):
        bundle = saga.root / SAGA_WORK.lstrip("/") / "ts-test-water"
        review = json.loads((bundle / "review.json").read_bytes()) | changes
        (bundle / "review.json").write_bytes(saga_prepare.review_bytes(review))
        old = json.loads((saga.saga_control / SAGA_TS_MARKER).read_bytes())["attempt"]
        saga_prepare.enroll_ts(bundle, replace=True)
        sftp_control = saga.root / ".local/lib/chembook3d"
        for name in (SAGA_TS_MARKER, f"ts-{old}.retired.json"):
            saga_prepare.atomic_write(sftp_control / name, (saga.saga_control / name).read_bytes())

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)
            server = {"server_id": "saga"}

            async def result(name, **params):
                answer = await bridge.call(name, {**server, **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            _enroll_saga(saga, install_helper=True)
            enable_saga_ts(saga, SAGA_WORK, monkeypatch)
            first = await result(tool.name)
            autonomy = await http.put("/api/claude/autonomy", json={"on": True}, headers=ORIGIN)
            assert autonomy.is_success
            status, _ = await _review_saga_ts(http, bridge, first, True)
            assert status == "done"
            receipt = await result("get_prepared_job", attempt=first["attempt"])
            assert receipt["state"] == "submitted" and receipt["job_id"] == "72411"

            replace({"mode_index": 2})
            second = await result(tool.name)
            assert second["attempt"] != first["attempt"]
            assert second["review"]["mode_index"] == 2
            assert await result("get_prepared_job", attempt=first["attempt"]) == receipt

            replace({"mode_index": 3})
            retired = await result("get_prepared_job", attempt=second["attempt"])
            assert retired["state"] == "rejected" and retired["job_id"] is None
            assert retired["detail"] == "Retired by the operator before submission."
            assert retired["directory"] == second["directory"] + "/submission"
            before = len(saga.record.saga_ts_requests)
            status, reply = await _review_saga_ts(http, bridge, second, True)
            assert status == "failed" and reply.is_error
            assert saga.record.saga_ts_requests[before:] == []
            assert (await result(tool.name))["review"]["mode_index"] == 3

    anyio.run(exercise)
    submits = [r for r in saga.record.saga_ts_requests if r["operation"] == "submit_ts"]
    assert [r["attempt"] for r in submits] == [submits[0]["attempt"]]


def test_saga_enrollment_routes_agent_files_through_the_pinned_helper(at_work, saga):
    work = _enroll_saga(saga, install_helper=True)
    (work / "results").mkdir()
    (work / "results" / "sample.txt").write_text("fixture result", encoding="utf-8")
    before_exec, before_sftp = len(saga.record.commands), len(saga.record.sftp_paths)
    files = "/api/server-files/saga"
    results = f"{SAGA_WORK}/results"
    geometry = f"{SAGA_WORK}/geometries/other.xyz"

    response = at_work.get(f"{files}/files", params={"path": results})
    assert response.is_success, response.text
    listing = response.json()
    assert listing["path"] == results and SAGA_WORK in listing["cwd_note"]
    assert [(e["name"], e["kind"], e["size"]) for e in listing["entries"]] == [
        ("sample.txt", "file", len("fixture result")),
    ]
    read = at_work.get(f"{files}/read", params={"path": f"{results}/sample.txt"})
    assert read.is_success and "fixture result" in read.text

    assert _write(at_work, geometry, WATER).status_code == 409
    assert [r["operation"] for r in saga.record.saga_file_requests] == ["list_files", "read_file"]
    assert _allow(at_work).is_success
    text = WATER.replace("\n", "\r\n").replace("water\r\n", "water\r\r\n")
    expected = WATER.replace("water\n", "water\r\n").encode()
    written = _write(at_work, geometry, text)
    assert written.is_success, written.text
    assert written.json()["path"] == f"saga:{geometry}"
    assert written.json()["folders"] == [] and written.json()["size"] == len(expected)
    assert saga.record.saga_file_requests[-1] == {
        "operation": "create_xyz",
        "path": geometry,
        "text": text,
    }
    assert _write(at_work, geometry, WATER.replace("water", "duplicate")).status_code == 409
    assert (work / "geometries" / "other.xyz").read_bytes() == expected
    assert [entry["path"] for entry in _status(at_work)["claude_written"]] == [geometry]

    # The agent learns the fixed scope from list_servers and from a refusal outside it.
    [listed] = at_work.get("/api/server-files").json()["servers"]
    assert listed["pilot_directory"] == SAGA_WORK
    assert listed["geometries"] == f"{SAGA_WORK}/geometries"
    refused = _write(at_work, "manual/guess.xyz", WATER)
    assert f"outside the enrolled Saga pilot directory {SAGA_WORK}" in refused.text
    assert f"new XYZ files go in {SAGA_WORK}/geometries" in refused.text
    # D290: a bare XYZ name goes in the geometries folder, wherever the terminal is.
    bare = _write(at_work, "manual.xyz", WATER)
    assert bare.is_success, bare.text
    assert bare.json()["path"] == f"saga:{SAGA_WORK}/geometries/manual.xyz"
    assert (work / "geometries" / "manual.xyz").is_file()
    assert _write(at_work, ".hidden.xyz", WATER).status_code == 409
    for path in (
        f"{results}/other.xyz",
        f"{SAGA_WORK}/geometries/deep/other.xyz",
        f"{SAGA_WORK}/geometries/other.inp",
    ):
        assert _write(at_work, path, WATER).status_code == 409, path
    assert at_work.get(f"{files}/files", params={"path": WORK}).status_code == 409
    assert at_work.get(f"{files}/read", params={"path": f"{WORK}/job.gjf"}).status_code == 409
    assert at_work.post(f"{files}/import", json={"paths": [f"{WORK}/{TS}"]}).status_code == 409
    assert not (saga.root / WORK.lstrip("/") / "manual.xyz").exists()
    assert not (work / "geometries" / "deep").exists()
    assert sorted(p.name for p in (work / "results").iterdir()) == ["sample.txt"]
    assert saga.record.commands[before_exec:] == [saga_access.COMMAND] * len(
        saga.record.saga_file_requests
    )
    _assert_only_enrollment_sftp(saga, before_sftp)
    assert saga.record.logins == 1


def test_saga_agent_import_copies_an_output_in_bounded_helper_reads(at_work, saga):
    work = _enroll_saga(saga, install_helper=True)
    output = (FIXTURES / TS).read_bytes()
    (work / "results").mkdir()
    (work / "results" / TS).write_bytes(output)
    path = f"{SAGA_WORK}/results/{TS}"
    before_exec, before_sftp = len(saga.record.commands), len(saga.record.sftp_paths)
    plan = at_work.post("/api/server-files/saga/import", json={"paths": [path]})
    assert plan.is_success, plan.text
    assert plan.json()["origin"] == {"device": "Saga", "path": f"saga:{path}", "name": TS}
    imported = at_work.post(f"/api/imports/{plan.json()['token']}/commit", json={})
    assert imported.is_success, imported.text
    node_id = imported.json()["node_id"]
    source = at_work.get(f"/api/nodes/{node_id}/calculations").json()[0]["source_file"]
    assert at_work.get(f"/api/source-files/{source['id']}/download").content == output

    assert all(
        r["operation"] == "read_file" and r["path"] == path for r in saga.record.saga_file_requests
    )
    chunks = [(r["offset"], r["length"]) for r in saga.record.saga_file_requests if r["length"]]
    assert chunks == [
        (start, min(keeper.MAX_READ, len(output) - start))
        for start in range(0, len(output), keeper.MAX_READ)
    ]
    assert saga.record.commands[before_exec:] == [saga_access.COMMAND] * len(
        saga.record.saga_file_requests
    )
    _assert_only_enrollment_sftp(saga, before_sftp)


def test_saga_download_discards_chunks_when_output_is_replaced(
    at_work, saga, tmp_path, monkeypatch
):
    work = _enroll_saga(saga, install_helper=True)
    output = work / "growing.out"
    output.write_bytes(b"a" * (keeper.MAX_READ + 10))
    replacement = work / "replacement"
    replacement.write_bytes(b"b" * output.stat().st_size)
    stamp = output.stat().st_mtime_ns
    os.utime(replacement, ns=(stamp, stamp))
    original = saga._saga_files

    async def file_request(process, request):
        if request["operation"] == "read_file" and request["offset"] == keeper.MAX_READ:
            replacement.replace(output)
        return await original(process, request)

    monkeypatch.setattr(saga, "_saga_files", file_request)
    destination = tmp_path / "copies"
    destination.mkdir()
    existing = destination / output.name
    existing.write_bytes(b"previous copy")
    reply = asyncio.run(
        client.call(
            "download",
            server="saga",
            paths=[f"{SAGA_WORK}/{output.name}"],
            folder=str(destination),
            within=True,
        )
    )
    assert not reply["files"] and "changed" in reply["failed"][0]["reason"]
    assert list(destination.iterdir()) == [existing]
    assert existing.read_bytes() == b"previous copy"


@pytest.mark.parametrize("failure", ["missing", "wrong pin", "refusal"])
def test_saga_agent_file_helper_failures_never_fall_back_to_sftp(at_work, saga, tmp_path, failure):
    work = _enroll_saga(saga, install_helper=failure == "refusal")
    if failure == "wrong pin":
        (saga.saga_control / "saga_prepare.py").write_text(
            "raise AssertionError()", encoding="utf-8"
        )
    if failure == "refusal":
        saga.saga_file_error = "Fixture helper refused the request."
    expected = {
        "missing": "Saga could not read ~/.local/lib/chembook3d/saga_prepare.py",
        "wrong pin": f"The running keeper expects Saga helper SHA-256 {saga_access._sha}",
        "refusal": saga.saga_file_error,
    }[failure]
    (work / "results").mkdir()
    (work / "results" / TS).write_bytes((FIXTURES / TS).read_bytes())
    results = f"{SAGA_WORK}/results"
    path = f"{results}/{TS}"
    geometry = f"{SAGA_WORK}/geometries/failed.xyz"
    assert _allow(at_work).is_success
    before_exec, before_sftp = len(saga.record.commands), len(saga.record.sftp_paths)
    files = "/api/server-files/saga"
    for response in (
        at_work.get(f"{files}/files", params={"path": results}),
        at_work.get(f"{files}/read", params={"path": path}),
        _write(at_work, geometry, WATER),
    ):
        assert response.status_code == 409, response.text
        assert expected in response.json()["detail"]
    folder = tmp_path / "copy"
    folder.mkdir()
    copied = asyncio.run(
        client.call("download", server="saga", paths=[path], folder=str(folder), within=True)
    )
    assert copied["files"] == [] and [item["path"] for item in copied["failed"]] == [path]
    assert not list(folder.iterdir()) and not list((work / "geometries").iterdir())
    assert [r["operation"] for r in saga.record.saga_file_requests] == [
        "list_files",
        "read_file",
        "create_xyz",
        "read_file",
    ]
    assert saga.record.commands[before_exec:] == [saga_access.COMMAND] * 4
    _assert_only_enrollment_sftp(saga, before_sftp)
    assert saga.record.logins == 1


@pytest.mark.parametrize("capability", [None, False])
def test_older_keeper_cannot_offer_agent_file_operations(at_work, saga, monkeypatch, capability):
    _enroll_saga(saga, install_helper=True)
    assert _allow(at_work).is_success
    call = client.call
    operations = []

    async def old_keeper(operation, **fields):
        operations.append(operation)
        result = await call(operation, **fields)
        if operation == "ping":
            if capability is None:
                result.pop("saga_file_operations", None)
            else:
                result["saga_file_operations"] = capability
        return result

    monkeypatch.setattr(client, "call", old_keeper)
    files = "/api/server-files/saga"
    path = f"{SAGA_WORK}/geometries/old.xyz"
    for response in (
        at_work.get(f"{files}/files", params={"path": SAGA_WORK}),
        at_work.get(f"{files}/read", params={"path": path}),
        _write(at_work, path, WATER),
        at_work.post(f"{files}/import", json={"paths": [path]}),
    ):
        assert response.status_code == 409
        assert "older version" in response.json()["detail"]
    assert operations == ["ping"] * 4
    assert not saga.record.saga_file_requests and saga.record.logins == 1


def test_saga_enrollment_preserves_manual_transfers_outside_the_pilot(at_work, saga):
    _enroll_saga(saga)  # manual transfers still work with the helper missing
    node = _node(at_work, "manual")
    sent = at_work.post("/api/remote/servers/saga/send", json={"node_id": node}, headers=ORIGIN)
    assert sent.json() == {"path": f"{WORK}/manual.xyz", "sent": True, "exists": False}
    url = "/api/remote/servers/saga/files"
    listing = at_work.get(url)
    assert listing.is_success, listing.text
    assert "manual.xyz" in {entry["name"] for entry in listing.json()["entries"]}
    before_sftp = len(saga.record.sftp_paths)
    agent = at_work.get(url, headers={"X-Chembook-Client": "claude"})
    assert agent.status_code == 403 and len(saga.record.sftp_paths) == before_sftp
    plan = at_work.post(
        "/api/remote/servers/saga/import", json={"paths": [f"{WORK}/{TS}"]}, headers=ORIGIN
    )
    assert plan.is_success, plan.text
    imported = at_work.post(f"/api/imports/{plan.json()['token']}/commit", json={})
    assert imported.is_success and imported.json()["node_id"]
    assert f"{WORK}/manual.xyz" in saga.record.sftp_paths
    assert f"{WORK}/{TS}" in saga.record.sftp_paths
    assert saga.record.saga_file_requests == []
    assert saga.record.logins == 1


async def _review_local_job(http, bridge, record, approve):
    ids = {"server_id": "saga", "attempt": record["attempt"]}
    task = asyncio.create_task(bridge.call("submit_prepared_job", ids))
    try:
        with anyio.fail_after(10):
            while not (pending := (await http.get("/api/live")).json()["confirmations"]):
                if task.done():
                    pytest.fail(str((await task).content))
                await asyncio.sleep(0.02)
        [dialog] = pending
        assert dialog["preview"] == record["input"]
        for value in (record["revision"], f"{record['cores']} cores, {record['hours']} h"):
            assert value in dialog["summary"]
        if pair := record.get("freeze_distance"):
            assert f"distance between atoms {pair[0]} and {pair[1]}" in dialog["summary"]
        if "checkpoint_sha256" in record:
            for key in ("checkpoint_sha256", "parent_attempt", "parent_job_id", "checkpoint_name"):
                assert str(record[key]) in dialog["summary"]
        answer = f"/api/confirmations/{dialog['id']}/answer"
        body = {"confirm": approve}
        assert (await http.post(answer, json=body)).status_code == 403
        response = await http.post(answer, json=body, headers=ORIGIN)
        assert response.is_success, response.text
        await task
        return response.json()["status"]
    finally:
        task.cancel()


@pytest.mark.parametrize(
    ("job_file", "drop_reply", "freeze_distance"),
    [
        pytest.param("minimum.jd", False, None, id="ordinary"),
        pytest.param("linked-minimum.jd", True, None, id="linked-lost-reply"),
        pytest.param("linked-minimum.jd", False, [1, 2], id="frozen-distance"),
    ],
)
def test_local_preparation_submission_and_follow_up_through_mcp(
    at_work, saga, config_dir, job_file, drop_reply, freeze_distance
):
    # The app, bridge, real keeper and loopback SSH helper exercise the production routes.
    args = {
        "server_id": "saga",
        "job_file": job_file,
        "geometry": "water.xyz",
        "cores": 40,
        "hours": 24,
    }
    if freeze_distance is not None:
        args["freeze_distance"] = freeze_distance
    assert (
        at_work.post(
            "/api/hpc-jobs/saga/prepare", json={k: v for k, v in args.items() if k != "server_id"}
        ).status_code
        == 409
    )
    enable_job_pilot(saga, config_dir, "saga")
    saga.drop_submit_reply = drop_reply
    remote = saga.job_pilot.remote_work
    # The user's shell stays in WORK, outside the pilot. Its location grants no agent access.
    assert _allow(at_work).is_success
    assert _write(at_work, "other.xyz").status_code == 409
    assert _write(at_work, f"{remote}/other.xyz").status_code == 409
    assert _write(at_work, f"{remote}/geometries/other.xyz", "1\n\nHe 0 0 0\n").is_success

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)
            assert (
                await bridge.call("list_server_files", {"server_id": "saga", "path": WORK})
            ).is_error
            prepared = await bridge.call("prepare_gaussian_job", args)
            assert not prepared.is_error, prepared.content
            record = json.loads(prepared.content[0].text)
            ids = {"attempt": record["attempt"], "server_id": "saga"}
            assert record["state"] == "prepared"
            steps = record["input"].split("--Link1--")
            assert len(steps) == (5 if job_file == "linked-minimum.jd" else 1)
            if freeze_distance:
                assert record["freeze_distance"] == freeze_distance
                assert "B 1 2 F" in steps[3].splitlines()
            else:
                assert "modredundant" not in record["input"].lower()
            url = f"/api/hpc-jobs/saga/attempts/{record['attempt']}/submit"
            assert (await http.post(url)).status_code == 403
            for approved in (False, True, True) if freeze_distance else (False, True):
                expected = ("failed" if drop_reply else "done") if approved else "refused"
                assert await _review_local_job(http, bridge, record, approved) == expected
                status = await bridge.call("get_prepared_job", ids)
                observed = json.loads(status.content[0].text)
                assert observed["state"] == ("submitted" if approved else "prepared")
                if freeze_distance:
                    assert observed["freeze_distance"] == freeze_distance
            checked = await bridge.call("check_server_job", observed["follow_up"])
            assert json.loads(checked.content[0].text)["state"] == (
                "completed" if freeze_distance else "started"
            )
            assert saga.record.logins == 1
            calls = saga.job_pilot.work / record["attempt"] / "submission" / "scheduler-calls.txt"
            assert calls.read_text().splitlines() == ["water.inp 1 40 24"]
            assert calls.with_name("water.inp").read_bytes() == record["input"].encode()

    anyio.run(exercise)


def test_local_preparation_api_rejects_invalid_freeze_distance(at_work, saga, config_dir):
    enable_job_pilot(saga, config_dir, "saga")
    args = {"job_file": "linked-minimum.jd", "geometry": "water.xyz", "cores": 40, "hours": 24}
    url = "/api/hpc-jobs/saga/prepare"
    for pair in ([], [1], [1, 2, 3], [True, 2], [1.0, 2], ["1", 2], [1, 1], [0, 2]):
        response = at_work.post(url, json={**args, "freeze_distance": pair})
        assert response.status_code == 422, response.text
    for job_file, pair in (("linked-minimum.jd", [1, 4]), ("minimum.jd", [1, 2])):
        response = at_work.post(url, json={**args, "job_file": job_file, "freeze_distance": pair})
        assert response.status_code == 409, response.text
    assert not list(saga.job_pilot.work.glob("*/submission"))


def test_preoptimization_checkpoint_to_ts_through_mcp(at_work, saga, config_dir, tmp_path):
    enable_job_pilot(saga, config_dir, "saga")

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def result(tool, **params):
                reply = await bridge.call(tool, {"server_id": "saga", **params})
                assert not reply.is_error, reply.content
                return json.loads(reply.content[0].text)

            parent = await result(
                "prepare_gaussian_job",
                job_file="linked-minimum.jd",
                geometry="water.xyz",
                freeze_distance=[1, 2],
                cores=2,
                hours=1,
            )
            source = {"parent_attempt": parent["attempt"]}
            args = {"server_id": "saga", **source}
            assert (await bridge.call("inspect_preoptimization_modes", args)).is_error
            assert await _review_local_job(http, bridge, parent, True) == "done"
            observed = await result("get_prepared_job", attempt=parent["attempt"])
            evidence = await result("inspect_preoptimization_modes", **source)
            [mode] = evidence["modes"]
            assert mode["mode_index"] == 1 and mode["frequency_cm1"] == -425.0 and mode["eligible"]
            selection = {"cores": 2, "hours": 1, "output_sha256": evidence["output_sha256"]}
            wrong = await bridge.call(
                "prepare_ts_from_preoptimization", {**args, **selection, "mode_index": 2}
            )
            assert wrong.is_error
            stale = await bridge.call(
                "prepare_ts_from_preoptimization",
                {**args, **selection, "mode_index": 1, "output_sha256": "0" * 64},
            )
            assert stale.is_error
            unsized = {**source, "mode_index": 1, "output_sha256": evidence["output_sha256"]}
            told = await bridge.call(
                "prepare_ts_from_preoptimization", {"server_id": "saga", **unsized, "cores": 2}
            )
            assert told.is_error and "Give cores and hours: the local" in told.content[0].text
            child = await result(
                "prepare_ts_from_preoptimization", **source, **selection, mode_index=1
            )
            assert child["parent_job_id"] == observed["job_id"]
            assert child["parent_attempt"] == parent["attempt"] and child["mode_index"] == 1
            assert child["state"] == "prepared" and child["job_id"] is None
            assert child["input"].count("--Link1--") == 1
            assert "modredundant" not in child["input"].lower()
            root = saga.job_pilot.work
            source_bytes = (root / parent["attempt"] / "submission" / "water.fchk.gz").read_bytes()
            assert hashlib.sha256(source_bytes).hexdigest() == child["checkpoint_sha256"]
            stage = root / child["attempt"] / "submission"
            assert await _review_local_job(http, bridge, child, False) == "refused"
            assert not stage.exists()
            saga.drop_submit_reply = True
            assert await _review_local_job(http, bridge, child, True) == "failed"
            receipt = await result("get_prepared_job", attempt=child["attempt"])
            assert receipt["state"] == "submitted" and receipt["job_id"] != observed["job_id"]
            assert receipt["checkpoint_sha256"] == child["checkpoint_sha256"]
            assert (stage / "water-ts.fchk.gz").read_bytes() == source_bytes
            assert (stage / "water-ts.inp").read_bytes() == child["input"].encode()
            assert (stage / "scheduler-calls.txt").read_text().splitlines() == [
                "water-ts.inp 1 2 1"
            ]
            report = await result(
                "check_server_job",
                **{key: value for key, value in receipt["follow_up"].items() if key != "server_id"},
            )
            assert report["state"] == "started"

            other = await http.post(
                "/api/investigations", json={"folder": str(tmp_path / "other"), "name": "Other"}
            )
            assert other.is_success, other.text
            assert (await bridge.call("inspect_preoptimization_modes", args)).is_error
            assert (
                await bridge.call(
                    "prepare_ts_from_preoptimization", {**args, **selection, "mode_index": 1}
                )
            ).is_error

    anyio.run(exercise)


# ---------- T-SSH-23 Claude imports outputs from the terminal's directory (D225) ----------


def test_claude_imports_outputs_from_the_terminals_directory(at_work, saga):
    claude = {"X-Chembook-Client": "claude"}
    url = "/api/server-files/saga/import"
    work = saga.root / WORK.lstrip("/")
    before = {p.name: p.read_bytes() for p in work.iterdir() if p.is_file()}

    # Several of one directory: the folder import's plan, with the server as the origin.
    several = at_work.post(url, json={"paths": [TS, TS_SP, "job.gjf"]}, headers=claude)
    assert several.status_code == 200, several.text
    plan = several.json()
    assert plan["folder"] == f"saga:{WORK}" and plan["origin_device"] == "Saga"
    assert sorted(r["path"] for r in plan["rows"]) == sorted([TS, TS_SP])
    assert at_work.get("/api/canvas").json()["nodes"] == []  # nothing imported yet
    assert at_work.delete(f"/api/batch-imports/{plan['token']}").status_code == 204

    # One file: the import's plan, committed as any import.
    one = at_work.post(url, json={"paths": [f"{WORK}/{TS}"]}, headers=claude)
    assert one.status_code == 200, one.text
    plan = one.json()
    assert plan["origin"] == {"device": "Saga", "path": f"saga:{WORK}/{TS}", "name": TS}
    done = at_work.post(f"/api/imports/{plan['token']}/commit", json={}, headers=claude)
    assert done.status_code == 200, done.text
    calc = at_work.get(f"/api/nodes/{done.json()['node_id']}/calculations").json()[0]
    source = calc["source_file"]
    assert (source["origin_device"], source["origin_path"]) == ("Saga", f"saga:{WORK}/{TS}")

    # Only the terminal's directory and below, files of one directory, and from this computer.
    (work / "old" / "x.log").write_bytes((FIXTURES / TS).read_bytes())
    for paths, status, why in (
        (["/etc/hostname"], 409, "outside the terminal's current directory"),
        (["missing.log"], 409, "Saga"),
        ([TS, "old/x.log"], 422, "one directory"),
        ([], 422, "at least one file"),
        (["job.gjf"], 422, ""),
    ):
        refused = at_work.post(url, json={"paths": paths}, headers=claude)
        assert refused.status_code == status and why in str(refused.json()["detail"]), paths
    foreign = at_work.post(url, json={"paths": [TS]}, headers={"origin": "https://example.com"})
    assert foreign.status_code == 403
    # Nothing on the server changed.
    (work / "old" / "x.log").unlink()
    assert {p.name: p.read_bytes() for p in work.iterdir() if p.is_file()} == before

    tool = BY_NAME["import_server_files"]
    assert tool.kind == "write" and tool.name not in READ_ONLY_TOOLS  # it asks in the terminal


def test_claudes_import_brings_an_orca_ircs_trajectories(at_work, saga):
    work = saga.root / WORK.lstrip("/") / "irc"
    work.mkdir()
    for name in IRC_NAMES:
        (work / name).write_bytes((ORCA_IRC / name).read_bytes())
    text = (ORCA_IRC / "output.out").read_text(encoding="utf-8")
    start = orca.parse(text).steps[0].geometries[0]
    xyz = f"{len(start)}\n\n" + "\n".join(f"{a.element} {a.x} {a.y} {a.z}" for a in start)
    body = {"label": "TS", "xyz": xyz, "role": "transition_state", "charge": 1, "multiplicity": 1}
    ts = at_work.post("/api/nodes", json=body).json()["id"]
    one = {"paths": ["irc/output.out"], "node_id": ts}
    plan = at_work.post("/api/server-files/saga/import", json=one).json()
    assert [t["node_id"] for t in plan["irc_targets"]] == [ts]
    options = {"target_node_id": ts, "irc_part": "path"}
    response = at_work.post(f"/api/imports/{plan['token']}/commit", json=options)
    assert response.status_code == 200, response.text
    found = at_work.get(f"/api/nodes/{ts}/irc").json()
    assert {s["direction"]: s["points"] for s in found["sides"]} == {"forward": 49, "reverse": 73}


# ---------- T-SSH-15..19 Claude writes new files once the user allows it (D126) ----------


def _allow(local, allow=True, headers=ORIGIN):
    return local.put(
        "/api/remote/servers/saga/claude-writes", json={"allow": allow}, headers=headers
    )


def _write(local, path, text="#P B3LYP/def2SVP Opt\n", **more):
    return local.post("/api/server-files/saga/write", json={"path": path, "text": text, **more})


def test_writing_is_off_until_the_apps_page_turns_it_on_and_at_every_login(at_work, saga):
    work = saga.root / WORK.lstrip("/")
    response = _write(at_work, "new.gjf")
    assert response.status_code == 409
    assert "Let Claude add new files on this server" in response.json()["detail"]
    # Claude's requests carry no Origin: it cannot give itself the go-ahead.
    assert _allow(at_work, headers={}).status_code == 403
    assert _allow(at_work, headers={"origin": "https://evil.example"}).status_code == 403
    assert _write(at_work, "new.gjf").status_code == 409
    assert not (work / "new.gjf").exists()

    assert _allow(at_work).status_code == 200
    assert _status(at_work)["claude_writes"] is True
    assert at_work.get("/api/server-files").json()["servers"][0]["writes"] is True
    assert _write(at_work, "new.gjf").status_code == 200
    assert _allow(at_work, False).status_code == 200  # Stop
    assert _write(at_work, "other.gjf").status_code == 409

    _allow(at_work)
    at_work.post("/api/remote/servers/saga/logout", headers=ORIGIN)
    assert _log_in(at_work, saga)["kind"] == "connected"
    status = _status(at_work)
    assert (status["claude_writes"], status["claude_written"]) == (False, [])


def test_a_new_file_and_its_folders_are_written_and_listed(at_work, saga):
    work = saga.root / WORK.lstrip("/")
    _allow(at_work)
    with _terminal(at_work) as ws:
        _read_until(ws, lambda text, m: "$ " in text)
        response = _write(at_work, "TS1_opt.gjf", "%chk=TS1_opt.chk\r\n#P Opt\r\n")
        assert response.status_code == 200, response.text
        _, messages = _read_until(ws, lambda text, m: any(x["type"] == "written" for x in m))
    answer = response.json()
    assert answer["path"] == f"saga:{WORK}/TS1_opt.gjf" and answer["size"] == 24
    assert (answer["folders"], answer["diff"], answer["based_on"]) == ([], None, None)
    written = work / "TS1_opt.gjf"
    assert written.read_bytes() == b"%chk=TS1_opt.chk\n#P Opt\n"  # LF, as on Saga
    if sys.platform != "win32":
        assert written.stat().st_mode & 0o111 == 0  # never executable
    assert next(m for m in messages if m["type"] == "written")["path"] == f"{WORK}/TS1_opt.gjf"

    deep = _write(at_work, f"{WORK}/conformers/c01/c01.xyz", WATER)
    assert deep.status_code == 200, deep.text
    assert deep.json()["folders"] == [f"{WORK}/conformers", f"{WORK}/conformers/c01"]
    assert (work / "conformers" / "c01" / "c01.xyz").read_text(encoding="utf-8") == WATER
    assert _write(at_work, "conformers/c02.xyz", WATER).json()["folders"] == []
    assert f"{WORK}/conformers/c01/c01.xyz" in saga.record.sftp_paths
    assert saga.record.saga_file_requests == []

    listed = _status(at_work)["claude_written"]
    assert [w["path"] for w in listed] == [
        f"{WORK}/TS1_opt.gjf",
        f"{WORK}/conformers/c01/c01.xyz",
        f"{WORK}/conformers/c02.xyz",
    ]
    assert all(w["time"] > 0 and w["size"] > 0 for w in listed)


def test_a_file_there_is_never_replaced_and_an_edit_is_a_copy(at_work, saga):
    work = saga.root / WORK.lstrip("/")
    before = (work / "job.gjf").read_bytes()
    _allow(at_work)
    response = _write(at_work, "job.gjf", "overwritten?\n")
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "never replaces a file" in detail and "job_v2.gjf" in detail
    for directory in ("old", f"{WORK}/old"):
        assert _write(at_work, directory).status_code == 409
    assert (work / "job.gjf").read_bytes() == before

    edited = before.decode().replace("Opt", "Opt Freq")
    copy = _write(at_work, "job_v2.gjf", edited, based_on="job.gjf")
    assert copy.status_code == 200, copy.text
    answer = copy.json()
    assert answer["based_on"] == f"saga:{WORK}/job.gjf"
    assert "-#P B3LYP/6-31G(d) Opt\n+#P B3LYP/6-31G(d) Opt Freq" in answer["diff"]
    assert answer["diff"].startswith("--- job.gjf\n+++ job_v2.gjf")
    assert f"{WORK}/job.gjf is unchanged" in answer["note"]
    assert (work / "job.gjf").read_bytes() == before
    # The next copy of either name is _v3.
    for name in ("job.gjf", "job_v2.gjf"):
        assert "job_v3.gjf" in _write(at_work, name, "x\n").json()["detail"]
    assert sorted(p.name for p in work.iterdir()) == sorted(
        [TS, TS_SP, "job.gjf", "job_v2.gjf", "old"]
    )


def test_what_claude_cannot_write(at_work, saga, monkeypatch):
    work = saga.root / WORK.lstrip("/")
    home = saga.root / "cluster" / "home" / USER
    home.mkdir(parents=True, exist_ok=True)
    _allow(at_work)
    for path, why in (
        (".bashrc", "starting with a dot"),
        (".ssh/authorized_keys", "starting with a dot"),
        ("jobs/.hidden.sh", "starting with a dot"),
        ("../escape.gjf", "current directory"),
        ("old/../../escape.gjf", "current directory"),
        ("/cluster/work/escape.gjf", "outside the terminal's current directory"),
        (f"/cluster/home/{USER}/x.gjf", "outside the terminal's current directory"),
        ("", "Name the file"),
        ("new.gjf\n", "no control characters"),
        ("jobs\n/new.gjf", "no control characters"),
        (f"{TS}/x.gjf", "is a file, not a directory"),
    ):
        response = _write(at_work, path)
        assert response.status_code == 409, (path, response.text)
        assert why in response.json()["detail"], (path, response.json())
    too_big = _write(at_work, "big.txt", "x" * (keeper.MAX_WRITE + 1))
    assert too_big.status_code == 409 and "at most 1 MB" in too_big.json()["detail"]
    assert "Only text" in _write(at_work, "nul.txt", "a\x00b").json()["detail"]
    # Half of a character, as JSON can carry it, is refused with its reason.
    for path, text in (("half.txt", "a\ud800b"), ("half\ud800.txt", "a")):
        response = at_work.post(
            "/api/server-files/saga/write",
            content=json.dumps({"path": path, "text": text}),
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 409 and "half of a character" in response.json()["detail"]
    missing = _write(at_work, "copy.gjf", "x\n", based_on="missing.gjf")
    assert missing.status_code == 409 and not (work / "copy.gjf").exists()
    if sys.platform != "win32":  # symlinks need extra rights on Windows
        (work / "away").symlink_to(home, target_is_directory=True)
        (work / "dangling.gjf").symlink_to(home / "nothing.gjf")
        assert "leads outside" in _write(at_work, "away/x.gjf").json()["detail"]
        assert "never replaces" in _write(at_work, "dangling.gjf").json()["detail"]
        assert not (home / "x.gjf").exists() and not (home / "nothing.gjf").exists()
    assert not list(home.iterdir())
    assert sorted(p.name for p in work.iterdir() if not p.is_symlink()) == sorted(
        [TS, TS_SP, "job.gjf", "old"]
    )

    with monkeypatch.context() as patched:  # a keeper from before D126
        patched.setattr("chembook3d.api.server_files.WRITER_PROTOCOL", keeper.PROTOCOL + 1)
        response = _write(at_work, "new.gjf")
    assert response.status_code == 409 and "cannot let Claude write" in response.json()["detail"]
    at_work.post("/api/remote/servers/saga/logout", headers=ORIGIN)
    assert "Claude cannot log in" in _write(at_work, "new.gjf").json()["detail"]


def test_claudes_write_tool_needs_only_the_apps_go_ahead_and_nothing_deletes(at_work, saga):
    spec = BY_NAME["write_server_file"]
    assert (spec.kind, spec.method, spec.allowed_in_app) == ("write", "POST", True)
    assert "write_server_file" in PANEL_ALLOWED and "write_server_file" not in READ_ONLY_TOOLS
    # Nothing Claude has deletes, renames or runs anything on a server: the one other tool
    # that is not a GET copies files down to stage their import (D225) and writes nothing there.
    assert {t.name for t in TOOLS if "/server-files" in t.path and t.method != "GET"} == {
        "write_server_file",
        "import_server_files",
    }

    async def run():
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=at_work.app), base_url=APP)
        async with http:
            bridge = Bridge(APP, http=http)
            off = await bridge.call(
                "write_server_file", {"server_id": "saga", "path": "a.gjf", "text": "x\n"}
            )
            assert off.is_error
            assert "Let Claude add new files on this server" in off.content[0].text
            assert _allow(at_work).status_code == 200
            done = await bridge.call(
                "write_server_file", {"server_id": "saga", "path": "a.gjf", "text": "x\n"}
            )
            assert not done.is_error and f"saga:{WORK}/a.gjf" in done.content[0].text

    anyio.run(run)
    assert (saga.root / WORK.lstrip("/") / "a.gjf").read_text(encoding="utf-8") == "x\n"


# ---------- T-SSH-22 the scan editor on the server (D138) ----------

SCAN = "dvb_scan_relaxed.log"


def test_scans_reports_go_to_the_app_apart_from_inspect():
    shell = keeper.Shell(process=None, tracked=True)  # type: ignore[arg-type]
    viewer: asyncio.Queue = asyncio.Queue()
    shell.viewers.add(viewer)
    shell.feed(
        b"\x1b]1337;Scans=/w/a.log\x07\x1b]1337;Inspect=/w/x.out\x07\x1b]1337;Sca"
        b"ns=/w/b.log\x07\x1b]1337;CurrentDir=/w\x07$ "
    )
    messages = [viewer.get_nowait() for _ in range(viewer.qsize())]
    assert [m for m in messages if m["type"] != "output"] == [
        {"type": "scans", "paths": ["/w/a.log", "/w/b.log"]},
        {"type": "inspect", "paths": ["/w/x.out"]},
        {"type": "cwd", "path": "/w"},
    ]
    assert "scans() {" in keeper.RC and keeper.PROTOCOL >= 7


def _editor_on(at_work, path: str) -> dict:
    body = {"targets": [{"server": "saga", "path": path}]}
    response = at_work.post("/api/scan-editor", json=body, headers=ORIGIN)
    assert response.status_code == 200, response.text
    return response.json()


def test_a_running_scan_on_the_server_is_refreshed_with_its_path(at_work, saga):
    with _terminal(at_work) as ws:
        _read_until(ws, lambda text, m: "$ " in text)
        ws.send_json({"type": "input", "data": "scans *.log missing.log\r"})
        _, messages = _read_until(ws, lambda text, m: any(x["type"] == "scans" for x in m))
    assert next(m["paths"] for m in messages if m["type"] == "scans") == [
        f"{WORK}/{TS}",
        f"{WORK}/{TS_SP}",
    ]

    remote = saga.root / WORK.lstrip("/") / SCAN
    full = (FIXTURES / SCAN).read_text(encoding="utf-8")
    lines = full.splitlines(keepends=True)
    remote.write_text("".join(lines[: len(lines) // 2]), encoding="utf-8")  # still running
    before = _copies()
    opened = _editor_on(at_work, f"{WORK}/{SCAN}")
    [scan] = opened["scans"]
    assert scan["server_name"] == "Saga" and scan["path"] == f"saga:{WORK}/{SCAN}"
    assert len(scan["points"]) == 6 and not scan["ended"]
    assert len(_copies() - before) == 1

    remote.write_text(full, encoding="utf-8")
    # The path from the scan's start to its last point, and a piece of it reversed in front.
    pieces = [{"scan": scan["key"], "first": 5, "last": 0}]
    url = f"/api/scan-editor/{opened['id']}/refresh"
    again = at_work.post(url, json={"pieces": pieces}, headers=ORIGIN).json()
    [fresh] = again["scans"]
    assert fresh["key"] == scan["key"] and len(fresh["points"]) == 13 and fresh["ended"]
    # The path's end at the scan's last point follows it to the new last point.
    assert again["pieces"] == [{"scan": scan["key"], "first": 12, "last": 0}]
    middle = [{"scan": scan["key"], "first": 1, "last": 3}]
    kept = at_work.post(url, json={"pieces": middle}, headers=ORIGIN).json()
    assert kept["pieces"] == middle  # pieces inside the scan keep their points
    assert len(_copies() - before) == 1  # the new copy in place of the old
    at_work.delete(f"/api/scan-editor/{opened['id']}", headers=ORIGIN)
    assert _copies() == before
    assert remote.read_text(encoding="utf-8") == full  # nothing changed on the server


def test_a_joined_scan_is_saved_to_the_server_never_over_a_file(at_work, saga):
    (saga.root / WORK.lstrip("/") / SCAN).write_bytes((FIXTURES / SCAN).read_bytes())
    opened = _editor_on(at_work, f"{WORK}/{SCAN}")
    [scan] = opened["scans"]
    pieces = {"pieces": [{"scan": scan["key"], "first": 0, "last": 6}]}
    path = at_work.post(f"/api/scan-editor/{opened['id']}/path", json=pieces, headers=ORIGIN)
    text = path.json()["text"]
    url = f"/api/scan-editor/{opened['id']}/save-to-server"
    body = {"server": "saga", "name": "dvb_joined.xyz", "text": text}
    first = at_work.post(url, json=body, headers=ORIGIN).json()
    assert first == {"path": f"{WORK}/dvb_joined.xyz", "renamed": False}
    second = at_work.post(url, json={**body, "text": text + "\n"}, headers=ORIGIN).json()
    assert second == {"path": f"{WORK}/dvb_joined_v2.xyz", "renamed": True}
    work = saga.root / WORK.lstrip("/")
    assert (work / "dvb_joined.xyz").read_text(encoding="utf-8") == text
    assert (work / "dvb_joined_v2.xyz").read_text(encoding="utf-8") == text + "\n"

    response = at_work.post(url, json={**body, "text": "3\nwater\n"}, headers=ORIGIN)
    assert response.status_code == 422
    assert at_work.post(url, json=body).status_code == 403  # the app's own page only


async def _calculations(http, node_id):
    response = await http.get(f"/api/nodes/{node_id}/calculations")
    assert response.is_success, response.text
    return response.json()


def _write_ts_child_result(directory, stem, job_id, *, completed=True):
    """A finished unconstrained TS optimization and frequency job with its wrapper log. It
    starts at the parent's frozen geometry, read from the parent's checkpoint."""
    common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
    end = gaussian_text.moved(preopt_fixture.WATER, 0.02)
    text = gaussian_text.output(
        gaussian_text.step(
            common + " Opt=(RecalcFC=30,MaxCycles=150,TS,NoLinear,NoEigenTest,Tight)",
            [preopt_fixture.WATER, end],
            converged=True,
        ),
        gaussian_text.step(common + " Freq", [end], frequencies=list(gaussian_text.TS_FREQUENCIES)),
    )
    (directory / (stem + ".out")).write_text(text, encoding="ascii")
    ending = f"Job exited normally.\nJob {job_id} completed at noon\n" if completed else ""
    (directory / (stem + ".log")).write_text(
        f"Starting job {job_id} on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
        f"JobName: {stem}\n"
        f"Checking normal termination:\n -> {stem}.out\n normally terminated\n"
        f"Copying './{stem}.out' to submission folder...\n" + ending,
        encoding="ascii",
    )


async def _review_saga_node(http, bridge, job, confirm, expected):
    params = {"server_id": "saga", "attempt": job["attempt"]}
    task = asyncio.create_task(bridge.call("submit_prepared_job", params))
    try:
        with anyio.fail_after(10):
            while not (pending := (await http.get("/api/live")).json()["confirmations"]):
                if task.done():
                    pytest.fail(str((await task).content))
                await asyncio.sleep(0.02)
        [dialog] = pending
        assert dialog["preview"] == job["input"]
        for value in expected:
            assert value in dialog["summary"], dialog["summary"]
        answer = f"/api/confirmations/{dialog['id']}/answer"
        response = await http.post(answer, json={"confirm": confirm}, headers=ORIGIN)
        assert response.is_success, response.text
        return response.json()["status"], await task
    finally:
        task.cancel()


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_node_jobs_ask_for_the_operators_job_settings(at_work, saga, monkeypatch):
    """D278, T-SSH-51: set-resources on Saga reaches the review, the signed submission and the
    wrapper through the keeper and the app; the agent reads the settings but has no way to
    change them; a preparation keeps its values after a change."""

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def result(name, **params):
                answer = await bridge.call(name, {"server_id": "saga", **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch)
            response = await http.post(
                "/api/nodes",
                json={"label": "TS1", "charge": 0, "multiplicity": 1, "role": "minimum"},
                headers=ORIGIN,
            )
            ts1 = response.json()["id"]
            (work / "geometries/guess.xyz").write_text(
                "3\nguess\nO 0 0 0\nH 0 0.757 0.587\nH 0 -0.757 0.587\n"
            )
            seed = {"source": "built by hand", "reason": "a test"}
            args = {"node_id": ts1, "geometry": "guess.xyz", "seed": seed}
            saga_prepare.set_resources("2", "20", "48")
            first = await result("prepare_saga_node_parent", **args)
            assert (first["nodes"], first["cores"], first["hours"]) == (2, 20, 48)
            found = await result("get_saga_budget")
            assert found["budget"] is None
            assert found["resources"]["scan"] == {"nodes": 2, "cores": 20, "hours": 48}
            assert "Node jobs ask for 2 nodes, 20 cores per node and 48 h." in found["text"]
            # A later change applies to new preparations; the first keeps its values.
            saga_prepare.set_resources("parent", "1", "40", "24")
            # D289: without request_id, the node's request with room is continued.
            second = await result("prepare_saga_node_parent", **args)
            assert second["request"] == first["request"] and "D289" in second["request_note"]
            assert (second["nodes"], second["cores"], second["hours"]) == (1, 40, 24)
            found = await result("get_saga_budget")
            assert (
                "parents 1 node, 40 cores per node and 24 h; TS children 2 nodes" in (found["text"])
            )
            stage = saga.root / first["directory"].lstrip("/") / "submission"
            status, reply = await _review_saga_node(
                http, bridge, first, True, ["2 nodes, 20 cores, 48 h"]
            )
            assert status == "done" and not reply.is_error, reply.content
            assert (stage / "scheduler-calls.txt").read_text().splitlines() == [
                "guess.inp -n 2 -c 20 -t 48"
            ]
            receipt = await result("get_prepared_job", attempt=first["attempt"])
            assert (receipt["nodes"], receipt["cores"], receipt["hours"]) == (2, 20, 48)
            # No tool sets them: the agent's tools name no job settings to write.
            assert not [t.name for t in TOOLS if "resources" in t.name]

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_node_parent_is_prepared_reviewed_and_limited(at_work, saga, monkeypatch):
    """D271, T-SSH-42, T-SSH-55: the agent prepares parents for one node; each start needs a
    review."""
    tool = BY_NAME["prepare_saga_node_parent"]
    schema = input_schema(tool)
    assert set(schema["properties"]) == {
        "server_id",
        "node_id",
        "geometry",
        "freeze",
        "request_id",
        "seed",
    }
    assert set(schema["required"]) == {"server_id", "node_id", "geometry", "seed"}

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)
            server = {"server_id": "saga"}

            async def result(name, **params):
                answer = await bridge.call(name, {**server, **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            async def refused(name, **params):
                answer = await bridge.call(name, {**server, **params})
                assert answer.is_error
                return answer.content[0].text

            async def node(**fields):
                response = await http.post("/api/nodes", json=fields, headers=ORIGIN)
                assert response.is_success, response.text
                return response.json()["id"]

            work = _enroll_saga(saga, install_helper=True)
            ts1 = await node(label="TS1", charge=0, multiplicity=1, role="transition_state")
            unset = await node(label="no state")
            ylide = await node(label="ylide", charge=0, multiplicity=1)
            seed = {
                "source": "frame 4 of the scan",
                "reason": "closest to the bond forming",
                "neighbour_ids": [ylide],
                "atom_mapping": [1, 3, 2],
            }
            args = {
                "node_id": ts1,
                "geometry": "guess.xyz",
                "freeze": [[1, 3]],
                "seed": seed,
            }
            assert "enroll the project job descriptions" in await refused(tool.name, **args)
            marker = enable_saga_node(saga, SAGA_WORK, monkeypatch)
            assert "charge and multiplicity" in await refused(
                tool.name, **{**args, "node_id": unset}
            )
            for wrong, message in [
                ({"neighbour_ids": [ts1]}, "not the node itself"),
                ({"neighbour_ids": ["nothing"]}, "Unknown adjacent node"),
                ({"calculation_id": "nothing"}, "Unknown seed calculation"),
                ({"atom_mapping": [1, 1, 2]}, "each atom once"),
            ]:
                assert message in await refused(tool.name, **{**args, "seed": {**seed, **wrong}})
            assert "No such file" in await refused(tool.name, **args)
            (work / "geometries/guess.xyz").write_text(
                "3\nguess\nO 0 0 0\nH 0 0.757 0.587\nH 0 -0.757 0.587\n"
            )
            first = await result(tool.name, **args)
            assert first["state"] == "prepared" and first["submission_enabled"] is True
            assert first["node_id"] == ts1 and first["charge"] == 0
            assert "\nB 1 3 F\n" in first["input"]
            # T-SSH-56, D292: the frozen pair's distance, named as a bond in this water guess
            assert [f["atoms"] for f in first["frozen"]] == [[1, 3]]
            assert first["frozen"][0]["value"] == pytest.approx(0.957, abs=0.01)
            assert "are bonded in this geometry" in first["frozen"][0]["note"]
            assert marker["key"] not in json.dumps(first) and "key_id" not in first
            request_id = first["request"]
            stage_path = first["directory"] + "/submission"
            stage = saga.root / stage_path.lstrip("/")
            expected = [
                "for node TS1 (charge 0, multiplicity 1)",
                "1 node, 40 cores, 24 h",
                "freeze B(1,3) at its starting value (D302)",
                f"Job description min-project.jd SHA-256 {marker['jobs']['minimum']['sha256']}",
                f"Node request {request_id}: at most 2 parents and 2 TS children",
                f"Directory {stage_path}",
                # D279b: the builder that wrote the input and its digest
                f"Input builder submit_all_DFT.sh SHA-256 {marker['generator_sha256']}",
                first["revision"],
                f"{USER}@127.0.0.1",
                "Seed: frame 4 of the scan. Why: closest to the bond forming. Adjacent nodes "
                "ylide. Atom mapping for 3 atoms",
            ]
            status, _ = await _review_saga_node(http, bridge, first, False, expected)
            assert status == "refused" and not stage.exists()
            ids = {"attempt": first["attempt"]}
            assert (await result("get_prepared_job", **ids))["state"] == "prepared"

            saga.drop_submit_reply = True
            status, reply = await _review_saga_node(http, bridge, first, True, expected)
            assert status == "failed" and reply.is_error
            receipt = await result("get_prepared_job", **ids)
            assert receipt["state"] == "submitted" and receipt["job_id"] == "72412"
            assert receipt["follow_up"] == {**server, "job_id": "72412", "path": stage_path}
            status, reply = await _review_saga_node(http, bridge, first, True, expected)
            assert status == "done" and not reply.is_error
            assert (stage / "scheduler-calls.txt").read_text().splitlines() == [
                "guess.inp -n 1 -c 40 -t 24"
            ]

            again = {**args, "request_id": request_id, "freeze": [[1, 2]]}
            other = await node(label="other", charge=0, multiplicity=1, role="minimum")
            assert "another node" in await refused(tool.name, **{**again, "node_id": other})
            # D288: the parent follows the node's role
            no_role = {**args, "node_id": ylide, "seed": {**seed, "neighbour_ids": [ts1]}}
            assert "“ylide” has no role" in await refused(tool.name, **no_role)
            plain = {k: v for k, v in again.items() if k != "freeze"}
            assert "is a transition state" in await refused(tool.name, **plain)
            second = await result(tool.name, **again)
            assert second["request"] == request_id
            third = await result(tool.name, **again)
            status, _ = await _review_saga_node(http, bridge, second, True, ["B(1,2)"])
            assert status == "done"
            status, reply = await _review_saga_node(http, bridge, third, True, ["B(1,2)"])
            assert (
                status == "failed"
                and "already started 2 constrained parents" in reply.content[0].text
            )
            assert "started its 2 constrained parents" in await refused(tool.name, **again)

            changed = await http.patch(
                f"/api/nodes/{ts1}", json={"multiplicity": 3}, headers=ORIGIN
            )
            assert changed.is_success, changed.text
            assert "charge or multiplicity changed" in await refused(tool.name, **again)

    anyio.run(exercise)
    submits = [r for r in saga.record.saga_node_requests if r["operation"] == "submit_node"]
    assert len(submits) == 4  # lost reply, its retry, the second parent, the refused third


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_node_ts_child_from_the_inspected_parent_mode(at_work, saga, monkeypatch):
    """D271b, T-SSH-43: modes from the parent's copied-back files, then the reviewed TS child.
    D271e, T-SSH-44: each finished output imports into the node once, with its provenance."""

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)
            server = {"server_id": "saga"}

            async def result(name, **params):
                answer = await bridge.call(name, {**server, **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            async def refused(name, **params):
                answer = await bridge.call(name, {**server, **params})
                assert answer.is_error
                return answer.content[0].text

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch)
            response = await http.post(
                "/api/nodes",
                json={"label": "TS1", "charge": 0, "multiplicity": 1, "role": "transition_state"},
                headers=ORIGIN,
            )
            ts1 = response.json()["id"]
            (work / "geometries/guess.xyz").write_text(
                "3\nwater guess\nO 0 0 0\nH 0.76 0.59 0\nH -0.76 0.59 0\n"
            )
            parent = await result(
                "prepare_saga_node_parent",
                node_id=ts1,
                geometry="guess.xyz",
                freeze=[[1, 2]],
                seed={"source": "built with build_ts_guess", "reason": "no frame fits"},
            )
            ids = {"parent_attempt": parent["attempt"]}
            assert "submitted Saga parent" in await refused("inspect_preoptimization_modes", **ids)
            importing = "import_saga_node_result"
            assert "submitted Saga attempt" in await refused(importing, attempt=parent["attempt"])
            status, _ = await _review_saga_node(http, bridge, parent, True, ["B(1,2)"])
            assert status == "done"
            stage = saga.root / parent["directory"].lstrip("/") / "submission"
            assert "Could not copy" in await refused("inspect_preoptimization_modes", **ids)
            write_completed_preopt(stage, "guess", "72412", [1, 2])

            modes = await result("inspect_preoptimization_modes", **ids)
            # D271e, T-SSH-44: the finished parent imports into its node, once.
            plan = await result(importing, attempt=parent["attempt"], preview=True)
            assert "token" not in plan and plan["steps"]
            assert await _calculations(http, ts1) == []
            imported = await result(importing, attempt=parent["attempt"])
            assert imported["node_id"] == ts1 and imported["job_id"] == "72412"
            calculations = await _calculations(http, ts1)
            assert {c["id"] for c in calculations} == set(imported["calculation_ids"])
            for value in [
                f"Parent attempt {parent['attempt']} (Slurm job 72412)",
                "frozen B(1,2)",
                f"Node request {parent['request']}",
                "Seed: built with build_ts_guess. Why: no frame fits",
                "A constrained parent is a TS guess: not checked as a TS or minimum.",
            ]:
                assert all(value in c["notes"] for c in calculations)
            assert imported["verification"] is None  # D272d: a guess has no verdict
            assert "imported already" in await refused(importing, attempt=parent["attempt"])
            assert modes["parent_job_id"] == "72412" and modes["freeze"] == [[1, 2]]
            [mode] = modes["modes"]
            assert mode["eligible"] and mode["frequency_cm1"] == -425.0
            body = {**ids, "mode_index": 1, "output_sha256": modes["output_sha256"]}
            tool = "prepare_ts_from_preoptimization"
            assert "changed" in await refused(
                tool, **{**body, "output_sha256": "0" * 64}, cores=40, hours=24
            )
            child = await result(tool, **body, cores=40, hours=24)
            assert child["kind"] == "child" and child["parent_job_id"] == "72412"
            assert (
                child["checkpoint_sha256"]
                == hashlib.sha256((stage / "guess.fchk.gz").read_bytes()).hexdigest()
            )
            expected = [
                "unconstrained TS optimization and frequency guess-ts.inp for node TS1",
                f"Parent attempt {parent['attempt']} (Slurm job 72412)",
                "Mode 1 (-425 cm⁻¹), frozen B(1,2); atoms 1 and 2, bond projection",
                "meets the D269 floor; eligible on B(1,2)",
                f"Checkpoint guess-ts.fchk.gz SHA-256 {child['checkpoint_sha256']}",
                f"Parent output SHA-256 {modes['output_sha256']}",
                "Job description ts-project.jd",
                "at most 2 TS children",
            ]
            status, reply = await _review_saga_node(http, bridge, child, True, expected)
            assert status == "done", reply.content
            receipt = await result("get_prepared_job", attempt=child["attempt"])
            assert receipt["state"] == "submitted" and receipt["job_id"] == "72413"
            staged = saga.root / receipt["follow_up"]["path"].lstrip("/")
            assert sorted(p.name for p in staged.iterdir()) == [
                "guess-ts.fchk.gz",
                "guess-ts.inp",
                "scheduler-calls.txt",
            ]
            assert (staged / "guess-ts.fchk.gz").read_bytes() == (
                stage / "guess.fchk.gz"
            ).read_bytes()

            # D271e, T-SSH-44: the child imports once its wrapper log shows it completed.
            assert "Could not copy" in await refused(importing, attempt=child["attempt"])
            _write_ts_child_result(staged, "guess-ts", "72413", completed=False)
            assert "wrapper log must confirm" in await refused(importing, attempt=child["attempt"])
            _write_ts_child_result(staged, "guess-ts", "72413")
            imported = await result(importing, attempt=child["attempt"])
            assert imported["job_id"] == "72413"
            assert imported["node_id"] == ts1 and imported["derived_node_id"] is None
            notes = imported["provenance"]
            for value in [
                f"TS child attempt {child['attempt']} (Slurm job 72413)",
                f"parent attempt {parent['attempt']} (Slurm job 72412)",
                "mode 1 (-425 cm⁻¹) with frozen B(1,2), eligible on B(1,2) (D302)",
                "Parent seed: built with build_ts_guess",
                "Job description ts-project.jd",
            ]:
                assert value in notes
            verdict = imported["verification"]  # D272d: checked as it imports
            assert verdict["kind"] == "TS" and "frequency_geometry" not in verdict
            for calculation_id in imported["calculation_ids"]:
                response = await http.get(f"/api/calculations/{calculation_id}")
                assert notes in response.json()["notes"]
                assert (
                    f"Saga check (D272, {verdict['checked']}): {verdict['reason']}."
                    in (response.json()["notes"])
                )
            assert "imported already" in await refused(importing, attempt=child["attempt"])

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_node_parent_freezes_several_coordinates(at_work, saga, monkeypatch):
    """D302, T-SSH-57: a parent freezing two bonds; every mode lists both and is eligible on
    either; the TS child keeps them and its verdict reports both."""

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)
            server = {"server_id": "saga"}

            async def result(name, **params):
                answer = await bridge.call(name, {**server, **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            async def refused(name, **params):
                answer = await bridge.call(name, {**server, **params})
                assert answer.is_error
                return answer.content[0].text

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch)
            response = await http.post(
                "/api/nodes",
                json={"label": "TS1", "charge": 0, "multiplicity": 1, "role": "transition_state"},
                headers=ORIGIN,
            )
            ts1 = response.json()["id"]
            (work / "geometries/guess.xyz").write_text(
                "3\nwater guess\nO 0 0 0\nH 0.76 0.59 0\nH -0.76 0.59 0\n"
            )
            args = {
                "node_id": ts1,
                "geometry": "guess.xyz",
                "seed": {"source": "built with build_ts_guess", "reason": "a [2+2]"},
            }
            for freeze, message in [
                ([[1, 2], [2, 1]], "Name each frozen coordinate once"),
                ([[1, 2], [1, 3], [2, 1, 3], [1, 3, 2], [3, 2]], "at most 4"),
                ([[1, 1]], "distinct atom numbers"),
                ([[1, 2, 3, 1, 2]], "at most 4"),
                ([[True, 2]], "valid integer"),
                ([], "at least 1"),
            ]:
                assert message in await refused(
                    "prepare_saga_node_parent", **args, freeze=freeze
                ), freeze
            parent = await result("prepare_saga_node_parent", **args, freeze=[[1, 2], [1, 3]])
            assert parent["freeze"] == [[1, 2], [1, 3]]
            assert "\n\nB 1 2 F\nB 1 3 F\n\n" in parent["input"]
            # D302f: each frozen coordinate's value in the input's first step
            assert [(f["atoms"], f["type"], f["unit"]) for f in parent["frozen"]] == [
                ([1, 2], "bond", "Å"),
                ([1, 3], "bond", "Å"),
            ]
            assert parent["frozen"][0]["value"] == pytest.approx(0.962, abs=0.001)
            expected = ["freeze B(1,2), B(1,3) at their starting values (D302)"]
            status, _ = await _review_saga_node(http, bridge, parent, True, expected)
            assert status == "done"
            listed = await result("list_saga_node_attempts", node_id=ts1)
            assert [a["freeze"] for a in listed["attempts"]] == [[[1, 2], [1, 3]]]
            stage = saga.root / parent["directory"].lstrip("/") / "submission"
            columns = [
                (-425.0, preopt_fixture.along([1, 2])),
                (-300.0, preopt_fixture.along([1, 3])),
                (3600.0, None),
            ]
            lines = ["B 1 2 F", "B 1 3 F"]
            preopt_fixture.write_node_preopt(stage, "guess", "72412", lines, columns)

            ids = {"parent_attempt": parent["attempt"]}
            modes = await result("inspect_preoptimization_modes", **ids)
            assert modes["freeze"] == [[1, 2], [1, 3]]
            assert [m["met_by"] for m in modes["modes"]] == [[[1, 2]], [[1, 3]]]
            for mode in modes["modes"]:
                assert mode["eligible"] and [b["atoms"] for b in mode["bonds"]] == [[1, 2], [1, 3]]
            body = {**ids, "mode_index": 2, "output_sha256": modes["output_sha256"]}
            child = await result("prepare_ts_from_preoptimization", **body, cores=40, hours=24)
            assert child["freeze"] == [[1, 2], [1, 3]]
            assert child["mode_evidence"]["met_by"] == [[1, 3]]
            expected = [
                "Mode 2 (-300 cm⁻¹), frozen B(1,2), B(1,3); atoms 1 and 2, bond projection",
                "below the D269 floor; atoms 1 and 3, bond projection",
                "meets the D269 floor; eligible on B(1,3)",
            ]
            status, reply = await _review_saga_node(http, bridge, child, True, expected)
            assert status == "done", reply.content
            receipt = await result("get_prepared_job", attempt=child["attempt"])
            assert receipt["freeze"] == [[1, 2], [1, 3]]
            staged = saga.root / receipt["follow_up"]["path"].lstrip("/")
            text = preopt_fixture.ts_child_text([1, 3], rows=preopt_fixture.along([1, 3]))
            preopt_fixture.write_finished(staged, "guess-ts", "72413", text)
            # D320d: the folder lost the child's file; Take over rebuilds it from Saga's receipt,
            # which does not say whether further bonds were named, so its import is no verified
            # TS until they are
            folder = at_work.app.state.investigation.folder
            saga_records.path(folder, child["attempt"]).unlink()
            taken = await http.post(
                "/api/hpc-jobs/saga/lease/take", json={"force": True}, headers=ORIGIN
            )
            assert taken.json()["recovered"] == [child["attempt"]], taken.text
            imported = await result("import_saga_node_result", attempt=child["attempt"])
            assert not imported["verification"]["verified"]
            assert "its frequency and evidence not known (recovered" in imported["provenance"]
            assert "Parent seed not known (recovered from Saga)" in imported["provenance"]
            verify = "verify_saga_node_result"
            verdict = await result(verify, attempt=child["attempt"])
            assert not verdict["verified"] and verdict["bonds_unknown"]
            verdict = await result(verify, attempt=child["attempt"], bonds=[])
            assert verdict["verified"], verdict["reason"]
            assert [b["atoms"] for b in verdict["bonds"]] == [[1, 2], [1, 3]]
            assert verdict["met_by"] == [[1, 3]] and "frozen, below it" in verdict["reason"]

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_node_parent_prepared_before_d302_keeps_its_one_pair(at_work, saga, monkeypatch):
    """A215: an attempt whose app record and Saga receipt store freeze_distance is reviewed,
    inspected and starts its TS child as the one frozen bond it names."""

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)
            server = {"server_id": "saga"}

            async def result(name, **params):
                answer = await bridge.call(name, {**server, **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch)
            response = await http.post(
                "/api/nodes",
                json={"label": "TS1", "charge": 0, "multiplicity": 1, "role": "transition_state"},
                headers=ORIGIN,
            )
            ts1 = response.json()["id"]
            (work / "geometries/guess.xyz").write_text(
                "3\nwater guess\nO 0 0 0\nH 0.76 0.59 0\nH -0.76 0.59 0\n"
            )
            parent = await result(
                "prepare_saga_node_parent",
                node_id=ts1,
                geometry="guess.xyz",
                freeze=[[1, 2]],
                seed={"source": "built with build_ts_guess", "reason": "no frame fits"},
            )
            attempt = parent["attempt"]
            # D320a: the app's record is in the investigation's saga/ folder
            folder = at_work.app.state.investigation.folder
            kept = saga_records.load(folder, attempt)
            kept["prepared"]["freeze_distance"] = kept["prepared"].pop("freeze")[0]
            saga_records.put(folder, attempt, kept)
            path = saga.saga_control / f"node-{attempt}.done"
            record = json.loads(path.read_text("utf-8"))
            record["freeze_distance"] = record.pop("freeze")[0]
            path.write_text(json.dumps(record), "utf-8")
            expected = ["freeze B(1,2) at its starting value (D302)"]
            status, _ = await _review_saga_node(http, bridge, parent, True, expected)
            assert status == "done"
            assert (await result("get_prepared_job", attempt=attempt))["freeze"] == [[1, 2]]
            listed = await result("list_saga_node_attempts", node_id=ts1)
            assert [a["freeze"] for a in listed["attempts"]] == [[[1, 2]]]
            stage = saga.root / parent["directory"].lstrip("/") / "submission"
            write_completed_preopt(stage, "guess", "72412", [1, 2])
            modes = await result("inspect_preoptimization_modes", parent_attempt=attempt)
            assert modes["freeze"] == [[1, 2]] and modes["modes"][0]["met_by"] == [[1, 2]]
            body = {"parent_attempt": attempt, "mode_index": 1}
            child = await result(
                "prepare_ts_from_preoptimization",
                **body,
                output_sha256=modes["output_sha256"],
            )
            assert child["freeze"] == [[1, 2]]

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_watcher_follows_the_agents_node_jobs(at_work, saga, monkeypatch, tmp_path):
    """D272g, T-SSH-45: each submitted node attempt is followed; while Claude works on its own
    and the login is live, the app reads its status and wrapper log, imports what completed
    into the node and tells Claude once; an ended job that did not complete is only reported.
    With no login the watcher pauses; it never counts as use of the login (A69)."""
    from chembook3d import saga_watch

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def result(name, **params):
                answer = await bridge.call(name, {"server_id": "saga", **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch)
            response = await http.post(
                "/api/nodes",
                json={"label": "TS1", "charge": 0, "multiplicity": 1, "role": "minimum"},
                headers=ORIGIN,
            )
            ts1 = response.json()["id"]
            (work / "geometries/guess.xyz").write_text(
                "3\nwater guess\nO 0 0 0\nH 0.76 0.59 0\nH -0.76 0.59 0\n"
            )
            seed = {"source": "built with build_ts_guess", "reason": "no frame fits"}
            first = await result(
                "prepare_saga_node_parent",
                node_id=ts1,
                geometry="guess.xyz",
                freeze=[[1, 2]],
                seed=seed,
            )
            folder = str(at_work.app.state.investigation.folder)
            assert saga_watch.entries(folder) == []  # prepared, not submitted
            status, _ = await _review_saga_node(http, bridge, first, True, ["B(1,2)"])
            assert status == "done"
            [entry] = saga_watch.entries(folder)
            assert entry["attempt"] == first["attempt"] and entry["job_id"] == "72412"
            assert entry["state"] == "submitted" and entry["node_label"] == "TS1"
            await result("get_prepared_job", attempt=first["attempt"])  # a status read again
            assert saga_watch.entries(folder) == [entry]

            app = at_work.app
            assert await saga_watch.check(app, force=True) == []  # Work on its own is off
            on = {"on": True, "job_limit": 3600, "cloud": False}
            assert (await http.put("/api/claude/autonomy", json=on, headers=ORIGIN)).is_success
            assert await saga_watch.check(app) == []  # not due yet: every 30 minutes
            [looked] = await saga_watch.check(app, force=True)
            assert looked["state"] == "queued" and looked["error"] is None
            out = (await http.get("/api/claude/autonomy")).json()["saga"]
            assert out["following"] == 1 and out["paused"] == [] and out["next_check"]

            stage = saga.root / first["directory"].lstrip("/") / "submission"
            (stage / "guess.log").write_text(
                "Starting job 72412 on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
                "JobName: guess\n",
                encoding="ascii",
            )
            [looked] = await saga_watch.check(app, force=True)
            assert looked["state"] == "running" and looked["started"]
            assert saga_watch.jobs(folder)[0]["status"] == "running"

            write_completed_preopt(stage, "guess", "72412", [1, 2])
            [looked] = await saga_watch.check(app, force=True)
            assert looked["state"] == "ended" and looked["ending"] == "completed"
            ids = looked["imported"]["calculation_ids"]
            calculations = await _calculations(http, ts1)
            assert {c["id"] for c in calculations} == set(ids)
            assert all(f"Parent attempt {first['attempt']}" in c["notes"] for c in calculations)
            hook = {"X-Chembook-Client": "claude-stop"}
            check = "/api/claude/stop-check"
            answer = (await http.post(check, json={"session_id": "s"}, headers=hook)).json()
            assert answer["decision"] == "block", answer
            assert "Saga parent of node TS1 (Slurm 72412) ended: imported" in answer["reason"]
            assert saga_watch.unreported(folder) == []  # told once

            # A job that was cancelled is reported, with its evidence, and never resubmitted.
            second = await result(
                "prepare_saga_node_parent",
                node_id=ts1,
                geometry="guess.xyz",
                request_id=first["request"],
                seed=seed,
            )
            status, _ = await _review_saga_node(http, bridge, second, True, ["Unconstrained"])
            assert status == "done"
            job_id = saga_watch.entries(folder)[-1]["job_id"]
            stage = saga.root / second["directory"].lstrip("/") / "submission"
            (stage / "guess.log").write_text(
                f"Starting job {job_id} on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
                f"JobName: guess\nslurmstepd: *** JOB {job_id} ON c1-1 CANCELLED AT noon ***\n",
                encoding="ascii",
            )
            at_work.post("/api/remote/servers/saga/logout", headers=ORIGIN)
            assert await saga_watch.check(app, force=True) == []
            assert saga_watch.summary(folder)["paused"] == ["Saga"]
            assert _log_in(at_work, saga)["kind"] == "connected"
            with _terminal(at_work) as ws:
                _read_until(ws, lambda text, m: "$ " in text)
            [looked] = await saga_watch.check(app, force=True)
            assert looked["ending"] == "cancelled" and looked["imported"] is None
            text = saga_watch.ended_text(looked)
            assert "was cancelled" in text and "CANCELLED AT" in text and "never resubmit" in text
            assert saga_watch.summary(folder)["following"] == 0
            calls = (stage / "scheduler-calls.txt").read_text().splitlines()
            assert len(calls) == 1  # status reads only: nothing submitted again

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_relaxed_scan_is_prepared_reviewed_and_imported(at_work, saga, monkeypatch):
    """D277, T-SSH-49: the agent gives the scanned and held coordinates; the helper writes the
    lines, the review shows them, and the finished scan is imported into the node with no
    verdict."""
    from chembook3d import saga_watch

    tool = BY_NAME["prepare_saga_node_scan"]
    schema = input_schema(tool)
    assert set(schema["properties"]) == {
        "server_id",
        "node_id",
        "geometry",
        "scan",
        "hold",
        "request_id",
        "seed",
    }
    assert set(schema["required"]) == {"server_id", "node_id", "geometry", "scan", "seed"}

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def call(name, **params):
                return await bridge.call(name, {"server_id": "saga", **params})

            async def result(name, **params):
                answer = await call(name, **params)
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            work = _enroll_saga(saga, install_helper=True)
            marker = enable_saga_node(saga, SAGA_WORK, monkeypatch)
            response = await http.post(
                "/api/nodes", json={"label": "TS1", "charge": 0, "multiplicity": 1}, headers=ORIGIN
            )
            ts1 = response.json()["id"]
            (work / "geometries/guess.xyz").write_text(
                "3\nwater guess\nO 0 0 0\nH 0 0.757 0.587\nH 0 -0.757 0.587\n"
            )
            seed = {"source": "the parent's last point", "reason": "no mode passed D269"}
            args = {
                "node_id": ts1,
                "geometry": "guess.xyz",
                "scan": {"atoms": [1, 2], "steps": 4, "step": 0.05},
                "hold": [[2, 1, 3]],
                "seed": seed,
            }
            for wrong, message in [
                ({"scan": {"atoms": [1, 2], "steps": 11, "step": 0.05}}, "less than or equal"),
                ({"scan": {"atoms": [1, 1], "steps": 4, "step": 0.05}}, "distinct atoms"),
                ({"hold": [[1, 2], [1, 3], [2, 3]]}, "at most 2"),
                ({"scan": {"atoms": [1, 2], "steps": 4, "step": 0.5}}, "0.01 to 0.1 Å"),
                ({"hold": [[2, 1]]}, "Name each coordinate once"),
            ]:
                answer = await call(tool.name, **{**args, **wrong})
                assert answer.is_error and message in answer.content[0].text, answer.content
            scan = await result(tool.name, **args)
            assert scan["kind"] == "scan" and scan["node_id"] == ts1
            assert scan["constraints"] == ["B 1 2 S 4 0.050", "A 2 1 3 F"]
            assert scan["coordinate"] == {"type": "bond", "start": 0.9579, "end": 1.1579}
            assert "Freq" not in scan["input"] and "ModRedundant" in scan["input"]
            expected = [
                "Submit the relaxed scan guess.inp for node TS1 (charge 0, multiplicity 1)",
                "scan the bond of atoms 1 and 2 from 0.958 to 1.158 Å in 4 steps of +0.05 Å",
                "holding the angle of atoms 2, 1 and 3 at its starting value",
                "ModRedundant lines in step 4: B 1 2 S 4 0.050; A 2 1 3 F.",
                f"Job description min-project.jd SHA-256 {marker['jobs']['minimum']['sha256']}, "
                "without its frequency (D277a)",
                f"Node request {scan['request']}: at most 2 relaxed scans are started (D277c)",
                "Seed: the parent's last point. Why: no mode passed D269",
            ]
            status, _ = await _review_saga_node(http, bridge, scan, True, expected)
            assert status == "done"
            # A scan is no parent: no modes, no TS child from its frequencies (D277b is PR 2).
            answer = await call("inspect_preoptimization_modes", parent_attempt=scan["attempt"])
            assert answer.is_error and "constrained pre-optimization" in answer.content[0].text

            folder = str(at_work.app.state.investigation.folder)
            [entry] = saga_watch.entries(folder)
            assert entry["kind"] == "scan" and entry["job_id"] == "72412"
            stage = saga.root / scan["directory"].lstrip("/") / "submission"
            energies = [-76.40, -76.39, -76.38, -76.385, -76.39]
            (stage / "guess.out").write_text(
                gaussian_text.relaxed_scan([1, 2], 0.05, energies), encoding="ascii"
            )
            (stage / "guess.log").write_text(
                "Starting job 72412 on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
                "JobName: guess\nChecking normal termination:\n -> guess.out\n normally "
                "terminated\nCopying './guess.out' to submission folder...\n"
                "Job exited normally.\nJob 72412 completed at noon\n",
                encoding="ascii",
            )
            # The node holds its parent's held pre-optimization already, at the scan's start.
            start_rows = [list(atom) for atom in gaussian_text.WATER]
            parent = gaussian_text.output(
                gaussian_text.step(
                    "#p B3LYP/6-31G(d) Opt=ModRedundant", [start_rows], converged=True
                )  # fmt: skip
            )
            plan = await http.post(
                f"/api/imports?filename=parent.out&node_id={ts1}",
                content=parent.encode(),
                headers=ORIGIN,
            )
            committed = await http.post(
                f"/api/imports/{plan.json()['token']}/commit",
                json={"target_node_id": ts1},
                headers=ORIGIN,
            )
            [parent_id] = committed.json()["calculation_ids"]
            before = (await http.get(f"/api/nodes/{ts1}/xyz")).text
            on = {"on": True, "job_limit": 3600, "cloud": False}
            assert (await http.put("/api/claude/autonomy", json=on, headers=ORIGIN)).is_success
            [looked] = await saga_watch.check(at_work.app, force=True)
            assert looked["ending"] == "completed", looked
            assert looked["verification"] is None
            text = saga_watch.ended_text(looked)
            assert "Saga relaxed scan of node TS1 (Slurm 72412) ended: imported" in text
            assert "TS guess, no verdict (D277)" in text
            calculations = await _calculations(http, ts1)
            assert {c["id"] for c in calculations} == {
                parent_id,
                *looked["imported"]["calculation_ids"],
            }
            # A203: the scan itself is kept on the node, beside its geometry
            assert any(c["constraints"] and c["type"] == "optimization" for c in calculations), [
                (c["type"], c["constraints"]) for c in calculations
            ]
            assert (await http.get(f"/api/nodes/{ts1}/xyz")).text == before
            notes = " ".join(c["notes"] for c in calculations)
            assert f"Saga relaxed scan (D277). Attempt {scan['attempt']} (Slurm job 72412)" in notes
            assert "A relaxed scan is a TS guess: not checked as a TS or minimum." in notes

            # D277b, T-SSH-49: the TS child from the scan's top, read by the helper
            top = BY_NAME["prepare_saga_scan_top"]
            assert set(input_schema(top)["properties"]) == {
                "server_id",
                "scan_attempt",
                "drops",
                "bonds",
                "while_running",  # D303d: through the person's approval
                "reason",
                "choice",  # D303d: a suggestion; the person picks
                "snapshot",  # D303e: a scan stopped to salvage
            }
            answer = await call(
                top.name,
                scan_attempt=scan["attempt"],
                drops=[{"point": 2, "reason": "the curve bends"}],
            )
            assert answer.is_error and "energy does not fall" in answer.content[0].text
            child = await result(top.name, scan_attempt=scan["attempt"])
            assert child["top"] == {"point": 3, "energy": -76.38}
            assert child["kind"] == "child" and child["freeze"] == [[1, 2]]
            expected = [
                "Submit the TS optimization and frequency guess-top.inp from the top of a "
                "relaxed scan, for node TS1",
                f"Scan attempt {scan['attempt']} (Slurm job 72412) along the bond of atoms 1 "
                "and 2; top at point 3, SCF energy -76.380000 Eh",
                "Scan curve, kcal/mol from point 1: 1: +0.0, 2: +6.3, 3: +12.6, 4: +9.4, 5: +6.3.",
                "all its steps (D277b)",
                "at most 2 TS children are started",
                "Scan seed: the parent's last point",
            ]
            status, _ = await _review_saga_node(http, bridge, child, True, expected)
            assert status == "done"
            [entry] = [e for e in saga_watch.entries(folder) if e["attempt"] == child["attempt"]]
            assert entry["kind"] == "child"
            stage = saga.root / child["directory"].lstrip("/") / "submission"
            assert sorted(p.name for p in stage.iterdir()) == [
                "guess-top.inp",
                "scheduler-calls.txt",
            ]
            common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
            # the TS child starts at the top's coordinates (point 3, 0.1 Å out)
            start = math.dist(gaussian_text.WATER[0][2:], gaussian_text.WATER[1][2:])
            water = gaussian_text.scan_point_geometry(gaussian_text.WATER, [1, 2], start + 0.1)
            bond = [b - a for a, b in zip(water[0][2:], water[1][2:], strict=True)]
            along = [0.75 * v / math.hypot(*bond) for v in bond]
            rows = [[-0.5 * v for v in along], [0.5 * v for v in along], [0.0, 0.0, 0.0]]
            ts_text = gaussian_text.output(
                gaussian_text.step("#p HF/Gen SP", [water]),
                gaussian_text.step(common + " SP", [water]),
                gaussian_text.step(common + " Stable=(Opt,RRHF)", [water]),
                gaussian_text.step(
                    common + " Opt=(RecalcFC=30,MaxCycles=150,TS,NoEigenTest,Tight)",
                    [water],
                    converged=True,
                ),
                gaussian_text.step(
                    common + " Freq",
                    [water],
                    after=preopt_fixture._modes_block((-425.0, 1600.0, 3600.0), [1, 2], rows=rows),
                ),
            )
            preopt_fixture.write_finished(stage, "guess-top", entry["job_id"], ts_text)
            [looked] = await saga_watch.check(at_work.app, force=True)
            assert looked["ending"] == "completed", looked
            assert looked.get("verification", {}).get("verified"), {
                k: looked.get(k) for k in ("import_error", "imported", "ending", "state", "error")
            }
            calculations = await _calculations(http, ts1)
            notes = " ".join(c["notes"] for c in calculations)
            assert f"from the top of scan attempt {scan['attempt']} (Slurm job 72412), " in notes
            assert "point 3, all steps of the TS job description (D277b)" in notes
            # A203: the TS optimization continues the scan, so the node's geometry is the TS
            xyz = (await http.get(f"/api/nodes/{ts1}/xyz")).text
            moved = [[float(v) for v in line.split()[1:]] for line in xyz.splitlines()[2:]]
            assert all(
                math.dist(a, b) < 1e-4 for a, b in zip(moved, [r[2:] for r in water], strict=True)
            ), xyz

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_scan_top_from_a_running_scan_needs_the_persons_approval(
    at_work, saga, monkeypatch, tmp_path
):
    """D303a, c, d, f: Claude reads a running scan's output under the enrolled scratch root;
    a TS child from its top goes only through the person's Confirm, never by "Work on its own"
    nor by a direct call; on approval the helper snapshots the output and the scan keeps
    running; the exception leads the review and the notes, and the node's history has it."""
    from chembook3d import saga_watch
    from chembook3d.api import hpc_jobs
    from chembook3d.api.live import AGENT, CLIENT_HEADER

    monkeypatch.setattr(saga_prepare, "slurm", lambda command: "RUNNING\n")

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def call(name, **params):
                return await bridge.call(name, {"server_id": "saga", **params})

            async def result(name, **params):
                answer = await call(name, **params)
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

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
            scan = await result(
                "prepare_saga_node_scan",
                node_id=ts1,
                geometry="guess.xyz",
                scan={"atoms": [1, 2], "steps": 4, "step": 0.05},
                hold=[],
                seed=seed,
            )
            status, _ = await _review_saga_node(http, bridge, scan, True, [])
            assert status == "done"
            # the scan runs: its output is in the run directory under the scratch root
            scratch = tmp_path.resolve() / "scratch"
            run = scratch / "72412-guess"
            run.mkdir(parents=True)
            energies = [-76.40, -76.39, -76.38, -76.385, -76.39]
            running = gaussian_text.relaxed_scan(
                [1, 2], 0.05, energies, converged=4, terminate=False
            )
            (run / "guess.out").write_text(running, encoding="ascii")
            stage = saga.root / scan["directory"].lstrip("/") / "submission"
            (stage / "guess.log").write_text(
                "Starting job 72412 on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
                f"JobName: guess\nWork space: {run}\nRunning Gaussian\n",
                encoding="ascii",
            )
            # D303c: without the operator's enroll-scratch, nothing is read
            answer = await call("read_saga_node_progress", attempt=scan["attempt"])
            assert answer.is_error and "enroll-scratch PATH" in answer.content[0].text
            on = {"on": True, "job_limit": 3600, "cloud": False, "saga_jobs": True}
            assert (await http.put("/api/claude/autonomy", json=on, headers=ORIGIN)).is_success
            folder = str(at_work.app.state.investigation.folder)
            [looked] = await saga_watch.check(at_work.app, force=True)
            assert looked["state"] == "running" and looked["progress"] is None
            saga_prepare.enroll_scratch(str(scratch))
            progress = await result("read_saga_node_progress", attempt=scan["attempt"])
            assert progress["job_id"] == "72412" and progress["slurm_state"] == "RUNNING"
            assert progress["size"] == progress["read"] == len(running)
            assert "relaxed scan, 4 converged point(s) so far" in progress["progress"]
            assert "point 3 -76.380000 Eh" in progress["progress"], progress["progress"]
            # D272g, A216: the watcher adds a line from the output's last MiB
            [looked] = await saga_watch.check(at_work.app, force=True)
            assert looked["state"] == "running"
            assert "scan point 5 of 5" in looked["progress"], looked["progress"]
            [listed] = [j for j in saga_watch.jobs(folder) if j["id"] == scan["attempt"]]
            assert listed["status"] == "running"
            assert listed["progress"].startswith("scan point 5 of 5")
            assert ("saga", scan["attempt"]) in keep_going.claude_jobs([], [], [listed])

            salvage = saga.root / scan["directory"].lstrip("/").removesuffix("/submission")
            salvage = salvage / "salvage"
            # D303a: neither a direct call nor the plain route does anything
            exception = f"/api/hpc-jobs/saga/attempts/{scan['attempt']}/exception"
            agent = {**ORIGIN, CLIENT_HEADER: AGENT}
            for headers in (ORIGIN, agent):
                response = await http.post(
                    exception, json={"exception": "scan_top_running"}, headers=headers
                )
                assert response.status_code == 403, response.text
            top = f"/api/hpc-jobs/saga/attempts/{scan['attempt']}/prepare-top"
            response = await http.post(
                top, json={"while_running": True, "reason": "x"}, headers=agent
            )
            assert response.status_code == 403 and "saga_exception" in response.text
            assert not salvage.exists()
            # Work on its own with Saga jobs ticked and a budget set: still the dialog
            saga_prepare.set_budget(4, 4000)
            reason = "The scan passed its top at point 3 two points ago."
            # A bond outside the molecule is refused before the person is asked anything.
            slip = await call(
                "prepare_saga_scan_top",
                scan_attempt=scan["attempt"],
                while_running=True,
                reason=reason,
                bonds=[{"atoms": [1, 99]}],
            )
            assert slip.is_error and "Atom 99 of a further bond" in slip.content[0].text
            assert not (await http.get("/api/live")).json()["confirmations"]
            task = asyncio.create_task(
                call(
                    "prepare_saga_scan_top",
                    scan_attempt=scan["attempt"],
                    while_running=True,
                    reason=reason,
                )
            )
            try:
                with anyio.fail_after(10):
                    while not (pending := (await http.get("/api/live")).json()["confirmations"]):
                        assert not task.done(), (await task).content
                        await asyncio.sleep(0.02)
                [dialog] = pending
                assert dialog["action"] == "saga_exception" and dialog["reason"] == reason
                rule = "Rule set aside: A TS child from a scan's top needs the finished"
                assert rule in dialog["summary"]
                assert "Pick one of two ways. Keep it running" in dialog["summary"]
                assert "Or stop it" in dialog["summary"]
                # D303d (Q133 c): both ways offered, and Claude's own is only a suggestion
                assert [c["value"] for c in dialog["choices"]] == ["keep_running", "stop"]
                assert dialog["suggested"] == "keep_running" and dialog["choice"] is None
                assert not salvage.exists()
                answer_url = f"/api/confirmations/{dialog['id']}/answer"
                for no_pick in ({"confirm": True}, {"confirm": True, "choice": "other"}):
                    response = await http.post(answer_url, json=no_pick, headers=ORIGIN)
                    assert response.status_code == 422, response.text
                response = await http.post(
                    answer_url, json={"confirm": True, "choice": "keep_running"}, headers=ORIGIN
                )
                assert response.json()["status"] == "done", response.text
                answer = await task
            finally:
                task.cancel()
            assert not answer.is_error, answer.content
            assert answer.content[0].text.startswith(
                "The user confirmed, choosing 'keep_running'; done:"
            )
            child = json.loads(answer.content[0].text.split("\n", 1)[1])
            assert child["top"] == {"point": 3, "energy": -76.38}
            assert child["exception"]["reason"] == reason
            assert child["exception"]["confirmation"] == dialog["id"]
            assert child["snapshot"]["name"] == "guess-1.out"
            assert (salvage / "guess-1.out").read_text() == running
            assert (run / "guess.out").read_text() == running  # the scan keeps running
            # D303f: the record, the review and the notes start with the exception
            info = at_work.app.state.investigation.info()
            record, _ = hpc_jobs._record(
                "saga", child["attempt"], at_work.app.state.investigation.folder, info.uuid
            )
            assert record["exception"] == child["exception"]
            lead = "Exception approved by the person (D303) at "
            assert hpc_jobs._summary(record).startswith(lead)
            assert "Read from snapshot guess-1.out of the running scan (Slurm job 72412" in (
                hpc_jobs._summary(record)
            )
            assert hpc_jobs._provenance(child["attempt"], "72413", record).startswith(lead)
            on["on"] = False
            assert (await http.put("/api/claude/autonomy", json=on, headers=ORIGIN)).is_success
            status, _ = await _review_saga_node(http, bridge, child, False, [lead, reason])
            assert status == "refused"
            history = (await http.get("/api/history", params={"record_id": ts1})).json()
            [entry] = [e for e in history if e["action"] == "saga_exception"]
            assert entry["new_value"]["prepared"] == child["attempt"]
            assert entry["new_value"]["snapshot"]["name"] == "guess-1.out"

    anyio.run(exercise)


NO_SLURM = "scancel: error: Unable to contact slurm controller (connect failure)"


def _scancel_error(tmp_path) -> str:
    error = tmp_path / "scancel-error"
    return f"if [ -f {error} ]; then cat {error} >&2; exit 1; fi\n"


def _salvage_scancel(tmp_path, monkeypatch, output: Path) -> Path:
    """A scancel on PATH that records its call and makes the output grow, as a stopped job
    flushes it (D303e). While `scancel-error` exists it only says that text and fails."""
    calls = tmp_path / "scancel-calls"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "scancel").write_text(
        f"#!/bin/sh\n{_scancel_error(tmp_path)}"
        f'echo "$*" >> {calls}\nprintf " Flushed after the stop.\\n" >> {output}\n'
    )
    (bin_dir / "scancel").chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setattr(saga_prepare, "SALVAGE_POLL", 0.01)
    return calls


async def _pending_dialog(http, task):
    with anyio.fail_after(10):
        while not (pending := (await http.get("/api/live")).json()["confirmations"]):
            assert not task.done(), (await task).content
            await asyncio.sleep(0.02)
    [dialog] = pending
    return dialog


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_running_scan_stopped_to_salvage_for_its_top_at_the_persons_pick(
    at_work, saga, monkeypatch, tmp_path
):
    """D303d-e (Q133 c): for a running scan the dialog offers both ways and the person picks;
    Claude's suggestion cannot decide it. On "stop" the helper snapshots, stops and snapshots
    again, and the top comes from the salvage snapshot in the same approval; the scan ends
    stopped to salvage, never retried, and the node goes on: a second top from the salvage
    snapshot needs no second approval."""
    from chembook3d import saga_watch
    from chembook3d.api import hpc_jobs

    monkeypatch.setattr(saga_prepare, "slurm", lambda command: "RUNNING\n")

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def call(name, **params):
                return await bridge.call(name, {"server_id": "saga", **params})

            async def result(name, **params):
                answer = await call(name, **params)
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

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
            scan = await result(
                "prepare_saga_node_scan",
                node_id=ts1,
                geometry="guess.xyz",
                scan={"atoms": [1, 2], "steps": 4, "step": 0.05},
                hold=[],
                seed=seed,
            )
            status, _ = await _review_saga_node(http, bridge, scan, True, [])
            assert status == "done"
            scratch = tmp_path.resolve() / "scratch"
            run = scratch / "72412-guess"
            run.mkdir(parents=True)
            energies = [-76.40, -76.39, -76.38, -76.385, -76.39]
            running = gaussian_text.relaxed_scan(
                [1, 2], 0.05, energies, converged=4, terminate=False
            )
            (run / "guess.out").write_text(running, encoding="ascii")
            stage = saga.root / scan["directory"].lstrip("/") / "submission"
            started = (
                "Starting job 72412 on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
                f"JobName: guess\nWork space: {run}\nRunning Gaussian\n"
            )
            (stage / "guess.log").write_text(started, encoding="ascii")
            saga_prepare.enroll_scratch(str(scratch))
            calls = _salvage_scancel(tmp_path, monkeypatch, run / "guess.out")
            on = {"on": True, "job_limit": 3600, "cloud": False, "saga_jobs": True}
            assert (await http.put("/api/claude/autonomy", json=on, headers=ORIGIN)).is_success
            saga_prepare.set_budget(4, 4000)
            [looked] = await saga_watch.check(at_work.app, force=True)
            assert looked["state"] == "running"

            # an ordinary call cannot read a snapshot of a scan that was not stopped to salvage
            answer = await call(
                "prepare_saga_scan_top", scan_attempt=scan["attempt"], snapshot="latest"
            )
            assert answer.is_error and "stopped to salvage" in answer.content[0].text

            reason = "The scan passed its top at point 3; its last points are not needed."
            task = asyncio.create_task(
                call(
                    "prepare_saga_scan_top",
                    scan_attempt=scan["attempt"],
                    while_running=True,
                    choice="keep_running",  # Claude's suggestion; the person picks "stop"
                    reason=reason,
                )
            )
            try:
                dialog = await _pending_dialog(http, task)
                assert dialog["suggested"] == "keep_running"
                labels = [c["label"] for c in dialog["choices"]]
                assert labels == ["Keep the scan running", "Stop the scan and salvage it"]
                assert not calls.exists()
                response = await http.post(
                    f"/api/confirmations/{dialog['id']}/answer",
                    json={"confirm": True, "choice": "stop"},
                    headers=ORIGIN,
                )
                assert response.json()["status"] == "done", response.text
                assert response.json()["choice"] == "stop"
                answer = await task
            finally:
                task.cancel()
            assert not answer.is_error, answer.content
            assert answer.content[0].text.startswith("The user confirmed, choosing 'stop'")
            child = json.loads(answer.content[0].text.split("\n", 1)[1])
            assert calls.read_text() == "72412\n"
            assert [s["name"] for s in child["salvaged"]["snapshots"]] == [
                "guess-1.out",
                "guess-2.out",
            ]
            assert child["snapshot"]["name"] == "guess-2.out"
            assert child["snapshot"]["purpose"] == "salvage"
            assert child["top"] == {"point": 3, "energy": -76.38}
            assert child["exception"]["rule"] == "scan_top_running"
            info = at_work.app.state.investigation.info()
            folder = at_work.app.state.investigation.folder
            record, _ = hpc_jobs._record("saga", child["attempt"], folder, info.uuid)
            summary = hpc_jobs._summary(record)
            assert summary.startswith("Exception approved by the person (D303)")
            assert "Read from salvage snapshot guess-2.out of the scan stopped to salvage" in (
                summary
            )
            history = (await http.get("/api/history", params={"record_id": ts1})).json()
            [entry] = [e for e in history if e["action"] == "saga_exception"]
            assert entry["new_value"]["choice"] == "stop"
            assert entry["new_value"]["prepared"] == child["attempt"]

            # the scan ends: stopped to salvage, never retried, and the node goes on
            (stage / "guess.log").write_text(
                started + "slurmstepd: *** JOB 72412 ON c1-2 CANCELLED AT noon ***\n",
                encoding="ascii",
            )
            [looked] = [
                e
                for e in await saga_watch.check(at_work.app, force=True)
                if e["attempt"] == scan["attempt"]
            ]
            assert looked["failure"]["class"] == "salvaged" and looked["failure"]["retry"] is False
            text = saga_watch.ended_text(looked)
            assert "stopped to salvage" in text
            assert "Node goes on" in text and "stop this node" not in text
            assert "prepare_saga_scan_next" in text
            found = await result("get_saga_node_failure", attempt=scan["attempt"])
            assert found["class"] == "salvaged" and "node goes on" in found["follow_up"]
            answer = await call("retry_saga_node_job", attempt=scan["attempt"])
            assert answer.is_error

            # Q134 c spirit: later reads of the salvaged scan are ordinary calls
            answer = await call(
                "prepare_saga_scan_next",
                scan_attempt=scan["attempt"],
                direction="continue",
                steps=2,
                snapshot="latest",
            )
            assert answer.is_error and "has a top at point 3" in answer.content[0].text
            second = await result(
                "prepare_saga_scan_top", scan_attempt=scan["attempt"], snapshot="guess-1.out"
            )
            assert second["top"] == {"point": 3, "energy": -76.38}
            assert "exception" not in second and second["snapshot"]["name"] == "guess-1.out"
            record, _ = hpc_jobs._record("saga", second["attempt"], folder, info.uuid)
            summary = hpc_jobs._summary(record)
            assert summary.startswith(f"Attempt {scan['attempt']} (Slurm job 72412) was stopped")
            assert reason in summary

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_parent_stopped_to_salvage_only_with_the_persons_approval(
    at_work, saga, monkeypatch, tmp_path
):
    """D303e: Claude asks to stop one of its running node jobs (here a parent) to salvage it;
    neither a direct call nor "Work on its own" does it, the dialog offers no choice, and on
    the person's Confirm the job is salvaged: never retried, but the node goes on. When Slurm
    does not confirm the stop, that is said and the person can still stop the job."""
    from chembook3d import saga_watch
    from chembook3d.api import hpc_jobs
    from chembook3d.api.live import AGENT, CLIENT_HEADER

    monkeypatch.setattr(saga_prepare, "slurm", lambda command: "RUNNING\n")

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def call(name, **params):
                return await bridge.call(name, {"server_id": "saga", **params})

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch)
            response = await http.post(
                "/api/nodes",
                json={"label": "TS1", "charge": 0, "multiplicity": 1, "role": "minimum"},
                headers=ORIGIN,
            )
            ts1 = response.json()["id"]
            (work / "geometries/guess.xyz").write_text(
                "3\nwater guess\nO 0 0 0\nH 0.76 0.59 0\nH -0.76 0.59 0\n"
            )
            seed = {"source": "built with build_ts_guess", "reason": "no frame fits"}
            answer = await call(
                "prepare_saga_node_parent", node_id=ts1, geometry="guess.xyz", seed=seed
            )
            parent = json.loads(answer.content[0].text)
            status, _ = await _review_saga_node(http, bridge, parent, True, ["Unconstrained"])
            assert status == "done"
            scratch = tmp_path.resolve() / "scratch"
            run = scratch / "72412-guess"
            run.mkdir(parents=True)
            (run / "guess.out").write_text(" Entering Link 1 = guess\n", encoding="ascii")
            stage = saga.root / parent["directory"].lstrip("/") / "submission"
            (stage / "guess.log").write_text(
                "Starting job 72412 on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
                f"JobName: guess\nWork space: {run}\nRunning Gaussian\n",
                encoding="ascii",
            )
            saga_prepare.enroll_scratch(str(scratch))
            calls = _salvage_scancel(tmp_path, monkeypatch, run / "guess.out")
            on = {"on": True, "job_limit": 3600, "cloud": False, "saga_jobs": True}
            assert (await http.put("/api/claude/autonomy", json=on, headers=ORIGIN)).is_success
            saga_prepare.set_budget(4, 4000)

            exception = f"/api/hpc-jobs/saga/attempts/{parent['attempt']}/exception"
            for headers in (ORIGIN, {**ORIGIN, CLIENT_HEADER: AGENT}):
                response = await http.post(
                    exception, json={"exception": "stop_salvage"}, headers=headers
                )
                assert response.status_code == 403, response.text
            # a stop to salvage takes no choice, drops or bonds
            answer = await call(
                "saga_exception",
                attempt=parent["attempt"],
                exception="stop_salvage",
                choice="stop",
                reason="r",
            )
            assert answer.is_error and "takes only Claude's reason" in answer.content[0].text
            assert not calls.exists()

            reason = "Its first optimization steps are enough to choose the TS structure."
            task = asyncio.create_task(
                call(
                    "saga_exception",
                    attempt=parent["attempt"],
                    exception="stop_salvage",
                    reason=reason,
                )
            )
            try:
                dialog = await _pending_dialog(http, task)  # Work on its own: still the dialog
                assert dialog["choices"] is None and dialog["reason"] == reason
                assert "is stopped to salvage what it has done" in dialog["summary"]
                assert "only once that copy is made, stops the job" in dialog["summary"]
                answer_url = f"/api/confirmations/{dialog['id']}/answer"
                response = await http.post(
                    answer_url, json={"confirm": True, "choice": "stop"}, headers=ORIGIN
                )
                assert response.status_code == 422  # no choice is offered
                (tmp_path / "scancel-error").write_text(NO_SLURM)
                response = await http.post(answer_url, json={"confirm": True}, headers=ORIGIN)
                assert response.json()["status"] == "done", response.text
                assert NO_SLURM in response.json()["result"]["stop_unconfirmed"]  # to the person
                answer = await task
            finally:
                task.cancel()
            assert not answer.is_error, answer.content
            done = json.loads(answer.content[0].text.split("\n", 1)[1])
            assert done["salvaged"]["exception"]["reason"] == reason
            # Slurm did not take the stop: the snapshot is kept, and Claude is told
            assert len(done["salvaged"]["snapshots"]) == 1 and not calls.exists()
            assert "may still be running" in done["stop_unconfirmed"]
            assert "The person should press Stop" in done["follow_up"]
            assert "node goes on" in done["follow_up"]
            folder = str(at_work.app.state.investigation.folder)
            [entry] = [e for e in saga_watch.entries(folder) if e["attempt"] == parent["attempt"]]
            assert entry["salvaged"]["reason"] == reason and entry["stopped"] is None
            assert NO_SLURM in entry["salvaged"]["stop_unconfirmed"]
            note = (await http.get(f"/api/nodes/{ts1}/handover")).json()["note"]
            assert "its stop was not confirmed" in note
            text = saga_watch.ended_text({**entry, "state": "ended", "ending": "cancelled"})
            assert "stopped to salvage" in text
            assert "ts_from_structure" in text
            history = (await http.get("/api/history", params={"record_id": ts1})).json()
            [entry] = [e for e in history if e["action"] == "saga_exception"]
            assert entry["new_value"]["rule"] == "stop_salvage"
            # stopped once: a second approval is refused by the helper
            task = asyncio.create_task(
                call(
                    "saga_exception",
                    attempt=parent["attempt"],
                    exception="stop_salvage",
                    reason=reason,
                )
            )
            try:
                dialog = await _pending_dialog(http, task)
                response = await http.post(
                    f"/api/confirmations/{dialog['id']}/answer",
                    json={"confirm": True},
                    headers=ORIGIN,
                )
                assert response.json()["status"] == "failed"
                assert "stopped already" in response.json()["error"]
            finally:
                task.cancel()
            # the job is still followed, and the person's Stop and Stop all reach it
            [looked] = await saga_watch.check(at_work.app, force=True)
            assert looked["state"] == "running" and looked["salvaged"]["stop_unconfirmed"]
            stop = f"/api/hpc-jobs/saga/attempts/{parent['attempt']}/stop"
            assert (await http.post(stop, headers=ORIGIN)).status_code == 409
            (tmp_path / "scancel-error").unlink()
            assert (await http.post(stop, headers=ORIGIN)).is_success
            response = await http.post("/api/hpc-jobs/saga/stop-all", headers=ORIGIN)
            assert [j["outcome"] for j in response.json()["jobs"]] == ["stopped"]
            assert calls.read_text() == "72412\n72412\n"
            kept = hpc_jobs.salvage_record(folder, parent["attempt"])
            assert kept["snapshots"] == done["salvaged"]["snapshots"]

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_ts_from_a_chosen_structure_only_with_the_persons_approval(at_work, saga, monkeypatch):
    """D303b: Claude asks for a TS child of a transition-state node from a structure it wrote
    in geometries/; neither a direct call nor "Work on its own" prepares it, the dialog shows
    the rule, the structure, its source and the named bonds, and on the person's Confirm the
    helper prepares all steps of the TS job description from that file, unconstrained, with
    the bonds as its frozen ones for the verdict; the exception leads the review and notes."""
    from chembook3d.api import hpc_jobs
    from chembook3d.api.live import AGENT, CLIENT_HEADER

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def call(name, **params):
                return await bridge.call(name, {"server_id": "saga", **params})

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch)
            response = await http.post(
                "/api/nodes",
                json={"label": "TS1", "charge": 0, "multiplicity": 1, "role": "transition_state"},
                headers=ORIGIN,
            )
            ts1 = response.json()["id"]
            text = "3\nTS1's geometry, H3 moved\nO 0 0 0\nH 0.76 0.59 0\nH -0.96 0.69 0\n"
            (work / "geometries/ts-guess.xyz").write_text(text, encoding="ascii")
            asked = {
                "node_id": ts1,
                "exception": "ts_from_structure",
                "xyz": "ts-guess.xyz",
                "xyz_text": text,
                "source": "node TS1's geometry with hydrogen 3 moved toward the oxygen",
                "seed": {"source": "node TS1", "reason": "no parent mode passed D269"},
                "ts_bonds": [[1, 3]],
            }
            # D303a: a direct call does nothing, from the page or as Claude
            route = f"/api/hpc-jobs/saga/nodes/{ts1}/ts-from-structure"
            body = {k: v for k, v in asked.items() if k != "node_id"}
            for headers in (ORIGIN, {**ORIGIN, CLIENT_HEADER: AGENT}):
                response = await http.post(route, json=body, headers=headers)
                assert response.status_code == 403, response.text
            # the dialog is refused before it shows for bonds outside the rules
            for bad in ([], [[1, 4]], [[1, 2], [2, 1]], [[1, 2], [1, 3], [2, 3], [2, 1], [3, 1]]):
                answer = await call("saga_exception", **{**asked, "ts_bonds": bad}, reason="r")
                assert answer.is_error, bad
            assert (await http.get("/api/live")).json()["confirmations"] == []
            # Work on its own with Saga jobs ticked and a budget set: still the dialog
            on = {"on": True, "job_limit": 3600, "cloud": False, "saga_jobs": True}
            assert (await http.put("/api/claude/autonomy", json=on, headers=ORIGIN)).is_success
            saga_prepare.set_budget(4, 4000)
            reason = "No mode of a constrained parent passed D269; the node's geometry is closer."
            task = asyncio.create_task(call("saga_exception", **asked, reason=reason))
            try:
                dialog = await _pending_dialog(http, task)
                assert dialog["action"] == "saga_exception" and dialog["reason"] == reason
                assert dialog["choices"] is None
                summary = dialog["summary"]
                assert "Rule set aside: A TS child needs a finished constrained parent" in summary
                assert "ts-guess.xyz in the pilot's geometries/ on Saga (3 atoms" in summary
                assert "which Claude chose from: node TS1's geometry" in summary
                assert "atoms 1 (O) and 3 (H), 1.182 Å" in summary, summary
                assert "one of the node request's 2 TS children (D271c)" in summary
                assert not [p for p in work.glob("node-*")]
                response = await http.post(
                    f"/api/confirmations/{dialog['id']}/answer", json={"confirm": True},
                    headers=ORIGIN,
                )  # fmt: skip
                assert response.json()["status"] == "done", response.text
                answer = await task
            finally:
                task.cancel()
            assert not answer.is_error, answer.content
            child = json.loads(answer.content[0].text.split("\n", 1)[1])
            assert child["kind"] == "child" and child["freeze"] == [[1, 3]]
            assert child["exception"]["confirmation"] == dialog["id"]
            assert child["structure"]["sha256"] == hashlib.sha256(text.encode()).hexdigest()
            assert child["named_bonds"][0]["length"] == 1.182
            assert "ModRedundant" not in child["input"]
            assert len(saga_prepare.linked_steps(child["input"])) == 5
            # D303f: the record, the receipt, the review and the notes start with it
            info = at_work.app.state.investigation.info()
            record, _ = hpc_jobs._record(
                "saga", child["attempt"], at_work.app.state.investigation.folder, info.uuid
            )
            assert record["exception"] == child["exception"] and record["freeze"] == [[1, 3]]
            assert record["structure"] == child["structure"]
            lead = "Exception approved by the person (D303) at "
            assert hpc_jobs._summary(record).startswith(lead)
            assert hpc_jobs._provenance(child["attempt"], "72413", record).startswith(lead)
            on["on"] = False
            assert (await http.put("/api/claude/autonomy", json=on, headers=ORIGIN)).is_success
            status, _ = await _review_saga_node(
                http, bridge, child, False, [lead, reason, "from a structure Claude chose"]
            )
            assert status == "refused"
            history = (await http.get("/api/history", params={"record_id": ts1})).json()
            [entry] = [e for e in history if e["action"] == "saga_exception"]
            assert entry["new_value"]["prepared"] == child["attempt"]
            assert entry["new_value"]["xyz"] == "ts-guess.xyz"

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_scan_is_reversed_and_its_stopped_reversal_retried(at_work, saga, monkeypatch):
    """D277b-c, T-SSH-49: a scan that falls after a sudden drop is reversed from the first
    point after it; the reversal, stopped at its wall time, is retried once with the steps it
    has left; each lands on the node beside its geometry."""
    from chembook3d import saga_watch

    tool = BY_NAME["prepare_saga_scan_next"]
    assert set(input_schema(tool)["properties"]) == {
        "server_id",
        "scan_attempt",
        "direction",
        "steps",
        "drops",
        "snapshot",  # D303e: a scan stopped to salvage
    }

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def call(name, **params):
                return await bridge.call(name, {"server_id": "saga", **params})

            async def result(name, **params):
                answer = await call(name, **params)
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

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
            scan = await result(
                "prepare_saga_node_scan",
                node_id=ts1,
                geometry="guess.xyz",
                scan={"atoms": [1, 2], "steps": 4, "step": 0.05},
                seed=seed,
            )
            status, _ = await _review_saga_node(http, bridge, scan, True, ["B 1 2 S 4 0.050"])
            assert status == "done"
            folder = str(at_work.app.state.investigation.folder)
            on = {"on": True, "job_limit": 3600, "cloud": False}
            assert (await http.put("/api/claude/autonomy", json=on, headers=ORIGIN)).is_success

            def stage_of(job):
                return saga.root / job["directory"].lstrip("/") / "submission"

            def job_id_of(job):
                [entry] = [e for e in saga_watch.entries(folder) if e["attempt"] == job["attempt"]]
                return entry["job_id"]

            def finish(job, text, end=None):
                stem = job["input_name"][:-4]
                if end is None:
                    end = (
                        f"Checking normal termination:\n -> {stem}.out\n normally terminated\n"
                        f"Copying './{stem}.out' to submission folder...\nJob exited normally.\n"
                        f"Job {job_id_of(job)} completed at noon"
                    )
                (stage_of(job) / f"{stem}.out").write_text(text, encoding="ascii")
                (stage_of(job) / f"{stem}.log").write_text(
                    f"Starting job {job_id_of(job)} on pilot-node on Saga at Tue Nov 24 "
                    f"09:00:00 CET 2026\nJobName: {stem}\n{end}\n",
                    encoding="ascii",
                )

            # Climbs, drops into point 4 and falls after it.
            energies = [-76.40, -76.39, -76.38, -76.42, -76.43]
            text = gaussian_text.relaxed_scan([1, 2], 0.05, energies, jumps=(4,))
            finish(scan, text)
            [looked] = await saga_watch.check(at_work.app, force=True)
            assert looked["ending"] == "completed" and looked["imported"], {
                k: looked.get(k) for k in ("ending", "evidence", "failure", "import_error")
            }

            answer = await call("prepare_saga_scan_top", scan_attempt=scan["attempt"])
            assert answer.is_error and "falls after its last drop" in answer.content[0].text
            answer = await call(
                tool.name, scan_attempt=scan["attempt"], direction="continue", steps=3
            )
            assert answer.is_error and "Not continued" in answer.content[0].text
            reversal = await result(
                tool.name, scan_attempt=scan["attempt"], direction="reverse", steps=3
            )
            assert reversal["scan"] == {"atoms": [1, 2], "steps": 3, "step": -0.05}
            assert reversal["from_point"] == {"point": 4, "energy": -76.42}
            expected = [
                "Submit the relaxed scan guess-rev.inp for node TS1",
                f"Reverses scan attempt {scan['attempt']} (Slurm job {job_id_of(scan)}) back "
                "toward its start from the first point after its last drop, point 4 (SCF "
                "energy -76.420000 Eh), read from its output by the helper.",
                "Drop into point 4:",
                "in 3 steps of -0.05 Å",
                "ModRedundant lines in step 4: B 1 2 S 3 -0.050.",
                "at most 2 relaxed scans are started (D277c)",
            ]
            status, _ = await _review_saga_node(http, bridge, reversal, True, expected)
            assert status == "done"

            # The reversal stops at its wall time after two converged points.
            stopped = gaussian_text.relaxed_scan(
                [1, 2], -0.05, [-76.42, -76.41, -76.40, -76.41], converged=2
            )
            wall = (
                f"slurmstepd: *** JOB {job_id_of(reversal)} ON c1-2 CANCELLED AT noon DUE TO "
                "TIME LIMIT ***"
            )
            finish(reversal, stopped, wall)
            [looked] = await saga_watch.check(at_work.app, force=True)
            assert looked["failure"]["class"] == "wall_time", looked
            again = await result("retry_saga_node_job", attempt=reversal["attempt"])
            assert again["scan"] == {"atoms": [1, 2], "steps": 2, "step": -0.05}
            assert again["constraints"] == ["B 1 2 S 2 -0.050"]
            expected = [
                f"Retry (D272c) of attempt {reversal['attempt']}",
                "from the scan's last converged point 2, with the 2 steps it has left",
                "in 2 steps of -0.05 Å",
                "ModRedundant lines in step 4: B 1 2 S 2 -0.050.",
            ]
            status, _ = await _review_saga_node(http, bridge, again, True, expected)
            assert status == "done"

            record = saga_records.load(folder, again["attempt"])["prepared"]
            assert record["scan"]["steps"] == 2 and record["coordinate"] == again["coordinate"]

            # The retry climbs to a top; it is kept on the node beside its geometry.
            before = (await http.get(f"/api/nodes/{ts1}/xyz")).text
            done = gaussian_text.relaxed_scan([1, 2], -0.05, [-76.41, -76.40, -76.41])
            finish(again, done)
            [looked] = await saga_watch.check(at_work.app, force=True)
            assert looked["ending"] == "completed" and looked["imported"], looked
            calculations = await _calculations(http, ts1)
            notes = " ".join(c["notes"] for c in calculations)
            assert f"Reverses scan attempt {scan['attempt']}" in notes
            assert f"Retry (D272c) of attempt {reversal['attempt']}" in notes
            assert sum(1 for c in calculations if c["constraints"]) == 2
            assert (await http.get(f"/api/nodes/{ts1}/xyz")).text == before

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_node_ts_is_verified_then_its_single_point_prepared(at_work, saga, monkeypatch):
    """D272d–f, T-SSH-46: the app checks the TS child as it imports it, again with further
    bonds when asked, and only a verified TS gets a single point: on its own checkpoint's
    geometry, from the enrolled SP job description, with its own review."""
    from chembook3d import saga_watch

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def result(name, **params):
                answer = await bridge.call(name, {"server_id": "saga", **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            async def refused(name, **params):
                answer = await bridge.call(name, {"server_id": "saga", **params})
                assert answer.is_error
                return answer.content[0].text

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch, sp=True)
            response = await http.post(
                "/api/nodes",
                json={"label": "TS1", "charge": 0, "multiplicity": 1, "role": "transition_state"},
                headers=ORIGIN,
            )
            ts1 = response.json()["id"]
            (work / "geometries/guess.xyz").write_text(
                "3\nwater guess\nO 0 0 0\nH 0.76 0.59 0\nH -0.76 0.59 0\n"
            )
            parent = await result(
                "prepare_saga_node_parent",
                node_id=ts1,
                geometry="guess.xyz",
                freeze=[[1, 2]],
                seed={"source": "built with build_ts_guess", "reason": "no frame fits"},
            )
            status, _ = await _review_saga_node(http, bridge, parent, True, ["B(1,2)"])
            assert status == "done"
            stage = saga.root / parent["directory"].lstrip("/") / "submission"
            write_completed_preopt(stage, "guess", "72412", [1, 2])
            assert "TS guess" in await refused("verify_saga_node_result", attempt=parent["attempt"])
            assert "verified TS or minimum" in await refused(
                "prepare_saga_node_sp", attempt=parent["attempt"]
            )
            modes = await result("inspect_preoptimization_modes", parent_attempt=parent["attempt"])
            bonds = [{"atoms": [1, 2], "change": "breaks"}]
            outside = [{"atoms": [1, 99]}]
            assert "Atom 99 of a further bond is not in the molecule" in await refused(
                "prepare_ts_from_preoptimization",
                parent_attempt=parent["attempt"],
                mode_index=1,
                output_sha256=modes["output_sha256"],
                bonds=outside,
            )
            child = await result(
                "prepare_ts_from_preoptimization",
                parent_attempt=parent["attempt"],
                mode_index=1,
                output_sha256=modes["output_sha256"],
                bonds=bonds,
            )
            also = "Also checked on the imaginary mode when it ends: atoms 1 and 2 breaks"
            status, _ = await _review_saga_node(http, bridge, child, True, [also])
            assert status == "done"
            staged = saga.root / child["directory"].lstrip("/") / "submission"
            text = preopt_fixture.ts_child_text([1, 2])
            preopt_fixture.write_finished(staged, "guess-ts", "72413", text)
            assert "Import this attempt first" in await refused(
                "prepare_saga_node_sp", attempt=child["attempt"]
            )

            parent_import = await result("import_saga_node_result", attempt=parent["attempt"])
            assert parent_import["verification"] is None  # a TS guess gets no verdict
            # imported by Claude, with the watcher off: not under way, and not told again
            folder = at_work.app.state.investigation.folder
            [entry] = [e for e in saga_watch.entries(folder) if e["attempt"] == parent["attempt"]]
            assert (entry["state"], entry["ending"]) == ("ended", "completed")
            assert entry["imported"]["calculation_ids"] == parent_import["calculation_ids"]
            assert entry["reported"]
            # The parent's level names a basis set (here set as the person would override it;
            # in the project's own inputs the first step names it).
            with at_work.app.state.investigation.sessions.begin() as db:
                for calculation_id in parent_import["calculation_ids"]:
                    level = db.get(LevelOfTheory, db.get(Calculation, calculation_id).level_id)
                    level.basis = "6-31G(D)"
            imported = await result("import_saga_node_result", attempt=child["attempt"])
            verdict = imported["verification"]
            assert verdict["verified"] and verdict["kind"] == "TS", verdict
            # A199: the child's ChkBasis steps take the parent's basis set, so both share a level
            with at_work.app.state.investigation.sessions.begin() as db:
                made = [db.get(Calculation, c) for c in imported["calculation_ids"]]
                levels = [db.get(LevelOfTheory, c.level_id) for c in made]
                assert [(lv.method, lv.basis) for lv in levels] == [("B3LYP", "6-31G(D)")] * 2
                assert all("the parent's basis set (A199)" in c.notes for c in made)
            assert [(b["atoms"], b["change"]) for b in verdict["bonds"]] == [([1, 2], "breaks")]
            assert verdict["follow_up"].startswith("Prepare its single point")
            # A mistyped atom number is refused, and nothing is recorded.
            slip = await refused("verify_saga_node_result", attempt=child["attempt"], bonds=outside)
            assert "names atom 99, but the molecule has 3 atoms" in slip
            assert "atom 99" not in (await _calculations(http, ts1))[-1]["notes"]
            # Asked again with a bond the mode does not move: not verified, and recorded so.
            again = await result(
                "verify_saga_node_result", attempt=child["attempt"], bonds=[{"atoms": [1, 3]}]
            )
            assert again["recorded"] and not again["verified"]
            assert "does not move atoms 1 and 3 enough" in again["reason"]
            notes = (await _calculations(http, ts1))[-1]["notes"]
            assert "verified TS" in notes and "does not move atoms 1 and 3" in notes
            assert "verified TS or minimum" in await refused(
                "prepare_saga_node_sp", attempt=child["attempt"]
            )
            assert (await result("verify_saga_node_result", attempt=child["attempt"]))["verified"]

            # The output changed on Saga after it was verified: no single point.
            out = staged / "guess-ts.out"
            out.write_text(text + " \n", encoding="ascii")
            os.utime(out, (1795510800, 1795510800))
            assert "changed since it was verified" in await refused(
                "prepare_saga_node_sp", attempt=child["attempt"]
            )
            out.write_text(text, encoding="ascii")
            os.utime(out, (1795510800, 1795510800))

            sp = await result("prepare_saga_node_sp", attempt=child["attempt"])
            assert sp["kind"] == "sp" and sp["source_attempt"] == child["attempt"]
            assert sp["source_job_id"] == "72413" and sp["input_name"] == "guess-ts-sp.inp"
            assert sp["job_file"] == "sp-project.jd" and sp["node_id"] == ts1
            assert "Opt" not in sp["input"].replace("Stable=(Opt", "")
            expected = [
                "Submit the single point guess-ts-sp.inp for node TS1 (charge 0, multiplicity 1)",
                f"On the verified TS of attempt {child['attempt']} (Slurm job 72413): verified TS",
                f"Its output SHA-256 {verdict['output_sha256']}",
                "at most 2 single points",
            ]
            status, reply = await _review_saga_node(http, bridge, sp, True, expected)
            assert status == "done", reply.content
            receipt = await result("get_prepared_job", attempt=sp["attempt"])
            assert receipt["state"] == "submitted"
            sp_stage = saga.root / receipt["follow_up"]["path"].lstrip("/")
            assert sorted(p.name for p in sp_stage.iterdir()) == [
                "guess-ts-sp.inp",
                "scheduler-calls.txt",
            ]
            folder = str(at_work.app.state.investigation.folder)
            [entry] = [e for e in saga_watch.entries(folder) if e["attempt"] == sp["attempt"]]
            assert saga_watch.name(entry) == "Saga single point of node TS1"

            common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
            sp_text = gaussian_text.output(
                gaussian_text.step("#p HF/Gen SP", [preopt_fixture.WATER]),
                gaussian_text.step(common + " Stable=(Opt,RRHF)", [preopt_fixture.WATER]),
            )
            preopt_fixture.write_finished(sp_stage, "guess-ts-sp", receipt["job_id"], sp_text)
            done = await result("import_saga_node_result", attempt=sp["attempt"])
            assert done["verification"]["verified"], done["verification"]
            assert done["verification"]["reason"] == "Single point on TS1: verified"
            assert "single point" not in done["verification"]["follow_up"].lower()
            assert done["provenance"].startswith("Saga single point (D272f).")
            assert f"on the verified TS of attempt {child['attempt']}" in done["provenance"]
            assert "Its job description has a stability step." in done["provenance"]
            assert "A TS guess" not in done["provenance"]

    anyio.run(exercise)


def _local_optimization(start, end, program, level, transition=False) -> str:
    """D305: a local optimization's result.json (the worker's format) from `start` to `end`."""
    return json.dumps(
        {
            "format": "chembook3d-local-result",
            "program": program,
            "method": level.lower(),
            "level": level,
            "charge": 0,
            "multiplicity": 1,
            "state": "converged",
            "transition": transition,
            "elements": [a[0] for a in start],
            "frames": [[a[2:] for a in start], [a[2:] for a in end]],
            "energies": [-5.0, -5.01],
            "energy": -5.01,
        }
    )


async def _import_onto(http, node_id, name, text) -> dict:
    params = {"filename": name, "node_id": node_id}
    response = await http.post("/api/imports", params=params, content=text.encode())
    assert response.is_success, response.text
    plan = response.json()
    url = f"/api/imports/{plan['token']}/commit"
    response = await http.post(url, json={"target_node_id": node_id}, headers=ORIGIN)
    assert response.is_success, response.text
    return plan


async def _oxygen_z(http, node_id) -> float:
    """The z of the node's oxygen: `gaussian_text.moved` shifts it, so it names the geometry."""
    xyz = (await http.get(f"/api/nodes/{node_id}")).json()["xyz"]
    return round(float(xyz.splitlines()[2].split()[3]), 4)


def _sp_text(atoms) -> str:
    common = "#p B3LYP/ChkBasis Geom=Check Guess=Read"
    return gaussian_text.output(
        gaussian_text.step("#p HF/Gen SP", [atoms]),
        gaussian_text.step(common + " Stable=(Opt,RRHF)", [atoms]),
    )


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_minimum_from_a_geometry_beside_the_node_becomes_its_geometry(
    at_work, saga, monkeypatch
):
    """T-SSH-59 (D305 a, d): node X's geometry is a g-xTB optimization's end and a MACE
    optimization from it is kept beside it (D246); the Saga minimum seeded from the MACE end
    moves the geometry, so its optimization continues the MACE one (PRE-OPT), all five steps
    land on X and X's geometry becomes the DFT result; its single point then imports onto X."""
    water = preopt_fixture.WATER
    guess, xtb_end, mace_end = (gaussian_text.moved(water, dz) for dz in (0.3, 0.2, 0.1))

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def result(name, **params):
                answer = await bridge.call(name, {"server_id": "saga", **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch, sp=True)
            xyz = "3\nguess\n" + "".join(f"{a[0]} {a[2]} {a[3]} {a[4]}\n" for a in guess)
            response = await http.post(
                "/api/nodes",
                json={"label": "X", "charge": 0, "multiplicity": 1, "role": "minimum", "xyz": xyz},
                headers=ORIGIN,
            )
            x = response.json()["id"]
            await _import_onto(
                http, x, "X_gxtb.json", _local_optimization(guess, xtb_end, "xTB", "g-xTB")
            )
            mace = _local_optimization(xtb_end, mace_end, "MACE", "MACE-OMOL-0")
            assert (await _import_onto(http, x, "X_mace.json", mace))["beside"]["chosen"]
            assert await _oxygen_z(http, x) == 0.2
            (work / "geometries/mace.xyz").write_text(
                "3\nMACE end\n" + "".join(f"{a[0]} {a[2]} {a[3]} {a[4]}\n" for a in mace_end)
            )
            seed = {"source": "the MACE optimization beside X", "reason": "lowest guess"}
            parent = await result(
                "prepare_saga_node_parent", node_id=x, geometry="mace.xyz", seed=seed
            )
            status, _ = await _review_saga_node(http, bridge, parent, True, [])
            assert status == "done"
            stage = saga.root / parent["directory"].lstrip("/") / "submission"
            preopt_fixture.write_finished(
                stage, "mace", "72412", preopt_fixture.minimum_text(start=mace_end)
            )
            importing = "import_saga_node_result"
            plan = await result(importing, attempt=parent["attempt"], preview=True)
            # D307: steps 1-3 (SCF guess, single point, stability check at the MACE end) only
            # prepare the optimization and are left out
            assert [s["assignment"] for s in plan["steps"]] == ["preview"] * 3 + ["node"] * 2
            assert [s["prepares"] for s in plan["steps"][:3]] == [4, 4, 4]
            assert "SETUP" in [w["code"] for w in plan["warnings"]]
            assert plan["continues_from"]["level_label"] == "MACE MACE-OMOL-0"
            [pre_opt] = [w["message"] for w in plan["warnings"] if w["code"] == "PRE-OPT"]
            assert "beside its own (D305)" in pre_opt
            imported = await result(importing, attempt=parent["attempt"])
            assert imported["node_id"] == x and imported["derived_node_id"] is None
            assert len(imported["calculation_ids"]) == 2
            assert [o["index"] for o in imported["steps_left_out"]] == [1, 2, 3]
            assert all("D307" in o["reason"] for o in imported["steps_left_out"])
            assert not [c for c in await _calculations(http, x) if c["type"] == "single_point"]
            assert imported["verification"]["verified"], imported["verification"]
            assert await _oxygen_z(http, x) == 0.0  # the DFT result
            pre = {
                c["composite_label"]: c["pre_optimization"]
                for c in await _calculations(http, x)
                if c["type"] == "optimization"
            }
            assert pre["xTB g-xTB"] and pre["MACE MACE-OMOL-0"]
            assert [v for k, v in pre.items() if k.startswith("Gaussian B3LYP")] == [False]

            sp = await result("prepare_saga_node_sp", attempt=parent["attempt"])
            status, _ = await _review_saga_node(http, bridge, sp, True, [])
            assert status == "done"
            receipt = await result("get_prepared_job", attempt=sp["attempt"])
            sp_stage = saga.root / receipt["follow_up"]["path"].lstrip("/")
            preopt_fixture.write_finished(sp_stage, "mace-sp", receipt["job_id"], _sp_text(water))
            done = await result(importing, attempt=sp["attempt"])
            assert done["node_id"] == x and len(done["calculation_ids"]) == 2

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_constrained_parent_is_held_beside_and_its_ts_child_continues_it(
    at_work, saga, monkeypatch
):
    """T-SSH-59 (D305 b–d): TS node Y's geometry is a MACE TS-guess optimization's end; the
    Saga constrained parent moves the geometry, so its constrained optimization and frequency
    job are kept on Y beside its geometry (BESIDE) and Y keeps it; the TS child from the
    parent's end continues the held optimization and becomes Y's geometry; the single point on
    the verified TS imports onto Y. D309: Y's only other optimization is a held (constrained)
    MACE refine and the TS ends within the tolerance of the parent's end, which the parent's
    frequency job must not make a geometry Y holds: the TS still continues the parent."""
    water = preopt_fixture.WATER
    guess, mace_end, held_end = (gaussian_text.moved(water, dz) for dz in (0.3, 0.16, 0.0007))

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def result(name, **params):
                answer = await bridge.call(name, {"server_id": "saga", **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch, sp=True)
            xyz = "3\nguess\n" + "".join(f"{a[0]} {a[2]} {a[3]} {a[4]}\n" for a in guess)
            response = await http.post(
                "/api/nodes",
                json={
                    "label": "Y",
                    "charge": 0,
                    "multiplicity": 1,
                    "role": "transition_state",
                    "xyz": xyz,
                },
                headers=ORIGIN,
            )
            y = response.json()["id"]
            mace = json.loads(
                _local_optimization(guess, mace_end, "MACE", "MACE-OMOL-0", transition=True)
            )
            mace["constraints"] = {"frozen": [1]}  # D309: a held refine, no free optimization
            mace = json.dumps(mace)
            await _import_onto(http, y, "Y_mace_ts.json", mace)
            assert await _oxygen_z(http, y) == 0.16
            (work / "geometries/guess.xyz").write_text(
                "3\nMACE TS guess\n" + "".join(f"{a[0]} {a[2]} {a[3]} {a[4]}\n" for a in mace_end)
            )
            parent = await result(
                "prepare_saga_node_parent",
                node_id=y,
                geometry="guess.xyz",
                freeze=[[1, 2]],
                seed={"source": "the MACE TS guess of Y", "reason": "its geometry"},
            )
            status, _ = await _review_saga_node(http, bridge, parent, True, ["B(1,2)"])
            assert status == "done"
            stage = saga.root / parent["directory"].lstrip("/") / "submission"
            write_completed_preopt(stage, "guess", "72412", [1, 2], start=mace_end, end=held_end)

            importing = "import_saga_node_result"
            plan = await result(importing, attempt=parent["attempt"], preview=True)
            # D307: steps 1-3 only prepare the constrained optimization
            assert [s["assignment"] for s in plan["steps"]] == ["preview"] * 3 + ["node"] * 2
            assert plan["continues_from"] is None and not plan["derived_offered"]
            [beside] = [w["message"] for w in plan["warnings"] if w["code"] == "BESIDE"]
            assert beside == (
                "The constrained optimization of step 4 is a TS guess, kept on 'Y' beside its "
                "geometry, which the node keeps (D305)."
            )
            assert "FREQ-LEVEL" not in [w["code"] for w in plan["warnings"]]
            imported = await result(importing, attempt=parent["attempt"])
            assert imported["node_id"] == y and len(imported["calculation_ids"]) == 2
            assert await _oxygen_z(http, y) == 0.16  # Y keeps its geometry
            by_id = {c["id"]: c for c in await _calculations(http, y)}
            held, frequency = (by_id[i] for i in imported["calculation_ids"])
            assert held["type"] == "optimization" and held["constraints"]
            assert frequency["geometry_source_id"] == held["id"]  # D305 b, D255

            modes = await result("inspect_preoptimization_modes", parent_attempt=parent["attempt"])
            child = await result(
                "prepare_ts_from_preoptimization",
                parent_attempt=parent["attempt"],
                mode_index=1,
                output_sha256=modes["output_sha256"],
            )
            status, _ = await _review_saga_node(http, bridge, child, True, [])
            assert status == "done"
            staged = saga.root / child["directory"].lstrip("/") / "submission"
            text = preopt_fixture.ts_child_text([1, 2], start=held_end)
            preopt_fixture.write_finished(staged, "guess-ts", "72413", text)
            plan = await result(importing, attempt=child["attempt"], preview=True)
            assert plan["continues_from"]["calculation_id"] == held["id"]
            assert plan["continues_from"]["level_label"].endswith(" with constraints")
            done = await result(importing, attempt=child["attempt"])
            assert done["node_id"] == y and done["derived_node_id"] is None
            assert len(done["calculation_ids"]) == 2
            assert done["verification"]["verified"], done["verification"]
            assert await _oxygen_z(http, y) == 0.0  # the TS is Y's geometry
            by_id = {c["id"]: c for c in await _calculations(http, y)}
            assert by_id[held["id"]]["pre_optimization"]

            sp = await result("prepare_saga_node_sp", attempt=child["attempt"])
            status, _ = await _review_saga_node(http, bridge, sp, True, [])
            assert status == "done"
            receipt = await result("get_prepared_job", attempt=sp["attempt"])
            sp_stage = saga.root / receipt["follow_up"]["path"].lstrip("/")
            preopt_fixture.write_finished(
                sp_stage, "guess-ts-sp", receipt["job_id"], _sp_text(water)
            )
            done = await result(importing, attempt=sp["attempt"])
            assert done["node_id"] == y and len(done["calculation_ids"]) == 2

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_node_job_that_did_not_converge_is_retried_once(at_work, saga, monkeypatch):
    """D272c, T-SSH-47: the watcher asks the helper what ended a job; an unconverged parent
    gets one retry from its last point, reviewed, not counted toward the request's limits."""
    from chembook3d import saga_watch
    from tests.test_saga_retry import parent_output

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def result(name, **params):
                answer = await bridge.call(name, {"server_id": "saga", **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            async def refused(name, **params):
                answer = await bridge.call(name, {"server_id": "saga", **params})
                assert answer.is_error
                return answer.content[0].text

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch)
            response = await http.post(
                "/api/nodes",
                json={"label": "TS1", "charge": 0, "multiplicity": 1, "role": "minimum"},
                headers=ORIGIN,
            )
            ts1 = response.json()["id"]
            (work / "geometries/guess.xyz").write_text(
                "3\nwater guess\nO 0 0 0\nH 0.76 0.59 0\nH -0.76 0.59 0\n"
            )
            parent = await result(
                "prepare_saga_node_parent",
                node_id=ts1,
                geometry="guess.xyz",
                freeze=[[1, 2]],
                seed={"source": "built with build_ts_guess", "reason": "no frame fits"},
            )
            assert "uncertain" in await refused("retry_saga_node_job", attempt=parent["attempt"])
            status, _ = await _review_saga_node(http, bridge, parent, True, ["B(1,2)"])
            assert status == "done"
            stage = saga.root / parent["directory"].lstrip("/") / "submission"
            (stage / "guess.log").write_text(
                "Starting job 72412 on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
                "JobName: guess\nJob 72412 completed at noon\n",
                encoding="ascii",
            )
            (stage / "guess.out").write_text(parent_output(), encoding="ascii")

            on = {"on": True, "job_limit": 3600, "cloud": False}
            assert (await http.put("/api/claude/autonomy", json=on, headers=ORIGIN)).is_success
            [looked] = await saga_watch.check(at_work.app, force=True)
            assert looked["ending"] == "abnormal", looked
            assert looked["failure"]["class"] == "unconverged", looked["failure"]
            text = saga_watch.ended_text(looked)
            assert "class unconverged" in text and "retry_saga_node_job" in text

            found = await result("get_saga_node_failure", attempt=parent["attempt"])
            assert found["class"] == "unconverged" and found["retry"] is True
            assert found["follow_up"].startswith("Retry it once with retry_saga_node_job")
            again = await result("retry_saga_node_job", attempt=parent["attempt"])
            assert again["retry_of"] == parent["attempt"] and again["node_id"] == ts1
            assert again["retry_class"] == "unconverged" and "\nB 1 2 F\n" in again["input"]
            expected = [
                f"Retry (D272c) of attempt {parent['attempt']} (Slurm job 72412), which ended "
                "with an unconverged optimization (Optimization stopped.",
                "from the optimization step's last point, with the same job description",
                "Not counted toward the request's limits, and not retried again.",
                "freeze B(1,2) at its starting value",
            ]
            status, reply = await _review_saga_node(http, bridge, again, True, expected)
            assert status == "done", reply.content
            assert "retried already" in await refused(
                "retry_saga_node_job", attempt=parent["attempt"]
            )
            assert "the retry already" in await refused(
                "retry_saga_node_job", attempt=again["attempt"]
            )
            folder = str(at_work.app.state.investigation.folder)
            [entry] = [e for e in saga_watch.entries(folder) if e["attempt"] == again["attempt"]]
            assert saga_watch.name(entry) == "Saga parent retry of node TS1"
            # The second parent still starts: the retry is not counted (D272c, A197).
            more = {
                "node_id": ts1,
                "geometry": "guess.xyz",
                "request_id": parent["request"],
                "seed": {"source": "built with build_ts_guess", "reason": "no frame fits"},
            }
            second = await result("prepare_saga_node_parent", **more)
            status, _ = await _review_saga_node(http, bridge, second, True, ["Unconstrained"])
            assert status == "done"
            assert "started its 2 constrained parents" in await refused(
                "prepare_saga_node_parent", **more
            )

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_node_jobs_go_unattended_within_the_budget_and_the_person_stops_them(
    at_work, saga, monkeypatch, tmp_path
):
    """D272a-b, T-SSH-48: with "Saga node jobs" ticked and a standing budget set on Saga, the
    agent's Submit job goes without the dialog; the helper refuses past the budget; the panel
    lists the job with a Stop that only the page can press, and a stopped job is not retried."""
    from chembook3d import saga_watch
    from chembook3d.api.live import AGENT, CLIENT_HEADER
    from chembook3d.remote import saga_prepare

    calls = tmp_path / "scancel-calls"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "scancel").write_text(f'#!/bin/sh\n{_scancel_error(tmp_path)}echo "$*" >> {calls}\n')
    (bin_dir / "scancel").chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setattr(saga_prepare, "slurm", lambda command: None)  # Slurm cannot tell

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def result(name, **params):
                answer = await bridge.call(name, {"server_id": "saga", **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch)
            response = await http.post(
                "/api/nodes",
                json={"label": "TS1", "charge": 0, "multiplicity": 1, "role": "minimum"},
                headers=ORIGIN,
            )
            ts1 = response.json()["id"]
            (work / "geometries/guess.xyz").write_text(
                "3\nwater guess\nO 0 0 0\nH 0.76 0.59 0\nH -0.76 0.59 0\n"
            )
            seed = {"source": "built with build_ts_guess", "reason": "no frame fits"}
            parent = await result(
                "prepare_saga_node_parent", node_id=ts1, geometry="guess.xyz", seed=seed
            )
            on = {"on": True, "job_limit": 3600, "cloud": False, "saga_jobs": True}
            response = await http.put("/api/claude/autonomy", json=on, headers=ORIGIN)
            assert response.json()["saga_jobs"] is True
            assert (await result("get_saga_budget"))["budget"] is None
            # No budget on Saga: the dialog, as before.
            status, _ = await _review_saga_node(http, bridge, parent, False, ["Unconstrained"])
            assert status == "refused"

            saga_prepare.set_budget(1, 4000)
            params = {"server_id": "saga", "attempt": parent["attempt"]}
            with anyio.fail_after(30):
                answer = await bridge.call("submit_prepared_job", params)
            assert not answer.is_error, answer.content
            assert answer.content[0].text.startswith("Submitted without asking, within the ")
            assert (await http.get("/api/live")).json()["confirmations"] == []
            found = await result("get_saga_budget")
            assert found["budget"]["in_flight"] == 1 and found["budget"]["spent"] == 960
            assert "3040 of 4000 core-hours left" in found["text"]
            panel = (await http.get("/api/claude/autonomy")).json()["saga"]
            [listed] = panel["unattended"]
            assert listed["attempt"] == parent["attempt"] and listed["job_id"] == "72412"
            assert panel["budget"]["budget"]["left"] == 3040

            # One at once: the helper refuses the next, with the operator's renewal.
            more = {"node_id": ts1, "geometry": "guess.xyz", "request_id": parent["request"],
                    "seed": seed}  # fmt: skip
            second = await result("prepare_saga_node_parent", **more)
            with anyio.fail_after(30):
                answer = await bridge.call(
                    "submit_prepared_job", {"server_id": "saga", "attempt": second["attempt"]}
                )
            text = answer.content[0].text
            assert "allows 1 node jobs at once and 1 are in flight" in text, text
            assert "set-budget 1 4000" in text and "reconnecting" not in text  # D342

            # D312e: Pause, Resume and Stop all: the person's, from the page only
            agent = {**ORIGIN, CLIENT_HEADER: AGENT}
            brakes = "/api/hpc-jobs/saga/"
            for path in ("pause", "resume", "stop-all"):
                assert (await http.post(brakes + path)).status_code == 403
                assert (await http.post(brakes + path, headers=agent)).status_code == 403
            assert (await http.get(brakes + "pause", headers=agent)).status_code == 403
            state = (await http.get(brakes + "pause")).json()
            assert state["paused"] is False and state["error"] is None
            assert [(j["attempt"], j["state"]) for j in state["jobs"]] == [
                (parent["attempt"], "submitted")
            ]
            response = await http.post(brakes + "pause", headers=ORIGIN)
            assert response.json() == {"paused": True}, response.text
            assert (await result("get_saga_budget"))["paused"] is True
            with anyio.fail_after(30):
                answer = await bridge.call(
                    "submit_prepared_job", {"server_id": "saga", "attempt": second["attempt"]}
                )
            assert "Saga jobs are paused" in answer.content[0].text, answer.content
            response = await http.post(brakes + "resume", headers=ORIGIN)
            assert response.json() == {"paused": False}, response.text

            # Stop: the page's own; neither the agent nor a request without origin.
            stop = f"/api/hpc-jobs/saga/attempts/{parent['attempt']}/stop"
            assert (await http.post(stop)).status_code == 403
            assert (await http.post(stop, headers=agent)).status_code == 403
            assert not calls.exists()
            # Slurm did not take the stop: said, and the job is not marked stopped, so the
            # panel's Stop stays enabled and pressing it again works.
            (tmp_path / "scancel-error").write_text(NO_SLURM)
            response = await http.post(stop, headers=ORIGIN)
            assert response.status_code == 409, response.text
            assert NO_SLURM in response.json()["detail"]
            assert "may still be running. Press Stop again" in response.json()["detail"]
            [job] = (await http.post(brakes + "stop-all", headers=ORIGIN)).json()["jobs"]
            assert job["outcome"] == "failed" and NO_SLURM in job["detail"]
            [listed] = (await http.get("/api/claude/autonomy")).json()["saga"]["unattended"]
            assert listed["stopped"] is None and not calls.exists()
            assert (await http.post(brakes + "resume", headers=ORIGIN)).is_success
            (tmp_path / "scancel-error").unlink()
            response = await http.post(stop, headers=ORIGIN)
            assert response.is_success, response.text
            assert response.json()["job_id"] == "72412"
            assert calls.read_text() == "72412\n"
            # Stop all pauses, then stops every unfinished job this computer follows on the
            # server, in any investigation, and says how each went.
            # (D320a: another investigation this computer knows, its folder holding only a watch)
            from chembook3d.api import hpc_jobs

            elsewhere = {"target": hpc_jobs._target("saga"), "investigation_id": "other-id",
                         "folder": str(tmp_path / "other"), "node_id": "n",
                         "input_name": "x.inp"}  # fmt: skip
            # Stop all goes oldest first; stamps have whole seconds, so a job followed in the
            # same second sorts by attempt. "f" * 32 sorts after every uuid4 hex, as it must.
            saga_watch.follow("f" * 32, elsewhere, "999")
            response = await http.post(brakes + "stop-all", headers=ORIGIN)
            assert response.is_success, response.text
            report = response.json()
            assert report["paused"] is True and report["pause_error"] is None
            first, other = report["jobs"]
            assert (first["attempt"], first["job_id"], first["outcome"]) == (
                parent["attempt"], "72412", "stopped"
            )  # fmt: skip
            assert first["name"] == "Saga parent of node TS1"
            assert (other["investigation"], other["outcome"]) == ("other", "failed")
            assert "no record" in other["detail"]
            assert calls.read_text() == "72412\n72412\n"
            assert (await http.get(brakes + "pause")).json()["paused"] is True
            assert (await http.post(brakes + "resume", headers=ORIGIN)).is_success
            stage = saga.root / parent["directory"].lstrip("/") / "submission"
            (stage / "guess.log").write_text(
                "Starting job 72412 on pilot-node on Saga at Tue Nov 24 09:00:00 CET 2026\n"
                "JobName: guess\nslurmstepd: *** JOB 72412 ON c1-2 CANCELLED AT noon ***\n",
                encoding="ascii",
            )
            [looked] = [
                e
                for e in await saga_watch.check(at_work.app, force=True)
                if e["attempt"] == parent["attempt"]
            ]
            assert looked["failure"]["class"] == "cancelled", looked
            assert looked["failure"]["retry"] is False
            assert "stopped by the person" in saga_watch.ended_text(looked)
            answer = await bridge.call("retry_saga_node_job", params)
            assert answer.is_error and "cancelled" in answer.content[0].text

            # Turning the switch off clears the tick; on again, it is unticked.
            off = {"on": False}
            assert (await http.put("/api/claude/autonomy", json=off, headers=ORIGIN)).is_success
            plain = {"on": True, "job_limit": 3600, "cloud": False}
            response = await http.put("/api/claude/autonomy", json=plain, headers=ORIGIN)
            assert response.json()["saga_jobs"] is False

    anyio.run(exercise)


@pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper uses Linux descriptors")
def test_saga_node_import_never_writes_part_of_a_file(at_work, saga, monkeypatch):
    """D304, T-SSH-58: steps 1-3 of the job match the node's seed geometry but its optimization
    and frequencies end elsewhere: the preview and the import are refused, and nothing, not
    even the marker, is written."""

    async def exercise():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=at_work.app), base_url=APP
        ) as http:
            bridge = Bridge(APP, http=http)

            async def result(name, **params):
                answer = await bridge.call(name, {"server_id": "saga", **params})
                assert not answer.is_error, answer.content
                return json.loads(answer.content[0].text)

            work = _enroll_saga(saga, install_helper=True)
            enable_saga_node(saga, SAGA_WORK, monkeypatch, sp=True)
            response = await http.post(
                "/api/nodes",
                json={"label": "TS1", "charge": 0, "multiplicity": 1, "role": "transition_state"},
                headers=ORIGIN,
            )
            ts1 = response.json()["id"]
            (work / "geometries/guess.xyz").write_text(
                "3\nwater guess\nO 0 0 0\nH 0.76 0.59 0\nH -0.76 0.59 0\n"
            )
            parent = await result(
                "prepare_saga_node_parent",
                node_id=ts1,
                geometry="guess.xyz",
                freeze=[[1, 2]],
                seed={"source": "built with build_ts_guess", "reason": "no frame fits"},
            )
            status, _ = await _review_saga_node(http, bridge, parent, True, ["B(1,2)"])
            assert status == "done"
            stage = saga.root / parent["directory"].lstrip("/") / "submission"
            write_completed_preopt(stage, "guess", "72412", [1, 2])
            modes = await result("inspect_preoptimization_modes", parent_attempt=parent["attempt"])
            child = await result(
                "prepare_ts_from_preoptimization",
                parent_attempt=parent["attempt"],
                mode_index=1,
                output_sha256=modes["output_sha256"],
                bonds=[{"atoms": [1, 2], "change": "breaks"}],
            )
            status, _ = await _review_saga_node(http, bridge, child, True, ["atoms 1 and 2 breaks"])
            assert status == "done"
            staged = saga.root / child["directory"].lstrip("/") / "submission"
            preopt_fixture.write_finished(
                staged, "guess-ts", "72413", preopt_fixture.moving_ts_text([1, 2])
            )
            parent_import = await result("import_saga_node_result", attempt=parent["attempt"])
            with at_work.app.state.investigation.sessions.begin() as db:
                for calculation_id in parent_import["calculation_ids"]:
                    level = db.get(LevelOfTheory, db.get(Calculation, calculation_id).level_id)
                    level.basis = "6-31G(D)"
            before = len(await _calculations(http, ts1))

            preview = await result(
                "import_saga_node_result", attempt=child["attempt"], preview=True
            )
            assert any("never writes part of a file (D304)" in b for b in preview["blockers"])
            assert any("differs from the node" in b for b in preview["blockers"])
            answer = await bridge.call(
                "import_saga_node_result", {"server_id": "saga", "attempt": child["attempt"]}
            )
            assert answer.is_error
            text = answer.content[0].text
            assert "step 4 (ts_optimization)" in text and "step 5 (frequency)" in text, text
            assert "Nothing was written" in text
            assert len(await _calculations(http, ts1)) == before
            folder = at_work.app.state.investigation.folder
            assert "verification" not in saga_records.load(folder, child["attempt"])

    anyio.run(exercise)


# ---------- T-ARC-03 archive to long-term storage through the keeper (D315) ----------

CLAUDE = {"x-chembook-client": "claude"}  # Claude's MCP server: this header, no Origin


def test_an_archive_run_through_the_keeper_lists_creates_new_files_and_applies(at_work, saga):
    from datetime import UTC, datetime

    from chembook3d.models import ArchiveRun

    work = saga.root / WORK.lstrip("/")
    water = gaussian_text.opt_freq(gaussian_text.WATER, gaussian_text.WATER)
    (work / "water.log").write_text(water, encoding="utf-8")
    (work / "water.gjf").write_text("#P Opt\n", encoding="utf-8")
    if sys.platform != "win32":
        (work / "water.lnk").symlink_to(work / "job.gjf")
    plan = at_work.post(
        "/api/remote/servers/saga/import", json={"paths": [f"{WORK}/water.log"]}, headers=ORIGIN
    ).json()
    node_id = at_work.post(f"/api/imports/{plan['token']}/commit", json={}).json()["node_id"]
    pc = gaussian_text.single_point(gaussian_text.WATER)
    staged = at_work.post(
        "/api/imports", params={"filename": "pc.log", "node_id": node_id}, content=pc.encode()
    ).json()
    commit = {"target_node_id": node_id, "origin_device": "laptop", "origin_path": "C:\\pc.log"}
    assert at_work.post(f"/api/imports/{staged['token']}/commit", json=commit).status_code == 200
    (saga.root / "nird" / "NS1").mkdir(parents=True)
    body = {"server_id": "saga", "location": "/nird/NS1"}

    # The plan lists only the outputs' own folder, for Claude too; names and sizes.
    before = len(saga.record.sftp_paths)
    found = at_work.post("/api/archive/plan", json=body, headers=CLAUDE)
    assert found.status_code == 200, found.text
    found = found.json()
    jobs = {j["folder"]: j for j in found["jobs"]}
    label = at_work.get(f"/api/nodes/{node_id}").json()["label"]
    folder = f"Ru/{label}/water"
    assert {f["name"] for f in jobs[folder]["files"]} == {"water.log", "water.gjf"}
    assert {c["name"] for c in jobs[folder]["choices"]} >= {"job.gjf", TS}
    if sys.platform != "win32":
        assert any("water.lnk" in w for w in jobs[folder]["warnings"])
    assert jobs[f"Ru/{label}/pc"]["files"][0]["source"] == "-"
    listed = set(saga.record.sftp_paths[before:])
    assert WORK in listed and "/cluster" not in listed
    assert at_work.post("/api/archive/plan", json=body).status_code == 403  # neither

    # Claude may not create the script while writing is off; the page may, never over a file.
    refused = at_work.post("/api/archive/runs", json=body, headers=CLAUDE)
    assert refused.status_code == 409 and "Write script in the Archive window" in refused.text
    taken = work / f"archive-Ru-{datetime.now(UTC):%Y%m%d}-1.sh"
    taken.write_text("theirs\n", encoding="utf-8")
    run = at_work.post("/api/archive/runs", json=body, headers=ORIGIN)
    assert run.status_code == 200, run.text
    run = run.json()
    assert run["script_path"] == f"{WORK}/{taken.stem}_v2.sh" and run["id"] == 1
    assert taken.read_text(encoding="utf-8") == "theirs\n"
    script = saga.root / run["script_path"].lstrip("/")
    assert "rsync -a --ignore-existing" in script.read_text(encoding="utf-8")
    assert at_work.get("/api/archive", headers=CLAUDE).json()["locations"] == {"saga": "/nird/NS1"}
    assert at_work.get("/api/archive").json()["runs"][0]["id"] == 1  # a page GET has no Origin

    # Outputs of this computer: Claude only through the go-ahead; the page by `place`.
    sent = at_work.post(f"/api/archive/runs/{run['id']}/outputs", headers=CLAUDE).json()
    assert sent["sent"] == [] and "Writing is off" in sent["refused"][0]["why"]
    sent = at_work.post(f"/api/archive/runs/{run['id']}/outputs", headers=ORIGIN).json()
    target = f"/nird/NS1/Ru/{label}/pc/pc.log"
    assert sent["sent"] == [target]
    assert (saga.root / target.lstrip("/")).read_text(encoding="utf-8") == pc
    again = at_work.post(f"/api/archive/runs/{run['id']}/outputs", headers=ORIGIN).json()
    assert again["sent"] == [] and again["there"] == [target]
    _allow(at_work)
    second = at_work.post("/api/archive/runs", json=body, headers=CLAUDE)
    assert second.status_code == 200, second.text
    assert second.json()["script_path"] == f"{WORK}/archive-Ru-{datetime.now(UTC):%Y%m%d}-2.sh"

    # The report beside the script (as the script writes it), read and applied by Claude.
    with at_work.app.state.investigation.sessions() as session:
        token = session.get(ArchiveRun, 1).token
        stored = session.get(ArchiveRun, 1).plan
    lines = [f"{archive_script.REPORT_HEADER} token={token} run=1"]
    for job in stored["jobs"]:
        for f in job["files"]:
            copy = saga.root / f"nird/NS1/{f['dst']}"
            source = copy if f["src"] == "-" else saga.root / f["src"].lstrip("/")
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            status = "present" if f["src"] == "-" else "copied"
            lines.append(
                "\t".join([job["folder"], status, f["src"], f["dst"], digest, digest, "1"])
            )
    (work / f"{taken.stem}_v2.report.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    checked = at_work.get(f"/api/archive/runs/{run['id']}/report", headers=CLAUDE).json()
    assert checked["counts"] == {"ready": 2, "skipped": 0, "applied": 0, "flagged": 0}
    applied = at_work.post(f"/api/archive/runs/{run['id']}/apply", headers=CLAUDE).json()
    assert applied["entry_id"] and len(applied["applied"]) == 2
    origins = {
        c["source_file"]["original_name"]: c["source_file"]
        for c in at_work.get(f"/api/nodes/{node_id}/calculations").json()
    }
    assert origins["water.log"]["origin_path"] == f"saga:/nird/NS1/{folder}/water.log"
    assert origins["water.log"]["archived_from"]["path"] == f"saga:{WORK}/water.log"
    history = at_work.get("/api/history").json()[0]
    assert (history["source"], history["undo"]) == ("claude", "archive")
    # Undo is the page's (the history's Undo), never Claude's.
    undo = f"/api/archive/applies/{applied['entry_id']}/undo"
    assert at_work.post(undo, headers=CLAUDE).status_code == 403
    assert at_work.post(undo, headers=ORIGIN).status_code == 200
