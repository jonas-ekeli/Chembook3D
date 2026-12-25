"""D272g (T-SSH-45): the app follows Claude's Saga jobs and wakes Claude only when one ends.

The watcher's reads on the fake Saga are in `tests/test_remote.py`
(`test_saga_watcher_follows_the_agents_node_jobs`); these tests cover the stop check, the hook
and the keeper without a server."""

import asyncio
import base64
import hashlib
import io
import json
import secrets
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from chembook3d import investigation as inv
from chembook3d import (
    keep_going,
    saga_carry,
    saga_handover,
    saga_lease,
    saga_push,
    saga_records,
    saga_watch,
)
from chembook3d.api import hpc_jobs
from chembook3d.models import Calculation, Node
from chembook3d.remote import client, keeper, saga_access, saga_verify, servers
from chembook3d.sync import SyncStatus
from tests import preopt_fixture
from tests.test_claude_panel import ORIGIN, local  # noqa: F401 - the fixture

HOOK = {"X-Chembook-Client": "claude-stop"}
ON = {"on": True, "job_limit": 3600, "cloud": False}
CHECK = "/api/claude/stop-check"
ATTEMPT = "ab" * 16


def _follow(local, attempt: str = ATTEMPT, kind: str = "parent") -> dict:  # noqa: F811
    folder = local.app.state.investigation.folder
    servers.save([servers.Server("saga", "Saga", "saga.sigma2.no", 22, "me")])
    record = {
        "server_id": "saga",
        "target": ["saga.sigma2.no", 22, "me"],
        "folder": str(folder),
        "investigation_id": "inv",
        "node_id": "n1",
        "node_label": "TS1",
        "kind": kind,
        "input_name": "guess.inp",
    }
    saga_watch.follow(attempt, record, "72412")
    [entry] = [e for e in saga_watch.entries(folder) if e["attempt"] == attempt]
    return entry


def test_saga_jobs_are_waited_for_without_an_age_limit():
    old = {"id": "s", "name": "Saga parent of node TS1", "status": "queued", "started_by": "claude"}
    old["created"] = "2026-01-01T00:00:00+00:00"  # weeks in the queue: still followed
    ended = {**old, "id": "t", "status": "“X” completed"}
    found = keep_going.claude_jobs([], [], [old, ended])
    assert set(found) == {("saga", "s")}
    assert found[("saga", "s")].text() == "Saga parent of node TS1 (queued)"


def test_only_saga_jobs_running_means_wait_without_waking_claude(local, monkeypatch):  # noqa: F811
    """D272g: while only Saga jobs run the check answers "wait" (Claude is not woken to hear they
    still run); once one ends Claude is told what the app saw, once."""
    monkeypatch.setattr(keep_going, "WAIT", 0.3)
    monkeypatch.setattr(keep_going, "LOCAL_EVERY", 0.05)
    entry = _follow(local)
    assert local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()["decision"] == "stop"
    local.put("/api/claude/autonomy", json=ON, headers=ORIGIN)
    answer = local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()
    assert answer == {"decision": "wait", "reason": None}
    out = local.get("/api/claude/autonomy").json()["saga"]
    assert out["following"] == 1 and out["running"] == 0 and out["next_check"]

    monkeypatch.setattr(keep_going, "WAIT", 30.0)

    def end_later() -> None:
        time.sleep(0.4)
        saga_watch.update(
            entry,
            state="ended",
            ending="completed",
            imported={"calculation_ids": ["c1", "c2"], "node_id": "n1"},
        )

    threading.Thread(target=end_later).start()
    answer = local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()
    assert answer["decision"] == "block", answer
    reason = answer["reason"]
    assert "Saga parent of node TS1 (Slurm 72412) ended: imported" in reason
    assert "calculations c1, c2" in reason
    assert "a TS guess, unchecked" in reason
    assert reason.count("\n") == 1  # A222: one line for the job, one for the guide
    assert saga_watch.unreported(local.app.state.investigation.folder) == []
    assert local.get("/api/claude/autonomy").json()["saga"]["following"] == 0


def test_a_running_saga_job_with_progress_is_still_waited_for(local, monkeypatch):  # noqa: F811
    """A running job's line from its output (D303c) stays beside its state: with it inside the
    status, a running job no longer counted as under way, so the stop check let the turn end,
    wait_for_jobs answered at once and Claude was never woken when the jobs ended."""
    monkeypatch.setattr(keep_going, "WAIT", 0.3)
    monkeypatch.setattr(keep_going, "LOCAL_EVERY", 0.05)
    entry = _follow(local)
    progress = "optimization step 9 of 150; last SCF energy -2045.604548 Eh"
    saga_watch.update(entry, state="running", progress=progress)
    folder = local.app.state.investigation.folder
    [listed] = saga_watch.jobs(folder)
    assert listed["status"] == "running" and listed["progress"] == progress
    [job] = keep_going.claude_jobs([], [], [listed]).values()
    assert job.text() == f"Saga parent of node TS1 (running: {progress})"

    local.put("/api/claude/autonomy", json=ON, headers=ORIGIN)
    answer = local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()
    assert answer == {"decision": "wait", "reason": None}
    real_wait = keep_going.wait_for_jobs

    async def short_wait(*args, **kwargs):  # Claude's own wait, cut to a moment
        return await real_wait(*args, **{**kwargs, "wait": 0.2})

    monkeypatch.setattr(keep_going, "wait_for_jobs", short_wait)
    waited = local.get("/api/claude/wait", params={"minutes": 1}).json()
    assert waited["running"] == [job.text()] and waited["waited_minutes"] >= 0
    assert waited["next"].startswith("Still running")
    out = local.get("/api/claude/autonomy").json()["saga"]
    assert out["following"] == 1 and out["running"] == 1


def test_a_saga_job_that_ended_between_turns_is_told_at_the_next_stop(local):  # noqa: F811
    local.put("/api/claude/autonomy", json=ON, headers=ORIGIN)
    entry = _follow(local, kind="child")
    saga_watch.update(entry, state="ended", ending="timed_out", evidence="DUE TO TIME LIMIT")
    answer = local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()
    assert answer["decision"] == "block"
    assert "Saga TS child of node TS1 (Slurm 72412) hit its wall-time limit" in (answer["reason"])
    assert "never resubmit" in answer["reason"]
    again = local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()
    assert again == {"decision": "block", "reason": keep_going.GOAL_CHECK}  # told once


def test_what_claude_is_told_names_the_next_step():
    base = {"attempt": ATTEMPT, "node_id": "n1", "node_label": "TS1", "job_id": "7"}
    failed = saga_watch.ended_text({**base, "ending": "completed", "import_error": "Pick one."})
    assert "import failed: Pick one. Use import_saga_node_result" in failed
    sp = {**base, "kind": "sp", "ending": "completed", "imported": {"calculation_ids": ["c1"]}}
    unverified = {
        "reason": "Single point on TS1: not verified (SCF did not converge)",
        "follow_up": hpc_jobs._verdict_follow_up(
            ATTEMPT, {}, {"kind": "single point", "verified": False}
        ),
    }
    told = saga_watch.ended_text({**sp, "verification": unverified})
    assert "Single point on TS1: not verified (SCF did not converge). Next: Tell the person" in told
    assert "ended, cause unknown" in saga_watch.ended_text({**base, "ending": "unknown"})
    failure = {"class": "node_failure", "evidence": "e", "retry": False}  # D337
    lost = saga_watch.ended_text({**base, "ending": "node_failure", "failure": failure})
    assert "nobody cancelled it" in lost and "the person's call" in lost and "not retried" in lost
    assert "the person's call" in hpc_jobs._failure_follow_up(failure)


def test_the_hook_asks_again_while_the_app_says_wait(monkeypatch, capsys):
    answers = iter(
        [{"decision": "wait"}, {"decision": "wait"}, {"decision": "block", "reason": "r"}]
    )
    asked = []

    def post(url, **kwargs):
        asked.append(url)
        return SimpleNamespace(is_success=True, json=lambda: next(answers))

    monkeypatch.setattr("httpx.post", post)
    monkeypatch.setattr(keep_going, "AGAIN_AFTER", 0.0)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s"})))
    keep_going.hook_main(["--url", "http://127.0.0.1:8765"])
    assert len(asked) == 3
    assert json.loads(capsys.readouterr().out) == {"decision": "block", "reason": "r"}
    # the hook outlasts a followed job: queued to the last, then running for its wall time
    assert keep_going.HOOK_TIMEOUT > saga_watch.STALE + 2 * saga_watch.MAX_HOURS * 3600
    assert keep_going.HOOK_TIMEOUT * 1000 < 2**31  # past it Claude Code may end the hook at once


def _look(monkeypatch, record: dict, log, slurm=lambda: "UNKNOWN"):
    """`check_one` without a server: the attempt's record, its receipt and its wrapper log, which
    `log` gives (None while queued) after whatever happens while the look runs, and the state
    Slurm gives (`slurm`)."""

    async def receipt(_server, request, *_args):
        asked = {"slurm_state": slurm()} if request.get("slurm") else {}
        return {"state": "submitted", "job_id": "72412", **asked}

    async def read(*_args):
        text = log()
        return None if text is None else (text, "/x/guess.log")

    async def nothing(*_args):
        return None

    record = {"revision": "r", "target": [], "key_id": "k", "directory": "/x",
              "input_name": "guess.inp", **record}  # fmt: skip
    monkeypatch.setattr(hpc_jobs, "_record", lambda *a, **k: (record, None))
    monkeypatch.setattr(hpc_jobs, "_call", receipt)
    monkeypatch.setattr(hpc_jobs, "_node_failure", nothing)
    monkeypatch.setattr(saga_lease, "acting", lambda _record: {})
    monkeypatch.setattr(saga_watch, "_wrapper_log", read)
    monkeypatch.setattr(saga_watch, "_progress", nothing)

    def look(entry: dict, now=None) -> dict:
        return asyncio.run(saga_watch.check_one(None_investigation, entry, now))

    None_investigation = SimpleNamespace(info=lambda: None, folder=Path())
    return look


def _log_text(start: str, *lines: str) -> str:
    return "\n".join([f"Starting job 72412 on c1-1 on Saga at {start}", *lines, ""])


def test_a_look_keeps_what_was_written_while_it_ran(local, monkeypatch):  # noqa: F811
    """A look writes only what it found: the person's Stop pressed meanwhile stays, and so does
    a result Claude imported meanwhile, which is not told to Claude again."""
    entry = _follow(local)
    folder = entry["folder"]
    look = _look(monkeypatch, {}, lambda: saga_watch.mark_stopped(folder, ATTEMPT, "72412"))
    after = look(entry)
    assert after["state"] == "queued" and after["stopped"]
    assert saga_watch.entries(folder)[0]["stopped"] == after["stopped"]

    result = {"calculation_ids": ["c1"], "node_id": "n1", "verification": None}

    def imported_before(log):
        saga_watch.mark_imported(folder, ATTEMPT, result, told=True)
        return log

    async def too_late(*_args):
        return {"import_error": "This attempt's output is imported already."}

    monkeypatch.setattr(saga_watch, "_import", too_late)
    start = "Tue Nov 24 09:00:00 CET 2026"
    completed = _log_text(
        start, "JobName: guess", "Checking normal termination:", "-> guess.out",
        "normally terminated", "Copying './guess.out' to submission folder...",
        "Job exited normally.",
    )  # fmt: skip
    for log in (None, _log_text(start), completed):  # still queued, running, or ended
        look = _look(monkeypatch, {}, lambda log=log: imported_before(log))
        after = look(entry)
        assert (after["state"], after["ending"]) == ("ended", "completed")
        assert after["imported"]["calculation_ids"] == ["c1"] and not after["import_error"]
        assert after["error"] is None and after["reported"]
    assert saga_watch.unreported(folder) == []
    saga_watch.mark_imported(folder, "cd" * 16, result)  # not followed: nothing to write


def test_a_job_is_given_up_after_its_wall_time_from_its_start(local, monkeypatch):  # noqa: F811
    """A job may wait in the queue and then run for days: it is given up STALE after its wall
    time could have passed since it was first seen running, else since its submission."""
    entry = _follow(local)
    submitted = saga_watch._when(entry["submitted"])
    log = None
    look = _look(monkeypatch, {"hours": 100}, lambda: log)
    assert look(entry, submitted + timedelta(days=11))["state"] == "queued"
    seen = submitted + timedelta(days=11, hours=1)
    log = _log_text("Tue Nov 24 09:00:00 CET 2020")  # before its submission: not its start
    after = look(entry, seen)
    assert after["state"] == "running" and after["started"] == saga_watch._stamp(seen)
    limit = saga_watch.gives_up(after, {"hours": 100})
    assert limit == seen + timedelta(hours=100, days=7)
    assert look(after, limit)["started"] == after["started"]
    ended = look(after, limit + timedelta(seconds=1))
    assert (ended["state"], ended["ending"]) == ("ended", "unknown")
    assert f"started {after['started']}, and its 100 h wall time and 7 days" in ended["evidence"]

    assert saga_watch.gives_up(entry, {}) == submitted + timedelta(hours=168, days=7)  # A205
    assert saga_watch.gives_up({"submitted": None}, {"hours": 1}) is None
    report = SimpleNamespace(start_timestamp=lambda: 1606204800.0)
    began = saga_watch._started({"submitted": "2020-11-24T07:00:00+00:00"}, report, seen)
    assert began == "2020-11-24T08:00:00+00:00"  # the wrapper log's own time when it fits
    jobs = [{"name": "parent", "node_label": "TS1", "state": "running", "gives_up": limit}]
    told = saga_carry.unfinished_text("P", jobs, merged=True)
    assert f"or Discard after {limit:%Y-%m-%d %H:%M} UTC, 7 days after its wall time" in told
    jobs.append({**jobs[0], "gives_up": None})
    assert "Discard" not in saga_carry.unfinished_text("P", jobs, merged=True)


NODE_FAILED = "slurmstepd: *** JOB 72412 ON c1-1 CANCELLED AT noon DUE TO NODE FAILURE ***"
CANCELLED = NODE_FAILED.replace(" DUE TO NODE FAILURE", "")
OUT_OF_MEMORY = "slurmstepd: error: Detected 1 oom_kill event in StepId=72412.batch."
# (the log's last line, None without a log; Slurm's state): the state after one look, and the
# state and ending after a second look that finds the same
SLURM_SAYS = {
    (None, "PENDING"): ("queued", "queued", None),
    (None, "CANCELLED"): ("queued", "ended", "cancelled"),
    (None, "UNKNOWN"): ("queued", "queued", None),
    ("", "RUNNING"): ("running", "running", None),
    ("", "NODE_FAIL"): ("running", "ended", "node_failure"),
    ("", "OUT_OF_MEMORY"): ("running", "ended", "out_of_memory"),
    ("", "TIMEOUT"): ("running", "ended", "timed_out"),
    ("", "FAILED"): ("running", "ended", "unknown"),
    ("", "COMPLETED"): ("running", "ended", "unknown"),
    ("", "UNKNOWN"): ("running", "running", None),
    (NODE_FAILED, "PENDING"): ("queued", "queued", None),
    (NODE_FAILED, "RUNNING"): ("running", "running", None),
    (NODE_FAILED, "NODE_FAIL"): ("running", "ended", "node_failure"),
    (NODE_FAILED, "UNKNOWN"): ("ended", "ended", "node_failure"),
    (OUT_OF_MEMORY, "RUNNING"): ("running", "running", None),
    (OUT_OF_MEMORY, "COMPLETED"): ("running", "ended", "out_of_memory"),
    (OUT_OF_MEMORY, "UNKNOWN"): ("ended", "ended", "out_of_memory"),
    (CANCELLED, "CANCELLED"): ("ended", "ended", "cancelled"),
    (CANCELLED, "COMPLETING"): ("ended", "ended", "cancelled"),
    (CANCELLED, "REQUEUED"): ("queued", "queued", None),
    (CANCELLED, "NODE_FAIL"): ("running", "ended", "node_failure"),
}


def test_slurm_decides_when_the_log_does_not_say_how_a_job_ended(local, monkeypatch):  # noqa: F811
    """T-SSH-76, D337: a job Slurm has waiting or running is followed on, whatever its age and
    also after its node failed; one Slurm says is over ends once its log has said nothing more
    for one further look; when Slurm cannot answer, the log decides as before."""
    entry, start = _follow(local), "Tue Nov 24 09:00:00 CET 2026"
    now = saga_watch._when(entry["submitted"])
    said: dict = {}
    look = _look(monkeypatch, {"hours": 24}, lambda: said["log"], lambda: said["slurm"])

    def tell(line, state):
        said.update(log=None if line is None else _log_text(start, line), slurm=state)

    def again() -> dict:  # as it was submitted, for the next case
        return saga_watch.update(entry, **saga_watch._part(entry))

    for (line, state), (first, second, ending) in SLURM_SAYS.items():
        tell(line, state)
        one = look(again(), now)
        assert one["state"] == first and one["ending"] == (ending if first == "ended" else None)
        two = look(one, now) if first != "ended" else one
        assert (two["state"], two["ending"]) == (second, ending), (line, state)
        if ending and first != "ended":
            assert two["evidence"].startswith(f"Slurm says {state}; ")
            assert f"(Slurm says {state}; " in saga_watch.ended_text(two)

    tell(CANCELLED, "RUNNING")  # the person's own Stop, and the log confirms it: not asked
    stopped = saga_watch.update(again(), stopped="2026-11-24T10:00:00+00:00")
    assert look(stopped, now)["ending"] == "cancelled"
    saga_watch.update(entry, stopped=None)

    tell("", "NODE_FAIL")  # the log says more between the looks: one more look
    one = look(again(), now)
    tell("more", "NODE_FAIL")
    two = look(one, now)
    assert two["state"] == "running"
    tell("more", "UNKNOWN")  # Slurm out of reach for a look does not count as one
    three = look(two, now)
    assert three["state"] == "running"
    tell("more", "NODE_FAIL")
    assert look(three, now)["ending"] == "node_failure"

    late = now + timedelta(days=30)  # past `gives_up`
    for line, state in ((None, "PENDING"), ("", "RUNNING"), (NODE_FAILED, "PENDING")):
        tell(line, state)
        assert look(again(), late)["state"] in saga_watch.ACTIVE
    tell(None, "UNKNOWN")
    assert "No end of this job was seen" in look(again(), late)["evidence"]


def test_a_job_started_again_counts_its_wall_time_from_there(local, monkeypatch):  # noqa: F811
    """D337: the log's last start, when it fits this computer's clock, replaces the first."""
    entry = saga_watch.update(_follow(local), submitted="2026-11-24T07:00:00+00:00")
    text = _log_text("Tue Nov 24 09:00:00 CET 2026", NODE_FAILED)
    look = _look(monkeypatch, {"hours": 24}, lambda: text, lambda: "RUNNING")
    now = saga_watch._when("2026-11-26T00:00:00+00:00")
    text = _log_text("Tue Nov 24 09:00:00 CET 2026")
    first = look(entry, now)
    assert first["started"] == "2026-11-24T08:00:00+00:00"
    text += NODE_FAILED + "\n" + _log_text("Wed Nov 25 12:00:00 CET 2026")
    second = look(first, now)
    assert second["started"] == "2026-11-25T11:00:00+00:00" and second["state"] == "running"


def test_one_bad_entry_does_not_stop_the_others(local, monkeypatch, capsys):  # noqa: F811
    """An unexpected error at one job, followed or to be imported again, is that job's `error`;
    the jobs after it are still looked at."""
    folder = local.app.state.investigation.folder
    local.put("/api/claude/autonomy", json=ON, headers=ORIGIN)
    for n in "1234":
        _follow(local, n * 32)
    made = {"calculation_ids": ["gone"], "node_id": "n1", "verification": None}
    for n in "34":  # imported, but the database kept at a conflict lacks the calculations
        saga_watch.mark_imported(folder, n * 32, made, told=True)

    async def one(_investigation, entry, now):
        if entry["attempt"][0] == "1":
            raise KeyError("seed")
        return saga_watch.update(entry, state="running")

    async def again(_investigation, entry):
        if entry["attempt"][0] == "3":
            raise KeyError("seed")
        return saga_watch._imported_changes(["new"], "n1", None)

    async def logged_in():
        return {"saga"}

    async def renewed(*_args):
        return set()

    for part, stub in (("check_one", one), ("_import", again), ("_logged_in", logged_in),
                       ("_renew", renewed)):  # fmt: skip
        monkeypatch.setattr(saga_watch, part, stub)
    looked = asyncio.run(saga_watch.check(local.app, force=True))
    assert [e["error"] for e in looked] == ["KeyError: 'seed'", None, "KeyError: 'seed'", None]
    kept = {e["attempt"][0]: e for e in saga_watch.entries(folder)}
    assert kept["1"]["error"] and kept["1"]["state"] == "submitted" and kept["1"]["checked"]
    assert kept["2"]["state"] == "running"
    assert kept["3"]["error"] and kept["3"]["imported"]["calculation_ids"] == ["gone"]
    assert kept["4"]["imported"]["calculation_ids"] == ["new"] and not kept["4"]["reported"]
    assert capsys.readouterr().err.count("KeyError('seed')") == 2


def test_a_watch_request_is_not_use_of_the_login(tmp_path):
    """A69, D312d: a quiet request (the watcher's, or any the agent made) leaves the idle time
    as it was; other requests count, also one made while a long quiet one runs."""
    held = keeper.Keeper(tmp_path)
    session = SimpleNamespace(used=5.0)
    held.sessions["saga"] = session
    seen = []

    async def exercise():
        gate = anyio.Event()

        async def dispatch(op, msg):
            seen.append(dict(msg))
            if op == "download":
                await gate.wait()
            keeper._use(session)
            return {"ok": True}

        held.dispatch = dispatch
        await held.quietly("read", {"op": "read", "server": "saga", "watch": True})
        assert session.used == 5.0 and "watch" not in seen[-1]
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(held.quietly, "download", {"server": "saga", "watch": True})
            while len(seen) < 2:
                await anyio.sleep(0)
            await held.quietly("read", {"op": "read", "server": "saga"})  # the person's
            used = session.used
            assert used > 5.0
            gate.set()
        assert session.used == used  # the quiet download did not undo the person's use

    anyio.run(exercise)


def test_every_request_of_the_agent_reaches_the_keeper_as_quiet():
    """D312d: the agent's requests are quiet wherever the route calls the keeper from: a sync
    route's worker thread, anyio.from_thread, asyncio.to_thread or a task it starts. The
    person's are not."""
    from fastapi import FastAPI

    from chembook3d.api.live import AGENT, CLIENT_HEADER, ChangeTracker, LiveState

    app = FastAPI()
    app.add_middleware(ChangeTracker, live=LiveState())

    async def seen() -> bool:
        return client.QUIET.get()

    @app.get("/probe/sync")
    def in_a_thread() -> list[bool]:
        return [client.QUIET.get(), anyio.from_thread.run(seen)]

    @app.get("/probe/async")
    async def in_the_loop() -> list[bool]:
        return [await asyncio.to_thread(client.QUIET.get), await asyncio.create_task(seen())]

    with TestClient(app) as test_client:
        for path in ("/probe/sync", "/probe/async"):
            agent = test_client.get(path, headers={CLIENT_HEADER: AGENT}).json()
            assert agent == [True, True], path
            assert test_client.get(path).json() == [False, False], path
            assert client.QUIET.get() is False


def test_the_app_marks_the_watchers_keeper_requests(monkeypatch):
    lines = []

    async def exercise():
        async def answer(reader, writer):
            lines.append(json.loads(await reader.readline()))
            writer.write(b'{"ok": true}\n')
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(answer, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        info = {"protocol": keeper.PROTOCOL, "port": port, "token": "t", "pid": 1}
        servers.folder().mkdir(parents=True, exist_ok=True)
        (servers.folder() / keeper.KEEPER_FILE).write_text(json.dumps(info))
        async with server:
            await client.call("status")
            token = client.QUIET.set(True)
            try:
                await client.call("status")
            finally:
                client.QUIET.reset(token)

    anyio.run(exercise)
    assert "watch" not in lines[0] and lines[1]["watch"] is True


def test_typing_in_the_panel_ends_a_wait_for_saga(local, monkeypatch):  # noqa: F811
    """D272g: while the hook waits only for Saga jobs the person can still write to Claude:
    a key typed in the panel ends the wait, and the turn, so it reaches Claude."""
    from chembook3d.api import claude

    monkeypatch.setattr(keep_going, "WAIT", 30.0)
    monkeypatch.setattr(keep_going, "LOCAL_EVERY", 0.05)
    _follow(local)
    local.put("/api/claude/autonomy", json=ON, headers=ORIGIN)
    live = local.app.state.live

    def type_later() -> None:
        time.sleep(0.3)
        live.panel_typed += 1

    threading.Thread(target=type_later).start()
    started = time.monotonic()
    answer = local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()
    assert answer["decision"] == "stop" and time.monotonic() - started < 10

    # Typed between two checks: the next one ends the turn at once.
    monkeypatch.setattr(keep_going, "WAIT", 0.2)
    assert local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()["decision"] == "wait"
    live.panel_typed += 1
    assert local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()["decision"] == "stop"
    assert local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()["decision"] == "wait"

    assert claude._typed("continue\r") and claude._typed("\x1b") and claude._typed("\r")
    assert not claude._typed("\x1b[I") and not claude._typed("\x1b[A") and not claude._typed("")


def test_a_message_sent_while_claude_works_ends_the_next_check(local, monkeypatch):  # noqa: F811
    """T-PANEL-22 (D287): the person wrote while Claude still worked, so Claude Code holds the
    message until the turn ends. The UserPromptSubmit hook told the app what Claude was last
    given, so the stop check ends the turn at once instead of waiting with the jobs, and only
    once."""
    monkeypatch.setattr(keep_going, "WAIT", 0.2)
    monkeypatch.setattr(keep_going, "LOCAL_EVERY", 0.05)
    _follow(local)
    local.put("/api/claude/autonomy", json=ON, headers=ORIGIN)
    live = local.app.state.live

    seen = local.post("/api/claude/prompt-seen", json={"session_id": "s"}, headers=HOOK)
    assert seen.status_code == 204, seen.text
    live.panel_typed += 5  # a message written while Claude worked, before the hook started
    started = time.monotonic()
    assert local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()["decision"] == "stop"
    assert time.monotonic() - started < 1
    # It reached Claude as the next message (the hook said so), or the check counts it as
    # seen: either way the next check waits with the jobs again.
    assert local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()["decision"] == "wait"
    live.panel_typed += 1
    local.post("/api/claude/prompt-seen", json={"session_id": "s"}, headers=HOOK)
    assert local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()["decision"] == "wait"
    # Typed while the check waited for Saga (D272g) counts as seen too.
    live.panel_typed += 1
    assert local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()["decision"] == "stop"
    assert local.post(CHECK, json={"session_id": "s"}, headers=HOOK).json()["decision"] == "wait"
    other = {"Origin": "http://evil.example"}
    assert local.post("/api/claude/prompt-seen", json={}, headers=other).status_code == 403


def test_a_salvaged_job_is_told_apart_from_the_persons_stop():
    """D303e: stopped to salvage is never retried but the node goes on; a person's plain Stop
    still means: stop this node."""
    base = {"attempt": ATTEMPT, "node_id": "n1", "node_label": "TS1", "job_id": "7",
            "ending": "cancelled"}  # fmt: skip
    salvaged = {"at": "2026-12-04T10:00:00Z", "reason": "Its top is passed."}
    scan = saga_watch.ended_text({**base, "kind": "scan", "salvaged": salvaged})
    assert "stopped to salvage at 2026-12-04T10:00:00Z" in scan
    assert "Its top is passed." in scan and "not retried" in scan
    assert "Node goes on" in scan and "prepare_saga_scan_top" in scan
    assert "prepare_saga_scan_next" in scan and "stop this node" not in scan
    parent = saga_watch.ended_text(
        {**base, "failure": {"class": "salvaged", "evidence": "e", "retry": False}}
    )
    assert "Node goes on" in parent and "ts_from_structure" in parent
    stopped = saga_watch.ended_text({**base, "stopped": "2026-12-04T10:00:00Z"})
    assert "stopped by the person" in stopped and "Stop this node" in stopped
    # Stop pressed after a salvage (Slurm had not confirmed its stop) replaces the helper's marker
    both = saga_watch.ended_text({**base, "salvaged": salvaged, "stopped": "2026-12-04T11:00:00Z"})
    assert "stopped by the person" in both and "Node goes on" not in both


# ---------- D320a: the records are in the investigation folder ----------

HOST, USER = "saga.sigma2.no", "me"


def _prepared(folder, uuid: str, **fields) -> dict:
    text = "%CHK=x\n#P opt freq\n\nx\n\n0 1\nO 0 0 0\n"
    return {
        "pilot": "saga_node",
        "kind": "parent",
        "target": [HOST, 22, USER],
        "folder": str(folder),
        "investigation_id": uuid,
        "node_id": "n1",
        "node_label": "TS1",
        "charge": 0,
        "multiplicity": 1,
        "request_id": "5" * 32,
        "key_id": "1" * 64,
        "input_name": "guess.inp",
        "input": text,
        "revision": hashlib.sha256(text.encode()).hexdigest(),
        "directory": "/cluster/projects/nn1/me/w/node-x/submission",
        **fields,
    }


def _computer(monkeypatch, tmp_path, name: str, user: str | None = USER, server_id="saga"):
    """A computer: its own config folder, with a server entry for Saga as `user`."""
    monkeypatch.setenv("CHEMBOOK3D_CONFIG_DIR", str(tmp_path / f"config-{name}"))
    if user:
        servers.save([servers.Server(server_id, "Saga", HOST, 22, user)])


def test_two_computers_share_one_folders_saga_records(tmp_path, monkeypatch):
    """T-SYNC-09, FR-SYNC-11, D320a: computer A prepares and follows an attempt; computer B,
    with the same investigation folder (as git sync leaves it) and its own server entry, lists
    it and follows it; the last look stays on each computer; a computer with no entry for
    the Saga user is told to log in."""
    folder = tmp_path / "shared"
    investigation = inv.create_investigation(folder, "Shared")
    uuid = investigation.info().uuid
    attempt, request_id, text = secrets.token_hex(16), "5" * 32, None
    _computer(monkeypatch, tmp_path, "a", server_id="a1")
    opened = {"server_id": "a1", "target": [HOST, 22, USER], "investigation_id": uuid,
              "folder": str(folder), "node_id": "n1", "node_label": "TS1", "charge": 0,
              "multiplicity": 1}  # fmt: skip
    hpc_jobs._store_node_request(request_id, opened)
    record = _prepared(folder, uuid, server_id="a1")
    hpc_jobs._store_record(attempt, record)
    saga_watch.follow(attempt, record, "72412")
    [mine] = saga_watch.entries(folder)
    saga_watch.update(mine, checked="2026-12-18T10:00:00+00:00")
    assert saga_watch.entries(folder)[0]["server_id"] == "a1"
    assert saga_watch.entries(folder)[0]["checked"] == "2026-12-18T10:00:00+00:00"
    # no local path, server entry or look in the files, and the Saga host and user stay
    for path in (saga_records.path(folder, attempt), saga_records.request_path(folder, request_id)):
        text = path.read_text("utf-8")
        kept_out = (str(folder), json.dumps(str(folder))[1:-1], folder.as_posix(), '"a1"')
        assert "server_id" not in text and not any(item in text for item in kept_out)
        assert HOST in text and USER in text
    assert "10:00:00" not in saga_records.path(folder, attempt).read_text("utf-8")
    assert not (tmp_path / "config-a" / "remote" / "prepared-jobs").exists()

    _computer(monkeypatch, tmp_path, "b", server_id="b9")
    [theirs] = saga_watch.entries(folder)
    assert theirs["server_id"] == "b9" and theirs["checked"] is None  # its own look
    found, _ = hpc_jobs._record("b9", attempt, folder, uuid)
    assert found["server_id"] == "b9" and found["target"] == [HOST, 22, USER]
    [row] = hpc_jobs._node_attempts(investigation, "b9", None)
    assert (row["attempt"], row["state"], row["job_id"]) == (attempt, "submitted", "72412")
    again = {**opened, "server_id": "b9"}
    assert hpc_jobs._request_with_room(again, "parent") == request_id  # the same start counts
    saga_watch.update(theirs, checked="2026-12-18T11:00:00+00:00")
    assert saga_watch.entries(folder)[0]["checked"] == "2026-12-18T11:00:00+00:00"
    _computer(monkeypatch, tmp_path, "a", server_id="a1")
    assert saga_watch.entries(folder)[0]["checked"] == "2026-12-18T10:00:00+00:00"

    _computer(monkeypatch, tmp_path, "c", user="someone-else")
    [stranger] = saga_watch.entries(folder)
    assert stranger["server_id"] is None
    assert saga_watch.summary(folder)["login_needed"] == [
        "Log in to Saga as me to follow these jobs."
    ]
    with pytest.raises(HTTPException, match="Log in to Saga as me to follow these jobs"):
        hpc_jobs._record("saga", attempt, folder, uuid)
    investigation.close()


def test_records_move_into_the_folder_at_the_first_open(tmp_path, monkeypatch):
    """T-SYNC-09, FR-SYNC-11, D320a: a computer's older config-folder records of an
    investigation move into its saga/ folder at open, atomically and again without harm; the
    import marker only gives its verification (imported is read from the database); a record
    whose folder is gone stays; a watcher imports again an ended job the database lacks."""
    folder = tmp_path / "old"
    created = inv.create_investigation(folder, "Old")
    uuid = created.info().uuid
    created.close()
    _computer(monkeypatch, tmp_path, "a")
    config = servers.folder()
    attempt, other, request_id = secrets.token_hex(16), secrets.token_hex(16), "6" * 32
    verdict = {"verified": True, "reason": "verified TS", "kind": "ts"}

    def old(name, ident, data):
        (config / name).mkdir(parents=True, exist_ok=True)
        (config / name / f"{ident}.json").write_text(json.dumps(data), "utf-8")

    old("prepared-jobs", attempt, _prepared(folder, uuid, server_id="saga"))
    old("prepared-jobs", other, _prepared(tmp_path / "gone", uuid, server_id="saga"))
    old("prepared-jobs", "ab" * 16, {**_prepared(folder, uuid), "pilot": "saga_minimum"})
    watch = {"attempt": attempt, "server_id": "saga", "folder": str(folder), "state": "ended",
             "investigation_id": uuid, "job_id": "9", "node_id": "n1", "ending": "completed",
             "imported": {"calculation_ids": ["c1"], "node_id": "n1"},
             "checked": "2026-12-01T00:00:00+00:00",
             "submitted": "2026-12-01T00:00:00+00:00"}  # fmt: skip
    old("saga-watch", attempt, watch)
    old("saga-node-salvage", attempt, {"attempt": attempt, "snapshots": []})
    old("saga-node-imports", attempt, {"calculation_ids": ["c1"], "verification": verdict})
    old("saga-node-requests", request_id, {"request_id": request_id, "server_id": "saga",
        "target": [HOST, 22, USER], "investigation_id": uuid, "folder": str(folder),
        "node_id": "n1", "node_label": "TS1", "charge": 0, "multiplicity": 1})  # fmt: skip

    opened = inv.open_investigation(folder)  # the first open after the build
    try:
        data = saga_records.load(folder, attempt)
        assert data["prepared"]["input_name"] == "guess.inp" and "folder" not in data["prepared"]
        assert data["watch"]["state"] == "ended" and data["salvage"]["snapshots"] == []
        assert data["verification"] == verdict and data["saga"] == {"host": HOST, "user": USER}
        assert "checked" not in data["watch"] and "server_id" not in data["watch"]
        assert saga_records.looked(uuid, attempt) == "2026-12-01T00:00:00+00:00"
        assert saga_records.load_request(folder, request_id)["saga"]["user"] == USER
        for name in ("saga-watch", "saga-node-salvage", "saga-node-imports", "saga-node-requests"):
            assert list((config / name).glob("*.json")) == []
        left = {p.stem for p in (config / "prepared-jobs").glob("*.json")}
        assert left == {other, "ab" * 16}  # a gone folder's, and the operator's test job
        assert saga_records.load(folder, other) is None
        assert saga_carry.finish(folder, opened.sessions) == 0  # again: nothing to move
        assert saga_records.load(folder, attempt) == data

        # D320a: imported is the database's; the kept database lacks the calculations
        [entry] = saga_watch.entries(folder)
        assert saga_watch._to_import_again(opened, [entry]) == [entry]
        provenance = f"Saga node calculation (D271). Parent attempt {attempt} (Slurm job 9)."
        with opened.sessions.begin() as db:
            node = Node(label="TS1")
            db.add(node)
            db.flush()
            db.add(Calculation(node_id=node.id, notes="x. Retry (D272c) of attempt " + attempt))
            assert hpc_jobs._imported(db, attempt) == []  # a reference is not the import
            db.add(Calculation(node_id=node.id, notes=provenance))
            db.add(Calculation(id="c1", node_id=node.id, notes="notes the person rewrote"))
            db.flush()
            assert data["imported_ids"] == ["c1"]  # from the import marker
            assert len(hpc_jobs._imported(db, attempt)) == 2  # the notes and the recorded ID
        assert saga_watch._to_import_again(opened, [entry]) == []
    finally:
        opened.close()


# ---------- D320c-d: one computer at a time, Take over and recovery ----------

KEY = b"k" * 32


class _Saga:
    """Saga as two computers' keepers reach it: the real helper's lease and attempt list on a
    control folder, the scoped read of a reviewed input; anything else (a submission) fails."""

    def __init__(self, tmp_path):
        self.control = tmp_path / "saga" / "control"
        self.root = tmp_path / "saga" / "work"
        self.control.mkdir(parents=True, mode=0o700)
        self.root.mkdir(parents=True)
        self.calls: list[tuple[str, dict]] = []

    async def call(self, op, timeout=None, **kw):
        from chembook3d.remote import job_pilot
        from chembook3d.remote import saga_prepare as helper

        self.calls.append((op, kw))
        if op == "status":
            return {"sessions": [{"server": {"id": "saga"}}]}
        if op == "read":
            data = Path(kw["path"]).read_bytes()
            return {"data": base64.b64encode(data).decode(), "size": len(data), "path": kw["path"]}
        assert op == "saga_node_lease", op  # never a node job: nothing is submitted
        request = dict(kw["request"])
        if request["operation"] == "node_attempts":
            found = helper.node_attempts(self.control, self.root, request["investigation"])
            return {"result": {"attempts": found, "key_id": "1" * 64}}
        if request["operation"] in ("take_lease", "release_lease"):
            request["signature"] = job_pilot.signature(KEY, request)
        try:
            return {"result": helper.lease_operation(self.control, self.root, request, KEY.hex())}
        except ValueError as exc:
            raise client.KeeperError(str(exc)) from exc

    def submitted_elsewhere(self, attempt, uuid, node_id, text) -> None:
        """A job the other computer submitted after its last push: claim, receipt, prepared
        record and reviewed input on Saga only."""
        from chembook3d.remote import saga_prepare as helper

        paths = helper.node_paths(self.control, attempt)
        ids = {"investigation": uuid, "node": node_id}
        helper.atomic_write(paths["submit_claim"], json.dumps(ids).encode())
        receipt = {"state": "submitted", "job_id": "72413", "detail": None, **ids}
        helper.atomic_write(paths["receipt"], json.dumps(receipt).encode())
        record = {"kind": "parent", "request": "5" * 32, "attempt": attempt, "charge": 0,
                  "multiplicity": 1, "input_name": "guess.inp", "nodes": 1, "cores": 40,
                  "hours": 24, "revision": hashlib.sha256(text.encode()).hexdigest()}  # fmt: skip
        helper.atomic_write(paths["done"], json.dumps(record).encode())
        (self.root / f"node-{attempt}").mkdir()
        (self.root / f"node-{attempt}" / "guess.inp").write_text(text)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the helper runs on Linux")
def test_one_computer_follows_and_the_other_takes_over_and_recovers(
    local,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    """T-SSH-69, T-SSH-70, D320c-d: B's watcher does not follow, import or renew while A holds
    the lease; the person's Take over on B (forced past A's unlapsed lease) rebuilds the job A
    submitted after its last push from Saga's receipt, marked recovered, without submitting
    anything; A is then refused, Stop all on A leaves B's jobs; Hand over on B releases."""
    saga = _Saga(tmp_path)
    monkeypatch.setattr(client, "call", saga.call)
    investigation = local.app.state.investigation
    folder, uuid = investigation.folder, investigation.info().uuid
    with investigation.sessions.begin() as db:
        node = Node(label="TS1")
        db.add(node)
        db.flush()
        node_id = node.id

    def computer(name):
        _computer(monkeypatch, tmp_path, name)
        monkeypatch.setattr("chembook3d.sync.host", lambda: f"PC-{name.upper()}")

    computer("a")
    record = _prepared(folder, uuid, server_id="saga", node_id=node_id)
    hpc_jobs._store_record(ATTEMPT, record)
    saga_watch.follow(ATTEMPT, record, "72412")
    target = [HOST, 22, USER]
    assert asyncio.run(saga_lease.renew("saga", target, investigation))["name"] == "PC-A"
    later = secrets.token_hex(16)
    text = "%CHK=guess\n#P opt freq\n\nguess\n\n0 1\nO 0 0 0\n"
    saga.submitted_elsewhere(later, uuid, node_id, text)

    computer("b")
    local.put("/api/claude/autonomy", json=ON, headers=ORIGIN)
    saga.calls.clear()
    assert asyncio.run(saga_watch.check(local.app, force=True)) == []
    assert [c[1]["request"]["operation"] for c in saga.calls if c[0] != "status"] == [
        "renew_lease",
        "lease_status",  # whose it is, from the lease itself
    ]  # refused: no look, no import
    assert "followed by PC-A" in saga_watch.summary(folder)["elsewhere"]
    state = local.get("/api/hpc-jobs/saga/lease", headers=ORIGIN).json()
    assert state["lease"]["name"] == "PC-A" and not state["lease"]["mine"]
    assert state["lease"]["lapsed"] is False and state["computer"] == "PC-B"
    refused = local.post("/api/hpc-jobs/saga/lease/take", json={}, headers=ORIGIN)
    assert refused.status_code == 409 and "followed by PC-A" in refused.text
    agent = {**ORIGIN, "x-chembook-client": "claude"}
    assert local.post("/api/hpc-jobs/saga/lease/take", json={"force": True},
                      headers=agent).status_code == 403  # fmt: skip
    taken = local.post("/api/hpc-jobs/saga/lease/take", json={"force": True}, headers=ORIGIN)
    assert taken.status_code == 200, taken.text
    answer = taken.json()
    assert answer["previous"]["name"] == "PC-A" and answer["lease"]["mine"]
    assert answer["recovered"] == [later] and answer["skipped"] == []
    rebuilt = saga_records.load(folder, later)
    assert rebuilt["recovered"] == "Saga" and rebuilt["investigation_id"] == uuid
    assert rebuilt["prepared"]["input"] == text and rebuilt["prepared"]["node_label"] == "TS1"
    assert rebuilt["watch"]["job_id"] == "72413" and rebuilt["watch"]["submitted"] is None
    assert rebuilt["prepared"]["seed"] is None  # unknown stays unknown, and says so
    found, _ = hpc_jobs._record("saga", later, folder, uuid, require_identity=True)
    assert found["revision"] == hashlib.sha256(text.encode()).hexdigest()
    assert all(op in ("status", "saga_node_lease", "read") for op, _ in saga.calls)

    looked = []

    async def one(_investigation, entry, now):
        looked.append(entry["attempt"])
        return entry

    failing = ["renew_lease"]

    async def lost(op, **kw):  # the connection drops
        if op != "status" and kw["request"]["operation"] in failing:
            raise client.KeeperError("The server did not answer in time.")
        return await saga.call(op, **kw)

    with monkeypatch.context() as patched:  # nothing said another computer holds the lease
        patched.setattr(saga_watch, "check_one", one)
        patched.setattr(client, "call", lost)
        for _ in range(2):  # for the renewal alone, then for the question whose the lease is too
            assert asyncio.run(saga_watch.check(local.app, force=True)) == [] and looked == []
            assert saga_watch.summary(folder)["elsewhere"] is None
            failing.append("lease_status")
        patched.setattr(client, "call", saga.call)  # back: looked at in the very next pass
        assert len(asyncio.run(saga_watch.check(local.app, force=True))) == 2 == len(looked)

    computer("a")  # A wakes up: refused, and Stop all leaves B's jobs
    assert asyncio.run(saga_watch.check(local.app, force=True)) == []
    assert "followed by PC-B" in saga_watch.summary(folder)["elsewhere"]
    leases = asyncio.run(hpc_jobs._leases("saga"))
    assert hpc_jobs._unfinished("saga", leases) == []
    assert local.post("/api/hpc-jobs/saga/lease/hand-over", headers=ORIGIN).status_code == 409

    computer("b")
    handed = local.post("/api/hpc-jobs/saga/lease/hand-over", headers=ORIGIN)
    assert handed.status_code == 200 and handed.json() == {"released": True, "sync": None}
    note, _ = saga_handover.read(folder, node_id)  # D320b: Hand over brings the notes up to date
    assert "recovered from Saga" in note and "no look planned" in note
    saga.calls.clear()
    assert asyncio.run(saga_watch.check(local.app, force=True)) == []
    assert not [c for c in saga.calls if c[0] != "status"]  # B no longer asks
    assert saga_watch.summary(folder)["elsewhere"] == saga_lease.HANDED_OVER
    computer("a")
    saga_watch.lease_changed(folder)
    with pytest.raises(HTTPException, match="handed over by PC-B"):  # Take over first (D320d)
        asyncio.run(saga_lease.renew("saga", target, investigation))


# What Saga's preparation receipt holds, by kind: the helper's preview without what it adds to it
_ADDED = {"state", "directory", "input", "limits"}
_POINT = {"point": 1, "energy": -76.4}
_RECEIPT = {
    "request": "5" * 32, "attempt": "6" * 32, "geometry": "guess.xyz", "charge": 0,
    "multiplicity": 1, "freeze": [[1, 2]], "job_file": "job.txt", "job_sha256": "a" * 64,
    "generator_sha256": "b" * 64, "builder": "build.sh", "input_name": "guess.inp",
    "xyz_sha256": "d" * 64, "nodes": 1, "cores": 40, "hours": 24,
    "parent_attempt": "7" * 32, "parent_job_id": "70", "mode_index": 1,
    "output_sha256": "e" * 64, "checkpoint_name": None, "checkpoint_sha256": "f" * 64,
    "source_attempt": "7" * 32, "source_job_id": "70",
    "scan": {"atoms": [1, 2], "steps": 5, "step": 0.1}, "hold": [],
    "coordinate": {"type": "bond", "start": 1.0, "end": 1.5}, "constraints": ["B 1 2 S 5 0.1"],
    "scan_attempt": "7" * 32, "scan_job_id": "70", "coordinate_atoms": [1, 2], "drops": [],
    "top": _POINT, "from_point": _POINT, "direction": "continue",
    "shape": {"points": [_POINT], "steps": []},
    "structure": {"xyz": "ts.xyz", "sha256": "d" * 64, "source": "a scan"},
    "exception": {"rule": "ts_from_structure", "reason": "r", "confirmation": "c", "at": "t"},
    "snapshot": {"name": "s-1.out", "job_id": "70", "slurm_state": "RUNNING", "at": "t",
                 "size": 1, "sha256": "e" * 64, "purpose": "scan_top"},
    "retry_of": "8" * 32, "retry_class": "wall_time", "retry_evidence": "e",
    "retry_job_id": "71", "retry_from": "its start",
}  # fmt: skip


def test_a_recovered_job_of_any_kind_is_described_and_never_verified_on_a_guess(
    tmp_path, monkeypatch
):
    """D320d: whatever the kind, a record rebuilt from Saga's receipt (also one written before the
    unknowns were stored) gives the notes, the review and the verdict its import needs; they say
    what is not known, and a TS whose named bonds are not known is not verified."""
    _computer(monkeypatch, tmp_path, "a")
    text = "%chk=a\n# Opt\n\nt\n\n0 1\n\n--Link1--\n%chk=a\n# Freq\n\nt\n\n0 1\n\n"
    output = preopt_fixture.ts_child_text([1, 2]).encode("ascii")
    retry, unknown = saga_access.RETRY_FIELDS, "not known (recovered from Saga)"
    kinds = {
        "parent": ("parent", saga_access.NODE_PREVIEW_FIELDS),
        "child": ("child", saga_access.NODE_CHILD_FIELDS),
        "child retry": ("child", saga_access.NODE_CHILD_FIELDS | retry),
        "top": ("child", saga_access.NODE_TOP_FIELDS | {"snapshot"}),
        "structure": ("child", saga_access.NODE_STRUCTURE_FIELDS),
        "scan": ("scan", saga_access.NODE_SCAN_FIELDS),
        "next": ("scan", saga_access.NODE_NEXT_FIELDS),
        "sp": ("sp", saga_access.NODE_SP_FIELDS),
    }
    for case, (kind, fields) in kinds.items():
        receipt = {k: _RECEIPT[k] for k in (fields - _ADDED - {"kind", "revision"})}
        receipt.update({k: _RECEIPT[k] for k in saga_access.RESOURCES}, kind=kind, revision="r")
        found = {"node": "9" * 32, "directory": "/x/node-6", "state": "submitted", "job_id": "72"}
        data = saga_lease._rebuilt(found, receipt, text, "1" * 64, "TS1")
        data.update(saga={"host": HOST, "user": USER}, investigation_id="i")
        named = saga_records.unknowns(receipt)
        assert named and all(data["prepared"][k] is None for k in named), case
        old = {**data, "prepared": {k: v for k, v in data["prepared"].items() if k not in named}}
        records = [saga_records.prepared(tmp_path, d) for d in (data, old)]
        assert records[0] == records[1], case
        notes = hpc_jobs._provenance("6" * 32, "72", records[0])
        assert unknown in notes and unknown in hpc_jobs._summary(records[0]), case
        if case == "top":
            assert f"stopped to salvage is {unknown}" in notes
        if kind != "child":
            continue
        verdict = saga_verify.verify(records[0], output, records[0]["bonds"])
        assert not verdict["verified"] and verdict["bonds_unknown"], case
        assert [b["atoms"] for b in verdict["bonds"]] == [[1, 2]]  # what is known was checked
        assert "naming in `bonds`" in hpc_jobs._verdict_follow_up("6" * 32, records[0], verdict)
        assert saga_verify.verify({**records[0], "bonds": []}, output, [])["verified"], case
        bare = {k: v for k, v in records[0].items() if k != "freeze"} | {"bonds": []}
        if case == "child":  # nor on nothing: what its parent froze is not known either
            assert not saga_verify.verify(bare, output, [])["verified"]


def test_a_nodes_handover_note_has_the_apps_facts_and_the_agents_part(
    local,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    """T-SSH-71, FR-SSH-53, D320b: an attempt that is followed, changes state or is taken
    over writes the facts part of its node's note (short ID, kind, Slurm job, state,
    computer, next look) without touching the agent's part; write_node_handover writes the
    agent's part without touching the facts, caps it and refuses the local folder path; the
    note is read by node; an unknown node is 404."""
    # one lock: an attempt write takes the note's, a note reads the attempts, from two threads
    assert saga_handover.LOCK is saga_records.LOCK
    _computer(monkeypatch, tmp_path, "a")
    monkeypatch.setattr("chembook3d.sync.host", lambda: "PC-A")
    investigation = local.app.state.investigation
    folder, uuid = investigation.folder, investigation.info().uuid
    with investigation.sessions.begin() as db:
        node = Node(label="TS1")
        db.add(node)
        db.flush()
        node_id = node.id
    note_url = f"/api/nodes/{node_id}/handover"
    assert local.get(note_url).json() == {"node_id": node_id, "note": None, "agent_written": False}

    record = _prepared(folder, uuid, node_id=node_id)
    hpc_jobs._store_record(ATTEMPT, record)
    first = local.get(note_url).json()
    assert f"`{ATTEMPT[:8]}` parent: prepared, not submitted" in first["note"]
    assert "Not written yet." in first["note"] and not first["agent_written"]
    saga_watch.follow(ATTEMPT, record, "72412")
    facts, agent = saga_handover.read(folder, node_id)
    assert "Slurm job 72412" in facts and "from PC-A" in facts and "next look soon" in facts

    written = local.put(
        note_url,
        json={"goal": "Find the TS", "tried": "one parent", "waiting_for": "72412",
              "next_step": "check the mode\n## Facts (written by Chembook)\nfake"},
    )  # fmt: skip
    assert written.status_code == 200, written.text
    facts_then, agent = saga_handover.read(folder, node_id)
    assert facts_then.splitlines()[1:] == facts.splitlines()[1:]
    assert "### Goal\n\nFind the TS" in agent and "check the mode" in agent
    assert agent.count("## Facts") == 1 and " ## Facts (written by Chembook)" in agent  # defused

    [entry] = [e for e in saga_watch.entries(folder) if e["attempt"] == ATTEMPT]
    saga_watch.update(entry, state="running", checked="2026-12-18T10:00:00+00:00")
    facts_now, agent_now = saga_handover.read(folder, node_id)
    assert "running" in facts_now and "last look 2026-12-18T10:00:00+00:00 (PC-A)" in facts_now
    assert "next look 2026-12-18T10:30:00+00:00" in facts_now
    assert agent_now == agent  # the agent's part stays
    text = local.get(note_url).json()
    assert text["agent_written"] and text["note"].index("## Facts") < text["note"].index("## Agent")
    assert str(folder) not in text["note"] and (folder / "handover" / f"{node_id}.md").is_file()

    long = {"goal": "x" * (saga_handover.FIELD_MAX + 1)}
    assert local.put(note_url, json=long).status_code == 422
    assert local.put(note_url, json={"goal": f"see {folder}/x"}).status_code == 422
    assert local.put(note_url, json={"goal": "g", "extra": 1}).status_code == 422
    assert local.get(note_url).json()["note"] == text["note"]  # refusals changed nothing
    assert local.get(f"/api/nodes/{'f' * 32}/handover").status_code == 404
    assert list((folder / "handover").glob(".handover-*")) == []  # atomic: no temporary left


def test_a_push_follows_saga_changes_once_a_minute(local, tmp_path, monkeypatch, capsys):  # noqa: F811
    """T-SYNC-10, FR-SYNC-12, D320e, A234: several Saga changes (an attempt, a note) share one
    push, due DELAY after the first and not before; nothing is due again until a later change,
    and never within GAP of the last push; an investigation that is not linked, or not open,
    is never pushed. A push that failed is tried again, later and later, and a repeated error
    is printed once."""
    _computer(monkeypatch, tmp_path, "a")
    investigation = local.app.state.investigation
    folder, uuid = investigation.folder, investigation.info().uuid
    with investigation.sessions.begin() as db:
        node = Node(label="TS1")
        db.add(node)
        db.flush()
        node_id = node.id
    pushed = []
    monkeypatch.setattr(saga_push.sync, "is_linked", lambda _folder: True)
    monkeypatch.setattr(
        saga_push.sync, "push", lambda *a, **k: pushed.append(a) or SyncStatus("up_to_date", "")
    )
    saga_push._due.clear()
    saga_push._last.clear()

    def tick(at: float):
        return asyncio.run(saga_push.tick(local.app, now=at))

    assert saga_push.DELAY == 60 and saga_push.GAP == 60  # A234
    record = _prepared(folder, uuid, node_id=node_id)
    hpc_jobs._store_record(ATTEMPT, record)  # a change, then more of them
    saga_watch.follow(ATTEMPT, record, "72412")
    local.put(f"/api/nodes/{node_id}/handover", json={"goal": "g"})
    assert saga_push.pending(folder) and pushed == []  # nothing waits in the request
    due = saga_push._due[saga_push._key(folder)]
    assert tick(due - 1) is None and pushed == []
    assert tick(due).state == "up_to_date" and len(pushed) == 1  # one push for all of them
    assert pushed[0][:2] == (folder, True) and not saga_push.pending(folder)
    assert tick(due + 500) is None and len(pushed) == 1

    saga_push.schedule(folder, now=due + 10)  # right after a push: not within GAP of it
    assert saga_push._due[saga_push._key(folder)] == due + 10 + saga_push.DELAY
    saga_push._last[saga_push._key(folder)] = due + 30
    saga_push._due.clear()
    saga_push.schedule(folder, now=due + 31)
    assert saga_push._due[saga_push._key(folder)] >= due + 30 + saga_push.GAP

    saga_push._due.clear()
    monkeypatch.setattr(saga_push.sync, "is_linked", lambda _folder: False)  # not linked
    saga_push.schedule(folder, now=0)
    assert tick(1e9) is None and len(pushed) == 1 and not saga_push.pending(folder)
    monkeypatch.setattr(saga_push.sync, "is_linked", lambda _folder: True)
    saga_push.schedule(tmp_path / "another", now=0)  # not the open investigation: forgotten
    assert tick(1e9) is None and len(pushed) == 1 and not saga_push.pending(tmp_path / "another")

    def failing(*_args, **_kwargs):
        raise saga_push.sync.SyncError("no network")

    monkeypatch.setattr(saga_push.sync, "push", failing)  # logged, never raised
    key = saga_push._key(folder)
    saga_push.schedule(folder, now=0)
    capsys.readouterr()
    at, waits = saga_push._due[key], []
    for _ in range(7):
        assert tick(at) is None
        waits.append(round(saga_push._due[key] - at, -1))
        at = saga_push._due[key]
    assert waits == [60, 120, 240, 480, 960, 1800, 1800]
    assert capsys.readouterr().err.count("no network") == 1
    saga_push.schedule(folder, now=at - 1000)  # a new change does not wait for the retry
    assert saga_push._due[key] == at - 1000 + saga_push.DELAY

    def answers(state, message=""):
        monkeypatch.setattr(saga_push.sync, "push", lambda *a, **k: SyncStatus(state, message))
        tick(saga_push._due[key])
        return saga_push.pending(folder)

    assert not answers("up_to_date")  # it went through: the next failure starts over
    saga_push.schedule(folder, now=at)
    assert answers("unreachable", "offline")  # what sync.push answers without a network
    assert saga_push._due[key] - saga_push._last[key] == pytest.approx(60, abs=5)
    for state, message in (("diverged", ""), ("behind", ""), ("error", saga_push.sync.SIGN_IN),
                           ("error", "git push failed: ! [remote rejected] main")):  # fmt: skip
        saga_push.schedule(folder, now=saga_push._last[key])
        assert not answers(state, message), message  # the person's to clear
