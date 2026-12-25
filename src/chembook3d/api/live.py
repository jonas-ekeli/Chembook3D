"""The app's live link with Claude (D91, FR-MCP).

- A change counter: every request that changes the investigation counts one change, with the
  client that made it (the `X-Chembook-Client` header). Open tabs wait on `GET /api/live` and
  reload when another client (Claude, or another tab) changed something.
- The selection a tab reports, and the energy level, type and reference it shows, which Claude
  reads to know what "this node" is.
- Confirmations: Claude cannot delete anything itself. It asks with `POST /api/confirmations`;
  the tab shows what would go, and only the user's Confirm there makes the app do it.
"""

import asyncio
import re
import sys
import threading
import time
import traceback
import uuid
from collections import deque
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import anyio.from_thread
import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from chembook3d import playgrounds
from chembook3d.api.identity import check_investigation_identity
from chembook3d.api.routes import DbSession
from chembook3d.autonomy import Autonomy
from chembook3d.models import (
    AlignmentSet,
    Branch,
    Calculation,
    ConformerEquilibrium,
    EnergyProfile,
    GroupNode,
    InvestigationInfo,
    Node,
    NodeNote,
    ReactionStep,
    Selectivity,
    StericProfile,
    SubInvestigation,
    Transition,
    Turnover,
)
from chembook3d.remote import client as keeper_client
from chembook3d.services import branches as branch_service
from chembook3d.services import calculation_removal, history, import_undo, node_merge, proposals
from chembook3d.services import groups as group_service
from chembook3d.services import nodes as node_service
from chembook3d.services import species as species_service
from chembook3d.services import steps as step_service
from chembook3d.services import sub_investigations as sub_service
from chembook3d.services import transitions as transition_service
from chembook3d.services.records import RecordError, get

router = APIRouter(prefix="/api")

CLIENT_HEADER = "x-chembook-client"
AGENT = "claude"  # the client name `chembook3d mcp` sends; its changes are "claude" in the history

DEFAULT_TIMEOUT = 120.0  # seconds a confirmation waits for the user's answer (A38)
LONGEST_WAIT = 30.0  # one long poll; the caller asks again

# Requests that change nothing in the investigation, so open tabs need not reload.
QUIET = re.compile(
    r"^/api/("
    r"live|selection|view-state|confirmations(/.*)?"
    r"|page(/.*)?"  # D226: what Claude asks the open page to do; the page's own saves count
    r"|energies/(profile|table|table\.csv)|pathways/extend|overlay|snapshot|snapshot/save|atom-match|measurements"
    r"|scan-paths|scan-paths/plan|calculations/[^/]+/steps/trim-preview"
    r"|steric-profiles/[^/]+/(difference|table\.csv)"
    r"|imports|imports/[^/]+|imports/[^/]+/preview|playgrounds/merge/preview"
    r"|batch-imports|batch-imports/[^/]+|batch-imports/[^/]+/preview"
    r"|note-images|source-files/[^/]+/open|claude(/.*)?|remote(/.*)?|presence(/.*)?|shutdown"
    r"|inspections(/.*)?"  # D123c: reading a file, and staging it for the import preview
    r"|scan-editor(/.*)?"  # D135: scans put together without importing anything
    r"|builder(/.*)?"  # D139: the Edit structure window's tools, nothing stored
    r"|server-files(/.*)?"  # D124, D126: files on a server, not the notebook
    r"|archive/plan|archive/runs/[^/]+/outputs"  # D315: a plan, and files sent to a server
    r"|energy-profiles(/.*)?"  # D190: the drawer saves its profile on every step (see PROFILES)
    r"|jobs|jobs/(?![^/]+/import-path$).*"  # importing a scan path changes the notebook
    r"|local/(?!jobs/[^/]+/import$).*"  # D213: only importing a local result changes it
    r")$"
)

# D227: a saved energy profile Claude makes, changes or deletes. Quiet as the drawer's own saves
# are, but an open drawer reads the saved profiles only when it starts, so the tabs are told.
PROFILES = re.compile(r"^/api/energy-profiles(/.*)?$")

# Identity discovery, explicit opening and computer-wide folder browsing must work from a
# stale tab. Close/sync/settings stay guarded: their target depends on the active notebook.
IDENTITY_DISCOVERY = re.compile(
    r"^/api/(live|presence|investigation|health|folders|remote|investigations"
    r"|investigations/open|investigations/clone|sync/resolve"
    r"|playgrounds|playgrounds/discard-preview|playgrounds/discard"  # D235: start page
    r"|playgrounds/merge/start"  # D235h: opens the playground's original
    r"|playgrounds/detach|playgrounds/detach-preview)$"  # D236: opens the moved playground
)

# D235h, Q64: what a merged playground, which is read-only, still takes besides reading:
# opening, closing and the start page; the app's and the tab's own state (settings, the live
# link, presence, the selection, the saved view, which is then not saved); Claude's panel
# sessions and the switch (turning it on is refused in api/claude.py); what Claude asks the page
# to do; and requests that only read with a body (the read-only copy, the energy table,
# overlays, measurements). Everything else that is not GET, HEAD or OPTIONS is refused, and the
# database's connections are query-only behind this (investigation._query_only).
READ_ONLY_TAKES = re.compile(
    r"^/api/("
    r"investigations(/.*)?|playgrounds(/.*)?|settings(/.*)?|shutdown"
    r"|live|presence(/.*)?|selection|view-state"
    r"|claude/(sessions|autonomy|stop-check)|page(/.*)?"
    r"|snapshot|snapshot/save|energies/(profile|table|table\.csv)|pathways/(extend|alternatives|placements)"
    r"|overlay|atom-match|measurements"
    r")$"
)


@dataclass
class Confirmation:
    id: str
    action: str
    params: dict[str, Any]
    summary: str
    reason: str
    folder: str
    expires: float
    status: str = "pending"  # pending, running, done, refused, expired, failed
    preview: str | None = None
    result: Any = None
    error: str | None = None
    # failed on an unexpected error or a lost reply, not on the app's refusal
    crashed: bool = False
    finished: float | None = None
    unasked: bool = False  # D223: Claude's own record, deleted without asking while it works alone
    # D303d (Q133 c): named ways the person picks one of in the dialog; Claude may suggest one,
    # and the pick goes into the action's params under `choice` before its request runs
    choices: list[dict[str, str]] | None = None
    suggested: str | None = None
    choice: str | None = None
    # D306: approved on the person's standing rule, not in the dialog: {id, use, uses_allowed,
    # created_at, created_by, choice}. Never set from a request; only `ask` sets it.
    standing_rule: dict[str, Any] | None = None


confirmed_action: ContextVar[Confirmation | None] = ContextVar("confirmed_action", default=None)


@dataclass
class PageCommand:
    """D226: something Claude asks the open page to do, as the user would there."""

    id: str
    action: str
    params: dict[str, Any]
    folder: str
    expires: float
    status: str = "pending"  # pending, running (a tab took it), done, failed, expired
    result: dict[str, Any] | None = None
    error: str | None = None
    finished: float | None = None


# The seconds a confirmation waits for the person's answer: what Claude asks for is kept between
# these. Module-level so a test of an unanswered one need not wait out the real floor.
MIN_CONFIRM_TIMEOUT = 5.0
MAX_CONFIRM_TIMEOUT = 600.0

LISTENING = 45.0  # seconds after its last poll a tab still counts as open (one poll: 30 s)


@dataclass
class LiveState:
    """Kept in memory by the running app; nothing here is saved in the investigation."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    version: int = 0
    changes: deque[tuple[int, str]] = field(default_factory=lambda: deque(maxlen=500))
    confirm_version: int = 0
    confirmations: dict[str, Confirmation] = field(default_factory=dict)
    selection: dict[str, Any] | None = None
    autonomy: Autonomy = field(default_factory=Autonomy)  # D223: Claude working on its own
    commands: dict[str, PageCommand] = field(default_factory=dict)  # D226
    listeners: dict[str, float] = field(default_factory=dict)  # tab: when it last polled
    profiles_version: int = 0  # D227: counts Claude's changes to the saved energy profiles
    claude_requests: int = 0  # D231: requests Claude's notebook tools made, for its stop check
    stop_checks: dict[str, int] = field(default_factory=dict)  # session: claude_requests then
    # D272g: keys the person typed into the panel's terminal, so a stop check waiting only for
    # Saga jobs ends when they write to Claude; and the count when each session was told "wait"
    panel_typed: int = 0
    saga_waits: dict[str, int] = field(default_factory=dict)
    # D287: session: panel_typed when Claude was last given a message (its UserPromptSubmit)
    prompt_typed: dict[str, int] = field(default_factory=dict)

    def profiles_changed(self) -> None:
        """Claude changed a saved energy profile: the tabs' polls answer, as for a confirmation."""
        with self.lock:
            self.profiles_version += 1
            self.confirm_version += 1

    def changed(self, client: str) -> None:
        with self.lock:
            self.version += 1
            self.changes.append((self.version, client))

    def changed_by_others(self, since: int, client: str) -> bool:
        """Whether anyone but `client` changed something after `since`."""
        with self.lock:
            if since >= self.version:
                return False
            if not self.changes or since < self.changes[0][0] - 1:
                return True  # older than what is kept: assume so
            return any(v > since and c != client for v, c in self.changes)

    def settle(self, folder: str | None) -> None:
        """Expire requests nobody answered in time, or made for an investigation that is no
        longer open, and forget old answers."""
        now = time.monotonic()
        with self.lock:
            for c in self.confirmations.values():
                if c.status == "pending" and (now >= c.expires or c.folder != folder):
                    self._finish(c, "expired")
            for key in [
                k
                for k, c in self.confirmations.items()
                if c.finished is not None and now - c.finished > 600
            ]:
                del self.confirmations[key]
            for command in self.commands.values():
                if command.finished is None and (
                    now >= command.expires or command.folder != folder
                ):
                    command.status = "expired"
                    command.finished = now
                    self.confirm_version += 1
            for key in [
                k
                for k, c in self.commands.items()
                if c.finished is not None and now - c.finished > 600
            ]:
                del self.commands[key]

    def heard(self, client: str) -> None:
        """A tab polled: it is open, and can be asked to do something (D226)."""
        if client and client != AGENT:
            with self.lock:
                self.listeners[client] = time.monotonic()

    def gone(self, client: str) -> None:
        with self.lock:
            self.listeners.pop(client, None)

    def listening(self) -> bool:
        now = time.monotonic()
        with self.lock:
            for key in [k for k, at in self.listeners.items() if now - at > LISTENING]:
                del self.listeners[key]
            return bool(self.listeners)

    def asked(self) -> list[PageCommand]:
        with self.lock:
            return [c for c in self.commands.values() if c.status == "pending"]

    def pending(self) -> list[Confirmation]:
        with self.lock:
            return [c for c in self.confirmations.values() if c.status == "pending"]

    def _finish(self, confirmation: Confirmation, status: str) -> None:
        confirmation.status = status
        confirmation.finished = time.monotonic()
        self.confirm_version += 1


def live_state(request: Request) -> LiveState:
    return request.app.state.live


def _folder(request: Request) -> str | None:
    investigation = getattr(request.app.state, "investigation", None)
    return None if investigation is None else str(investigation.folder)


class ChangeTracker:
    """Counts each successful request that changes the investigation, and marks what Claude
    does as "claude" in the history (D91)."""

    def __init__(self, app: ASGIApp, live: LiveState) -> None:
        self.app = app
        self.live = live

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        client = ""
        for name, value in scope.get("headers", []):
            if name == CLIENT_HEADER.encode():
                client = value.decode("latin-1")[:100]
        path: str = scope["path"]
        if path.startswith("/api/") and not IDENTITY_DISCOVERY.fullmatch(path):
            try:
                check_investigation_identity(Request(scope))
            except HTTPException as exc:
                await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(
                    scope, receive, send
                )
                return
        refused = _read_only(scope, path)
        if refused is not None:
            await JSONResponse({"detail": refused}, status_code=409)(scope, receive, send)
            return
        counts = (
            scope["method"] not in ("GET", "HEAD", "OPTIONS")
            and path.startswith("/api/")
            and not QUIET.match(path)
        )
        profiles = (
            client == AGENT
            and scope["method"] not in ("GET", "HEAD", "OPTIONS")
            and PROFILES.match(path) is not None
        )
        if client == AGENT and path.startswith("/api/"):
            with self.live.lock:
                self.live.claude_requests += 1  # D231: Claude did something since it stopped
        status: dict[str, int] = {}

        async def watched(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        token = history.SOURCE.set(AGENT if client == AGENT else "manual")
        made = history.MADE.set(self.live.autonomy)  # D223: what Claude made, for its deletes
        # D312d: only the person's actions on the page are use of a server login; whatever the
        # agent asks reaches the keeper as quiet, as the Saga watcher's reads do (D272g), so the
        # idle logout (A69) counts from the person's last action. Set once here for the whole
        # request: sync routes (anyio's worker threads), asyncio.to_thread, anyio.from_thread
        # and the tasks a route starts all run in a copy of this context.
        quiet = keeper_client.QUIET.set(True) if client == AGENT else None
        try:
            await self.app(scope, receive, watched if counts or profiles else send)
        finally:
            if quiet is not None:
                keeper_client.QUIET.reset(quiet)
            history.MADE.reset(made)
            history.SOURCE.reset(token)
        if counts and status.get("code", 500) < 400:
            self.live.changed(client)
        if profiles and status.get("code", 500) < 400:
            self.live.profiles_changed()


def _read_only(scope: Scope, path: str) -> str | None:
    """Why a request that would change a merged playground is refused (D235h, Q64), or None."""
    if scope["method"] in ("GET", "HEAD", "OPTIONS") or not path.startswith("/api/"):
        return None
    if READ_ONLY_TAKES.fullmatch(path):
        return None
    investigation = getattr(scope["app"].state, "investigation", None)
    if not getattr(investigation, "read_only", False):
        return None
    return read_only_message(investigation)


def read_only_message(investigation: Any) -> str:
    found = playgrounds.describe(investigation) or {}
    merged = found.get("merged_at")
    when = f" on {merged:%Y-%m-%d}" if merged else ""
    name = found.get("name") or investigation.folder.name
    original = found.get("original_name") or "its original"
    return (
        f"{name} was merged into {original}{when} and is read-only. Make a new playground "
        "from the original to go on."
    )


# ---------- changes ----------


class ChoiceOut(BaseModel):
    value: str
    label: str
    consequence: str


class ConfirmationOut(BaseModel):
    id: str
    action: str
    summary: str
    preview: str | None = None
    reason: str
    status: str
    seconds_left: float
    result: Any = None
    error: str | None = None
    crashed: bool = False  # an unexpected error or a lost reply: part of it may be done
    unasked: bool = False
    choices: list[ChoiceOut] | None = None  # the person picks one in the dialog
    suggested: str | None = None  # Claude's suggestion among them, if any
    choice: str | None = None  # what the person picked
    standing_rule: dict[str, Any] | None = None  # D306: approved on this rule instead


class PageCommandOut(BaseModel):
    id: str
    action: str
    params: dict[str, Any]


class LiveOut(BaseModel):
    version: int
    changed: bool  # another client changed something after `since`
    confirm_version: int
    confirmations: list[ConfirmationOut]  # waiting for the user's answer, oldest first
    commands: list[PageCommandOut] = Field(default_factory=list)  # D226: for a tab to take
    profiles_version: int = 0  # D227: differs once Claude changed a saved energy profile
    investigation: str | None


def _confirmation_out(c: Confirmation) -> ConfirmationOut:
    return ConfirmationOut(
        id=c.id,
        action=c.action,
        summary=c.summary,
        preview=c.preview,
        reason=c.reason,
        status=c.status,
        seconds_left=max(0.0, round(c.expires - time.monotonic(), 1)),
        result=c.result,
        error=c.error,
        crashed=c.crashed,
        unasked=c.unasked,
        choices=[ChoiceOut(**x) for x in c.choices] if c.choices else None,
        suggested=c.suggested,
        choice=c.choice,
        standing_rule=c.standing_rule,
    )


@router.get("/live", response_model=LiveOut)
async def live(
    request: Request,
    since: int | None = None,
    confirmations: int | None = None,
    client: str = "",
    wait: float = 0,
    expected_investigation: str | None = None,
):
    """A long poll: answers as soon as another client changed something after `since`, or the
    list of confirmations differs from `confirmations`, or after `wait` seconds."""
    state = live_state(request)
    initial_folder = _folder(request)
    deadline = time.monotonic() + max(0.0, min(wait, LONGEST_WAIT))
    while True:
        state.heard(client)
        state.settle(_folder(request))
        changed = since is not None and state.changed_by_others(since, client)
        if (
            changed
            # D91: identity must update even for this client's own close, before a slow
            # push finishes. Explicit identity also catches a switch before this poll began.
            or _folder(request) != initial_folder
            or (
                expected_investigation is not None
                and (_folder(request) or "") != expected_investigation
            )
            or (confirmations is not None and confirmations != state.confirm_version)
            or time.monotonic() >= deadline
            or await request.is_disconnected()
        ):
            break
        await asyncio.sleep(0.2)
    return LiveOut(
        version=state.version,
        changed=changed,
        confirm_version=state.confirm_version,
        confirmations=[_confirmation_out(c) for c in state.pending()],
        commands=[PageCommandOut(id=c.id, action=c.action, params=c.params) for c in state.asked()],
        profiles_version=state.profiles_version,
        investigation=_folder(request),
    )


# ---------- selection ----------


class SelectionIn(BaseModel):
    nodes: list[str] = Field(default_factory=list)  # nodes and free species
    groups: list[str] = Field(default_factory=list)
    transitions: list[str] = Field(default_factory=list)
    branch_id: str | None = None
    view: str = "canvas"  # canvas, history or analyses
    level: str | None = None  # the composite level key the tab shows energies at
    energy_type: str | None = None
    reference_id: str | None = None


@router.put("/selection", status_code=204)
def report_selection(body: SelectionIn, request: Request):
    """The tab reports what is selected; the tab used last is the one Claude reads (A38)."""
    investigation = getattr(request.app.state, "investigation", None)
    check_investigation_identity(request, investigation)
    folder = None if investigation is None else str(investigation.folder)
    with live_state(request).lock:
        live_state(request).selection = {"folder": folder, **body.model_dump()}


def _label(record: Any) -> str:
    if isinstance(record, Node):
        if species_service.is_species(record):
            return species_service.label(record)
        return record.label or "Untitled node"
    if isinstance(record, GroupNode):
        return record.label or "Group"
    if isinstance(record, SubInvestigation):
        return record.label or "Sub-investigation"
    return getattr(record, "name", "") or "unnamed"


def _end(session: Session, record_id: str) -> Node | GroupNode | None:
    return session.get(Node, record_id) or session.get(GroupNode, record_id)


@router.get("/selection")
def read_selection(request: Request, session: DbSession) -> dict[str, Any]:
    """What the user has selected in the app, by id and name, with the energy view shown.
    Records deleted since are left out."""
    with live_state(request).lock:
        reported = live_state(request).selection
    if reported is None or reported["folder"] != _folder(request):
        return {"reported": False, "nodes": [], "groups": [], "transitions": [], "branch": None}
    nodes = [n for i in reported["nodes"] if (n := session.get(Node, i)) is not None]
    groups = [g for i in reported["groups"] if (g := session.get(GroupNode, i)) is not None]
    edges = [t for i in reported["transitions"] if (t := session.get(Transition, i)) is not None]
    branch = session.get(Branch, reported["branch_id"]) if reported["branch_id"] else None
    reference = _end(session, reported["reference_id"]) if reported["reference_id"] else None
    return {
        "reported": True,
        "view": reported["view"],
        "nodes": [{"id": n.id, "label": _label(n), "kind": n.kind, "role": n.role} for n in nodes],
        "groups": [
            {
                "id": g.id,
                "label": _label(g),
                "member_ids": [m.id for m in group_service.members(session, g.id)],
            }
            for g in groups
        ],
        "transitions": [
            {
                "id": t.id,
                "source_id": t.source_id,
                "target_id": t.target_id,
                "label": " → ".join(
                    _label(end) if (end := _end(session, i)) else "?"
                    for i in (t.source_id, t.target_id)
                ),
            }
            for t in edges
        ],
        "branch": {"id": branch.id, "name": branch.name} if branch else None,
        "energy_view": {
            "level": reported["level"],
            "type": reported["energy_type"],
            "reference": {"id": reference.id, "label": _label(reference)} if reference else None,
        },
    }


# ---------- confirmations ----------


@dataclass(frozen=True)
class Action:
    """One kind of change that needs the user's Confirm (D91): the request the app makes once
    confirmed, and what the dialog says it does."""

    method: str
    path: str  # with {param} placeholders, each a record id
    describe: Callable[[Session, dict[str, Any]], str | tuple[str, str]]
    body: Callable[[dict[str, Any]], dict[str, Any] | None] = lambda _params: None
    # D223: whether everything the change removes is Claude's own (made by it, and changed by
    # nobody else since); None: it always asks
    own: Callable[[Session, dict[str, Any], Autonomy], bool] | None = None
    # D303d (Q133 c): the named ways the person picks one of in the dialog, each
    # {value, label, consequence}, or None for a plain Confirm; with choices it always asks
    choices: Callable[[dict[str, Any]], list[dict[str, str]] | None] | None = None
    # D303b: the path for these params when it is not always `path`, or None
    route: Callable[[dict[str, Any]], str] | None = None

    @property
    def params(self) -> list[str]:
        return re.findall(r"{(\w+)}", self.path)

    def path_for(self, params: dict[str, Any]) -> str:
        return self.route(params) if self.route is not None else self.path

    def params_for(self, params: dict[str, Any]) -> list[str]:
        """The record ids the path for these params takes."""
        return re.findall(r"{(\w+)}", self.path_for(params))


def _count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _listing(parts: list[str]) -> str:
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _describe_node(session: Session, params: dict[str, Any]) -> str:
    node = get(session, Node, params["node_id"], "Node")
    if species_service.is_species(node):
        uses = len(species_service.usage(session, node.id))
        on = f", which joins or leaves on {_count(uses, 'edge')}" if uses else ""
        return f"Delete the free species “{_label(node)}”{on}"
    calculations = node_service.calculation_count(session, node.id)
    edges = len(transition_service.touching(session, [node.id]))
    notes = session.scalar(
        select(func.count()).select_from(NodeNote).where(NodeNote.node_id == node.id)
    )
    parts = [
        _count(calculations, "calculation") if calculations else "",
        _count(edges, "edge") if edges else "",
        _count(notes, "note") if notes else "",
    ]
    text = f"Delete node “{_label(node)}”"
    if any(parts):
        text += " with " + _listing(parts)
    if node.group_id:
        group = session.get(GroupNode, node.group_id)
        text += f" (a member of group “{_label(group)}”)"
    return text


def _describe_group(session: Session, params: dict[str, Any]) -> str:
    preview = group_service.delete_preview(session, params["group_id"])
    parts = [
        _count(len(preview["members"]), "member"),
        _count(preview["calculations"], "calculation"),
        _count(len(preview["all_transitions"]), "edge"),
    ]
    return f"Delete group “{_label(preview['group'])}” with its contents: " + _listing(parts)


def _describe_dissolve(session: Session, params: dict[str, Any]) -> str:
    preview = group_service.delete_preview(session, params["group_id"])
    members = _count(len(preview["members"]), "member")
    text = f"Dissolve group “{_label(preview['group'])}”: its {members} stay as nodes"
    edges = len(preview["group_transitions"])
    if edges:
        text += f", and {_count(edges, 'edge')} to or from the group go with it"
    if params.get("restore_branches"):
        text += "; members go back to the branches they came from"
    return text


def _describe_sub(session: Session, params: dict[str, Any]) -> str:
    """D193: everything inside goes with the box."""
    found = sub_service.delete_preview(session, params["sub_investigation_id"])
    inside = found.contents
    parts = [
        _count(len(inside.nodes), "node") if inside.nodes else "",
        _count(len(inside.groups), "group") if inside.groups else "",
        _count(len(inside.subs), "sub-investigation") if inside.subs else "",
        _count(found.calculations, "calculation") if found.calculations else "",
        _count(len(found.transitions), "edge") if found.transitions else "",
    ]
    text = f"Delete sub-investigation “{_label(found.sub)}”"
    return text + (" with its contents: " + _listing(parts) if any(parts) else " (it is empty)")


def _describe_sub_dissolve(session: Session, params: dict[str, Any]) -> str:
    found = sub_service.delete_preview(session, params["sub_investigation_id"])
    where = (
        f"“{_label(session.get(SubInvestigation, found.sub.parent_id))}”"
        if found.sub.parent_id
        else "the main canvas"
    )
    return (
        f"Dissolve sub-investigation “{_label(found.sub)}”: what it holds goes back onto {where}, "
        "where the box was; nothing is deleted"
    )


def _describe_step(session: Session, params: dict[str, Any]) -> str:
    step = get(session, ReactionStep, params["step_id"], "Reaction step")
    nodes, groups = _left_without_step(session, step.id)
    left = [_count(len(nodes), "node")] if nodes else []
    if groups:
        left.append(_count(len(groups), "group"))
    text = f"Delete reaction step “{_label(step)}”"
    if left:
        text += f"; {_listing(left)} will have no step"
    return text


def _left_without_step(session: Session, step_id: str) -> tuple[list[Node], list[GroupNode]]:
    """D348: the nodes and groups deleting a step leaves with none. A member whose group is
    in another step is in that one afterwards."""
    groups = list(session.scalars(select(GroupNode).where(GroupNode.step_id == step_id)))
    elsewhere = select(GroupNode.id).where(GroupNode.step_id != step_id)
    moving = set(session.scalars(select(Node.id).where(Node.group_id.in_(elsewhere))))
    nodes = [n for n in step_service.nodes_in(session, step_id) if n.id not in moving]
    return nodes, groups


def _describe_branch(session: Session, params: dict[str, Any]) -> str:
    branch = get(session, Branch, params["branch_id"], "Branch")
    kids = branch_service.children(session, branch.id)
    if kids:
        names = ", ".join(f"“{_label(k)}”" for k in kids)
        raise RecordError(f"Branch “{_label(branch)}” has child branches ({names}) (INV-1)")
    count = len(branch_service.members(session, branch.id))
    text = f"Delete branch “{_label(branch)}”"
    if count:
        text += f"; its {_count(count, 'node')} stay with no branch"
    return text


def _describe_transition(session: Session, params: dict[str, Any]) -> str:
    edge = get(session, Transition, params["transition_id"], "Transition")
    ends = [_end(session, i) for i in (edge.source_id, edge.target_id)]
    text = "Delete the edge " + " → ".join(f"“{_label(e)}”" if e else "?" for e in ends)
    if edge.species:
        text += f" with {_count(len(edge.species), 'free species', 'free species')} on it"
    return text


def _describe_coordinates(session: Session, params: dict[str, Any]) -> str:
    node = get(session, Node, params["node_id"], "Node")
    if not node.geometry:
        raise RecordError(f"Node “{_label(node)}” has no coordinates")
    if node_service.calculation_count(session, node.id):
        # D90: they are the geometry its calculations were run on (ID-4, ID-5).
        raise RecordError(
            f"Node “{_label(node)}” has calculations, so it keeps its coordinates (D90)"
        )
    return (
        f"Remove the coordinates of node “{_label(node)}” ({_count(len(node.geometry), 'atom')});"
        " Restore in its history brings them back"
    )


def _describe_note(session: Session, params: dict[str, Any]) -> str:
    note = get(session, NodeNote, params["note_id"], "Note")
    node = session.get(Node, note.node_id)
    title = f"“{note.title}” " if note.title else ""
    return f"Delete the note {title}on node “{_label(node)}”"


def _describe_undo(session: Session, params: dict[str, Any]) -> str:
    """D102: only one file's import; a batch is undone from the app's history."""
    try:
        entry_id = int(params["entry_id"])
    except ValueError as exc:
        raise RecordError("entry_id must be the id of a history entry") from exc
    found = import_undo.preview_import(session, entry_id)
    if found.blockers:
        raise RecordError("This import cannot be undone: " + "; ".join(found.blockers))
    summary = found.as_dict()
    parts = [_count(len(summary["calculations"]), "calculation")]
    if summary["group"]:
        parts.append(f"the group “{summary['group']['label']}” with its members")
    elif summary["deleted"]:
        parts.append(_count(len(summary["deleted"]), "node") + " it made")
    text = f"Undo the import of {summary['file']}: remove {_listing(parts)}"
    if summary["restored"]:
        text += " and put back what it changed on the node"
    if summary["affected"]:
        text += ". " + ". ".join(summary["affected"])
    return text


def _describe_named(model: type, what: str, param: str) -> Callable[[Session, dict], str]:
    def describe(session: Session, params: dict[str, Any]) -> str:
        record = get(session, model, params[param], what)
        return f"Delete the {what.lower()} “{_label(record)}”"

    return describe


# ---------- D223: what Claude made itself ----------


def _own_nodes(session: Session, made: Autonomy, node_ids: list[str], *more: str) -> bool:
    """The nodes with all that goes when they are deleted: their calculations, notes, the edges
    touching them and the edges a free species is on."""
    ids = [*node_ids, *more]
    if node_ids:
        ids += session.scalars(select(Calculation.id).where(Calculation.node_id.in_(node_ids)))
        ids += session.scalars(select(NodeNote.id).where(NodeNote.node_id.in_(node_ids)))
        ids += [t.id for t in transition_service.touching(session, node_ids)]
        for node_id in node_ids:
            ids += [u.transition_id for u in species_service.usage(session, node_id)]
    return made.owns(*ids)


def _own_node(session: Session, params: dict[str, Any], made: Autonomy) -> bool:
    return _own_nodes(session, made, [params["node_id"]])


def _own_group(session: Session, params: dict[str, Any], made: Autonomy) -> bool:
    preview = group_service.delete_preview(session, params["group_id"])
    edges = [t.id for t in preview["all_transitions"]]
    return _own_nodes(
        session, made, [n.id for n in preview["members"]], preview["group"].id, *edges
    )


def _own_dissolve(session: Session, params: dict[str, Any], made: Autonomy) -> bool:
    preview = group_service.delete_preview(session, params["group_id"])
    return made.owns(preview["group"].id, *(t.id for t in preview["group_transitions"]))


def _own_sub(session: Session, params: dict[str, Any], made: Autonomy) -> bool:
    found = sub_service.delete_preview(session, params["sub_investigation_id"])
    inside = found.contents
    others = [found.sub.id, *(g.id for g in inside.groups), *(s.id for s in inside.subs)]
    others += [t.id for t in found.transitions]
    return _own_nodes(session, made, [n.id for n in inside.nodes], *others)


def _own_undo(session: Session, params: dict[str, Any], made: Autonomy) -> bool:
    plan = import_undo.preview_import(session, int(params["entry_id"]))
    ids = [c.id for c in plan.records.calculations] + [n.id for n in plan.deleted]
    ids += [n.id for n, _field in [*plan.restored, *plan.kept]] + [n.id for n, _a, _r in plan.tags]
    if plan.group is not None:
        ids.append(plan.group.id)
    return made.owns(*ids)


def _own_step(session: Session, params: dict[str, Any], made: Autonomy) -> bool:
    """The step, and the nodes and groups that would lose it (D348)."""
    step_id = params["step_id"]
    nodes = [n.id for n in step_service.nodes_in(session, step_id)]
    groups = session.scalars(select(GroupNode.id).where(GroupNode.step_id == step_id))
    return made.owns(step_id, *nodes, *groups)


def _own_branch(session: Session, params: dict[str, Any], made: Autonomy) -> bool:
    """The branch, and the nodes that would be left with no branch."""
    members = branch_service.members(session, params["branch_id"])
    return made.owns(params["branch_id"], *(n.id for n in members))


def _describe_removal(session: Session, params: dict[str, Any]) -> str:
    """D259: the calculation and those sitting on it, which go with it."""
    found = calculation_removal.plan(session, params["calculation_id"])

    def one(c: dict[str, Any]) -> str:
        return f"{c['type'].replace('_', ' ')} at {c['level'] or 'an unknown level'}"

    text = (
        f"Remove the {one(found.as_dict()['calculation'])} from “{_label(found.calculation.node)}”"
    )
    linked = found.as_dict()["linked"]
    if linked:
        text += ", with " + _listing([one(c) for c in linked]) + " sitting on it"
    if found.files:
        text += "; the copy of " + _listing([f.original_name for f in found.files]) + " goes too"
    if found.earlier is not None:  # D286
        text += (
            "; the node keeps the coordinates the import of "
            if params.get("keep_coordinates")
            else "; the node gets back the coordinates it had before the import of "
        ) + f"{found.earlier_file or 'the file'}"
        if params.get("keep_coordinates"):
            text += " gave it"
    return text


def _describe_merge(session: Session, params: dict[str, Any]) -> str:
    """D262: the merge as its preview gives it; refused, with why, as the app's window is."""
    found = node_merge.plan(
        session,
        params["node_id"],
        params["into_id"],
        node_merge.Options(
            pairs=params.get("pairs") or [],
            branch=params.get("branch") or "none",
            anyway=bool(params.get("anyway", False)),
        ),
    )
    if found.refusals:
        raise RecordError(found.refusals[0])
    if found.warnings and not found.options.anyway:
        raise RecordError(
            "Merging warns: " + "; ".join(found.warnings) + ". Ask again with anyway once the "
            "user has seen it"
        )
    summary = found.as_dict()
    text = f"Merge “{_label(found.source)}” into “{_label(found.into)}”"
    parts = [_count(len(summary["calculations"]), "calculation") + " move"]
    if summary["edges_moved"]:
        parts.append(_count(len(summary["edges_moved"]), "edge") + " move")
    if summary["edges_dropped"]:
        parts.append(_count(len(summary["edges_dropped"]), "edge") + " go")
    text += ": " + _listing(parts)
    for level in found.levels:
        winner = found.source if level.counts == "source" else found.into
        text += f". At {level.label} “{_label(winner)}”'s calculations count"
    if found.warnings:
        text += ". Despite: " + "; ".join(found.warnings)
    return text


def _own_removal(session: Session, params: dict[str, Any], made: Autonomy) -> bool:
    found = calculation_removal.plan(session, params["calculation_id"])
    return made.owns(*(c.id for c in found.all))


def _replace_offer(session: Session, params: dict[str, Any]) -> tuple[dict[str, Any], dict]:
    """D260: a local job waiting for the user's choice, and what replacing would remove."""
    from chembook3d import local_jobs

    folder = Path(str(session.get_bind().url.database)).parent
    try:
        job = local_jobs.read_job(folder, params["job_id"])
    except local_jobs.LocalJobError as exc:
        raise RecordError(str(exc)) from exc
    offer = job.get("replace_offer")
    if not offer or job.get("imported"):
        raise RecordError(
            "This job's result is waiting for no choice: only a job started with replace whose "
            "result would replace a geometry can be imported this way"
        )
    return job, offer


def _describe_replace(session: Session, params: dict[str, Any]) -> str:
    job, offer = _replace_offer(session, params)
    gone = _listing(
        [
            f"the {c['type'].replace('_', ' ')} at {c['level'] or 'an unknown level'}"
            for c in offer["removes"]
        ]
    )
    text = (
        f"Replace the {offer['level_label']} geometry of “{job['node_label']}” with the result of "
        f"local job {job['id']}, removing {gone}"
    )
    if offer["node_geometry"]:
        text += "; the node's coordinates move to the result"
    return text


def _own_replace(session: Session, params: dict[str, Any], made: Autonomy) -> bool:
    _job, offer = _replace_offer(session, params)
    return made.owns(*(c["id"] for c in offer["removes"]))


def _own_merge(session: Session, params: dict[str, Any], made: Autonomy) -> bool:
    """D264c: in a playground, two nodes Claude made itself, with all that is theirs (their
    calculations, notes and edges, as when they are deleted) and changed by nobody else since,
    merge without asking. Everywhere else a merge always asks (D262i)."""
    if not proposals.in_playground(session):
        return False
    if not _own_nodes(session, made, [params["node_id"], params["into_id"]]):
        return False
    source = session.get(Node, params["node_id"])
    into = session.get(Node, params["into_id"])
    found = node_merge.runs(into, source) if source and into else []
    if found and not params.get("anyway"):
        # A194: two runs of one structure stay two nodes, in one conformer group; merged
        # without asking only when Claude says the user wants it (anyway).
        raise RecordError(
            f"“{_label(source)}” and “{_label(into)}” both hold an optimization at "
            + ", ".join(found)
            + ": two runs that ended on one structure, which the import keeps as two nodes "
            "(D246, A194). Put them in one conformer group instead; merge them (anyway) only "
            "when the user asks for it"
        )
    return True


def _own(param: str) -> Callable[[Session, dict[str, Any], Autonomy], bool]:
    """A record that takes nothing else with it."""
    return lambda _session, params, made: made.owns(params[param])


def _describe_hpc_submission(session: Session, params: dict) -> tuple[str, str]:
    from chembook3d.api.hpc_jobs import describe_submission

    return describe_submission(session, params)


def _own_saga_submission(session: Session, params: dict, made: Autonomy) -> bool:
    """D272b: a Saga node job goes without the dialog while the person ticked Saga node jobs
    and a standing budget is set on Saga, which the helper enforces at submission."""
    from chembook3d.api.hpc_jobs import unattended_submission

    return unattended_submission(session, params, made.saga_jobs)


def _describe_saga_exception(session: Session, params: dict) -> tuple[str, str | None]:
    from chembook3d.api.hpc_jobs import describe_exception

    return describe_exception(session, params)


def _saga_exception_choices(params: dict) -> list[dict[str, str]] | None:
    from chembook3d.api.hpc_jobs import exception_choices

    return exception_choices(params)


EXCEPTION_FIELDS = ("exception", "choice", "drops", "bonds", "request_id", "xyz", "xyz_text",
                    "source", "seed", "ts_bonds")  # fmt: skip


def _saga_exception_path(params: dict) -> str:
    """D303b: a TS child from a chosen structure names the node, not a job."""
    if params.get("exception") == "ts_from_structure":
        return "/api/hpc-jobs/{server_id}/nodes/{node_id}/ts-from-structure"
    return "/api/hpc-jobs/{server_id}/attempts/{attempt}/exception"


ACTIONS: dict[str, Action] = {
    "submit_prepared_job": Action(
        "POST",
        "/api/hpc-jobs/{server_id}/attempts/{attempt}/submit",
        _describe_hpc_submission,
        own=_own_saga_submission,
    ),
    # D303a: an exception to the Saga node-job order is always the person's to approve: no
    # `own`, so "Work on its own" never grants it, and the route checks the confirmation.
    "saga_exception": Action(
        "POST",
        "/api/hpc-jobs/{server_id}/attempts/{attempt}/exception",
        _describe_saga_exception,
        lambda p: {k: p[k] for k in EXCEPTION_FIELDS if k in p},
        own=None,
        choices=_saga_exception_choices,  # D303d: keep the scan running, or stop and salvage
        route=_saga_exception_path,  # D303b: a TS child from a chosen structure, by its node
    ),
    "delete_node": Action("DELETE", "/api/nodes/{node_id}", _describe_node, own=_own_node),
    "delete_group": Action("DELETE", "/api/groups/{group_id}", _describe_group, own=_own_group),
    "dissolve_group": Action(
        "POST",
        "/api/groups/{group_id}/dissolve",
        _describe_dissolve,
        lambda p: {"restore_branches": bool(p.get("restore_branches", False))},
        own=_own_dissolve,
    ),
    "delete_sub_investigation": Action(
        "DELETE", "/api/sub-investigations/{sub_investigation_id}", _describe_sub, own=_own_sub
    ),
    "dissolve_sub_investigation": Action(
        "POST",
        "/api/sub-investigations/{sub_investigation_id}/dissolve",
        _describe_sub_dissolve,
        own=_own("sub_investigation_id"),
    ),
    "delete_step": Action("DELETE", "/api/steps/{step_id}", _describe_step, own=_own_step),
    "delete_branch": Action(
        "DELETE", "/api/branches/{branch_id}", _describe_branch, own=_own_branch
    ),
    "delete_transition": Action(
        "DELETE",
        "/api/transitions/{transition_id}",
        _describe_transition,
        own=_own("transition_id"),
    ),
    "remove_coordinates": Action(
        "PUT",
        "/api/nodes/{node_id}/geometry",
        _describe_coordinates,
        lambda _p: {"xyz": ""},
        own=_own("node_id"),
    ),
    "delete_note": Action("DELETE", "/api/notes/{note_id}", _describe_note, own=_own("note_id")),
    "delete_selectivity": Action(
        "DELETE",
        "/api/selectivities/{selectivity_id}",
        _describe_named(Selectivity, "Selectivity", "selectivity_id"),
        own=_own("selectivity_id"),
    ),
    "delete_turnover": Action(
        "DELETE",
        "/api/turnovers/{turnover_id}",
        _describe_named(Turnover, "Turnover", "turnover_id"),
        own=_own("turnover_id"),
    ),
    "delete_conformer_equilibrium": Action(
        "DELETE",
        "/api/equilibria/{equilibrium_id}",
        _describe_named(ConformerEquilibrium, "Conformer equilibrium", "equilibrium_id"),
        own=_own("equilibrium_id"),
    ),
    "delete_steric_profile": Action(
        "DELETE",
        "/api/steric-profiles/{profile_id}",
        _describe_named(StericProfile, "Steric profile", "profile_id"),
        own=_own("profile_id"),
    ),
    # D227: saved energy profiles are not in the history, so none is known to be Claude's own:
    # deleting one always asks.
    "delete_energy_profile": Action(
        "DELETE",
        "/api/energy-profiles/{energy_profile_id}",
        _describe_named(EnergyProfile, "Energy profile", "energy_profile_id"),
    ),
    "undo_import": Action("POST", "/api/history/{entry_id}/undo", _describe_undo, own=_own_undo),
    "remove_calculation": Action(
        "DELETE",
        "/api/calculations/{calculation_id}",
        _describe_removal,
        lambda p: {"keep_coordinates": bool(p.get("keep_coordinates"))},
        own=_own_removal,
    ),
    # D262i: a merge asks, whoever made the nodes, except two of Claude's own in a playground
    # while it works on its own (D264c).
    "merge_nodes": Action(
        "POST",
        "/api/nodes/{node_id}/merge/{into_id}",
        _describe_merge,
        lambda p: {k: p[k] for k in ("pairs", "branch", "anyway") if k in p},
        own=_own_merge,
    ),
    "replace_with_local_result": Action(
        "POST", "/api/local/jobs/{job_id}/replace", _describe_replace, own=_own_replace
    ),
    "delete_alignment_set": Action(
        "DELETE",
        "/api/alignment-sets/{set_id}",
        _describe_named(AlignmentSet, "Alignment set", "set_id"),
    ),
}


class ConfirmationIn(BaseModel):
    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""  # why Claude asks, shown in the dialog
    timeout: float = DEFAULT_TIMEOUT


@router.post("/confirmations", response_model=ConfirmationOut, status_code=201)
def ask(body: ConfirmationIn, request: Request, session: DbSession):
    """Claude asks to delete something (D91). Nothing changes until the user confirms in the
    app; the answer says what the dialog shows. D223: while Claude works on its own, what it
    made itself (and nobody else changed since) goes at once, without the dialog."""
    action = ACTIONS.get(body.action)
    if action is None:
        raise HTTPException(422, f"'{body.action}' is not a change that can be asked for")
    for name in action.params_for(body.params):
        value = body.params.get(name)
        if not isinstance(value, str) or not value or "/" in value:
            raise HTTPException(422, f"'{name}' must be the id of a record")
    params = dict(body.params)
    choices = action.choices(params) if action.choices is not None else None
    suggested = None
    if choices:  # D303d: Claude's `choice` is only a suggestion; the person's pick is the one
        suggested = params.pop("choice", None)
        if suggested not in {c["value"] for c in choices}:
            suggested = None
    description = action.describe(session, params)
    summary, preview = description if isinstance(description, tuple) else (description, None)
    timeout = max(MIN_CONFIRM_TIMEOUT, min(body.timeout, MAX_CONFIRM_TIMEOUT))
    confirmation = Confirmation(
        id=uuid.uuid4().hex,
        action=body.action,
        params=params,
        summary=summary,
        preview=preview,
        reason=body.reason.strip()[:1000],
        folder=_folder(request) or "",
        expires=time.monotonic() + timeout,
        choices=[dict(c) for c in choices] if choices else None,
        suggested=suggested,
    )
    state = live_state(request)
    made = state.autonomy
    unasked = (
        request.headers.get(CLIENT_HEADER) == AGENT
        and made.on_for(_folder(request))
        and action.own is not None
        and not choices  # a pick is always the person's
        and action.own(session, params, made)
    )
    ruled = None if unasked else _standing_rule(request, session, confirmation)
    with state.lock:
        state.confirmations[confirmation.id] = confirmation
        if unasked or ruled:
            confirmation.unasked = unasked
            confirmation.status = "running"  # never shown in the page's dialog
        else:
            state.confirm_version += 1
    if unasked or ruled:
        session.close()  # the delete below is a request of its own; hold no read open over it
        try:
            anyio.from_thread.run(_run, request.app, state, confirmation)
        finally:
            if ruled and confirmation.status != "done":  # D306: what did nothing counts no use
                from chembook3d import standing_rules

                standing_rules.release(
                    ruled, confirmation.folder, confirmation.standing_rule["id"], confirmation.id
                )
    return _confirmation_out(confirmation)


def _standing_rule(request: Request, session: Session, confirmation: Confirmation) -> str | None:
    """D306: a running scan's top that a standing rule of this investigation may approve in
    place of the dialog: the rule's use is counted here, at once, so two requests cannot both
    take its last use. The route then checks the clear top itself from the scan's own output
    and gives the use back when it does nothing (api/hpc_jobs.py saga_exception)."""
    from chembook3d import standing_rules

    params = confirmation.params
    if (
        confirmation.action != "saga_exception"
        or params.get("exception") != "scan_top_running"
        or params.get("drops")  # named drops may move the helper's top: the person decides
        or not confirmation.reason
    ):
        return None
    info = session.get(InvestigationInfo, 1)
    use = {"confirmation": confirmation.id, "server_id": params.get("server_id"),
           "attempt": params.get("attempt")}  # fmt: skip
    claimed = standing_rules.claim(info.uuid if info else None, _folder(request) or "", use)
    if claimed is None:
        return None
    rule, number = claimed
    confirmation.standing_rule = {
        "id": rule["id"],
        "use": number,
        "uses_allowed": rule["uses_allowed"],
        "created_at": rule["created_at"],
        "created_by": rule["created_by"],
        "choice": rule["choice"],
    }
    confirmation.choice = rule["choice"]  # D306b: the rule's way, set by the person
    confirmation.params = {**params, "choice": rule["choice"]}
    return info.uuid


PART_DONE = "Part of it may have been done, so check before asking again."


async def _run(app: ASGIApp, state: LiveState, found: Confirmation) -> None:
    """Do a confirmed (or, D223, unasked) change and finish its request, whatever happens: an
    unexpected error or a cancellation ends it as failed, never left running."""
    try:
        response = await _request(app, found)
        done = response.is_success
        if done:
            found.result = response.json() if response.content else None
        else:
            found.crashed = response.status_code == 504  # D342: a submission's reply was lost
            try:
                found.error = str(response.json().get("detail"))
            except ValueError:
                found.error = response.text or f"HTTP {response.status_code}"
    except Exception as exc:  # noqa: BLE001 - whatever it is, the request must end
        print(f"Chembook3D request '{found.action}' from Claude:", file=sys.stderr)
        traceback.print_exception(exc, file=sys.stderr)
        done, found.crashed = False, True
        found.error = f"Something went wrong in the app ({type(exc).__name__}: {exc}). {PART_DONE}"
    except BaseException:
        found.crashed = True
        found.error = f"The app stopped while it was doing this. {PART_DONE}"
        with state.lock:
            state._finish(found, "failed")
        raise
    with state.lock:
        state._finish(found, "done" if done else "failed")


async def _request(app: ASGIApp, found: Confirmation) -> httpx.Response:
    """The app's own request for the change, as Claude."""
    action = ACTIONS[found.action]
    path = action.path_for(found.params).format(
        **{k: quote(found.params[k], safe="") for k in action.params_for(found.params)}
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        token = confirmed_action.set(found)
        try:
            return await client.request(
                action.method, path, json=action.body(found.params), headers={CLIENT_HEADER: AGENT}
            )
        finally:
            confirmed_action.reset(token)


def _confirmation(request: Request, confirmation_id: str) -> Confirmation:
    found = live_state(request).confirmations.get(confirmation_id)
    if found is None:
        raise HTTPException(404, "No such request")
    return found


@router.get("/confirmations/{confirmation_id}", response_model=ConfirmationOut)
async def answer_of(request: Request, confirmation_id: str, wait: float = 0):
    """The request's state; with `wait`, answers as soon as the user has decided."""
    state = live_state(request)
    deadline = time.monotonic() + max(0.0, min(wait, LONGEST_WAIT))
    while True:
        state.settle(_folder(request))
        found = _confirmation(request, confirmation_id)
        if found.status not in ("pending", "running") or time.monotonic() >= deadline:
            return _confirmation_out(found)
        if await request.is_disconnected():
            return _confirmation_out(found)
        await asyncio.sleep(0.2)


class AnswerIn(BaseModel):
    confirm: bool
    choice: str | None = None  # D303d: the person's pick, when the request offers choices


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def own_origin(scope, origin: str | None) -> bool:
    """Whether `origin` is the app's own page (D312c, A226-4): http, a loopback name, and the
    port this request reached, so a page another program serves on this computer (any other
    port) is not taken for the app's. `npm run dev`'s proxy sends the backend's origin
    (frontend/vite.config.ts)."""
    if not origin:
        return False
    server = scope.get("server")
    try:
        parts = urlsplit(origin)
        port = parts.port or 80
    except ValueError:
        return False
    return (
        parts.scheme == "http"
        and (parts.hostname or "").lower() in LOOPBACK
        and bool(server)
        and port == server[1]
    )


@router.post("/confirmations/{confirmation_id}/answer", response_model=ConfirmationOut)
async def answer(request: Request, confirmation_id: str, body: AnswerIn):
    """The user's Confirm or Refuse, from the app's page. A browser always sends the page's
    origin with this request; the MCP server sends none and offers no way to answer."""
    if request.headers.get(CLIENT_HEADER) == AGENT or not own_origin(
        request.scope, request.headers.get("origin")
    ):
        raise HTTPException(403, "Only the app's own page can answer a request")
    state = live_state(request)
    state.settle(_folder(request))
    with state.lock:
        found = _confirmation(request, confirmation_id)
        if found.status != "pending":
            raise HTTPException(409, f"This request is already {found.status}")
        if not body.confirm:
            state._finish(found, "refused")
            return _confirmation_out(found)
        if found.choices:  # D303d: the person picks one of the named ways
            if body.choice not in {c["value"] for c in found.choices}:
                raise HTTPException(422, "Pick one of the request's choices.")
            found.choice = body.choice
            found.params = {**found.params, "choice": body.choice}
        elif body.choice is not None:
            raise HTTPException(422, "This request offers no choice.")
        found.status = "running"
    await _run(request.app, state, found)
    return _confirmation_out(found)
