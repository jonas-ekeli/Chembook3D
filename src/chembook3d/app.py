"""FastAPI application: the local API plus the built web interface."""

import asyncio
import os
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import OperationalError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from chembook3d import __version__, cloud_jobs, local_tools, saga_push, saga_watch
from chembook3d.api.archive import router as archive_router
from chembook3d.api.archive_delete import router as archive_delete_router
from chembook3d.api.batch_imports import router as batch_router
from chembook3d.api.builder import router as builder_router
from chembook3d.api.builds import Builds
from chembook3d.api.calculation_removal import router as removal_router
from chembook3d.api.claude import Panel
from chembook3d.api.claude import router as claude_router
from chembook3d.api.conformer_search import router as conformer_search_router
from chembook3d.api.crystals import router as crystals_router
from chembook3d.api.energies import router as energy_router
from chembook3d.api.energy_profiles import router as energy_profile_router
from chembook3d.api.equilibrium import router as equilibrium_router
from chembook3d.api.hpc_jobs import router as hpc_job_router
from chembook3d.api.import_undo import router as undo_router
from chembook3d.api.inspect import inspections
from chembook3d.api.inspect import router as inspect_router
from chembook3d.api.irc import router as irc_router
from chembook3d.api.jobs import router as job_router
from chembook3d.api.lifetime import SHUTDOWN_PUSH_TIMEOUT, Lifetime, TabRequests, watch
from chembook3d.api.lifetime import router as lifetime_router
from chembook3d.api.live import ChangeTracker, LiveState
from chembook3d.api.live import router as live_router
from chembook3d.api.local import router as local_router
from chembook3d.api.local_files import router as local_files_router
from chembook3d.api.lookup import router as lookup_router
from chembook3d.api.measurements import router as measurement_router
from chembook3d.api.node_handover import router as node_handover_router
from chembook3d.api.node_merge import router as node_merge_router
from chembook3d.api.notes import router as note_router
from chembook3d.api.page import router as page_router
from chembook3d.api.pathway import router as pathway_router
from chembook3d.api.playgrounds import router as playground_router
from chembook3d.api.proposals import router as proposals_router
from chembook3d.api.remote import router as remote_router
from chembook3d.api.routes import close_and_push, router
from chembook3d.api.saga_lease import router as saga_lease_router
from chembook3d.api.scan_editor import router as scan_editor_router
from chembook3d.api.scan_editor import scan_editors
from chembook3d.api.scan_paths import router as scan_path_router
from chembook3d.api.selectivity import router as selectivity_router
from chembook3d.api.server_files import copies as server_copies
from chembook3d.api.server_files import router as server_files_router
from chembook3d.api.snapshot import router as snapshot_router
from chembook3d.api.standing_rules import router as standing_rules_router
from chembook3d.api.sterics import router as steric_router
from chembook3d.api.structures import router as structures_router
from chembook3d.api.sub_investigations import router as sub_investigation_router
from chembook3d.api.turnover import router as turnover_router
from chembook3d.api.view_state import router as view_state_router
from chembook3d.investigation import BUSY, InvestigationError, is_busy
from chembook3d.services.imports import Staging
from chembook3d.services.records import RecordError, RecordNotFound
from chembook3d.sync import SyncStatus


def static_dir() -> Path | None:
    """Locate the built frontend: packaged copy first, then the repo's frontend/dist."""
    packaged = Path(__file__).parent / "static"
    repo_build = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    for candidate in (packaged, repo_build):
        if (candidate / "index.html").is_file():
            return candidate
    return None


class InterfaceFiles(StaticFiles):
    """The built interface. Its HTML page names the current bundle, so the browser must check
    it on every load (no-cache: it still gets a quick "not modified" answer). Without this a
    browser could keep showing the old interface for hours after a rebuild."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.media_type == "text/html":
            response.headers["Cache-Control"] = "no-cache"
        return response


NOT_BUILT_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Chembook3D</title></head>
<body style="font-family: system-ui, sans-serif; max-width: 40em; margin: 4em auto">
<h1>The interface has not been built yet</h1>
<p>Stop the server (Ctrl+C), build the interface once, then start it again:</p>
<pre>uv run python scripts/build_frontend.py
uv run chembook3d</pre>
<p>See README.md for installing Node.js on Windows, Linux or WSL.</p>
</body></html>
"""


class SlowRequests:
    """Set CHEMBOOK3D_SLOW_REQUESTS to a number of seconds (CI does) to print every HTTP request
    whose answer took that long or longer to start, so a test that timed out shows where the
    time went. Long polls (a `wait` in the query: /api/live, /api/presence) are left out."""

    def __init__(self, app: ASGIApp, seconds: float):
        self.app = app
        self.seconds = seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or "wait" in parse_qs(scope["query_string"].decode()):
            await self.app(scope, receive, send)
            return
        from chembook3d.investigation import TimedConnection as T

        start, cpu, com, n = time.perf_counter(), time.process_time(), T.seconds, T.count

        async def timed(message: Message) -> None:
            if message["type"] == "http.response.start":
                took = time.perf_counter() - start
                if took >= self.seconds:
                    print(
                        f"Chembook3D slow request: {scope['method']} {scope['path']} took "
                        f"{took:.1f} s (status {message['status']}) at={time.time():.1f} "
                        f"cpu={time.process_time() - cpu:.2f} commit={T.seconds - com:.2f} "
                        f"commits={T.count - n}",
                        file=sys.stderr,
                        flush=True,
                    )
            await send(message)

        await self.app(scope, receive, timed)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.investigation = None
    app.state.staging = Staging()
    # D107: started by the launcher, the server stops when the last tab has closed.
    lifetime = app.state.lifetime
    watcher = asyncio.create_task(watch(lifetime)) if lifetime.launched else None
    saga = asyncio.create_task(saga_watch.run(app))  # D272g: follows Claude's Saga jobs
    pusher = asyncio.create_task(saga_push.run(app))  # D320e: push after Saga changes
    yield
    saga.cancel()
    pusher.cancel()
    if watcher is not None:
        watcher.cancel()
    app.state.claude_panel.close_all()  # stop Claude Code in any open panel (D92)
    app.state.cloud_jobs.close_all()  # and `claude --cloud` launchers; sessions go on (D93)
    app.state.staging.clear()  # previewed but not imported files (FR-IMP-05)
    inspections(app).close_all()  # copies of server files in Inspect windows (D123c)
    scan_editors(app).close_all()  # and in scan editors (D135)
    server_copies(app).close_all()  # and those Claude read (D124)
    if app.state.investigation is not None:  # release the lock file on shutdown (P22)
        # A linked investigation is also pushed, with a short time limit (FR-SYNC-05);
        # what does not get through is pushed when it is next opened (FR-SYNC-04).
        investigation = app.state.investigation
        status = close_and_push(investigation, timeout=SHUTDOWN_PUSH_TIMEOUT)
        if status is not None:
            print(shutdown_sync_line(investigation.folder.name, status), flush=True)


# What happens to an investigation that was not pushed when the server stopped (FR-SYNC-04).
_NOT_PUSHED = {
    "diverged": "not pushed; when you next open it, Chembook3D asks which copy to keep",
    "not_pushed": "not pushed yet; it is pushed when you next open it",
    "unreachable": "not pushed; it is pushed when you next open it",
    "error": "not pushed; it is pushed when you next open it",
}


def shutdown_sync_line(name: str, status: SyncStatus) -> str:
    """The terminal line on the push of the open investigation as the server stops."""
    after = _NOT_PUSHED.get(status.state)
    message = status.message.rstrip(". ")
    return f"Chembook3D sync of {name}: {message}" + (f" ({after})." if after else ".")


def create_app(launched: bool = False, notices: list[str] | None = None) -> FastAPI:
    """launched: started by the launcher (D107), which passes what tabs should be told."""
    app = FastAPI(title="Chembook3D", version=__version__, lifespan=_lifespan)
    app.state.lifetime = Lifetime(launched=launched, notices=list(notices or []))
    app.state.investigation = None
    app.state.staging = Staging()
    app.state.claude_panel = Panel()
    app.state.cloud_jobs = cloud_jobs.Launcher()  # D93
    app.state.live = LiveState()  # D91: changes, selection and confirmations
    app.state.builds = Builds()  # D148: build_structure's results by id
    app.state.local_tools = local_tools.Installer()  # D213
    app.state.gxtb_installer = local_tools.Installer("gxtb")  # D216
    app.state.mace_installer = local_tools.Installer("mace")  # D237
    # D213: an install of the local tools (or of g-xTB) finishes even when its tab is closed
    app.state.lifetime.holds.append(lambda: app.state.local_tools.current.state == "running")
    app.state.lifetime.holds.append(lambda: app.state.gxtb_installer.current.state == "running")
    app.state.lifetime.holds.append(lambda: app.state.mace_installer.current.state == "running")
    app.add_middleware(ChangeTracker, live=app.state.live)
    app.add_middleware(TabRequests, lifetime=app.state.lifetime)  # D107
    if slow := os.environ.get("CHEMBOOK3D_SLOW_REQUESTS"):
        app.add_middleware(SlowRequests, seconds=float(slow))

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.exception_handler(RecordError)
    def record_error(_request: Request, exc: RecordError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(RecordNotFound)
    def record_not_found(_request: Request, exc: RecordNotFound) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(InvestigationError)
    async def investigation_error(_request: Request, exc: InvestigationError) -> JSONResponse:
        # A captured notebook may begin closing before its request acquires a session lease.
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(OperationalError)
    async def database_busy(_request: Request, exc: OperationalError) -> JSONResponse:
        if not is_busy(exc):
            raise exc
        return JSONResponse({"detail": BUSY}, status_code=503)  # D324

    app.include_router(router)
    app.include_router(batch_router)
    app.include_router(undo_router)
    app.include_router(removal_router)
    app.include_router(node_merge_router)
    app.include_router(pathway_router)
    app.include_router(energy_router)
    app.include_router(energy_profile_router)  # D190
    app.include_router(sub_investigation_router)  # D193
    app.include_router(playground_router)  # D235
    app.include_router(snapshot_router)
    app.include_router(page_router)  # D226
    app.include_router(steric_router)
    app.include_router(selectivity_router)
    app.include_router(note_router)
    app.include_router(turnover_router)
    app.include_router(equilibrium_router)
    app.include_router(measurement_router)  # D151
    app.include_router(claude_router)
    app.include_router(local_router)  # D213
    app.include_router(remote_router)  # D122
    app.include_router(inspect_router)  # D123c
    app.include_router(scan_editor_router)  # D135
    app.include_router(builder_router)  # D139
    app.include_router(server_files_router)  # D124
    app.include_router(hpc_job_router)  # D266: loopback preparation/submission pilot
    app.include_router(node_handover_router)  # D320b
    app.include_router(saga_lease_router)  # D320c: Take over and Hand over, the person's
    app.include_router(standing_rules_router)  # D306
    app.include_router(archive_router)  # D315
    app.include_router(archive_delete_router)  # D315d: saved on this computer only
    app.include_router(local_files_router)  # D225
    app.include_router(crystals_router)  # D234
    app.include_router(structures_router)  # D263
    app.include_router(proposals_router)  # D264
    app.include_router(lookup_router)  # D282
    app.include_router(job_router)
    app.include_router(scan_path_router)  # D114
    app.include_router(conformer_search_router)  # D318
    app.include_router(irc_router)  # D131
    app.include_router(view_state_router)  # D105
    app.include_router(live_router)
    app.include_router(lifetime_router)  # D107

    static = static_dir()
    if static is not None:
        app.mount("/", InterfaceFiles(directory=static, html=True), name="ui")
    else:

        @app.get("/", include_in_schema=False)
        def not_built() -> HTMLResponse:
            return HTMLResponse(NOT_BUILT_PAGE, status_code=503)

    return app
