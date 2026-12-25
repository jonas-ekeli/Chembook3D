"""A node's reported energies (D343c) when a playground is merged into its original: compared
and written value by value (A250), so that a value or a set only one side knows of is never
lost with the other side's version of the list.

A node holds one value of a set (`reported_energies._entries`), so on a node the set's id
names the value on every side, also after the set was recorded again, which gives the values
new ids. Where a version holds two of one set (nodes merged before A250), their own ids do.
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from chembook3d.services.reported_energies import content, named_value

Entry = dict[str, Any]

# The parts of a value the review names, when they differ, beside its name, number and unit.
PARTS = {
    "note": "note",
    "is_zero": "is the zero",
    "page": "page",
    "place": "place",
    "file": "file",
    "citation": "citation",
    "doi": "DOI",
    "quantity": "quantity",
    "energy_type": "energy type",
    "level": "level",
    "conditions": "conditions",
    "zero": "zero",
}
CHECKS = {
    "text": "found on the page",
    "not_in_text": "not found in the page's text",
    "picture": "read from a figure",
    "unchecked": "no page named",
    "user": "corrected by the user",
    "not_read": "not read",
}


@dataclass(frozen=True)
class Value:
    """One reported value of a node in the three versions; None where a version lacks it."""

    key: str
    base: Entry | None
    play: Entry | None
    orig: Entry | None

    @property
    def conflict(self) -> str | None:
        """Why a side must be picked; None when only the playground changed the value."""
        if _same(self.orig, self.base):
            return None
        if self.orig is None:
            return "Removed in the original"
        return "Changed in the original too" if self.play else "Changed in the original since"

    @property
    def label(self) -> str:
        entry = self.play or self.orig or self.base or {}
        return f"Reported energy “{entry.get('name')}” ({entry.get('citation')})"


def changed(base: list[Entry], play: list[Entry], orig: list[Entry]) -> list[Value]:
    """The values the playground changed, added or removed, and the original does not hold as
    the playground does; in the playground's order, then the removed ones."""
    doubled = {
        set_id
        for version in (base, play, orig)
        for set_id, count in Counter(e["set_id"] for e in version).items()
        if count > 1
    }
    b, p, o = (_by_key(version, doubled) for version in (base, play, orig))
    values = [Value(key, b.get(key), p.get(key), o.get(key)) for key in {**p, **b}]
    return [v for v in values if not _same(v.play, v.base) and not _same(v.play, v.orig)]


def _by_key(entries: list[Entry], doubled: set[str]) -> dict[str, Entry]:
    return {e["id"] if e["set_id"] in doubled else e["set_id"]: e for e in entries}


def _same(a: Entry | None, b: Entry | None) -> bool:
    if a is None or b is None:
        return a is b
    return content(a) == content(b)


def written(entries: list[Entry], key: str, new: Entry | None) -> list[Entry]:
    """A node's list with the value `key` replaced, added at the end, or removed (None)."""
    if not any(key in _keys(e) for e in entries):
        return entries if new is None else [*entries, new]
    kept = [new if key in _keys(e) else e for e in entries]
    return [e for e in kept if e is not None]


def _keys(entry: Entry) -> tuple[str, str]:
    return entry["set_id"], entry["id"]


def touched(old: list[Entry], new: list[Entry]) -> set[str]:
    """The keys of the values that differ between a node's lists before and after a change."""
    differ = [e for e in old if e not in new] + [e for e in new if e not in old]
    return {key for entry in differ for key in _keys(entry)}


# ---------- what the review says ----------


def texts(versions: Sequence[Entry | None]) -> list[str | None]:
    """One value in several versions as text, with every part they differ in named."""
    held = [e for e in versions if e is not None]
    differ = [part for part in PARTS if any(e.get(part) != held[0].get(part) for e in held)]
    found = [None if e is None else _text(e, differ) for e in versions]
    if len(set(found)) < 2:  # only how far the number was checked
        found = [None if e is None else f"{_text(e, [])}, {CHECKS[e['check']]}" for e in versions]
    return found


def _text(entry: Entry, parts: Iterable[str]) -> str:
    return ", ".join([named_value(entry), *(f"{PARTS[p]}: {_said(entry.get(p))}" for p in parts)])


def _said(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value) if value not in (None, "") else "none"


def list_text(entries: list[Entry]) -> str:
    """A node's whole list, where its record was removed on one side."""
    return "; ".join(_text(e, ["note"] if e["note"] else []) for e in entries) or "none"
