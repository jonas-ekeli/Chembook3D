"""Calculations handed to Claude Code cloud sessions (D93, T-CLOUD-*). A local bare repository
stands in for GitHub, `tests/fake_claude_cloud.py` for `claude --cloud`, and a second clone
pushing a branch for the cloud session."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from chembook3d import cloud_jobs, cloud_templates
from chembook3d.app import create_app
from chembook3d.investigation import DB_NAME

from .conftest import WATER
from .old_cloud_jobs import write_old_job

APP = "http://127.0.0.1:8765"
ORIGIN = {"origin": APP}
WS = "ws://127.0.0.1:8765"

FIXTURES = Path(__file__).parent / "fixtures"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture(autouse=True)
def git_config(tmp_path, monkeypatch):
    """Keep the user's own git settings out (as in test_sync.py)."""
    path = tmp_path / "gitconfig"
    path.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(path))


@pytest.fixture
def remote(tmp_path) -> Path:
    path = tmp_path / "remote.git"
    path.mkdir()
    git(path, "init", "-q", "--bare")
    git(path, "symbolic-ref", "HEAD", "refs/heads/main")
    return path


@pytest.fixture
def fake_claude(tmp_path, monkeypatch) -> Path:
    """`claude` as an installer leaves it (a .cmd file on Windows); returns its log file."""
    script = Path(__file__).with_name("fake_claude_cloud.py")
    folder = tmp_path / "bin"
    folder.mkdir()
    if sys.platform == "win32":
        path = folder / "claude.cmd"
        path.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        path = folder / "claude"
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        path.chmod(0o755)
    log = tmp_path / "fake-claude.log"
    monkeypatch.setenv("CHEMBOOK3D_CLAUDE", str(path))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    return log


@pytest.fixture
def app_client(tmp_path):
    with TestClient(create_app()) as client:
        response = client.post(
            "/api/investigations", json={"folder": str(tmp_path / "inv"), "name": "Metathesis"}
        )
        assert response.status_code == 200, response.text
        yield client


@pytest.fixture
def linked_client(app_client, remote):
    response = app_client.post("/api/sync/link", json={"url": str(remote)})
    assert response.status_code == 200, response.text
    return app_client


def folder_of(client) -> Path:
    return Path(client.get("/api/investigation").json()["folder"])


def new_node(client, label="TS1-2 guess", xyz=WATER, **fields) -> str:
    response = client.post("/api/nodes", json={"label": label, "xyz": xyz, **fields})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def new_job(client, name="TS1-2 guess", **choices) -> dict:
    """A cloud job as D318 allows: a CREST conformer search of a new node, written as a draft."""
    node = new_node(client, label=name, charge=0, multiplicity=1)
    response = client.post(
        "/api/conformer-search", json={"node_id": node, "where": "cloud", "start": False, **choices}
    )
    assert response.status_code == 200, response.text
    return response.json()["job"]


def cloud_pushes(remote: Path, tmp_path: Path, job_id: str, result: dict, extra=None) -> None:
    """What the cloud session does: outputs and result.json on a branch of its own."""
    work = tmp_path / "cloud"
    git(tmp_path, "clone", "-q", str(remote), str(work))
    git(work, "checkout", "-q", "-b", "claude/run-job-x1")
    outputs = work / "jobs" / job_id / "outputs" / "opt"
    outputs.mkdir(parents=True)
    shutil.copy(FIXTURES / "xtb" / "dvb_opt.out", outputs / "opt.out")
    (work / "jobs" / job_id / "result.json").write_text(json.dumps(result), encoding="utf-8")
    for relative, text in (extra or {}).items():
        (work / relative).parent.mkdir(parents=True, exist_ok=True)
        (work / relative).write_text(text, encoding="utf-8")
    git(work, "add", "-A")
    git(work, "-c", "user.name=c", "-c", "user.email=c@x", "commit", "-q", "-m", "results")
    git(work, "push", "-q", "origin", "claude/run-job-x1")


DONE = {
    "job": "",
    "status": "done",
    "summary": "Optimised with GFN2-xTB; normal termination.",
    "outputs": [{"file": "outputs/opt/opt.out", "program": "xtb"}],
}


def test_create_writes_the_job_folder(app_client):
    # T-CLOUD-01, FR-CLOUD-01, FR-CLOUD-16
    job = new_job(app_client)
    assert job["status"] == "draft" and job["state"] == "draft"
    assert job["id"].endswith("-ts1-2-guess-conformer-search")
    folder = Path(job["folder"])
    assert folder.parent == folder_of(app_client) / "jobs"
    text = (folder / "job.md").read_text(encoding="utf-8")
    assert "inputs/ts1-2-guess.xyz" in text and "charge 0, multiplicity 1" in text
    assert "GFN2-xTB" in text and "CREST" in text
    assert (folder / "inputs" / "ts1-2-guess.xyz").read_text(encoding="utf-8").startswith("3\n")
    again = new_job(app_client)
    assert again["id"] == job["id"] + "-2"
    listed = app_client.get("/api/jobs").json()
    assert [j["id"] for j in listed] == [job["id"], again["id"]]
    assert job["start_refused"] is None


def test_a_free_form_job_is_refused_with_what_to_use_instead(app_client):
    # T-CLOUD-11, FR-CLOUD-16, D318c: an xTB optimization brief, by the route and by the code
    node = new_node(app_client, charge=0, multiplicity=1)
    response = app_client.post(
        "/api/jobs",
        json={
            "name": "TS guess opt",
            "instructions": "GFN2-xTB optimisation with ALPB(toluene). Return opt.out.",
            "nodes": [{"node_id": node}],
        },
    )
    assert response.status_code == 422
    for words in ("conformer search", "on this computer", "optimization", "Scan path"):
        assert words in response.text
    folder = folder_of(app_client)
    with pytest.raises(cloud_jobs.CloudJobError, match="only a CREST conformer search"):
        cloud_jobs.create_job(folder, "x", "run xtb", [], "Metathesis")
    with pytest.raises(cloud_jobs.CloudJobError, match="only a CREST conformer search"):
        cloud_jobs.create_job(folder, "x", "run xtb", [], "Metathesis", {"kind": "scan_path"})
    assert not (folder / "jobs").exists() or not list((folder / "jobs").iterdir())
    # the cloud scan path route is gone with the dialog's send
    assert app_client.post("/api/scan-paths", json={}).status_code in (404, 405)


def test_other_web_pages_cannot_create_or_start(app_client):
    # T-CLOUD-06: a browser names its page's origin; Claude's MCP server sends none
    job = new_job(app_client)
    # D312c: nor a page on this computer at another port than the app's.
    for origin in ("https://example.com", "http://127.0.0.1:5173"):
        evil = {"Origin": origin}
        response = app_client.post(
            "/api/jobs", json={"name": "x", "instructions": "run"}, headers=evil
        )
        assert response.status_code == 403
        assert app_client.post(f"/api/jobs/{job['id']}/start", headers=evil).status_code == 403
        assert app_client.post(f"/api/jobs/{job['id']}/fetch", headers=evil).status_code == 403
    page = {"Origin": "http://127.0.0.1"}  # the test client's port is 80
    made = app_client.post("/api/jobs", json={"name": "y", "instructions": "r"}, headers=page)
    assert made.status_code == 422 and "conformer search" in made.text  # D318c


def test_start_needs_github(app_client, fake_claude):
    # T-CLOUD-02
    job = new_job(app_client)
    response = app_client.post(f"/api/jobs/{job['id']}/start")
    assert response.status_code == 422 and "not linked" in response.text
    assert not fake_claude.exists()
    assert app_client.get(f"/api/jobs/{job['id']}").json()["status"] == "draft"


def test_start_needs_claude_code(linked_client, monkeypatch, tmp_path):
    monkeypatch.setenv("CHEMBOOK3D_CLAUDE", str(tmp_path / "missing" / "claude"))
    job = new_job(linked_client)
    response = linked_client.post(f"/api/jobs/{job['id']}/start")
    assert response.status_code == 422 and "not installed" in response.text


def test_round_trip_through_a_cloud_session(linked_client, remote, fake_claude, tmp_path):
    # T-CLOUD-03, T-CLOUD-04, FR-CLOUD-02…05
    client = linked_client
    folder = folder_of(client)
    job = new_job(client)
    job_id = job["id"]
    started = client.post(f"/api/jobs/{job_id}/start")
    assert started.status_code == 200, started.text
    out = started.json()
    assert out["status"] == "running"
    assert out["session_id"] == "session_01FakeCloudJob42"
    assert out["session_url"].startswith("https://claude.ai/code/session_01FakeCloudJob42")
    # claude --cloud ran in the investigation folder with only the job in its task
    call = json.loads(fake_claude.read_text(encoding="utf-8").splitlines()[0])
    assert call["args"] == ["--permission-mode", "auto", "--cloud", cloud_jobs.task_text(job_id)]
    assert call["tty"]  # without a terminal, Claude Code creates no cloud session
    assert Path(call["cwd"]).resolve() == folder.resolve()
    # GitHub has the job and the cloud files, in one commit that leaves the database alone
    pushed = git(remote, "show", "--name-only", "--format=", "main").split()
    assert f"jobs/{job_id}/job.md" in pushed and f"jobs/{job_id}/inputs/ts1-2-guess.xyz" in pushed
    assert set(pushed) >= {
        cloud_templates.SETUP_SCRIPT,
        cloud_templates.INSTRUCTIONS,
        cloud_templates.SETTINGS,
    }
    assert DB_NAME not in pushed
    assert all(p.startswith(("jobs/", ".claude/")) for p in pushed)
    assert git(folder, "status", "--porcelain", "--", DB_NAME).strip()  # left for the next sync
    # A second start does not start a second session
    again = client.post(f"/api/jobs/{job_id}/start")
    assert again.status_code == 422 and "already running" in again.text

    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "running"
    cloud_pushes(
        remote,
        tmp_path,
        job_id,
        {**DONE, "job": job_id},
        extra={DB_NAME: "touched", f"jobs/{job_id}/notes.txt": "x"},
    )
    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["status"] == "finished"
    assert status["result_branch"] == "origin/claude/run-job-x1"
    assert status["result"]["summary"].startswith("Optimised")

    fetched = client.post(f"/api/jobs/{job_id}/fetch")
    assert fetched.status_code == 200, fetched.text
    result = fetched.json()
    local = folder / "jobs" / job_id / "outputs" / "opt" / "opt.out"
    assert result["files"] == [str(local)]
    assert local.read_bytes() == (FIXTURES / "xtb" / "dvb_opt.out").read_bytes()
    assert (folder / "jobs" / job_id / "result.json").is_file()
    assert result["changed_outside_job"] == [DB_NAME]  # reported, never copied
    assert result["skipped"] == [f"jobs/{job_id}/notes.txt"]
    assert not (folder / "jobs" / job_id / "notes.txt").exists()
    assert (folder / DB_NAME).read_bytes() != b"touched"
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "fetched"

    # The output imports like any other xTB output
    staged = client.post("/api/imports/from-path", json={"path": result["files"][0]})
    assert staged.status_code == 200, staged.text
    assert staged.json()["program"] == "xTB"


def test_a_failed_launch_says_why_and_can_be_retried(
    linked_client, remote, fake_claude, monkeypatch
):
    # T-CLOUD-05
    job = new_job(linked_client)
    monkeypatch.setenv("FAKE_CLAUDE_CLOUD", "fail")
    out = linked_client.post(f"/api/jobs/{job['id']}/start").json()
    assert out["status"] == "launch_failed"
    assert "organization UUID" in out["launch_error"] and "\x1b" not in out["launch_error"]
    assert "--cloud" in out["launch_error"]  # how to start it in a terminal instead
    pushed = git(remote, "rev-parse", "main")
    monkeypatch.delenv("FAKE_CLAUDE_CLOUD")
    out = linked_client.post(f"/api/jobs/{job['id']}/start").json()
    assert out["status"] == "running" and out["launch_error"] is None
    assert len(fake_claude.read_text(encoding="utf-8").splitlines()) == 2
    assert git(remote, "rev-parse", "main") == pushed  # the job went to GitHub only once


@pytest.fixture
def local_client(tmp_path, remote):
    """The app as the browser on this computer reaches it (the Claude panel needs that)."""
    app = create_app()
    with TestClient(app, base_url=APP, client=("127.0.0.1", 50000)) as client:
        response = client.post(
            "/api/investigations", json={"folder": str(tmp_path / "inv"), "name": "Metathesis"}
        )
        assert response.status_code == 200, response.text
        assert client.post("/api/sync/link", json={"url": str(remote)}).status_code == 200
        yield client


def test_a_question_stays_until_answered(monkeypatch):
    # A terminal redrawing itself (Windows does when the panel resizes it) answers nothing;
    # this let a start report "starting" while the question was on screen.
    monkeypatch.setattr(cloud_jobs, "LAUNCH_QUIET", 0.05)
    run = cloud_jobs.Launch("J", screen="Quick safety check")
    run.last_output -= 1
    assert run.waiting
    run.last_output = time.monotonic()  # redrawn
    assert run.waiting
    run.answer("\x1b[?1;2c")  # the panel's terminal reporting itself, not the user
    run.answer("\x1b[24;80R")
    run.answer("\x1b[I")  # the panel taking focus
    run.answer("\x1b]11;rgb:0000/0000/0000\x1b\\")
    assert run.waiting
    run.answer("\r")
    assert not run.waiting
    run.last_output -= 1  # still again: the next question
    assert run.waiting
    run.session_id = "session_01X"
    assert not run.waiting


def test_a_question_is_answered_in_the_claude_panel(local_client, fake_claude, monkeypatch):
    # T-CLOUD-08: the app answers nothing itself; the user answers in the panel
    client = local_client
    monkeypatch.setattr(cloud_jobs, "LAUNCH_QUIET", 0.5)
    monkeypatch.setenv("FAKE_CLAUDE_CLOUD", "ask")
    job = new_job(client)
    out = client.post(f"/api/jobs/{job['id']}/start").json()
    assert out["status"] == "waiting_for_answer", out
    assert "Accessing workspace:" in out["question"]  # words kept apart
    out = client.get(f"/api/jobs/{job['id']}", params={"wait": 0.3, "refresh": False}).json()
    assert out["status"] == "waiting_for_answer"
    (waiting,) = client.get("/api/claude/launches").json()
    assert waiting["job_id"] == job["id"] and waiting["name"] == "TS1-2 guess conformer search"
    assert "trust this folder" in waiting["screen"]
    # Only the app's page may answer (Claude's requests carry no origin)
    view = f"/api/claude/launches/{job['id']}/view"
    assert client.post(view).status_code == 403
    assert client.post(view, headers={"origin": "http://x.example"}).status_code == 403
    token = client.post(view, headers=ORIGIN).json()["token"]
    url = f"{WS}/api/claude/launch-view?token={token}&rows=20&cols=80"
    with client.websocket_connect(url, headers=ORIGIN) as ws:
        seen = ""
        while "trust this folder" not in seen:
            message = ws.receive_json()
            assert message["type"] == "output"
            seen += message["data"]
        ws.send_text(json.dumps({"type": "input", "data": "\r"}))
        while (message := ws.receive_json())["type"] == "output":
            pass
        # The link with or without `?from=cli…`: on Windows the id can arrive a chunk before it.
        assert message["type"] == "named"
        assert message["url"].startswith("https://claude.ai/code/session_01FakeCloudJob42")
    out = client.get(f"/api/jobs/{job['id']}", params={"refresh": False}).json()
    assert out["status"] == "running" and out["session_id"] == "session_01FakeCloudJob42"
    assert client.get("/api/claude/launches").json() == []
    assert client.post(view, headers=ORIGIN).status_code == 404  # nothing left to answer
    # a token works once
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(url, headers=ORIGIN):
            pass


def test_a_launch_that_names_no_session_is_stopped(linked_client, fake_claude, monkeypatch):
    monkeypatch.setattr(cloud_jobs, "LAUNCH_QUIET", 0.2)
    monkeypatch.setattr(cloud_jobs, "LAUNCH_GIVE_UP", 1.0)
    monkeypatch.setenv("FAKE_CLAUDE_CLOUD", "ask")
    job = new_job(linked_client)
    linked_client.post(f"/api/jobs/{job['id']}/start")
    out = linked_client.get(f"/api/jobs/{job['id']}", params={"wait": 10, "refresh": False})
    out = out.json()
    assert out["status"] == "launch_failed", out
    assert "waiting for an answer" in out["launch_error"]
    assert "Claude panel" in out["launch_error"]


def test_a_launch_that_keeps_following_the_session(linked_client, fake_claude, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_CLOUD", "attach")
    job = new_job(linked_client)
    out = linked_client.post(f"/api/jobs/{job['id']}/start").json()
    assert out["status"] == "running" and out["launcher_running"]
    assert out["session_id"] == "session_01FakeCloudJob42"


def test_launch_command_for_a_terminal():
    command = cloud_jobs.launch_command("claude", Path("inv"), "2026-10-05-ts-scan")
    assert "--cloud" in command and cloud_jobs.task_text("2026-10-05-ts-scan") in command


def test_waiting_gives_up_after_the_time_asked(linked_client, fake_claude, monkeypatch):
    monkeypatch.setattr(cloud_jobs, "POLL_EVERY", 0.05)
    job = new_job(linked_client)
    linked_client.post(f"/api/jobs/{job['id']}/start")
    out = linked_client.get(f"/api/jobs/{job['id']}", params={"wait": 0.3}).json()
    assert out["status"] == "running" and out["fetch_error"] is None
    assert linked_client.get(f"/api/jobs/{job['id']}", params={"wait": 301}).status_code == 422


def test_a_newer_version_on_github_stops_the_start(linked_client, remote, fake_claude, tmp_path):
    # T-CLOUD-02: the job is never pushed over changes from another computer
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(remote), str(other))
    (other / "readme.txt").write_text("x", encoding="utf-8")
    git(other, "add", "-A")
    git(other, "-c", "user.name=o", "-c", "user.email=o@x", "commit", "-q", "-m", "other")
    git(other, "push", "-q", "origin", "main")
    job = new_job(linked_client)
    response = linked_client.post(f"/api/jobs/{job['id']}/start")
    assert response.status_code == 422 and "newer version" in response.text
    assert not fake_claude.exists()


def test_cloud_settings_keep_what_is_there():
    # T-CLOUD-07
    existing = json.dumps({"model": "opus", "hooks": {"Stop": [{"hooks": []}]}})
    text = cloud_templates.settings_text(existing)
    settings = json.loads(text)
    assert settings["model"] == "opus" and "Stop" in settings["hooks"]
    (entry,) = settings["hooks"]["SessionStart"]
    assert entry["hooks"][0]["command"] == cloud_templates.HOOK_COMMAND
    assert cloud_templates.settings_text(text) == text  # added once
    assert json.loads(cloud_templates.settings_text("not json"))["hooks"]["SessionStart"]


def test_setup_script_is_pinned_and_only_runs_in_the_cloud(tmp_path):
    # T-CLOUD-07
    text = cloud_templates.SETUP_TEXT
    assert cloud_templates.XTB_SHA256 in text and cloud_templates.CREST_SHA256 in text
    # D318: the g-xTB build is pinned as the app pins it, and fetched only for a job that needs it
    assert cloud_templates.GXTB_SHA256 in text and cloud_templates.GXTB_URL in text
    assert "needs_gxtb" in text and "GXTB_XTB" in text
    assert "sha256sum -c" in text and 'CLAUDE_CODE_REMOTE:-}" != "true"' in text
    assert "\r" not in text
    if sys.platform != "win32" and shutil.which("bash"):
        script = tmp_path / "setup-tools.sh"
        script.write_text(text, encoding="utf-8", newline="\n")
        subprocess.run(["bash", "-n", str(script)], check=True)
        env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}  # not a cloud session
        done = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
        assert done.returncode == 0 and done.stdout == ""
        assert not (tmp_path / ".local").exists()


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("jobs/J/outputs/opt/opt.out", True),
        ("jobs/J/result.json", True),
        ("jobs/J/outputs", False),
        ("jobs/J/job.md", False),
        ("jobs/J/inputs/a.xyz", False),
        ("jobs/K/outputs/a.out", False),
        ("investigation.sqlite", False),
        ("jobs/J/outputs/a:b.out", False),
        ("jobs/J/outputs/trailing. ", False),
    ],
)
def test_only_outputs_and_the_result_are_copied(path, allowed):
    assert (cloud_jobs._safe_output("J", path) is not None) is allowed


@pytest.mark.parametrize(
    "printed",
    [
        "Created cloud session: x\nSession ID: session_01AbCdEf12\nView: https://claude.ai/code/session_01AbCdEf12?from=cli",
        '{"ok":true,"session_id":"session_01AbCdEf12","url":"https://claude.ai/code/session_01AbCdEf12"}',
        "\x1b[2mView: \x1b[0mhttps://claude.ai/code/session_01AbCdEf12",
        # Windows' ConPTY moves the cursor instead of starting a new line
        "\x1b[2;1HSession ID: session_01AbCdEf12\x1b[3;1HView: \x1b]8;;"
        "https://claude.ai/code/session_01AbCdEf12\x1b\\https://claude.ai/code/"
        "session_01AbCdEf12\x1b]8;;\x1b\\\x1b[4;1HResume with",
    ],
)
def test_the_session_is_read_from_what_claude_prints(printed):
    session, url = cloud_jobs.find_session(printed)
    assert session == "session_01AbCdEf12"
    assert url.startswith("https://claude.ai/code/session_01AbCdEf12")


def test_the_task_is_safe_on_a_windows_command_line():
    task = cloud_jobs.task_text("2026-10-05-ts-guess-opt")
    assert not set(task) & set('&|<>^%"!()')
    with pytest.raises(cloud_jobs.CloudJobError):
        cloud_jobs.task_text("2026-10-05-x & calc")


def test_the_cloud_instructions_name_the_repository(tmp_path):
    # T-CLOUD-09: a session given an uploaded folder has no origin, so it is told where to push
    folder = tmp_path / "inv"
    folder.mkdir()
    git(folder, "init", "-q")
    git(folder, "remote", "add", "origin", "https://jonas:ghp_secret@github.com/jonas/rucaac.git")
    cloud_jobs.write_cloud_files(folder)
    text = (folder / cloud_templates.INSTRUCTIONS).read_text(encoding="utf-8")
    assert "git remote add origin https://github.com/jonas/rucaac.git" in text
    assert "ghp_secret" not in text and "@REPOSITORY@" not in text
    assert cloud_templates.github_https("git@github.com:a/b.git") == "https://github.com/a/b.git"
    assert cloud_templates.github_https("https://gitlab.com/a/b.git") is None


def test_an_uploaded_folder_is_flagged_and_the_session_can_be_asked_to_push(
    linked_client, fake_claude, monkeypatch
):
    # T-CLOUD-10: the Claude GitHub App is not set up, so Claude Code uploads the folder
    client = linked_client
    draft = new_job(client, name="Draft")
    response = client.post(f"/api/jobs/{draft['id']}/message", json={"text": "Push again"})
    assert response.status_code == 422 and "no cloud session" in response.text
    monkeypatch.setenv("FAKE_CLAUDE_CLOUD", "upload")
    job = new_job(client)
    out = client.post(f"/api/jobs/{job['id']}/start").json()
    assert out["status"] == "running" and out["uploaded"] is True
    assert "Claude GitHub App" in out["warning"]
    response = client.post(
        f"/api/jobs/{job['id']}/message", json={"text": 'Push again & say "done" | 100%'}
    )
    assert response.status_code == 200, response.text
    assert response.json()["sent"] is True
    sent = [json.loads(line) for line in fake_claude.read_text(encoding="utf-8").splitlines()]
    assert {
        "message": 'Push again & say "done" | 100%',
        "session": "session_01FakeCloudJob42",
    } in sent
    monkeypatch.setenv("FAKE_CLAUDE_CLOUD", "fail")
    response = client.post(f"/api/jobs/{job['id']}/message", json={"text": "Push again"})
    assert response.status_code == 422 and "Session not found" in response.text


def test_job_list_looks_up_results_in_a_fixed_number_of_git_calls(tmp_path, monkeypatch):
    """Listing jobs used a git call per job and branch: with 52 jobs and 55 branches that took
    minutes on Windows, the app's checks piled up, and the tab lost its connections."""
    from chembook3d import sync

    folder = tmp_path / "inv"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    git(folder, "config", "user.email", "t@example.org")
    git(folder, "config", "user.name", "T")
    ids = [f"2026-10-0{n}-job-{n}" for n in range(1, 6)]
    (folder / "README").write_text("x", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "base")

    def branch(name: str, files: dict[str, str], when: str) -> None:
        git(folder, "checkout", "-q", "-b", name, "main")
        for path, text in files.items():
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        git(folder, "add", "-A")
        env = {"GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when}
        subprocess.run(
            ["git", "commit", "-q", "-m", name],
            cwd=folder,
            check=True,
            env={**os.environ, **env},
        )
        git(folder, "checkout", "-q", "main")

    result = "jobs/{}/result.json"
    branch("older", {result.format(ids[0]): '{"summary": "old"}'}, "2026-10-01T10:00:00+00:00")
    branch("newer", {result.format(ids[0]): '{"summary": "new"}'}, "2026-10-02T10:00:00+00:00")
    branch("broken", {result.format(ids[1]): "not json"}, "2026-10-03T10:00:00+00:00")
    branch("folder", {f"jobs/{ids[2]}/result.json/x": "a folder"}, "2026-10-03T11:00:00+00:00")
    for n in range(20):  # branches with no result at all
        branch(f"other-{n}", {f"notes/{n}.txt": "x"}, "2026-10-04T10:00:00+00:00")

    calls = []
    run = sync._run
    monkeypatch.setattr(sync, "_run", lambda *a, **k: calls.append(a[1][0]) or run(*a, **k))
    refs = cloud_jobs._results_on_branches(folder, ids)
    assert [r for r, _ in refs[ids[0]]] == ["refs/heads/newer", "refs/heads/older"]
    assert [r for r, _ in refs[ids[1]]] == ["refs/heads/broken"]
    assert refs[ids[2]] == [] and refs[ids[3]] == [] and refs[ids[4]] == []
    results = cloud_jobs._read_results(
        folder, {j: found[0][0] for j, found in refs.items() if found}
    )
    assert results[ids[0]]["summary"] == "new"
    assert results[ids[1]]["status"] == "unreadable"
    assert len(calls) == 3  # for-each-ref, cat-file --batch-check, cat-file --batch
    # One job alone gives the same as before
    assert cloud_jobs._result_refs(folder, ids[0]) == refs[ids[0]]
    assert cloud_jobs._read_result(folder, "refs/heads/older", ids[0])["summary"] == "old"


def test_a_conformer_search_cloud_job_holds_the_choices_and_its_ensemble_imports(
    linked_client, remote, fake_claude, tmp_path
):
    # T-CLOUD-11, FR-CLOUD-16: GFN2-xTB with a solvent, then g-xTB; the setup installs CREST
    client = linked_client
    node = new_node(client, label="TS guess", charge=-1, multiplicity=2)
    plan = client.get("/api/conformer-search/plan", params={"node_id": node}).json()
    assert [(w["value"], w["available"]) for w in plan["where"]][1] == ("cloud", True)
    folder = folder_of(client)
    made = client.post(
        "/api/conformer-search",
        json={"node_id": node, "level": "gfn2", "window": 5, "where": "cloud", "start": False},
    )
    assert made.status_code == 200, made.text
    job = made.json()["job"]
    record = json.loads((folder / "jobs" / job["id"] / "job.json").read_text(encoding="utf-8"))
    assert record["kind"] == "conformer_search" and record["node_id"] == node
    assert record["conformer_search"] == {
        "level": "gfn2",
        "level_label": "GFN2-xTB",
        "level_text": "GFN2-xTB, gas phase",
        "solvent": None,
        "solvent_note": "The node's level has no implicit solvent: the search runs in gas phase.",
        "charge": -1,
        "multiplicity": 2,
        "window": 5.0,
    }
    brief = (folder / "jobs" / job["id"] / "job.md").read_text(encoding="utf-8")
    assert "--gfn2 --chrg -1 --uhf 1 --ewin 5 -T $(nproc)" in brief
    assert "crest_conformers.xyz" in brief and "crest.energies" in brief and "crest.out" in brief
    assert "GFN2-xTB, gas phase" in brief and "Charge -1, multiplicity 2" in brief
    assert not record["needs_gxtb"]

    # g-xTB: the brief gives the TOML level, and the job asks the setup for the g-xTB build
    second = client.post(
        "/api/conformer-search", json={"node_id": node, "level": "gxtb", "where": "cloud"}
    )
    assert second.status_code == 200, second.text
    job = second.json()["job"]
    assert job["status"] == "running" and second.json()["start_error"] is None
    text = (folder / "jobs" / job["id"] / "job.json").read_text(encoding="utf-8")
    assert '"needs_gxtb": true' in text  # what the setup script greps for
    brief = (folder / "jobs" / job["id"] / "job.md").read_text(encoding="utf-8")
    assert "--input gxtb.toml" in brief and 'flags = "--gxtb"' in brief and "$GXTB_XTB" in brief
    assert "--gfn2" not in brief
    pushed = git(remote, "show", "--name-only", "--format=", "main").split()
    assert cloud_templates.SETUP_SCRIPT in pushed
    pushed_setup = git(remote, "show", f"main:{cloud_templates.SETUP_SCRIPT}")
    assert (
        cloud_templates.CREST_SHA256 in pushed_setup and cloud_templates.GXTB_SHA256 in pushed_setup
    )

    # the result comes back through the CREST import preview (FR-IMP-10)
    ensemble = (FIXTURES / "crest" / "crest_conformers.xyz").read_text(encoding="utf-8")
    assert client.get(f"/api/jobs/{job['id']}/ensemble").status_code == 422  # not fetched yet
    cloud_pushes(
        remote,
        tmp_path,
        job["id"],
        {**DONE, "job": job["id"]},
        extra={f"jobs/{job['id']}/outputs/crest_conformers.xyz": ensemble},
    )
    assert client.post(f"/api/jobs/{job['id']}/fetch").status_code == 200
    got = client.get(f"/api/jobs/{job['id']}/ensemble")
    # git may check the file out with CRLF on Windows; the import reads either
    assert got.status_code == 200 and got.text.replace("\r\n", "\n") == ensemble
    staged = client.post(
        "/api/imports", params={"filename": "TS guess CREST.xyz"}, content=got.content
    )
    assert staged.status_code == 200 and staged.json()["ensemble"]["conformers"]
    # a job that is not a conformer search has no ensemble, and one made before D318 (xTB or a
    # scan path) is listed but cannot be started or restarted, whatever its state (A233-6)
    old = write_old_job(folder, "Old xTB optimization")
    assert "not a conformer search" in client.get(f"/api/jobs/{old['id']}/ensemble").text
    listed = {j["id"]: j for j in client.get("/api/jobs", params={"detail": True}).json()}
    assert listed[old["id"]]["start_refused"] and listed[job["id"]]["start_refused"] is None
    for kind, state in ((None, "draft"), ("scan_path", "draft"), ("scan_path", "started")):
        made = write_old_job(folder, "Old", kind, state)
        refused = client.post(f"/api/jobs/{made['id']}/start")
        assert refused.status_code == 422 and "made before D318" in refused.text
        assert "node's menu" in refused.text
    assert not fake_claude.read_text(encoding="utf-8").count(old["id"])  # nothing was launched
    assert cloud_jobs.read_job(folder, old["id"])["state"] == "draft"
