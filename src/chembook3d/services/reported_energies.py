"""Energies a paper reports, kept on nodes apart from everything computed (D343c-e, A243,
FR-MCP-33).

A node's `reported` is a list of entries, one per value a paper gives for it. Entries recorded
together form a set: they share `set_id` and the header (`HEADER`: citation, level, zero, ...).
They are no calculation and no level: nothing in energies, pathways, warnings, selectivity or
turnover reads them, so energies stay compared within one level only (D27). Only relative
energies are kept. A value that could not be read is kept as not read, with the reason, and
each printed number is looked for in the text of the page it was read from (D343d).
"""

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from chembook3d import units
from chembook3d.models import Node, new_id
from chembook3d.services import history, nodes, pdfs, species
from chembook3d.services.paper_lines import PLAIN_MINUS, RARE_MINUS
from chembook3d.services.records import RecordError, RecordNotFound
from chembook3d.settings import CONFIG_REFUSED, inside_config

# What the entries of one set share.
HEADER = ("citation", "doi", "quantity", "energy_type", "level", "conditions", "zero")
UNITS = ("kcal/mol", "kJ/mol", "eV")
ABSOLUTE_UNITS = ("hartree", "hartrees", "ha", "eh", "a.u.", "au")
TABLE_UNIT = "kcal/mol"  # A243-3: every value is converted to it, and kept as printed too
# A printed number: a sign, digits, and a decimal point or a decimal comma. A comma followed by
# three digits would separate thousands, so it is not taken for a decimal comma.
NUMBER = re.compile(r"[+-]?[ ]*(\d+(\.\d+|,\d{1,2})?|\.\d+)")
_MINUS = str.maketrans(dict.fromkeys(PLAIN_MINUS + RARE_MINUS, "-"))
_RANGE = re.compile(rf"(?<=\d)[{RARE_MINUS}](?=\d)")  # "12—15": two numbers, no sign
# What may stand between a minus sign and its number: any space, or a line's end when the minus
# ends no word ("well-" at a line's end is hyphenated).
_APART = re.compile(r"-[^\S\n]+(?=\.?\d)|(?<!\w)-\s+(?=\.?\d)")


# ---------- numbers ----------


def parse_printed(printed: str) -> float:
    """The number as the paper prints it; anything that is not one plain number is refused."""
    text = _normalised(printed).strip()
    if not NUMBER.fullmatch(text):
        raise RecordError(
            f"“{printed}” is not one number: record what is meant and put the rest in the note"
        )
    return float(text.replace(" ", "").replace(",", "."))


def _in_table_unit(value: float, unit: str) -> float:
    if unit == TABLE_UNIT:
        return value
    return value / units.HARTREE_IN[unit] * units.HARTREE_IN[TABLE_UNIT]


def _unit_problem(unit: str) -> str | None:
    if unit.strip().lower() in ABSOLUTE_UNITS:
        return "only relative energies are kept (D343c)"
    if unit not in UNITS:
        return f"unit “{unit}” is not one of {', '.join(UNITS)}"
    return None


# ---------- is the number on the page ----------


def _normalised(text: str) -> str:
    """Text with every minus sign as "-", joined to the number after it."""
    return _APART.sub("-", _RANGE.sub(" ", text).translate(_MINUS))


def _holds_number(text: str, printed: str) -> bool:
    """Whether `printed` stands in the text as a whole number: not inside a longer number or a
    compound label, and not without the minus sign the text gives it."""
    number = _normalised(printed).strip().lstrip("+").strip()
    pattern = r"(?<![\w.,])" + re.escape(number) + r"(?![\w]|[.,]\d)"
    if not number.startswith("-"):
        pattern = r"(?<!-)" + pattern
    return re.search(pattern, _normalised(text)) is not None


def _local_file(path: str) -> Path:
    try:
        local = Path(path).expanduser().resolve()
    except (OSError, ValueError, RuntimeError) as exc:  # a NUL in it, "~" of an unknown user
        raise RecordError(f"Cannot read {path!r}") from exc
    if inside_config(local):  # D312b
        raise RecordError(CONFIG_REFUSED)
    if not local.is_file():
        raise RecordError(f"{local} is not a file")
    return local


def _text_of_file(path: Path) -> str:
    """A text or XYZ file whole; Word and other binary files are not read (A243-2)."""
    if path.stat().st_size > pdfs.MAX_SIZE:
        raise RecordError(f"{path} is too large to read")
    content = path.read_bytes()
    if b"\0" in content:
        raise RecordError(f"{path} is neither a PDF nor a text file")
    return content.decode("utf-8", errors="replace")


class _Pages:
    """The text of the pages named, each read once."""

    def __init__(self) -> None:
        self.read: dict[tuple[str, int | None], str] = {}

    def text(self, path: str, page: int | None) -> str | None:
        """The page's text; for a text file the whole file; None for a PDF with no page named.
        A page the PDF does not have is refused."""
        local = _local_file(path)
        if not pdfs.is_pdf(local):
            page = None
        elif page is None:
            return None
        key = (str(local), page)
        if key not in self.read:
            self.read[key] = (
                _text_of_file(local)
                if page is None
                else pdfs.read(local, pages=str(page))["pages"][0].get("text", "")
            )
        return self.read[key]


def _check(value: Mapping[str, Any], pages: _Pages) -> str:
    """How far the app could check the value (D343d); unchecked when no file or no page of the
    PDF was named, so there was nothing to look in."""
    path = value.get("path")
    text = pages.text(path, value.get("page")) if path else None
    if value.get("printed") is None:
        return "not_read"
    if value.get("from_picture"):
        return "picture"
    if text is None:
        return "unchecked"
    return "text" if _holds_number(text, value["printed"]) else "not_in_text"


# ---------- recording ----------


def _number_of(printed: str | None, unit: str, note: str, is_zero: bool) -> float | None:
    """The value in kcal/mol, None when not read; the rules one value must keep."""
    if printed is None:
        if not note:
            raise RecordError("a value that was not read needs a note saying why")
        value = None
    else:
        value = _in_table_unit(parse_printed(printed), unit)
    if is_zero and value != 0:
        raise RecordError("an entry marked as the zero must have the value 0")
    return value


def _entry(set_id: str, header: dict, value: Mapping[str, Any], pages: _Pages) -> dict:
    name = (value.get("name") or "").strip()
    if not name:
        raise RecordError("give the species as the paper names it (name)")
    unit = value.get("unit") or header["unit"]
    problem = _unit_problem(unit)
    if problem:
        raise RecordError(problem)
    note = (value.get("note") or "").strip()
    is_zero = bool(value.get("is_zero"))
    number = _number_of(value.get("printed"), unit, note, is_zero)
    path = value.get("path")
    return {
        "id": new_id(),
        "set_id": set_id,
        **{field: header[field] for field in HEADER},
        "file": Path(path).name if path else None,
        "is_zero": is_zero,
        "name": name,
        "printed": value.get("printed"),
        "unit": unit,
        "value": number,
        "page": value.get("page"),
        "place": (value.get("place") or "").strip(),
        "check": _check(value, pages),
        "note": note,
    }


def _clean_header(header: Mapping[str, Any]) -> dict[str, Any]:
    def text(field: str) -> str:
        return (header.get(field) or "").strip()

    return {
        "citation": text("citation"),
        "doi": text("doi") or None,
        "quantity": text("quantity") or "ΔG",
        "energy_type": header.get("energy_type"),
        "level": text("level"),
        "conditions": text("conditions"),
        "zero": text("zero"),
        "unit": text("unit") or TABLE_UNIT,
    }


def _entries(
    session: Session, set_id: str, header: dict, values: list[Mapping[str, Any]]
) -> dict[str, dict]:
    """The new entry of each node; every problem of the request is listed at once."""
    problems = [
        f"give the {what}"
        for field, what in (("citation", "citation"), ("level", "level of theory"))
        if not header[field]
    ]
    if not values:
        problems.append("give at least one value")
    made: dict[str, dict] = {}
    pages = _Pages()
    for value in values:
        node_id = value.get("node_id")
        where = f"{value.get('name') or 'value'} (node {node_id})"
        if session.get(Node, node_id) is None:
            problems.append(f"{where}: unknown node")
        elif node_id in made:
            problems.append(f"{where}: the node is in this set twice")
        else:
            try:
                made[node_id] = _entry(set_id, header, value, pages)
            except RecordError as exc:
                problems.append(f"{where}: {exc}")
    if not problems and not header["zero"] and not any(e["is_zero"] for e in made.values()):
        problems.append("mark the value that is zero (is_zero), or say in zero what the zero is")
    if problems:
        raise RecordError("Nothing was recorded: " + "; ".join(problems))
    return made


def _store(session: Session, node: Node, entries: list[dict]) -> bool:
    """A node's new list, with its history entry; whether it changed."""
    old = list(node.reported)
    if old == entries:
        return False
    history.record(session, "node", node.id, "update", "reported", old, entries)
    node.reported = entries
    return True


def _without_set(node: Node, set_id: str) -> list[dict]:
    return [e for e in node.reported if e["set_id"] != set_id]


def content(entry: Mapping[str, Any]) -> dict[str, Any]:
    """What a value says, without the id it got when it was recorded: recording a set again
    gives its values new ones."""
    return {k: v for k, v in entry.items() if k != "id"}


def named_value(entry: Mapping[str, Any]) -> str:
    """A value in a sentence: the paper's name, the number as printed and its unit."""
    return f"{entry['name']} {entry['printed'] or 'not read'} {entry['unit']}"


def _named(node: Node, entry: Mapping[str, Any]) -> dict[str, Any]:
    return {"node_id": node.id, "node_label": node.label, **entry}


def record(
    session: Session,
    header: Mapping[str, Any],
    values: list[Mapping[str, Any]],
    set_id: str | None = None,
) -> dict[str, Any]:
    """Keep a paper's values on nodes, all or nothing. With `set_id` the whole set is replaced
    on every node, so a node left out loses its value (A243-4). `not_found`: the numbers their
    page does not hold; `read_by_eye`: those the app did not look for at all."""
    if set_id is not None:
        get_set(session, set_id)
    set_id = set_id or new_id()
    made = _entries(session, set_id, _clean_header(header), values)
    recorded, removed = [], 0
    for node in nodes.list_nodes(session):
        kept = _without_set(node, set_id)
        entry = made.get(node.id)
        if entry is None:
            removed += _store(session, node, kept)
        else:
            _store(session, node, [*kept, entry])
            recorded.append(_named(node, entry))
    session.flush()
    return {
        "set_id": set_id,
        "entries": recorded,
        "removed": removed,
        "not_found": [e for e in recorded if e["check"] == "not_in_text"],
        "read_by_eye": [e["name"] for e in recorded if e["check"] in ("picture", "unchecked")],
    }


# ---------- reading ----------


def sets(session: Session) -> list[dict[str, Any]]:
    """Every set with its entries, in the order of the nodes. Should a set's header differ
    between nodes (after a merge), the first one met counts."""
    found: dict[str, dict[str, Any]] = {}
    for node in nodes.list_nodes(session):
        for entry in node.reported:
            header = {field: entry.get(field) for field in HEADER}
            group = found.setdefault(
                entry["set_id"], {"set_id": entry["set_id"], **header, "entries": []}
            )
            own = {k: v for k, v in entry.items() if k not in (*HEADER, "set_id")}
            group["entries"].append(_named(node, own))
    return list(found.values())


def get_set(session: Session, set_id: str) -> dict[str, Any]:
    found = next((s for s in sets(session) if s["set_id"] == set_id), None)
    if found is None:
        raise RecordNotFound("Set of reported energies not found.")
    return found


# ---------- comparing ----------


def zero_node(
    session: Session, found: dict, values: Mapping[str, Any], zero_node_id: str | None
) -> str | None:
    """The node the own values are relative to: the one asked for, else the first that holds
    the paper's zero and has a value at the level (A243-5)."""
    if zero_node_id is not None:
        return nodes.get(session, zero_node_id).id
    for entry in found["entries"]:
        value = values.get(entry["node_id"])
        if entry["is_zero"] and value is not None and value.value is not None:
            return entry["node_id"]
    return None


def _own(
    session: Session, node_id: str, zero: str | None, values: Mapping, relative: Mapping
) -> dict[str, Any]:
    """The node's own value relative to the zero node, as the canvas gives it, in kcal/mol. A
    node no transitions join to the zero has no species counted, so it gets no value across
    other atoms or another charge."""
    value, found = values.get(node_id), relative.get(node_id)
    empty = {"own": None, "own_message": None, "own_check": None}
    if value is None:
        return empty
    if value.value is None:
        return {**empty, "own_message": value.message or "no value at this level"}
    if found is None:
        return empty
    message = found.message
    if message is None and not found.joined:
        differs = species.mismatch(session, node_id, {}, zero)
        if differs:
            message = f"not joined to the zero by transitions, and not its atoms: {differs}"
    if message is not None:
        return {**empty, "own_message": message}
    checks = [value.check.message if value.check else None, found.check]
    return {
        "own": found.value * units.HARTREE_IN[TABLE_UNIT],
        "own_message": None,
        "own_check": "; ".join(c for c in checks if c) or None,
    }


REPORTED_FIELDS = ("value", "printed", "unit", "check", "page", "place", "file", "note", "is_zero")


def rows(
    session: Session,
    found: dict,
    zero: str | None,
    values: Mapping[str, Any],
    relative_to: Callable[[str], Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """One row per value of the set: the paper's beside the node's own, never their difference
    (D343e, A243-8)."""
    relative = relative_to(zero) if zero is not None else {}
    made = [
        {
            "name": entry["name"],
            "node_id": entry["node_id"],
            "node_label": entry["node_label"],
            "entry_id": entry["id"],
            "reported": {field: entry[field] for field in REPORTED_FIELDS},
            **_own(session, entry["node_id"], zero, values, relative),
        }
        for entry in found["entries"]
    ]
    _quieten(session, made)
    return made


def _quieten(session: Session, made: list[dict[str, Any]]) -> None:
    """A node without calculations (the paper's own) says nothing about its missing value when
    another node of the same paper name has one."""
    counts = nodes.calculation_counts(session)
    valued = {row["name"] for row in made if row["own"] is not None}
    for row in made:
        if row["name"] in valued and not counts.get(row["node_id"]):
            row["own_message"] = None


# ---------- the person's corrections ----------


def _find(node: Node, entry_id: str) -> dict:
    entry = next((e for e in node.reported if e["id"] == entry_id), None)
    if entry is None:
        raise RecordNotFound("Reported value not found on this node.")
    return entry


def update_entry(
    session: Session, node_id: str, entry_id: str, changes: Mapping[str, Any]
) -> dict[str, Any]:
    """The person's correction of one value: its printed number (None: not read) or note. The
    number is checked by the person only when they changed it, not with a note alone."""
    node = nodes.get(session, node_id)
    old = _find(node, entry_id)
    printed = changes.get("printed", old["printed"])
    note = (changes.get("note", old["note"]) or "").strip()
    value = _number_of(printed, old["unit"], note, old["is_zero"])
    check = old["check"] if printed == old["printed"] else "user"
    new = {**old, "printed": printed, "value": value, "note": note, "check": check}
    _store(session, node, [new if e["id"] == entry_id else e for e in node.reported])
    session.flush()
    return _named(node, new)


def remove_entry(session: Session, node_id: str, entry_id: str) -> None:
    node = nodes.get(session, node_id)
    _find(node, entry_id)
    _store(session, node, [e for e in node.reported if e["id"] != entry_id])
    session.flush()


def remove_set(session: Session, set_id: str) -> None:
    get_set(session, set_id)
    for node in nodes.list_nodes(session):
        _store(session, node, _without_set(node, set_id))
    session.flush()
