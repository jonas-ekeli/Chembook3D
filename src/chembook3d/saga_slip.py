"""Whether a Saga node minimum still has the bonds its work started with (D342, D280).

A minimum often slips into a neighbouring structure (a π-complex into the metallacycle) and is
then a verified minimum of something else than the node. `say_bonds` compares its end with the
geometry its work started from, by the bond rule of `compare_structures` (A181, A184), and adds
what changed to the verdict; `follow_up` then names what D280 allows next. It is a notice only:
`verified` and everything that rests on it stay as they are. A start that cannot be read leaves
the verdict without a word about bonds. Weak contacts are not bonds here, so the agent looks at
those itself (the guide, `claude_panel.py`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from chembook3d import saga_records, xyz
from chembook3d.remote import saga_prepare
from chembook3d.services import structure_compare

LISTED = 6  # the changed bonds a sentence names; the verdict's `changed_bonds` holds them all


# ---------- the geometry the work started from ----------


def _start_rows(record: dict) -> list[list[Any]] | None:
    """The atoms of the job's input, or None when it cannot be read so."""
    from chembook3d.api import hpc_jobs

    try:
        atoms = hpc_jobs._first_step_atoms(record["input"])
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None
    return [[element, *position] for element, position in atoms] or None


def _first_job(folder: Path | str, record: dict) -> dict:
    """The job itself or, for a retry, the one it retries: a retry starts where that one
    stopped, perhaps after it slipped. Empty when that one is not in the investigation."""
    if not record.get("retry_of"):
        return record
    return (saga_records.load(folder, record["retry_of"]) or {}).get("prepared") or {}


def _displaced_from(folder: Path | str, record: dict, start: list[list[Any]]) -> dict | None:
    """The request's earlier minimum whose geometry, displaced along its imaginary mode
    (D272e), is this job's start; None for any other start, such as a new guess."""
    own = [(row[0], row[1:]) for row in start]
    for _attempt, data in saga_records.attempts(folder):
        prepared = data.get("prepared") or {}
        displaced = (data.get("verification") or {}).get("displaced_xyz")
        if not displaced or prepared.get("request_id") != record["request_id"]:
            continue
        atoms = [(a.element, [a.x, a.y, a.z]) for a in xyz.parse_xyz(displaced)]
        if saga_prepare.same_geometry(own, atoms):
            return prepared
    return None


def work_start(folder: Path | str, record: dict) -> list[list[Any]] | None:
    """The geometry that was meant to be the node when the work behind this minimum started:
    the job's own input, a second parent's too, for its guess is the new attempt at the node. A
    retry, and a minimum run again from a displaced geometry, go on from an earlier job's end,
    so theirs is where that job started. None when it cannot be read."""
    first = _first_job(folder, record)
    start = _start_rows(first)
    if start is None:
        return None
    earlier = _displaced_from(folder, first, start)
    return start if earlier is None else _start_rows(_first_job(folder, earlier))


# ---------- what the verdict says ----------


def bond_changes(folder: Path | str, record: dict, end: list[list[Any]] | None) -> list | None:
    """The bonds formed or broken between the start of the work behind this minimum and its
    `end`; None when either is not known."""
    start = work_start(folder, record) if end else None
    if start is None or [row[0] for row in start] != [row[0] for row in end]:
        return None
    return structure_compare.changed_bonds(start, end)


def say_bonds(folder: Path | str, record: dict, verdict: dict) -> None:
    """Add to a minimum's verdict the bonds that changed since its work started
    (`changed_bonds`, empty when none did) and say so in its reason. Any other verdict, or one
    whose start or end is not known, is left as it is."""
    if verdict["kind"] != "minimum":
        return
    changed = bond_changes(folder, record, verdict.get("frequency_geometry"))
    if changed is None:
        return
    verdict["changed_bonds"] = changed
    if changed:
        verdict["reason"] += (
            f"; bonds changed since the start: {named(changed)}, so it may be another structure "
            "than the node (D342)"
        )
    else:
        verdict["reason"] += "; the bonds are the same as at the start"


def named(changed: list[dict]) -> str:
    """The bonds with both lengths: "C8–C11 formed (2.76 → 1.58 Å)"."""
    bonds = [
        f"{bond['bond']} {bond['change']} ({bond['start']:.2f} → {bond['end']:.2f} Å)"
        for bond in changed[:LISTED]
    ]
    if len(changed) > LISTED:
        bonds.append(f"{len(changed) - LISTED} more")
    return ", ".join(bonds)


def follow_up(request_id: str, left: dict[str, int], usual: str) -> str:
    """What D280 allows after a minimum with changed bonds, of the starts the request has
    `left`; `usual`: what would follow had they not changed."""
    ways = []
    if left["parent"]:
        ways.append(
            "the request's second parent, from the original guess with the atoms of the changed "
            "bonds moved further from this structure (prepare_saga_node_parent without freeze)"
        )
    if left["scan"] == saga_prepare.START_LIMITS["scan"]:  # D280: one scan, then the node stops
        ways.append(
            ("if that slips too, " if ways else "")
            + "one relaxed scan of the changed bond from this structure toward the intended one "
            "(prepare_saga_node_scan), then stop the node"
        )
    allowed = "nothing more: report it to the person and stop this node"
    if ways:
        allowed = f"with request_id {request_id}: {'; '.join(ways)}"
    return (
        "It may be another structure than the node: compare it with the neighbouring nodes "
        "(compare_structures) and say whether it is one of them. If it is not the node, D280 "
        f"allows next, {allowed}. Only if this change is what the node is meant to be, go on: "
        f"{usual}"
    )
