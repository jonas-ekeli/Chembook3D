"""Append-only change history (D29, FR-HIST-01…03). Entries are only ever added."""

from contextvars import ContextVar
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from chembook3d.models import Calculation, HistoryEntry

# Who makes the current request's changes: "manual" for the user, "claude" when Claude makes
# them through `chembook3d mcp` (D91). Set per request by api.live.ChangeTracker.
SOURCE: ContextVar[str] = ContextVar("history_source", default="manual")
# D223: the running app's ledger of what Claude made (`autonomy.Autonomy`), told of every entry
# with who asked for it, whatever the entry's own source says (an import by Claude is "import").
MADE: ContextVar[Any] = ContextVar("history_made", default=None)


def record(
    session: Session,
    record_type: str,
    record_id: str,
    action: str,
    field: str | None = None,
    old: Any = None,
    new: Any = None,
    source: str = "manual",
) -> HistoryEntry:
    """Add one entry; returned so a caller can point later entries at it (D235h)."""
    ledger = MADE.get()
    if ledger is not None:
        ledger.note(SOURCE.get(), record_type, record_id, action, old, new)
    if source == "manual":
        source = SOURCE.get()
    entry = HistoryEntry(
        record_type=record_type,
        record_id=record_id,
        action=action,
        field=field,
        old_value=old,
        new_value=new,
        source=source,
    )
    session.add(entry)
    return entry


def entries(session: Session, record_id: str | None = None, limit: int = 200) -> list[HistoryEntry]:
    """Newest first, for one record or for the whole investigation (FR-HIST-02). A node's
    history includes the calculations on it."""
    query = select(HistoryEntry).order_by(HistoryEntry.id.desc()).limit(limit)
    if record_id is not None:
        calculations = select(Calculation.id).where(Calculation.node_id == record_id)
        query = query.where(
            (HistoryEntry.record_id == record_id) | HistoryEntry.record_id.in_(calculations)
        )
    return list(session.scalars(query))


def gone(session: Session, record_id: str | None) -> str:
    """D291: why a node or group id no longer opens, from the history: deleted (with when) or
    merged into another node (with which); "" when the history does not say."""
    if not record_id:
        return ""
    deleted = session.scalars(
        select(HistoryEntry)
        .where(HistoryEntry.record_id == record_id, HistoryEntry.action == "delete")
        .order_by(HistoryEntry.id.desc())
    ).first()
    if deleted is not None:
        when = deleted.timestamp.strftime("%Y-%m-%d %H:%M UTC")
        return (
            f" It was deleted ({when}); get_history with record_id {record_id} shows what it held."
        )
    for entry in session.scalars(
        select(HistoryEntry)
        .where(HistoryEntry.action == "merge_nodes")  # node_merge.ACTION (D262)
        .order_by(HistoryEntry.id.desc())
    ):
        if isinstance(entry.new_value, dict) and entry.new_value.get("from_id") == record_id:
            label = entry.new_value.get("into_label") or "another node"
            return f" It was merged into “{label}” ({entry.record_id})."
    return ""
