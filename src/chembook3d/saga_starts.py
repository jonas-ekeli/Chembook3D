"""What a finished Saga node job's import starts from and what it may replace (D272c, D336).

`import_node_result` in `api/hpc_jobs.py` asks here whether the output came home whole
(`copied_whole`), where the job a retry goes on from had started (`retry_start`), and whether the
request's earlier parent may give up the node's geometry (`earlier_parent`). Each answers from the
outputs, the attempt files and the database; what cannot be proved is refused with its reason.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import select

from chembook3d import saga_records
from chembook3d.models import Calculation, HistoryEntry, Node
from chembook3d.parsers import gaussian
from chembook3d.remote import saga_prepare
from chembook3d.services import geometry, import_undo, levels, node_merge, thermo_settings

START_AGAIN = "the job's starting geometry"  # `retry_from` of a retry that repeats the whole job


# ---------- an output that is not home yet ----------


def copied_whole(output: str) -> bool:
    """Whether the copied output has its end: its last step terminated normally, or with an
    error, with which the job itself says that it failed. The number of steps is not compared
    with the input's here: a real output that prints another number must not wait for ever, and
    the checks that follow judge it."""
    steps = saga_prepare.output_steps(output.replace("\r\n", "\n"))
    if not steps:
        return False
    if "Error termination" in steps[-1]:
        return True
    return saga_prepare.NORMAL_END.search(steps[-1]) is not None


# ---------- the retry of a stopped job (D272c) ----------


def goes_on(record: dict) -> bool:
    """Whether the attempt is a retry whose optimization goes on from where a stopped one ended,
    and whose import depends on where it started: a TS child or an unconstrained minimum. (A scan
    and a constrained parent are kept beside the node's geometry wherever they start.)"""
    kind = record.get("kind", "parent")
    return (
        bool(record.get("retry_of"))
        and record.get("retry_from") != START_AGAIN
        and (kind == "child" or (kind == "parent" and not saga_prepare.frozen_coordinates(record)))
    )


def _optimization_start(output: str, record: dict) -> list[list[Any]]:
    """The first geometry of the output's optimization step."""
    index = saga_prepare.optimization_step(record)
    steps = gaussian.parse(output).steps
    if index is None or index >= len(steps) or not steps[index].geometries:
        raise ValueError("an output has no optimization step with a geometry")
    return [[a.element, a.x, a.y, a.z] for a in steps[index].geometries[0]]


def retry_start(record: dict, output: str, stopped: dict, stopped_output: str) -> dict:
    """The retry's link to the job it goes on from, as `ImportOptions.retried` takes it: proved by
    the retry's first geometry being the last point of the stopped attempt's own output, the same
    atoms in the same order at the same distances. ValueError says why it is not proved."""
    first = _optimization_start(output, record)
    last = saga_prepare.last_point(stopped_output, stopped)
    if last is None:
        raise ValueError("the stopped attempt's output has no optimization point")
    if not saga_prepare.same_geometry([(row[0], row[1:]) for row in first], last):
        raise ValueError("it does not start at the last point of the stopped attempt's output")
    return {
        "attempt": record["retry_of"],
        "first": _optimization_start(stopped_output, stopped),
        "last": [[element, *position] for element, position in last],
    }


# ---------- the second parent of a request (D336) ----------


def _unconstrained_parent(record: Any) -> bool:
    return (
        isinstance(record, dict)
        and record.get("kind", "parent") == "parent"
        and record.get("pilot") == "saga_node"
        and not saga_prepare.frozen_coordinates(record)
    )


def _at_node(
    db, node: Node, calculation_ids: Iterable[str], tolerance: float
) -> Calculation | None:
    """The free optimization among these calculations that ended on the node's geometry."""
    for calculation_id in calculation_ids:
        found = db.get(Calculation, calculation_id)
        if (
            found is not None
            and found.node_id == node.id
            and levels.is_geometry_source(found)
            and geometry.matches(found.geometry, node.geometry, tolerance)
        ):
            return found
    return None


def parent_at_node(db, folder: Path, attempt: str, record: dict) -> tuple[str, Calculation] | None:
    """Another unconstrained parent of this attempt's node request whose imported optimization
    ended on the geometry the node has now: its attempt and that optimization."""
    from chembook3d.api import hpc_jobs

    node = db.get(Node, record["node_id"])
    if node is None or not node.geometry or not _unconstrained_parent(record):
        return None
    tolerance = thermo_settings.tolerance(db)
    for other, data in saga_records.attempts(folder):
        prepared = data.get("prepared")
        if (
            other != attempt
            and _unconstrained_parent(prepared)
            and prepared.get("request_id") == record["request_id"]
            and prepared.get("node_id") == node.id
        ):
            found = _at_node(db, node, hpc_jobs._imported(db, other), tolerance)
            if found is not None:
                return other, found
    return None


def replaced_by(db, folder: Path, attempt: str, record: dict) -> str | None:
    """D336: the parent whose end is the node's geometry in place of this parent's, or None."""
    from chembook3d.api import hpc_jobs

    found = parent_at_node(db, folder, attempt, record)
    if found is None:
        return None
    imported, tolerance = hpc_jobs._imported(db, attempt), thermo_settings.tolerance(db)
    own = _at_node(db, db.get(Node, record["node_id"]), imported, tolerance)
    return found[0] if own is None else None


def earlier_parent(
    db, folder: Path, attempt: str, record: dict, job_id: str
) -> tuple[dict | None, str]:
    """D336: the request's earlier parent whose end is the node's geometry, as
    `ImportOptions.replaces_parent` takes it, and "" when this attempt's end may replace it; None
    and the reason when it may not; None and "" when there is no such parent."""
    found = parent_at_node(db, folder, attempt, record)
    if found is None:
        return None, ""
    earlier, optimization = found
    why = _not_replaced(db, folder, (attempt, record, job_id), earlier, optimization)
    if why:
        return None, (
            f"The node's geometry is the end of attempt {earlier}, another parent of this node "
            f"request, and is not replaced (D336): {why}. Report it to the person; or, when this "
            "result is the right one, undo that attempt's import (undo_import) and import this "
            "one again."
        )
    return {"attempt": earlier, "calculation_id": optimization.id}, ""


def _first_job(record: dict, job_id: Any) -> int | None:
    """The Slurm ID of a parent's first job: a retry stands where the job it retries did."""
    found = record.get("retry_job_id") if record.get("retry_of") else job_id
    return int(found) if str(found or "").isdigit() else None


def _not_replaced(
    db, folder: Path, second: tuple[str, dict, str], earlier: str, optimization: Calculation
) -> str:
    """Why the earlier parent keeps the node's geometry; "" when nothing speaks for it. Slurm
    numbers its jobs in the order they were submitted."""
    attempt, record, job_id = second
    data = saga_records.load(folder, earlier) or {}
    first = _first_job(data["prepared"], (data.get("watch") or {}).get("job_id"))
    own = _first_job(record, job_id)
    if first is None or own is None or first >= own:
        return "it is not known to be the earlier of the two"
    node = optimization.node
    ours = {c.id for c in node.calculations if c.source_file_id == optimization.source_file_id}
    return (
        _changed_since(db, node, optimization)
        or _calculations_on(db, node, optimization, ours)
        or _jobs_on(folder, node, earlier, ours, {attempt, record.get("retry_of")})
    )


def _changed_since(db, node: Node, optimization: Calculation) -> str:
    """The node's coordinates must be the ones that parent's own import wrote, last of all."""
    last = db.scalars(
        select(HistoryEntry)
        .where(
            HistoryEntry.record_type == "node",
            HistoryEntry.record_id == node.id,
            HistoryEntry.field == "geometry",
        )
        .order_by(HistoryEntry.id.desc())
        .limit(1)
    ).first()
    try:
        entries = import_undo.records_of(db, optimization.source_file_id or "").entries
    except import_undo.UndoNotPossible:
        return "the history does not say what its import changed"
    if last is None or last.id not in {e.id for e in entries} or last.new_value != node.geometry:
        return "the node's coordinates were changed since its import, or not set by it"
    return ""


def _calculations_on(db, node: Node, optimization: Calculation, ours: set[str]) -> str:
    """Another calculation at that geometry, linked to one of the parent's, or started from it
    (one that prints no coordinates is at the node's, A15); or a node derived from this one."""
    tolerance = thermo_settings.tolerance(db)
    for calculation in node.calculations:
        if calculation.id in ours:
            continue
        if (
            not calculation.geometry
            or calculation.geometry_source_id in ours
            or geometry.matches(calculation.geometry, optimization.geometry, tolerance)
            or geometry.matches(calculation.start_geometry, optimization.geometry, tolerance)
        ):
            return f"the {calculation.type.replace('_', ' ')} {calculation.id} rests on it"
    derived = db.scalars(
        select(Node).where(
            Node.derived_from_id == node.id, Node.created_at >= optimization.created_at
        )
    ).first()
    return f"“{derived.label}” was derived from it" if derived is not None else ""


def _jobs_on(folder: Path, node: Node, earlier: str, ours: set[str], own: set[str | None]) -> str:
    """A job prepared or running from that geometry, whose result would come onto the node."""
    for other, data in saga_records.attempts(folder):
        prepared = data.get("prepared") or {}
        if other in own or other == earlier or prepared.get("node_id") != node.id:
            continue
        from_it = {
            prepared.get(k) for k in ("source_attempt", "parent_attempt", "scan_attempt")
        } | {(prepared.get("seed") or {}).get("calculation_id")}
        if from_it & {earlier, *ours}:
            return f"Saga attempt {other} was prepared from it"
    waiting = node_merge._waiting_jobs(folder, node)
    return waiting[0] if waiting else ""
