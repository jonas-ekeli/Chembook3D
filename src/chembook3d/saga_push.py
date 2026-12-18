"""D320e, A234: a linked investigation pushes soon after Saga changes.

A submission, an import, a stop, a note change, Take over or Hand over (anything that writes an
attempt file or a handover note, `saga_handover`) calls `schedule`. The first change after a
push sets the time of the next one, `DELAY` later (but never less than `GAP` after the last
push), and further changes before then add nothing: they share one push. `run`, started with the
app (`app._lifespan`), looks every `POLL` seconds; the push is the Sync button's (`sync.push`
commits everything, then pushes) and runs in a thread, so no request waits for it. Only the
open investigation is pushed, and only when it is linked and not a playground (D235); anything
else is forgotten. A push that fails is printed like the Saga watcher's errors and never
reaches the Saga flow. At shutdown the task is cancelled; a push already running holds the
investigation's ownership lock, so the closing push (FR-SYNC-05) follows it, never alongside.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path

from chembook3d import playgrounds, sync
from chembook3d.investigation import InvestigationError

DELAY = 60.0  # seconds from a change to its push (A234)
GAP = 60.0  # at most one push a minute (A234)
POLL = 5.0  # seconds between looks at whether a push is due

_LOCK = threading.Lock()
_due: dict[str, float] = {}  # folder: when its push is due (time.monotonic)
_last: dict[str, float] = {}  # folder: when its last push started


def _key(folder: Path | str) -> str:
    return str(Path(folder).resolve())


def schedule(folder: Path | str, now: float | None = None) -> None:
    """A Saga change was made in `folder`: push it at the next allowed time. Cheap and never
    blocks (called from request handlers and the watcher thread)."""
    key = _key(folder)
    now = time.monotonic() if now is None else now
    with _LOCK:
        if key not in _due:
            _due[key] = max(now + DELAY, _last.get(key, -GAP) + GAP)


def pending(folder: Path | str) -> bool:
    with _LOCK:
        return _key(folder) in _due


def _push(investigation) -> sync.SyncStatus | None:
    folder = investigation.folder
    if playgrounds.describe(investigation) is not None or not sync.is_linked(folder):
        return None
    return sync.push(folder, True, ownership=investigation.ownership)


async def tick(app, now: float | None = None) -> sync.SyncStatus | None:
    """Push the open investigation if a push is due; returns the push's status, or None."""
    now = time.monotonic() if now is None else now
    investigation = app.state.investigation
    with _LOCK:
        open_key = _key(investigation.folder) if investigation is not None else None
        for key in [k for k in _due if k != open_key]:
            del _due[key]  # not open: its closing push or next opening takes care of it
        if open_key is None or open_key not in _due or now < _due[open_key]:
            return None
        del _due[open_key]
        _last[open_key] = now
    try:
        status = await asyncio.to_thread(_push, investigation)
    except (sync.SyncError, InvestigationError, OSError) as exc:
        print(f"Chembook3D push after Saga changes: {exc}", file=sys.stderr, flush=True)
        return None
    if status is not None and status.state not in ("up_to_date", "not_pushed"):
        print(f"Chembook3D push after Saga changes: {status.message}", file=sys.stderr, flush=True)
    return status


async def run(app) -> None:
    """For as long as the app runs (started by `app._lifespan`)."""
    while True:
        await asyncio.sleep(POLL)
        try:
            await tick(app)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - must outlive one bad push
            print(f"Chembook3D push after Saga changes: {exc!r}", file=sys.stderr, flush=True)
