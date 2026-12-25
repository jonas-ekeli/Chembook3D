"""D320b (Q170): the handover note of a node, `handover/<node>.md` in the investigation folder.

The note has two parts with a marker line each, so each side rewrites only its own:

- `## Facts (written by Chembook)`: the app's. Every Saga attempt of the node (short ID, kind,
  Slurm job ID, state, when it was submitted and from which computer, this computer's last look,
  the watcher's next look) and the node's local jobs (D318; they stay on the computer that
  started them). Rewritten whenever an attempt of the node changes (`attempt_changed`, called by
  `saga_records` after each write, so the preparation, submission, watcher, import, stop and
  salvage all reach it) and at Take over and Hand over (`refresh`).
- `## Agent's notes`: Claude's, from the MCP tool `write_node_handover` (`write_agent`): the
  goal, what it tried, what it waits for and the next step. At a sync conflict the other copy's
  come back too (`merge_agent`); the agent's next write replaces both.

One lock covers both (the attempt files' own, `saga_records.LOCK`); a file is replaced whole
(`saga_records._replace`), so a reader sees the old or the new note. The names are DB node IDs
(32 hex characters) and the paths relative: the note holds no local path and nothing the
investigation does not already hold. A change also asks `saga_push` for the push of a linked
investigation (D320e).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from chembook3d import saga_lease, saga_records
from chembook3d.services.records import RecordError

DIR = "handover"
FACTS = "## Facts (written by Chembook)"
AGENT = "## Agent's notes"
FIELD_MAX = 1500  # characters of each of the agent's four fields
SECTIONS = (
    ("goal", "Goal"),
    ("tried", "What I tried"),
    ("waiting_for", "Waiting for"),
    ("next_step", "Next step"),
)
NOT_WRITTEN = "Not written yet."
# D320a: starts the other copy's notes that `merge_agent` appends at a sync conflict
OTHER_COPY = "### From the other copy at a sync conflict"
LOCAL_JOBS_SHOWN = 10
HEX32 = re.compile(r"[a-f0-9]{32}")
# The very lock of `saga_records`, not one of its own: an attempt write holds that lock and then
# writes the note (`attempt_changed`), while a note reads the attempt files (`facts_text`); two
# locks would be taken in both orders and freeze the app. Nothing done under it takes another
# lock but the short, innermost ones of `saga_lease` and `saga_push`.
LOCK = saga_records.LOCK


class NoteError(RecordError):
    """The note cannot be written as asked (an unusable node ID, a local path in the text)."""


def path(folder: Path | str, node_id: str) -> Path:
    if not isinstance(node_id, str) or not HEX32.fullmatch(node_id):
        raise NoteError("Invalid node ID.")
    return Path(folder) / DIR / f"{node_id}.md"


def _stamp() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _publish(file: Path, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=file.parent, prefix=".handover-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        saga_records._replace(temporary, file)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def _marker(line: str) -> bool:
    return line.strip() in (FACTS, AGENT)


def _clean(text: str) -> str:
    """Text of one side cannot carry the other side's marker lines: they get a leading space."""
    return "\n".join(f" {x}" if _marker(x) else x for x in text.strip().splitlines())


def read(folder: Path | str, node_id: str) -> tuple[str, str] | None:
    """The note's two parts, each without its marker line, or None when there is no note."""
    file = path(folder, node_id)
    with LOCK:
        try:
            text = file.read_text("utf-8")
        except OSError:
            return None
    return _parts(text)


def _parts(text: str) -> tuple[str, str]:
    facts: list[str] = []
    agent: list[str] = []
    into = None
    for line in text.splitlines():
        if line.rstrip() == FACTS:
            into = facts
        elif line.rstrip() == AGENT:
            into = agent
        elif into is not None:
            into.append(line)
    return "\n".join(facts).strip(), "\n".join(agent).strip()


def _compose(node_id: str, facts: str, agent: str) -> str:
    return (
        f"# Handover note for node {node_id}\n\n{FACTS}\n\n{facts.strip()}\n\n"
        f"{AGENT}\n\n{agent.strip() or NOT_WRITTEN}\n"
    )


def text(folder: Path | str, node_id: str) -> str | None:
    """The whole note, or None when there is none."""
    found = read(folder, node_id)
    return None if found is None else _compose(node_id, *found)


# ---------- the facts ----------


def _node_of(data: dict) -> str | None:
    for part in ("watch", "prepared"):
        found = data.get(part)
        if isinstance(found, dict) and isinstance(found.get("node_id"), str):
            return found["node_id"] if HEX32.fullmatch(found["node_id"]) else None
    return None


def _time(stamp: str | None) -> datetime | None:
    try:
        when = datetime.fromisoformat(stamp) if stamp else None
    except ValueError:
        return None
    return when if when is None or when.tzinfo else when.replace(tzinfo=UTC)


def _state(data: dict) -> str:
    watch = data.get("watch")
    if not isinstance(watch, dict) and (lost := data.get("submission")):
        said = " ".join(str(lost.get("detail")).split())
        state = str(lost.get("state"))
        return f"{state}, no Slurm receipt ({said}): {saga_records.submission_next(state)}"
    if not isinstance(watch, dict):
        return "prepared, not submitted"
    if watch.get("imported"):
        state = "imported"
    elif watch.get("ending"):
        state = f"ended ({watch['ending']}), not imported"
    else:
        state = str(watch.get("state") or "submitted")
    if watch.get("stopped"):  # also after a salvage: the person's Stop is the later word
        state += ", stopped by the person"
    elif salvaged := watch.get("salvaged"):
        if salvaged.get("stop_unconfirmed") and not watch.get("ending"):
            state += ", salvaged, but its stop was not confirmed: it may still be running"
        else:
            state += ", stopped to salvage"
    return state


def _attempt_line(folder: Path, attempt: str, data: dict, me: str) -> str:
    from chembook3d import saga_watch

    watch = data.get("watch") if isinstance(data.get("watch"), dict) else None
    prepared = data.get("prepared") if isinstance(data.get("prepared"), dict) else {}
    source = watch or prepared
    kind = source.get("kind") or "parent"
    head = f"- `{attempt[:8]}` {kind}"
    if source.get("retry_of"):
        head += f" (retry of `{str(source['retry_of'])[:8]}`)"
    if data.get("recovered"):
        head += " (recovered from Saga)"
    parts = [_state(data)]
    if watch is None:
        return f"{head}: {parts[0]}"
    parts.insert(0, f"Slurm job {watch.get('job_id')}")
    parts.append(
        f"submitted {watch.get('submitted')} from {watch.get('computer') or 'an unknown computer'}"
    )
    uuid = data.get("investigation_id")
    last = saga_records.looked(uuid, attempt)
    parts.append(f"last look {last} ({me})" if last else f"no look on {me} yet")
    following = (
        watch.get("state") in saga_watch.ACTIVE
        and not watch.get("ending")
        and not saga_lease.handed_over(uuid)
    )
    if following:
        when = _time(last)
        parts.append(
            "next look "
            + (
                (when + timedelta(seconds=saga_watch.EVERY)).isoformat(timespec="seconds")
                if when
                else f"soon ({me})"
            )
        )
    else:
        parts.append("no look planned")
    if watch.get("error"):
        parts.append(f"last look failed: {str(watch['error'])[:200]}")
    return f"{head}: " + "; ".join(parts)


def _local_jobs(folder: Path, node_id: str) -> list[str]:
    from chembook3d import local_jobs

    found = []
    root = local_jobs.jobs_dir(folder)
    for file in sorted(root.glob(f"*/{local_jobs.JOB_JSON}")) if root.is_dir() else []:
        try:
            job = json.loads(file.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(job, dict) and node_id in (job.get("node_id"), job.get("ts_node_id")):
            found.append(f"`{file.parent.name}` ({job.get('kind', 'job')})")
    return found[-LOCAL_JOBS_SHOWN:]


def facts_text(folder: Path | str, node_id: str) -> str:
    """The facts part for a node, from the attempt files of the folder (the first line, with
    the time, is not compared when `write_facts` decides whether anything changed)."""
    folder = Path(folder)
    me = saga_lease.computer()["name"]
    lines = [f"As of {_stamp()}, written on {me}.", ""]
    rows = sorted(
        (
            (saga_records.prepared_order(folder, attempt, data), attempt, data)
            for attempt, data in saga_records.attempts(folder)
            if _node_of(data) == node_id
        ),
        key=lambda row: row[0],
    )
    if rows:
        lines.append("Saga attempts, oldest first:")
        lines += [_attempt_line(folder, attempt, data, me) for _, attempt, data in rows]
    else:
        lines.append("No Saga attempts of this node yet.")
    jobs = _local_jobs(folder, node_id)
    if jobs:
        lines += [
            "",
            "Local jobs of this node (D318; they run on the computer that started them and are "
            "not handed over): " + ", ".join(jobs) + ".",
        ]
    return "\n".join(lines)


def _body(facts: str) -> list[str]:
    return facts.splitlines()[1:]  # without the "As of" line


def write_facts(folder: Path | str, node_id: str) -> bool:
    """Rewrite the facts part of one node's note, keeping the agent's part. Nothing is written
    when only the time would change. Returns whether the file was written."""
    file = path(folder, node_id)
    with LOCK:
        facts = facts_text(folder, node_id)
        current = read(folder, node_id)
        if current is not None and _body(current[0]) == _body(facts):
            return False
        _publish(file, _compose(node_id, facts, current[1] if current else ""))
    return True


def write_agent(
    folder: Path | str, node_id: str, goal: str, tried: str, waiting_for: str, next_step: str
) -> str:
    """Rewrite the agent's part of a node's note from the four fields, keeping the facts part
    (made when there is no note yet). Returns the whole note. Refuses text naming the
    investigation's own folder, which the note must not carry (NFR-PORT-01)."""
    given = {"goal": goal, "tried": tried, "waiting_for": waiting_for, "next_step": next_step}
    folder = Path(folder)
    for value in given.values():
        if len(value) > FIELD_MAX:
            raise NoteError(f"Each part is at most {FIELD_MAX} characters; shorten it.")
        for form in {str(folder), folder.as_posix()}:
            if form in value:
                raise NoteError("Leave the local folder path out of the note; use relative paths.")
    parts = [f"Updated {_stamp()}.", ""]
    for key, heading in SECTIONS:
        parts += [f"### {heading}", "", _clean(given[key]) or "-", ""]
    with LOCK:
        current = read(folder, node_id)
        facts = current[0] if current else facts_text(folder, node_id)
        note = _compose(node_id, facts, "\n".join(parts))
        _publish(path(folder, node_id), note)
    _push(folder)
    return note


# ---------- a sync conflict ----------


def _blocks(agent: str) -> list[tuple[str | None, str]]:
    """An agent's part as (heading, text): its own notes (heading None), then each part an
    earlier conflict appended."""
    found: list[tuple[str | None, list[str]]] = [(None, [])]
    for line in agent.splitlines():
        if line.startswith(OTHER_COPY):
            found.append((line.rstrip(), []))
        else:
            found[-1][1].append(line)
    blocks = [(heading, "\n".join(lines).strip("\n").rstrip()) for heading, lines in found]
    return [(h, text) for h, text in blocks if text.strip() and text.strip() != NOT_WRITTEN]


def merge_agent(folder: Path | str, node_id: str, other: str) -> bool:
    """D320a: at a sync conflict, give the kept copy's note the agent's notes of the same note
    in the other copy (`other`, its whole text). Where the kept note has none it takes them;
    else the kept ones stay first and each part it lacks is appended under a dated heading.
    The other copy's facts are never taken. Returns whether the file was written."""
    file = path(folder, node_id)
    with LOCK:
        current = read(folder, node_id)
        kept = _blocks(current[1]) if current else []
        have = {text for _, text in kept}
        lacking = [(h, text) for h, text in _blocks(_parts(other)[1]) if text not in have]
        if not lacking:
            return False
        if kept:
            lacking = [(h or _dated(text), text) for h, text in lacking]
        agent = "\n\n".join(
            text if heading is None else f"{heading}\n\n{text}" for heading, text in kept + lacking
        )
        _publish(file, _compose(node_id, facts_text(folder, node_id), agent))
    return True


def _dated(text: str) -> str:
    """The heading of the other copy's notes, with the time the agent wrote them if they say."""
    written = re.match(r"Updated (\S+)\.\s", text)
    if written and _time(written[1]):
        return f"{OTHER_COPY} (written {written[1]})"
    return f"{OTHER_COPY} (added {_stamp()})"


def merge_notes(folder: Path | str, others: dict[str, bytes]) -> int:
    """`merge_agent` for the other copy's notes, by file name relative to `handover/`; anything
    but `<node ID>.md` is left alone. Returns how many notes were written."""
    written = 0
    for name, raw in sorted(others.items()):
        node_id = name.removesuffix(".md")
        if name.endswith(".md") and HEX32.fullmatch(node_id):
            written += merge_agent(folder, node_id, raw.decode("utf-8", errors="replace"))
    return written


# ---------- when a note changes ----------


def _push(folder: Path | str) -> None:
    from chembook3d import saga_push

    saga_push.schedule(folder)


def attempt_changed(folder: Path | str, attempt: str, data: dict | None) -> None:
    """After an attempt file was written, moved or removed (`saga_records`): the facts of its
    node, and a push of a linked investigation (D320e). `data` is the file's content (before a
    removal). Never raises: a failing note must not break the Saga flow."""
    try:
        node_id = _node_of(data or {})
        if node_id is not None:
            write_facts(folder, node_id)
            _push(folder)
    except Exception as exc:  # noqa: BLE001 - the Saga flow goes on without its note
        print(f"Chembook3D handover note of attempt {attempt[:8]}: {exc!r}", file=sys.stderr)


def refresh(folder: Path | str, *, push: bool = True) -> int:
    """Take over and Hand over: the facts of every node that has an attempt, so each note says
    what this computer holds now. Returns how many notes were written."""
    written = 0
    try:
        seen = {_node_of(data) for _, data in saga_records.attempts(folder)} - {None}
        for node_id in sorted(seen):  # type: ignore[type-var]
            written += write_facts(folder, node_id)  # type: ignore[arg-type]
        if push and seen:
            _push(folder)
    except Exception as exc:  # noqa: BLE001
        print(f"Chembook3D handover notes: {exc!r}", file=sys.stderr)
    return written
