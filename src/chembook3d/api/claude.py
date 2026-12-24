"""HTTP and WebSocket API of the Claude panel (D92). The terminal itself is in
`claude_panel.py`.

A terminal is new attack surface, so the WebSocket takes a connection only when all of these
hold: the app is bound to the loopback address, the request names a loopback host (no DNS
rebinding), the page comes from a loopback origin (WebSockets are not covered by the browser's
same-origin rule), and it carries a one-time token that only the app's own page can read
(`POST /api/claude/sessions`). The process it starts is always `claude`, never a shell.

The panel also shows a `claude --cloud` launch of a calculation job (D93) that stops at a
question, such as whether Claude Code may trust the investigation folder: the app answers none
itself, so the user answers it in the panel, through a second WebSocket with its own one-time
token, which only the app's page can ask for (it must send its origin).
"""

import asyncio
import contextlib
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from starlette.datastructures import Headers

from chembook3d import (
    autonomy,
    claude_panel,
    cloud_jobs,
    keep_going,
    local_jobs,
    playgrounds,
    saga_watch,
)
from chembook3d.api.live import own_origin
from chembook3d.api.routes import _investigation

router = APIRouter(prefix="/api/claude")

LOOPBACK_ADDRESSES = {"127.0.0.1", "::1"}
LOOPBACK_NAMES = LOOPBACK_ADDRESSES | {"localhost"}
TOKEN_LIFETIME = 60.0  # seconds between asking for a terminal and connecting to it
MAX_TERMINALS = 4
# WebSocket close codes: policy violation, and "try again later" when too many are open.
POLICY = 1008
BUSY = 1013


@dataclass
class _Launch:
    expires: float
    resume: bool
    folder: Path
    name: str
    app_url: str
    alone: claude_panel.Alone | None = None  # D223: Claude works on its own in this session
    playground: claude_panel.Playground | None = None  # D235i: the investigation is a playground


@dataclass
class _View:
    expires: float
    run: cloud_jobs.Launch


@dataclass
class Panel:
    """The panel's state on the app: launch tokens not yet used, and running terminals."""

    launches: dict[str, _Launch] = field(default_factory=dict)
    terminals: set[claude_panel.Terminal] = field(default_factory=set)
    views: dict[str, _View] = field(default_factory=dict)  # tokens for a cloud job's launch

    def take(self, token: str) -> _Launch | None:
        now = time.monotonic()
        for key in [k for k, v in self.launches.items() if v.expires < now]:
            del self.launches[key]
        return self.launches.pop(token, None)

    def take_view(self, token: str) -> _View | None:
        now = time.monotonic()
        for key in [k for k, v in self.views.items() if v.expires < now]:
            del self.views[key]
        return self.views.pop(token, None)

    def close_all(self) -> None:
        for terminal in list(self.terminals):
            terminal.close()
        self.terminals.clear()


def _panel(app) -> Panel:
    panel = getattr(app.state, "claude_panel", None)
    if panel is None:
        panel = app.state.claude_panel = Panel()
    return panel


def _hostname(host_header: str) -> str:
    return (urlsplit(f"//{host_header}").hostname or "").lower()


def _bound_locally(scope) -> bool:
    server = scope.get("server")
    return bool(server) and server[0] in LOOPBACK_ADDRESSES


def _refusal(scope, headers: Headers) -> str | None:
    """Why a request may not use the panel, or None."""
    if not _bound_locally(scope):
        return "The Claude panel works only while the app listens on 127.0.0.1."
    client = scope.get("client")
    if not client or client[0] not in LOOPBACK_ADDRESSES:
        return "The Claude panel accepts connections from this computer only."
    if _hostname(headers.get("host", "")) not in LOOPBACK_NAMES:
        return "The Claude panel must be opened at 127.0.0.1 or localhost."
    origin = headers.get("origin")
    if origin is not None and not own_origin(scope, origin):  # D312c: this app's port only
        return "The Claude panel accepts requests from the app's own page only."
    return None


class InstallHint(BaseModel):
    command: str
    docs: str


class PanelStatus(BaseModel):
    available: bool  # `claude` was found
    enabled: bool  # the panel may be used from this page
    reason: str | None = None  # why not, when it may not
    notebook_tools: bool  # the chembook3d MCP server (D91) is part of this app
    install: InstallHint


@router.get("")
def panel_status(request: Request) -> PanelStatus:
    refusal = _refusal(request.scope, request.headers)
    return PanelStatus(
        available=claude_panel.find_claude() is not None,
        enabled=refusal is None,
        reason=refusal,
        notebook_tools=claude_panel.notebook_server() is not None,
        install=InstallHint(**claude_panel.install_hint()),
    )


class LaunchIn(BaseModel):
    resume: bool = False  # continue the investigation's last conversation (`claude --continue`)


class LaunchOut(BaseModel):
    token: str


@router.post("/sessions")
def new_session(body: LaunchIn, request: Request) -> LaunchOut:
    refusal = _refusal(request.scope, request.headers)
    if refusal is not None:
        raise HTTPException(403, refusal)
    investigation = _investigation(request)
    if claude_panel.find_claude() is None:
        raise HTTPException(409, "Claude Code is not installed on this computer.")
    token = secrets.token_urlsafe(32)
    port = request.scope["server"][1]
    _panel(request.app).launches[token] = _Launch(
        expires=time.monotonic() + TOKEN_LIFETIME,
        resume=body.resume,
        folder=investigation.folder,
        name=investigation.name,
        app_url=f"http://127.0.0.1:{port}",
        alone=_alone(request, investigation.folder),
        playground=_playground(investigation),
    )
    return LaunchOut(token=token)


def _playground(investigation) -> claude_panel.Playground | None:
    found = playgrounds.describe(investigation)
    if found is None:
        return None
    return claude_panel.Playground(name=found["name"], original=found["original_name"])


# ---------- Claude working on its own (D223) ----------


def _alone(request: Request, folder: Path) -> claude_panel.Alone | None:
    state: autonomy.Autonomy = request.app.state.live.autonomy
    if not state.on_for(folder):
        return None
    return claude_panel.Alone(
        limit=autonomy.limit_text(state.job_limit), cloud=state.cloud, saga_jobs=state.saga_jobs
    )


class SagaWatchOut(BaseModel):
    following: int  # Saga jobs of Claude's not yet seen to end
    running: int  # of those, the ones whose wrapper log says they started
    paused: list[str]  # servers with no login: the app waits for the person to log in again
    checked: str | None = None  # when the app last looked
    next_check: str | None = None
    # D272b: the jobs Claude submitted without the dialog, still followed; each has a Stop
    unattended: list[dict] = Field(default_factory=list)
    budget: dict | None = None  # the standing budget as the app last read it from Saga
    # D320a: jobs followed in the folder that no server entry of this computer matches
    login_needed: list[str] = Field(default_factory=list)


class AutonomyOut(BaseModel):
    on: bool  # for the investigation open in the app
    job_limit: int  # seconds: the longest local job Claude may start on its own
    job_limits: list[int]  # what the dialog offers
    cloud: bool  # Claude may also start cloud sessions without asking
    saga_jobs: bool = False  # D272b: and submit Saga node jobs within the standing budget
    since: str | None = None
    backup: str | None = None  # the copy of the database made when it was turned on
    saga: SagaWatchOut | None = None  # D272g: the Saga jobs the app follows, while on
    rule_notice: str | None = None  # D306f: the latest use of a standing rule, in the last day


class AutonomyIn(BaseModel):
    on: bool
    job_limit: int = Field(autonomy.DEFAULT_JOB_LIMIT, ge=60, le=14 * 24 * 3600)
    cloud: bool = False
    saga_jobs: bool = False  # D272b: only from this page; no MCP tool sets it


def _autonomy_out(request: Request) -> AutonomyOut:
    state: autonomy.Autonomy = request.app.state.live.autonomy
    investigation = getattr(request.app.state, "investigation", None)
    on = investigation is not None and state.on_for(investigation.folder)
    return AutonomyOut(
        on=on,
        job_limit=state.job_limit if on else autonomy.DEFAULT_JOB_LIMIT,
        job_limits=list(autonomy.JOB_LIMITS),
        cloud=state.cloud if on else False,
        saga_jobs=state.saga_jobs if on else False,
        since=state.since if on else None,
        backup=state.backup if on else None,
        saga=SagaWatchOut(**saga_watch.summary(investigation.folder)) if on else None,
        rule_notice=_rule_notice(investigation),
    )


def _rule_notice(investigation) -> str | None:
    """D306f: one line for the panel when a standing rule approved a scan top lately."""
    from chembook3d import standing_rules

    if investigation is None:
        return None
    info = investigation.info()
    return standing_rules.notice(info.uuid if info else None, investigation.folder)


@router.get("/autonomy")
def autonomy_status(request: Request) -> AutonomyOut:
    """Whether Claude works on its own in the open investigation, and within what."""
    return _autonomy_out(request)


@router.put("/autonomy")
def set_autonomy(body: AutonomyIn, request: Request) -> AutonomyOut:
    """The switch "Work on its own", from the app's own page only: Claude has no
    way to turn it on (the MCP server sends no origin). Turning it on copies the database to
    backups/ first. Either way every running panel terminal is stopped, since its permissions
    were written when it started; the page starts Claude again and continues the conversation.
    """
    refusal = _refusal(request.scope, request.headers)
    if refusal is not None:
        raise HTTPException(403, refusal)
    if not request.headers.get("origin"):
        raise HTTPException(403, "Only the app's own page can change how Claude works")
    investigation = _investigation(request)
    state: autonomy.Autonomy = request.app.state.live.autonomy
    if body.on and investigation.read_only:
        # D235h, Q64: a merged playground is read-only; there is nothing for Claude to do there
        from chembook3d.api.live import read_only_message

        raise HTTPException(409, read_only_message(investigation))
    if body.on:
        # D235i: a playground needs no backup; its base and its original are the copy
        playground = playgrounds.describe(investigation) is not None
        state.turn_on(
            investigation.folder,
            body.job_limit,
            body.cloud,
            backup=not playground,
            saga_jobs=body.saga_jobs,
        )
    else:
        state.turn_off()
    _panel(request.app).close_all()
    return _autonomy_out(request)


# ---------- Claude keeps going on its own (D231) ----------


class StopCheckIn(BaseModel):
    session_id: str = Field("", max_length=200)
    stop_hook_active: bool = False


@router.post("/prompt-seen", status_code=204)
async def prompt_seen(body: StopCheckIn, request: Request) -> None:
    """D287: asked by the panel's UserPromptSubmit hook (`chembook3d claude-prompt`) each time
    Claude Code gives Claude a message while it works on its own: what the person typed so far
    has reached Claude. A stop check then ends the turn at once if they typed more since. Not
    an MCP tool: Claude Code itself calls it, from this computer."""
    refusal = _refusal(request.scope, request.headers)
    if refusal is not None:
        raise HTTPException(403, refusal)
    live = request.app.state.live
    live.prompt_typed[body.session_id] = live.panel_typed
    live.saga_waits.pop(body.session_id, None)  # what was typed during a wait has reached it


class StopCheckOut(BaseModel):
    # "stop": the turn ends; "block": Claude goes on, told `reason`; "wait": only Saga jobs of
    # Claude's run, and the hook asks again without waking Claude (D272g)
    decision: str
    reason: str | None = None


@router.post("/stop-check")
async def stop_check(body: StopCheckIn, request: Request) -> StopCheckOut:
    """Asked by the panel's Stop hook (`chembook3d claude-stop`, written only while Claude works
    on its own) each time Claude is about to end its turn. While a job Claude started runs,
    this waits with it (up to `keep_going.WAIT`) and then says what ended; with nothing running
    it asks Claude once to check the request is done, and again only after it did more work.
    Not an MCP tool: Claude Code itself calls it, from this computer."""
    refusal = _refusal(request.scope, request.headers)
    if refusal is not None:
        raise HTTPException(403, refusal)
    stop = StopCheckOut(decision="stop")
    investigation = getattr(request.app.state, "investigation", None)
    live = request.app.state.live
    state: autonomy.Autonomy = live.autonomy
    if investigation is None or not state.on_for(investigation.folder):
        return stop
    folder = investigation.folder
    # D272g: the person typed in the panel while the hook waited for Saga jobs, or since it was
    # last told to wait: the turn ends, so what they wrote reaches Claude
    typed = live.panel_typed
    # D287: or they wrote since Claude was last given a message (sent while it still worked,
    # so Claude Code holds it until the turn ends): end the turn now, and count it as seen
    waited = live.saga_waits.pop(body.session_id, typed)
    if waited != typed or live.prompt_typed.get(body.session_id, typed) != typed:
        live.prompt_typed[body.session_id] = typed
        return stop
    local, cloud, saga = _job_lists(request, folder)

    def still_on() -> bool:
        current = getattr(request.app.state, "investigation", None)
        return (
            current is not None
            and current.folder == folder
            and state.on_for(folder)
            and live.panel_typed == typed
        )

    # D272g: a Saga job that ended while no turn was ending is told at the next stop
    if told := await asyncio.to_thread(saga_watch.unreported, folder):
        saga_watch.mark_reported(folder, [e["attempt"] for e in told])
        done = [
            (
                keep_going.Job("saga", e["attempt"], saga_watch.name(e), "ended"),
                saga_watch.ended_text(e),
            )
            for e in told
        ]
        running = list(keep_going.claude_jobs(local(), [], saga()).values())
        return StopCheckOut(decision="block", reason=keep_going.finished_reason(done, running))
    running, done, waited = await keep_going.wait_for_jobs(
        local,
        cloud,
        still_on,
        gone=request.is_disconnected,
        wait=keep_going.WAIT,
        every=keep_going.LOCAL_EVERY,
        cloud_every=keep_going.CLOUD_EVERY,
        saga_jobs=saga,
    )
    if not still_on():
        return stop
    if done:
        saga_watch.mark_reported(folder, [job.id for job, _ in done if job.kind == "saga"])
        return StopCheckOut(decision="block", reason=keep_going.finished_reason(done, running))
    if running and all(job.kind == "saga" for job in running):
        # D272g: only Saga jobs are under way; the hook asks again without waking Claude
        live.saga_waits[body.session_id] = typed
        return StopCheckOut(decision="wait")
    if running:
        return StopCheckOut(decision="block", reason=keep_going.waiting_reason(running, waited))
    with live.lock:
        work = live.claude_requests
        if live.stop_checks.get(body.session_id) == work:
            return stop  # asked already, and Claude did nothing since: the turn ends
        live.stop_checks[body.session_id] = work
    return StopCheckOut(decision="block", reason=keep_going.GOAL_CHECK)


def _job_lists(request: Request, folder: Path):
    """The jobs Claude started, as the stop check and wait_for_jobs read them: local jobs,
    cloud sessions (fetched from GitHub) and Saga jobs (from the app's watcher, D272g)."""
    from chembook3d.api.jobs import launcher

    cloud_launcher = launcher(request)

    def local() -> list[dict]:
        return local_jobs.list_jobs(folder)

    def cloud() -> list[dict]:
        records = [j for j in cloud_jobs.list_jobs(folder) if j.get("started_by") == "claude"]
        return [
            cloud_jobs.job_status(folder, j["id"], cloud_launcher, fetch=True)
            for j in records
            if j.get("state") != "draft" and not j.get("fetched")
        ]

    def saga() -> list[dict]:
        return saga_watch.jobs(folder)

    return local, cloud, saga


WAIT_MINUTES = 30  # D285: the longest one wait_for_jobs waits


@router.get("/wait")
async def wait_for_jobs(request: Request, minutes: float = 30) -> dict:
    """D285: Claude's own wait (MCP `wait_for_jobs`): until a local job, cloud session or Saga
    job Claude started ends, the person types in the panel or `minutes` are over; at once when
    none runs. It never starts or checks anything on a server: Saga jobs are read from what the
    app's watcher wrote."""
    refusal = _refusal(request.scope, request.headers)
    if refusal is not None:
        raise HTTPException(403, refusal)
    if not 1 <= minutes <= WAIT_MINUTES:
        raise HTTPException(422, f"Wait 1 to {WAIT_MINUTES} minutes")
    investigation = _investigation(request)
    folder = investigation.folder
    live = request.app.state.live
    typed = live.panel_typed
    local, cloud, saga = _job_lists(request, folder)

    def still_on() -> bool:
        current = getattr(request.app.state, "investigation", None)
        return current is not None and current.folder == folder and live.panel_typed == typed

    running, done, waited = await keep_going.wait_for_jobs(
        local,
        cloud,
        still_on,
        gone=request.is_disconnected,
        wait=minutes * 60,
        every=keep_going.LOCAL_EVERY,
        cloud_every=keep_going.CLOUD_EVERY,
        saga_jobs=saga,
    )
    if done:
        saga_watch.mark_reported(folder, [job.id for job, _ in done if job.kind == "saga"])
    answer: dict = {
        "waited_minutes": round(waited / 60, 1),
        "ended": [
            status if job.kind == "saga" else f"“{job.name}” ({status.replace('_', ' ')})"
            for job, status in done
        ],
        "running": [job.text() for job in running],
    }
    if live.panel_typed != typed:
        answer["next"] = "The person wrote in the panel."
    elif done:
        answer["next"] = "Read the results and go on."
    elif running:
        answer["next"] = "Still running: do other work, wait again or end the turn."
    else:
        answer["next"] = "Nothing you started is running."
    return answer


def _size(value: str | None, default: int) -> int:
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


def _typed(data: str) -> bool:
    """Whether terminal input is the person writing (or pressing Esc), not an escape sequence
    the terminal sends by itself (focus, cursor reports) or a cursor key."""
    return data == "\x1b" or (bool(data) and not data.startswith("\x1b"))


async def _accept_terminal(websocket: WebSocket, panel: Panel) -> tuple[_Launch, str] | None:
    """Accept the connection if it may start a terminal, and return what to launch and the
    `claude` program; else close it and return None."""
    launch = panel.take(websocket.query_params.get("token", ""))  # spent by any attempt
    if launch is None or _refusal(websocket.scope, websocket.headers) is not None:
        await websocket.close(code=POLICY)
        return None
    if len(panel.terminals) >= MAX_TERMINALS:
        await websocket.close(code=BUSY)
        return None
    executable = claude_panel.find_claude()
    if executable is None:
        await websocket.close(code=POLICY)
        return None
    await websocket.accept()
    return launch, executable


def _start_claude(
    websocket: WebSocket,
    launch: _Launch,
    executable: str,
    on_output: Callable[[str | None], None],
) -> claude_panel.Terminal:
    """Claude Code running in the launch's folder, in a terminal of the page's size."""
    work = claude_panel.prepare(
        launch.folder, launch.name, launch.app_url, launch.alone, launch.playground
    )
    return claude_panel.Terminal(
        claude_panel.command(executable, launch.resume),
        work,
        rows=_size(websocket.query_params.get("rows"), 24),
        cols=_size(websocket.query_params.get("cols"), 80),
        on_output=on_output,
    )


async def _send_output(
    websocket: WebSocket, process: claude_panel.Terminal, queue: asyncio.Queue[str | None]
) -> None:
    """Send the terminal's output to the page, and the exit code when None ends the queue."""
    while True:
        text = await queue.get()
        # Join what has piled up, so a burst of output is one message.
        chunks: list[str] = []
        while text is not None:
            chunks.append(text)
            if queue.empty():
                break
            text = queue.get_nowait()
        if chunks:
            await websocket.send_json({"type": "output", "data": "".join(chunks)})
        if text is None:
            await websocket.send_json({"type": "exit", "code": process.exit_code})
            return


def _pass_on(app, process: claude_panel.Terminal, message: dict) -> None:
    """Give the terminal the page's input or new size; any other message is ignored."""
    if message.get("type") == "input" and isinstance(message.get("data"), str):
        if _typed(message["data"]):
            app.state.live.panel_typed += 1  # D272g: ends a wait for Saga
        process.write(message["data"])
    elif message.get("type") == "resize":
        rows, cols = message.get("rows"), message.get("cols")
        if isinstance(rows, int) and isinstance(cols, int):
            process.resize(rows, cols)


async def _receive_input(websocket: WebSocket, process: claude_panel.Terminal) -> None:
    """Pass the page's messages on to the terminal until the page goes away; text that is not
    a JSON object is ignored."""
    while True:
        try:
            message = json.loads(await websocket.receive_text())
        except ValueError:
            continue
        if isinstance(message, dict):
            _pass_on(websocket.app, process, message)


async def _stop_terminal(
    websocket: WebSocket,
    panel: Panel,
    process: claude_panel.Terminal,
    tasks: tuple[asyncio.Task, asyncio.Task],
) -> None:
    """End both directions of the connection, the program and the socket."""
    for task in tasks:
        task.cancel()
    panel.terminals.discard(process)
    # Stopping can wait a moment for the program to exit, so not on the event loop; and it
    # goes on even if this handler is cancelled (the server shutting down).
    await asyncio.shield(asyncio.to_thread(process.close))
    for task in tasks:
        with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
            await task
    with contextlib.suppress(RuntimeError, WebSocketDisconnect):  # the page may be gone
        await websocket.close()


@router.websocket("/terminal")
async def terminal(websocket: WebSocket) -> None:
    """Messages from the page: {"type": "input", "data": text} and
    {"type": "resize", "rows": n, "cols": n}. To the page: {"type": "output", "data": text},
    then {"type": "exit", "code": n} when Claude Code has ended."""
    panel = _panel(websocket.app)
    accepted = await _accept_terminal(websocket, panel)
    if accepted is None:
        return
    launch, executable = accepted

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    def on_output(text: str | None) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, text)

    try:
        process = _start_claude(websocket, launch, executable, on_output)
    except OSError as exc:
        await websocket.send_json({"type": "output", "data": f"Could not start Claude Code: {exc}"})
        await websocket.send_json({"type": "exit", "code": None})
        await websocket.close()
        return
    panel.terminals.add(process)

    sender = asyncio.create_task(_send_output(websocket, process, queue))
    receiver = asyncio.create_task(_receive_input(websocket, process))
    try:
        # Claude Code ended (the sender told the page), or the page went away.
        await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        await _stop_terminal(websocket, panel, process, (sender, receiver))


# ---------- a cloud job's launch waiting for an answer (D93) ----------


class LaunchQuestion(BaseModel):
    job_id: str
    name: str
    screen: str  # what it shows, as text


@router.get("/launches")
def waiting_launches(request: Request) -> list[LaunchQuestion]:
    """`claude --cloud` launches of this investigation's jobs that wait for an answer."""
    refusal = _refusal(request.scope, request.headers)
    if refusal is not None:
        raise HTTPException(403, refusal)
    folder = _investigation(request).folder
    return [
        LaunchQuestion(job_id=run.job_id, name=run.name or run.job_id, screen=run.output())
        for run in request.app.state.cloud_jobs.waiting(folder)
    ]


@router.post("/launches/{job_id}/view")
def launch_view(job_id: str, request: Request) -> LaunchOut:
    refusal = _refusal(request.scope, request.headers)
    if refusal is None and request.headers.get("origin") is None:
        refusal = "Only the app's own page can answer Claude Code's questions."
    if refusal is not None:
        raise HTTPException(403, refusal)
    folder = _investigation(request).folder
    run = request.app.state.cloud_jobs.get(folder, job_id)
    if run is None or not run.running or run.session_id is not None:
        raise HTTPException(404, "That job is not being started.")
    token = secrets.token_urlsafe(32)
    _panel(request.app).views[token] = _View(expires=time.monotonic() + TOKEN_LIFETIME, run=run)
    return LaunchOut(token=token)


@router.websocket("/launch-view")
async def launch_terminal(websocket: WebSocket) -> None:
    """The screen of a `claude --cloud` launch, and the user's keys to it. Messages as for
    the panel's terminal, and {"type": "named", "url": link} once the session exists."""
    view = _panel(websocket.app).take_view(websocket.query_params.get("token", ""))
    if view is None or _refusal(websocket.scope, websocket.headers) is not None:
        await websocket.close(code=POLICY)
        return
    await websocket.accept()
    run = view.run
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, str | None]] = asyncio.Queue()

    def viewer(kind: str, data: str | None) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, (kind, data))

    screen = run.watch(viewer)
    if screen:
        await websocket.send_json({"type": "output", "data": screen})
    if run.ended:
        await websocket.send_json({"type": "exit", "code": run.exit_code})
        await websocket.close()
        return
    # Claude Code draws its screen again for the panel's size.
    run.resize(
        max(2, min(_size(websocket.query_params.get("rows"), 24), 500)),
        max(10, min(_size(websocket.query_params.get("cols"), 80), 1000)),
    )

    async def send_output() -> None:
        while True:
            kind, data = await queue.get()
            if kind == "output":
                await websocket.send_json({"type": "output", "data": data})
            elif kind == "named":
                await websocket.send_json({"type": "named", "url": data})
                return
            else:
                await websocket.send_json({"type": "exit", "code": run.exit_code})
                return

    async def receive_input() -> None:
        while True:
            try:
                message = json.loads(await websocket.receive_text())
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("type") == "input" and isinstance(message.get("data"), str):
                run.answer(message["data"])
            elif message.get("type") == "resize":
                rows, cols = message.get("rows"), message.get("cols")
                if isinstance(rows, int) and isinstance(cols, int):
                    run.resize(max(2, min(rows, 500)), max(10, min(cols, 1000)))

    sender = asyncio.create_task(send_output())
    receiver = asyncio.create_task(receive_input())
    try:
        await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (sender, receiver):
            task.cancel()
        run.unwatch(viewer)  # the launch itself goes on
        for task in (sender, receiver):
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError):
                await task
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close()
