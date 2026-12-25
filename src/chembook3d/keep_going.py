"""D231: Claude keeps going on its own until the person's request is done.

While "Work on its own" is on, the panel's Claude Code runs `chembook3d claude-stop` as its Stop
hook (`claude_panel.prepare`). Each time Claude is about to end its turn, the hook asks the app
(`POST /api/claude/stop-check`) whether it may:

- While a job Claude started is still running (a local calculation, or a cloud session it
  started), the app waits with it, up to `WAIT`, and then wakes Claude with what finished, or
  with what is still running if nothing did.
- D272g: while only Saga jobs of Claude's are followed (`saga_watch`), the app does not wake
  Claude to say they still run, which would cost the person's plan usage every `WAIT`: the
  check answers "wait", and the hook asks again, until a Saga job ends (or the switch goes off,
  or the app is gone). A Saga job can wait in the queue for days and then run for up to a week,
  so the hook may run for up to `HOOK_TIMEOUT`.
- With nothing running, it asks Claude once to check whether part of the request is still open,
  and again only after Claude did more work in the notebook (so it never loops).
- With the switch off, another investigation open, or the app gone, the turn ends as usual.
- D287: the person wrote in the panel since Claude was last given a message (`chembook3d
  claude-prompt`, the UserPromptSubmit hook, tells the app when that was): the turn ends at
  once, so what they wrote reaches Claude rather than waiting behind the check.

The wording of what Claude is told is factual, not an order: the person asked for the work, the
app only reminds Claude of it and of the jobs.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import anyio
import anyio.to_thread

WAIT = 45 * 60.0  # seconds one stop check may wait for a job
# Seconds Claude Code lets the hook run: above WAIT, and above the longest a followed Saga job
# takes to end (saga_watch.gives_up, D272g), since the hook asks again while only those run: at
# most its wall time (7 days, A205) and saga_watch.STALE in the queue, then its wall time, 21
# days. It cannot be much longer: Claude Code hands it to a JavaScript timer, and one past 2**31
# ms (24.8 days) ends the hook at once in some versions. Only a job whose end is never seen, or
# that Slurm still has waiting or running after that (D337), may be followed longer; Claude is
# then told at the end of its next turn.
HOOK_TIMEOUT = int(24 * 24 * 3600)
AGAIN_AFTER = 60.0  # seconds the hook waits before asking again after a quick "wait"
LOCAL_EVERY = 2.0  # seconds between looks at the local jobs
CLOUD_EVERY = 60.0  # seconds between looks at cloud jobs (each one fetches from GitHub)
MAX_AGE = 24 * 3600.0  # a job older than this is no longer waited for (it may have hung)
PATH = "/api/claude/stop-check"
PROMPT_PATH = "/api/claude/prompt-seen"  # D287


@dataclass(frozen=True)
class Job:
    kind: str  # "local", "cloud" or "saga" (D272g)
    id: str
    name: str
    status: str
    detail: str | None = None  # a running Saga job's line from its output (D303c)

    def text(self) -> str:
        """A running job in a few words (A222): the name already says Saga, local or cloud."""
        detail = f": {self.detail}" if self.detail else ""
        return f"{self.name} ({self.status.replace('_', ' ')}{detail})"


LOCAL_ACTIVE = ("starting", "queued", "running", "cancelling")
CLOUD_ACTIVE = ("starting", "running")
SAGA_ACTIVE = ("submitted", "queued", "running")  # saga_watch.ACTIVE


def _age(job: dict[str, Any]) -> float:
    from datetime import UTC, datetime

    stamp = job.get("started") or job.get("created")
    try:
        when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (datetime.now(UTC) - when).total_seconds()


def claude_jobs(
    local: list[dict[str, Any]],
    cloud: list[dict[str, Any]],
    saga: list[dict[str, Any]] | None = None,
) -> dict[tuple[str, str], Job]:
    """The jobs Claude started that are still under way, by (kind, id). A Saga job is followed
    by the app until it ends or is given up on (`saga_watch.gives_up`), so no age applies."""
    out: dict[tuple[str, str], Job] = {}
    for kind, jobs, active in (
        ("local", local, LOCAL_ACTIVE),
        ("cloud", cloud, CLOUD_ACTIVE),
        ("saga", saga or [], SAGA_ACTIVE),
    ):
        for job in jobs:
            if job.get("started_by") != "claude" or job.get("status") not in active:
                continue
            if kind != "saga" and _age(job) > MAX_AGE:
                continue
            name = str(job.get("name") or job["id"])
            detail = job.get("progress") if kind == "saga" else None
            out[(kind, job["id"])] = Job(kind, job["id"], name, str(job["status"]), detail)
    return out


def _minutes(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


# A222: short, since the system prompt's "Work on its own" section already says what to do.
GOAL_CHECK = (
    "Work on its own: if part of the request is still open and you can do it without the "
    "person, go on; otherwise end the turn without repeating your summary."
)


def finished_reason(done: list[tuple[Job, str]], running: list[Job]) -> str:
    """One line per job that ended (A222), only what changed: `status` of a Saga job is its
    whole line (`saga_watch.ended_text`). What to do is in the guide, named once."""
    lines = [
        status if job.kind == "saga" else f"{job.name} ended ({status.replace('_', ' ')})"
        for job, status in done
    ]
    if any(job.kind == "local" for job, _ in done):
        lines.append("(get_local_job)")
    if any(job.kind == "cloud" for job, _ in done):
        lines.append("(get_cloud_job)")
    if running:
        lines.append("Still running: " + "; ".join(job.text() for job in running) + ".")
    return "\n".join(lines) + "\nGo on (guide: 'You are working on your own')."


def waiting_reason(running: list[Job], waited: float) -> str:
    return (
        f"Still running after {_minutes(waited)}: "
        + "; ".join(job.text() for job in running)
        + ". Do other work that does not need them, else end the turn with one line: the app "
        "wakes you when a job ends."
    )


Jobs = Callable[[], list[dict[str, Any]]]


def _none() -> list[dict[str, Any]]:
    return []


async def wait_for_jobs(
    local_jobs: Jobs,
    cloud_jobs: Jobs,
    still_on: Callable[[], bool],
    gone: Callable[[], Awaitable[bool]] | None = None,
    wait: float = WAIT,
    every: float = LOCAL_EVERY,
    cloud_every: float = CLOUD_EVERY,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    clock: Callable[[], float] = time.monotonic,
    saga_jobs: Jobs = _none,
) -> tuple[list[Job], list[tuple[Job, str]], float]:
    """Wait until a job Claude started ends, the switch goes off or `wait` is over. Returns the
    jobs still running, those that ended with their status, and the time waited. `gone`: the
    request's client went away, so the wait ends. Cloud jobs
    are looked at only every `cloud_every` seconds, as each look fetches from GitHub. Saga jobs
    (D272g) are read from what the app's watcher wrote, which costs nothing on Saga. The
    lists are read in a worker thread; the wait itself is cancelled with the request."""
    start = clock()
    local = await anyio.to_thread.run_sync(local_jobs)
    cloud = await anyio.to_thread.run_sync(cloud_jobs)
    saga = await anyio.to_thread.run_sync(saga_jobs)
    running = claude_jobs(local, cloud, saga)
    last_cloud = start
    while running and still_on() and clock() - start < wait:
        await sleep(min(every, max(wait - (clock() - start), 0.0)))
        if gone is not None and await gone():
            break  # nobody waits for the answer any more (the terminal closed)
        local = await anyio.to_thread.run_sync(local_jobs)
        if any(kind == "cloud" for kind, _ in running) and clock() - last_cloud >= cloud_every:
            cloud, last_cloud = await anyio.to_thread.run_sync(cloud_jobs), clock()
        if any(kind == "saga" for kind, _ in running):
            saga = await anyio.to_thread.run_sync(saga_jobs)
        now = claude_jobs(local, cloud, saga)
        ended = [key for key in running if key not in now]
        if ended:
            statuses = {
                (kind, job["id"]): str(job.get("status"))
                for kind, jobs in (("local", local), ("cloud", cloud), ("saga", saga))
                for job in jobs
            }
            done = [(running[key], statuses.get(key, "gone")) for key in ended]
            return list(now.values()), done, clock() - start
        running = now
    return list(running.values()), [], clock() - start


# ---------- the hook itself, run by Claude Code ----------


def hook_main(argv: list[str]) -> None:
    """`chembook3d claude-stop --url <app>`: read the Stop hook's input, ask the app, and block
    the stop when it says so. Any failure lets the turn end, as if there were no hook."""
    import argparse

    import httpx

    parser = argparse.ArgumentParser(prog="chembook3d claude-stop")
    parser.add_argument("--url", required=True)
    args = parser.parse_args(argv)
    try:
        data = json.load(sys.stdin)
    except (ValueError, OSError):
        return
    body = {
        "session_id": str(data.get("session_id") or ""),
        "stop_hook_active": bool(data.get("stop_hook_active")),
    }
    while True:
        asked = time.monotonic()
        try:
            response = httpx.post(
                args.url.rstrip("/") + PATH,
                json=body,
                headers={"X-Chembook-Client": "claude-stop"},
                timeout=httpx.Timeout(WAIT + 120.0, connect=5.0),
            )
            answer = response.json() if response.is_success else {}
        except (httpx.HTTPError, ValueError):
            return
        if answer.get("decision") != "wait":
            break
        # D272g: only Saga jobs run; ask again without waking Claude (never in a tight loop)
        time.sleep(max(0.0, AGAIN_AFTER - (time.monotonic() - asked)))
    if answer.get("decision") == "block" and answer.get("reason"):
        print(json.dumps({"decision": "block", "reason": answer["reason"]}))


def prompt_main(argv: list[str]) -> None:
    """D287: `chembook3d claude-prompt --url <app>`, the panel's UserPromptSubmit hook while
    Claude works on its own: tell the app that Claude now has what the person typed so far.
    Prints nothing (Claude Code would add it to the message), and any failure is ignored."""
    import argparse

    import httpx

    parser = argparse.ArgumentParser(prog="chembook3d claude-prompt")
    parser.add_argument("--url", required=True)
    args = parser.parse_args(argv)
    try:
        data = json.load(sys.stdin)
        httpx.post(
            args.url.rstrip("/") + PROMPT_PATH,
            json={"session_id": str(data.get("session_id") or "")},
            headers={"X-Chembook-Client": "claude-stop"},
            timeout=5.0,
        )
    except (ValueError, OSError, httpx.HTTPError):
        return
