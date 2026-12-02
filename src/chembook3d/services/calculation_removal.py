"""Remove one calculation from a node (D259, FR-CALC-10).

A calculation goes with every calculation stored as sitting on it (D255's
`geometry_source_id`, followed to the end): removing an optimization also removes the
frequency jobs and single points run at its geometry, so nothing is left pointing at a
geometry the node no longer holds. The node keeps its coordinates, unless they came from the
import of a calculation that goes and no calculation left is at them: then the coordinates the
node had before that import are put back, unless the user keeps them (D286). Like deleting a
node it is permanent: one history entry on the node lists what went (P15). A copied file stays while
another calculation still comes from it; the copy of a file none does any more is removed
once the transaction has committed, as an undone import's is (D102).

The user confirms in the app first (D91): the API's preview lists what goes, and Claude's
`remove_calculation` is a confirm tool.
"""

from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from chembook3d.models import Calculation, Node, SourceFile
from chembook3d.services import geometry, history, levels, thermo_settings
from chembook3d.services.records import RecordError, get

ACTION = "remove_calculations"


class RemovalError(RecordError):
    pass


@dataclass
class Removal:
    calculation: Calculation
    linked: list[Calculation] = field(default_factory=list)  # sitting on it, in order
    files: list[SourceFile] = field(default_factory=list)  # no calculation comes from them after
    # D286: the coordinates the node had before the import of a calculation that goes gave it
    # its present ones, and that file's name; None when the node keeps its coordinates anyway
    earlier: list | None = None
    earlier_file: str | None = None

    @property
    def all(self) -> list[Calculation]:
        return [self.calculation, *self.linked]

    def as_dict(self) -> dict[str, Any]:
        node = self.calculation.node
        return {
            "node_id": node.id,
            "node_label": node.label,
            "calculation": describe(self.calculation),
            "linked": [describe(c) for c in self.linked],
            "files": [f.original_name for f in self.files],
            "earlier_coordinates": None
            if self.earlier is None
            else {"file": self.earlier_file, "atoms": len(self.earlier)},
        }


def describe(calculation: Calculation) -> dict[str, Any]:
    source = calculation.source_file
    return {
        "id": calculation.id,
        "type": calculation.type,
        "level": levels.composite_label(
            calculation.level, calculation.geometry_level if calculation.geometry_level_id else None
        ),
        "file": source.original_name if source else None,
        "step": calculation.step_index,
    }


def plan(session: Session, calculation_id: str) -> Removal:
    """What removing the calculation takes with it. Changes nothing."""
    calculation = get(session, Calculation, calculation_id, "Calculation")
    if calculation.irc_part is not None:
        raise RemovalError(
            "This is one direction of an IRC; undo the import of its file instead (D102)"
        )
    return plan_many(session, [calculation])


def plan_many(session: Session, calculations: list[Calculation]) -> Removal:
    """D260: what removing these calculations of one node takes with them, the first as the
    one named. Changes nothing."""
    linked: list[Calculation] = list(calculations[1:])
    seen = {c.id for c in calculations}
    frontier = list(seen)
    while frontier:
        found = list(
            session.scalars(
                select(Calculation)
                .where(Calculation.geometry_source_id.in_(frontier))
                .order_by(Calculation.created_at, Calculation.id)
            )
        )
        found = [c for c in found if c.id not in seen]
        seen.update(c.id for c in found)
        linked.extend(found)
        frontier = [c.id for c in found]
    removal = Removal(calculations[0], linked)
    for source_id in dict.fromkeys(c.source_file_id for c in removal.all if c.source_file_id):
        others = session.scalars(
            select(Calculation.id).where(
                Calculation.source_file_id == source_id, Calculation.id.not_in(seen)
            )
        ).first()
        source = session.get(SourceFile, source_id)
        if others is None and source is not None:
            removal.files.append(source)
    _find_earlier(session, removal, seen)
    return removal


def _find_earlier(session: Session, removal: Removal, going: set[str]) -> None:
    """D286: when the node's coordinates are those the import of a calculation that goes put
    on it, in place of coordinates it already had, and no calculation that stays is at them,
    the earlier coordinates are offered back."""
    from chembook3d.services import import_undo  # it reaches the repairs, which reach us

    node: Node = removal.calculation.node
    if not node.geometry:
        return
    tolerance = thermo_settings.tolerance(session)
    for calculation in node.calculations:
        if (
            calculation.id not in going
            and calculation.geometry
            and geometry.matches(calculation.geometry, node.geometry, tolerance)
        ):
            return  # the present coordinates are still a calculation's
    for source_id in dict.fromkeys(c.source_file_id for c in removal.all if c.source_file_id):
        try:
            records = import_undo.records_of(session, source_id)
        except import_undo.UndoNotPossible:
            continue
        change = records.changes.get((node.id, "geometry"))
        if change is None or not change[0] or not change[1]:
            continue
        old, new = change
        if geometry.matches(node.geometry, new, tolerance):
            removal.earlier, removal.earlier_file = old, records.name
            return


def apply(session: Session, removal: Removal, keep_coordinates: bool = False) -> list[str]:
    """Remove them, and put back the node's earlier coordinates when the plan found them
    unless `keep_coordinates` (D286). Returns the stored copies' folders, relative to the
    investigation, for the caller to remove once the transaction is committed."""
    summary = removal.as_dict()
    node: Node = removal.calculation.node
    put_back = removal.earlier is not None and not keep_coordinates
    for calculation in reversed(removal.all):
        session.delete(calculation)
    session.flush()
    session.expire(node, ["calculations"])
    stored = [PurePath(f.stored_path).parent.as_posix() for f in removal.files]
    for source in removal.files:
        session.delete(source)
    session.flush()
    history.record(
        session,
        "node",
        node.id,
        ACTION,
        old={
            **{k: summary[k] for k in ("calculation", "linked", "files")},
            "coordinates_put_back": put_back,
        },
    )
    if put_back:
        old = node.geometry
        history.record(session, "node", node.id, "update", "geometry", old, removal.earlier)
        node.geometry = removal.earlier
    session.flush()
    return stored
