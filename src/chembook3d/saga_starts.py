"""What a finished Saga node job's import starts from and what it may replace (D272c, D336).

`import_node_result` in `api/hpc_jobs.py` asks here whether the output came home whole
(`copied_whole`), where the job a retry goes on from had started (`retry_start`), and whether the
request's earlier parent or TS child may give up the node's geometry (`earlier_job`). Each answers
from the outputs, the attempt files and the database; what cannot be proved is refused with its
reason.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from sqlalchemy import select

from chembook3d import saga_records, saga_slip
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


# ---------- the second parent or TS child of a request (D336) ----------

JOB = {"parent": "parent", "child": "TS child"}  # the kinds that can take the node's geometry
NOT_REPLACED = "is not replaced (D336)"  # in every refusal that keeps an earlier job's geometry


def _kind(record: Any) -> str | None:
    """Which jobs of a request may follow each other on the node: "parent", an unconstrained
    one, or "child", a TS child, whatever it started from; None for any other job."""
    if not isinstance(record, dict) or record.get("pilot") != "saga_node":
        return None
    kind = record.get("kind", "parent")
    if kind == "parent" and saga_prepare.frozen_coordinates(record):
        return None
    return kind if kind in JOB else None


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


def _imported_others(
    db, folder: Path, attempt: str, record: dict
) -> Iterator[tuple[str, list[str]]]:
    """The other jobs of this attempt's kind and node request with calculations in the
    investigation, and those calculations."""
    from chembook3d.api import hpc_jobs

    kind = _kind(record)
    if kind is None:
        return
    for other, data in saga_records.attempts(folder):
        prepared = data.get("prepared")
        if (
            other != attempt
            and _kind(prepared) == kind
            and prepared.get("request_id") == record["request_id"]
            and prepared.get("node_id") == record["node_id"]
            and (imported := hpc_jobs._imported(db, other))
        ):
            yield other, imported


def job_at_node(db, folder: Path, attempt: str, record: dict) -> tuple[str, Calculation] | None:
    """Another job of this attempt's kind and node request whose imported optimization ended on
    the geometry the node has now: its attempt and that optimization."""
    node = db.get(Node, record["node_id"])
    if node is None or not node.geometry:
        return None
    tolerance = thermo_settings.tolerance(db)
    for other, imported in _imported_others(db, folder, attempt, record):
        found = _at_node(db, node, imported, tolerance)
        if found is not None:
            return other, found
    return None


def replaced_by(db, folder: Path, attempt: str, record: dict) -> str | None:
    """D336: the job whose end is the node's geometry in place of this one's, or None."""
    from chembook3d.api import hpc_jobs

    found = job_at_node(db, folder, attempt, record)
    if found is None:
        return None
    imported, tolerance = hpc_jobs._imported(db, attempt), thermo_settings.tolerance(db)
    own = _at_node(db, db.get(Node, record["node_id"]), imported, tolerance)
    return found[0] if own is None else None


def earlier_job(
    db, folder: Path, attempt: str, record: dict, job_id: str, verdict: dict | None
) -> tuple[dict | None, str]:
    """D336: the request's earlier parent or TS child whose end is the node's geometry, as
    `ImportOptions.replaces_earlier` takes it, and "" when this attempt's end may replace it;
    None and the reason when it may not; None and "" when no other one is on the node.
    `verdict`: the app's check of this attempt's output."""
    found = job_at_node(db, folder, attempt, record)
    if found is None:
        return None, _moved_away(db, folder, attempt, record)
    earlier, optimization = found
    kind = _kind(record)
    subject = (
        f"The node's geometry is the end of attempt {earlier}, another {JOB[kind]} of this node "
        f"request, and {NOT_REPLACED}: "
    )
    if kind == "parent" and (why := _slipped(folder, record, verdict, earlier, optimization)):
        return None, subject + why
    if kind == "child" and (why := _not_known_wrong(folder, earlier, optimization)):
        return None, subject + why
    why = _not_replaced(db, folder, (attempt, record, job_id), earlier, optimization)
    if why:
        return None, (
            f"{subject}{why}. Report it to the person; or, when this result is the right one, "
            "undo that attempt's import (undo_import) and import this one again."
        )
    return {"attempt": earlier, "calculation_id": optimization.id, "kind": kind}, ""


def _moved_away(db, folder: Path, attempt: str, record: dict) -> str:
    """The reason when another such job is on the node, but the node has a geometry that is not
    its end; "" when there is no other."""
    other = next((o for o, _ in _imported_others(db, folder, attempt, record)), None)
    if other is None:
        return ""
    return (
        f"Attempt {other}, another {JOB[_kind(record)]} of this node request, is on the node, but "
        "the node's geometry is not its end, so this result does not take its place (D336). "
        "Report it to the person, who chooses the node's geometry."
    )


def _verified(folder: Path, attempt: str, optimization: Calculation) -> bool:
    """Whether an imported job is verified, by the check of the output it was imported from."""
    from chembook3d.api import hpc_jobs

    verdict, source = hpc_jobs._verification(folder, attempt) or {}, optimization.source_file
    return (
        verdict.get("verified") is True
        and source is not None
        and verdict.get("output_sha256") == source.checksum
    )


def _slipped(
    folder: Path, record: dict, verdict: dict | None, earlier: str, optimization: Calculation
) -> str:
    """D345: why the earlier parent keeps the geometry by the bonds, with the next step: it has
    the bonds its work started with, and the later one has not, or that is not known. "" when
    the earlier one changed bonds too, or its start cannot be read."""
    first = (saga_records.load(folder, earlier) or {}).get("prepared") or {}
    if saga_slip.bond_changes(folder, first, optimization.geometry) != []:
        return ""
    changed = saga_slip.bond_changes(folder, record, (verdict or {}).get("frequency_geometry"))
    if changed == []:
        return ""
    found = "whether this result's bonds changed since its start is not known"
    if changed:
        found = f"this result's bonds changed since its start, {saga_slip.named(changed)}"
    on = "Report both to the person and stop this node"
    if _verified(folder, earlier, optimization):
        on = f"Go on from attempt {earlier} (prepare_saga_node_sp) and tell the person"
    return (
        f"it has the bonds its work started with, and {found}, so it may be another structure "
        f"than the node (D345). {on}. Do not import this one again: the answer stays the same. "
        "Only if the person says that this result is the node, undo that attempt's import "
        "(undo_import) and then import this one."
    )


def stays_refused(db, folder: Path, attempt: str) -> bool:
    """D345: whether this attempt, imported before, would be refused for its changed bonds now,
    so that the watcher does not try it again and again."""
    data = saga_records.load(folder, attempt) or {}
    record = data.get("prepared") or {}
    if _kind(record) != "parent":
        return False
    found = job_at_node(db, folder, attempt, record)
    return found is not None and bool(_slipped(folder, record, data.get("verification"), *found))


def _not_known_wrong(folder: Path, earlier: str, optimization: Calculation) -> str:
    """Why an earlier TS child keeps the geometry by its verdict, with the next step: only one
    that the app checked, on the output it imported, and found not to be the TS gives way."""
    from chembook3d.api import hpc_jobs

    verdict = hpc_jobs._verification(folder, earlier) or {}
    if verdict.get("verified"):
        return (
            f"it is a verified TS. Go on from attempt {earlier} (prepare_saga_node_sp), and "
            "report this result to the person."
        )
    source = optimization.source_file
    if (
        verdict.get("verified") is not False
        or hpc_jobs.UNKNOWN in str(verdict.get("reason"))
        or source is None
        or verdict.get("output_sha256") != source.checksum
    ):
        return (
            "whether it is the TS is not known. Check it with verify_saga_node_result, naming in "
            "`bonds` the further bonds the step forms or breaks ([] when there are none); if it "
            "is not verified then, import this one again. If that is still not known, report it "
            "to the person."
        )
    return ""


def _first_job(record: dict, job_id: Any) -> int | None:
    """The Slurm ID of a job's first start: a retry stands where the job it retries did."""
    found = record.get("retry_job_id") if record.get("retry_of") else job_id
    return int(found) if str(found or "").isdigit() else None


def _guesses(folder: Path, record: dict) -> set[str]:
    """The constrained parents and scans of a TS child's own request. They are kept beside the
    node's geometry wherever they start (D305, A203), so they never rest on it, also when their
    guess was made from the earlier child's end."""
    if _kind(record) != "child":
        return set()
    return {
        other
        for other, data in saga_records.attempts(folder)
        if (prepared := data.get("prepared") or {}).get("request_id") == record["request_id"]
        and (
            prepared.get("kind") == "scan"
            or (
                prepared.get("kind", "parent") == "parent"
                and saga_prepare.frozen_coordinates(prepared)
            )
        )
    }


def _not_replaced(
    db, folder: Path, second: tuple[str, dict, str], earlier: str, optimization: Calculation
) -> str:
    """Why the earlier job keeps the node's geometry; "" when nothing speaks for it. Slurm
    numbers its jobs in the order they were submitted."""
    from chembook3d.api import hpc_jobs

    attempt, record, job_id = second
    data = saga_records.load(folder, earlier) or {}
    first = _first_job(data["prepared"], (data.get("watch") or {}).get("job_id"))
    own = _first_job(record, job_id)
    if first is None or own is None or first >= own:
        return "it is not known to be the earlier of the two"
    node = optimization.node
    ours = {c.id for c in node.calculations if c.source_file_id == optimization.source_file_id}
    guesses = _guesses(folder, record)
    beside = {c for guess in guesses for c in hpc_jobs._imported(db, guess)}
    return (
        _changed_since(db, node, optimization)
        or _calculations_on(db, node, optimization, ours, beside)
        or _jobs_on(folder, node, earlier, ours, {attempt, record.get("retry_of"), *guesses})
    )


def _changed_since(db, node: Node, optimization: Calculation) -> str:
    """The node's coordinates must be the ones the earlier job's own import wrote, last of all."""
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


def _calculations_on(
    db, node: Node, optimization: Calculation, ours: set[str], beside: set[str]
) -> str:
    """Another calculation at that geometry, linked to one of the earlier job's (`ours`), or
    started from it (one that prints no coordinates is at the node's, A15), but none of those
    kept `beside` it; an IRC of the node, wherever it starts; or a node derived from this one."""
    if node.irc_calculations:  # D345: `calculations` leaves them out
        return f"the node's IRC (calculation {node.irc_calculations[0].id}) rests on it"
    tolerance = thermo_settings.tolerance(db)
    for calculation in node.calculations:
        if calculation.id in ours or calculation.id in beside:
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
