"""D327: levels of theory an earlier version read wrongly, corrected once when an older
investigation is opened (the repair "level_names" in `services/repairs.py`).

What was wrong: a Gaussian solvent cut at its first comma (`1,4-Dioxane` and
`1,2-DiChloroEthane` both "1") or given only as "generic"; rare Gaussian routes; ORCA's
relativistic keywords, taken for the method or dropped; and TD-DFT jobs on an excited state's
surface, stored at the ground state's level with its SCF energy.

One old level can hold calculations of several new ones, so each calculation is judged by its
own route. `Calculation.parsed_level` keeps what the import read: a field of the level is
changed only while the level still says that, and never on a level set by hand. A copied file is
read again only where the route is not enough: an excited state's energy, a generic solvent's
dielectric constant, and an ORCA input's `%rel` block (its first part only)."""

import json
import re
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import Row, select
from sqlalchemy.orm import Session

from chembook3d.models import (
    Calculation,
    CalculationType,
    HistoryEntry,
    InvestigationInfo,
    LevelOfTheory,
    SourceFile,
)
from chembook3d.parsers import gaussian, orca
from chembook3d.parsers.common import BSSE, ParsedStep
from chembook3d.services import energies, history, imports, levels, node_merge

RECORD_TYPE = "levels"
RECORD_ID = "investigation"
FIELD = "levels of theory read again"
W_PARSE = {"method": "method", "basis": "basis set"}  # what W-PARSE calls the fields not read

# What the old reading left of a solvent with a comma (`1`, `n`, `e-1`), of Solvent=Generic, and
# of `Solvent=(Generic,Read)`.
_CUT_SOLVENT = re.compile(r"^(?:(?:e|z|cis|trans)-)?(?:\d+|n)$|^generic$|^\(")
# An ORCA output echoes its input at the top; the parser reads its first 3,000 lines.
_ORCA_HEAD = 600_000
_ORCA_REL = re.compile(rb"^\|\s*\d+>\s*%rel\b", re.IGNORECASE | re.MULTILINE)


class _Unread(Exception):
    """The calculation's copied file is needed and is gone or no longer gives its step."""


def _level(session: Session, fields: dict[str, str]) -> LevelOfTheory:
    """The level with these fields. A new one gets its id from them, so a playground and its
    original, each repaired on its own, hold the same level and a merge sees no change."""
    values = {key: fields[key] for key in levels.LEVEL_FIELDS}
    found = session.scalars(select(LevelOfTheory).filter_by(**values)).first()
    if found is None:
        name = json.dumps(values, sort_keys=True)
        found = LevelOfTheory(id=uuid.uuid5(uuid.NAMESPACE_OID, name).hex, **values)
        session.add(found)
        session.flush()
    return found


# ---------- what a calculation's route and file say now ----------


@dataclass
class _Reading:
    """The fields of the level that read otherwise now, and the step when its energy must be
    taken from the file again."""

    fields: dict[str, str] = field(default_factory=dict)
    step: ParsedStep | None = None


class _Files:
    """The copied files of the investigation, each parsed at most once."""

    def __init__(self, session: Session, folder: Path):
        self.session, self.folder = session, folder
        self.parsed: dict[str, list[ParsedStep]] = {}

    def path(self, source_id: str | None) -> tuple[Path, str]:
        source = self.session.get(SourceFile, source_id) if source_id else None
        if source is None:
            raise _Unread
        return self.folder / source.stored_path, source.original_name

    def step(self, row: Row) -> ParsedStep:
        if row.source_file_id not in self.parsed:
            path, name = self.path(row.source_file_id)
            steps: list[ParsedStep] = []
            try:
                text = path.read_bytes().decode("utf-8", errors="replace")
                steps = getattr(imports.read_file(text, name), "steps", None) or []
            except (OSError, imports.ImportFailed):
                pass
            self.parsed[row.source_file_id] = steps
        for step in self.parsed[row.source_file_id]:
            if step.index == row.step_index and step.route is not None:
                return step
        raise _Unread

    def orca_input(self, row: Row) -> list[str]:
        """The echoed input's lines when it has a `%rel` block; none when it has not, or its
        file is gone (the keywords then say what they can)."""
        try:
            with self.path(row.source_file_id)[0].open("rb") as file:
                head = file.read(_ORCA_HEAD)
        except (OSError, _Unread):
            return []
        if not _ORCA_REL.search(head):
            return []
        return orca._read_input(head.decode("utf-8", errors="replace").splitlines())[1]


def _read_gaussian(row: Row, files: _Files, earlier: list[tuple[Row, _Reading]]) -> _Reading:
    if not row.route.lstrip().startswith("#"):
        return _Reading()  # a joined scan (D137) names its pieces' level, not a route
    parsed = row.parsed_level
    route = gaussian.parse_route(row.route)
    words = gaussian.split_route_words(row.route)
    found = _Reading()

    def inherited(name: str) -> str | None:
        """What an earlier step of the file, read the same way then, has in this field now."""
        for other, reading in reversed(earlier):
            if other.parsed_level.get(name) == parsed.get(name) and name in reading.fields:
                return reading.fields[name]
        return None

    cut = bool(_CUT_SOLVENT.match(parsed.get("solvent") or ""))
    if route.solvation_model == gaussian._FROM_CHECKPOINT:
        for name in ("solvent", "solvation_model"):
            if (value := inherited(name)) is not None:
                found.fields[name] = value
        if cut and "solvent" not in found.fields:  # that step was not imported
            found.fields["solvent"] = files.step(row).route.solvent or ""
    elif cut or sum(gaussian.keyword_of(word)[0] == "SCRF" for word in words) > 1:
        generic = route.solvent == gaussian.GENERIC
        solvent = files.step(row).route.solvent if generic else route.solvent
        found.fields["solvent"] = solvent or ""
        found.fields["solvation_model"] = route.solvation_model or ""

    if route.method and any(gaussian._BASIS_WORD.match(word.upper()) for word in words):
        found.fields["method"] = levels.method_of(gaussian.PROGRAM, route, row.multiplicity)
        if route.basis and route.basis != parsed.get("basis_written"):
            found.fields["basis"] = route.basis
    elif route.basis == "CHKBASIS" and (basis := inherited("basis")) is not None:
        found.fields["basis"] = basis

    # A compound job's frequency step need not repeat TD: it follows the state before it.
    if route.excited or (earlier and earlier[-1][1].step is not None):
        step = files.step(row)
        if step.route.excited:
            found.step = step
            found.fields["method"] = levels.method_of(
                gaussian.PROGRAM, step.route, step.multiplicity
            )
    return found


def _read_orca(row: Row, files: _Files) -> _Reading:
    words = row.route.removeprefix("!").split()
    route = orca.parse_keywords(words, row.multiplicity, files.orca_input(row))
    return _Reading({"method": route.method} if route.method else {})


# ---------- the repair ----------


@dataclass
class _Moves:
    """Which level each calculation was at, and which it moved to."""

    at: dict[str, list[Row]]  # old level id -> the calculations that were at it
    was: dict[str, str]  # calculation id -> the level it was at
    to: dict[str, str] = field(default_factory=dict)  # calculation id -> its new level

    def together(self, calculations: Iterable[Row]) -> str | None:
        """The one level all of these moved to; None when they did not move together."""
        targets = {self.to.get(c.id) for c in calculations}
        return targets.pop() if len(targets) == 1 else None

    def follow(self, calculation: Calculation, old: str, optimizations: bool) -> str | None:
        """Where a level this calculation names, not its own, went: with the calculation whose
        geometry it is at, else with those of its node at the old level (its `optimizations`),
        else with every calculation at the old level; None when they went several ways."""
        source = levels.linked_source(calculation)
        if source is not None and self.was.get(source.id) == old:
            return self.to.get(source.id)
        here = [
            c
            for c in self.at.get(old, [])
            if c.node_id == calculation.node_id
            and (not optimizations or c.type in levels.OPTIMIZATION_TYPES)
        ]
        return (self.together(here) if here else None) or self.together(self.at.get(old, []))


def _set_by_hand(session: Session, source: str) -> set[str]:
    return set(
        session.scalars(
            select(HistoryEntry.record_id).where(
                HistoryEntry.record_type == "calculation",
                HistoryEntry.field == "level",
                HistoryEntry.source != source,
            )
        )
    )


def _set_energy(calculation: Calculation, step: ParsedStep) -> bool:
    """The excited state's energy (or that it is missing) in place of the ground state's;
    whether the energy changed."""
    result = calculation.result
    if result is None:
        return False
    before = result.energy
    kept = {
        k: v for k, v in (result.printed or {}).items() if k not in ("energy", "energy_label", BSSE)
    }
    found = {k: step.printed[k] for k in ("energy", BSSE) if k in step.printed}
    label = {"energy_label": step.energy_label} if step.energy_label else {}
    result.printed = {**kept, **found, **label}
    result.energy = step.scf_energy
    warnings = [
        w
        for w in calculation.parse_warnings
        if w != "SCF energy" and not w.startswith("correlated energy")
    ]
    missing = [step.energy_missing] if step.energy_missing else []
    calculation.parse_warnings = list(dict.fromkeys([*warnings, *missing]))
    return result.energy != before


def _apply(
    session: Session, calculation: Calculation, found: _Reading, by_hand: set[str]
) -> LevelOfTheory | None:
    """Correct what the calculation says its file gave, and its level where that is still what
    was read; the level it goes to, or None when it keeps its own."""
    parsed = dict(calculation.parsed_level or {})
    changed = {k: v for k, v in found.fields.items() if v != (parsed.get(k) or "")}
    if "basis" in changed and (parsed.get("basis") or "") != (parsed.get("basis_resolved") or ""):
        del changed["basis"]  # named or given at import
    if not changed:
        return None
    level = calculation.level
    fields = levels.fields_of(level)
    if fields is not None and calculation.id not in by_hand:
        fields |= {k: v for k, v in changed.items() if fields[k] == (parsed.get(k) or "")}
    found_now = {label for k, label in W_PARSE.items() if k in changed}
    calculation.parse_warnings = [w for w in calculation.parse_warnings if w not in found_now]
    if "basis" in changed:
        parsed |= {"basis_resolved": changed["basis"]}
        if parsed.get("basis_written") != "CHKBASIS":
            parsed["basis_written"] = changed["basis"]
    calculation.parsed_level = {**parsed, **changed}
    if fields is None or fields == levels.fields_of(level):
        return None
    return _level(session, fields)


def _follow_set_aside(session: Session, moves: _Moves) -> None:
    """D262d: the composite levels a merge set a calculation aside at move with the levels they
    name, here and in the merge's own entry, which its undo compares with (D262h)."""
    renamed: dict[str, dict[str, str]] = {}
    marks = session.execute(select(Calculation.id, Calculation.set_aside)).all()
    for calculation_id, aside in marks:
        if aside:
            _rename_aside(session.get_one(Calculation, calculation_id), moves, renamed)
    if not renamed:
        return
    for entry in session.scalars(
        select(HistoryEntry).where(HistoryEntry.action == node_merge.ACTION)
    ):
        value = entry.old_value
        if not isinstance(value, dict):
            continue
        rows = []
        for row in value.get("rows", []):
            names = renamed.get(str(row["key"][0])) if row.get("table") == "calculations" else None
            if names:
                row = {**row}
                for when in ("before", "after"):
                    if isinstance(row.get(when), dict) and row[when].get("set_aside"):
                        aside = [names.get(key, key) for key in row[when]["set_aside"]]
                        row[when] = {**row[when], "set_aside": aside}
            rows.append(row)
        if rows != value.get("rows", []):
            entry.old_value = {**value, "rows": rows}


def _rename_aside(
    calculation: Calculation, moves: _Moves, renamed: dict[str, dict[str, str]]
) -> None:
    names = {}
    for key in calculation.set_aside or []:
        moved = {}
        for part in energies.key_level_ids(key):
            if part not in moves.at:
                continue
            own = moves.was.get(calculation.id) == part
            new = moves.to.get(calculation.id) if own else moves.follow(calculation, part, False)
            if new is not None:
                moved[part] = new
        if moved:
            names[key] = energies.rekeyed(key, moved) or key
    if names:
        renamed[calculation.id] = names
        calculation.set_aside = [names.get(key, key) for key in calculation.set_aside]


def _saved_level_ids(session: Session) -> set[str]:
    """The levels a saved analysis, the remembered view or a set-aside mark names."""
    keys: list[str | None] = []
    for model, _record_type in energies.LEVEL_KEY_MODELS:
        keys += session.scalars(select(model.level))
    for aside in session.scalars(select(Calculation.set_aside)):
        keys += aside or []
    info = session.get(InvestigationInfo, 1)
    if info is not None and isinstance(info.view_state, dict):
        keys.append(info.view_state.get("level"))
    return {level_id for key in keys for level_id in energies.key_level_ids(key)}


def _count(number: int, what: str) -> str:
    return f"{number} {what}{'' if number == 1 else 's'}"


def run(session: Session, folder: Path, source: str) -> dict[str, int]:
    """Correct every calculation's level, and what names it: the geometry levels, the merges'
    set-aside marks and the saved analyses. One history entry says what changed."""
    counts = dict.fromkeys(("levels", "energies", "geometry_levels", "atoms", "unread", "left"), 0)
    columns = (
        Calculation.id, Calculation.node_id, Calculation.type, Calculation.program,
        Calculation.route, Calculation.parsed_level, Calculation.level_id,
        Calculation.multiplicity, Calculation.source_file_id, Calculation.step_index,
        Calculation.parse_warnings,
    )  # fmt: skip
    rows = session.execute(
        select(*columns).order_by(Calculation.source_file_id, Calculation.step_index)
    ).all()
    files = _Files(session, folder)
    by_hand = _set_by_hand(session, source)
    was = {row.id: row.level_id for row in rows if row.level_id is not None}
    moves = _Moves({}, was)
    labels: Counter[tuple[str, str]] = Counter()
    earlier: list[tuple[Row, _Reading]] = []  # of the same file
    for row in rows:
        if earlier and earlier[-1][0].source_file_id != row.source_file_id:
            earlier = []
        if row.type == CalculationType.FREQUENCY and "frequencies" in row.parse_warnings:
            calculation = session.get_one(Calculation, row.id)
            if len(calculation.geometry or []) == 1:  # an atom has none to print
                calculation.parse_warnings = [w for w in row.parse_warnings if w != "frequencies"]
                counts["atoms"] += 1
        if not row.parsed_level or not row.route:
            continue
        try:
            if row.program == gaussian.PROGRAM:
                found = _read_gaussian(row, files, earlier)
            elif row.program == orca.PROGRAM:
                found = _read_orca(row, files)
            else:
                continue
        except _Unread:
            counts["unread"] += 1
            continue
        if row.source_file_id is not None:
            earlier.append((row, found))
        if found.step is None and all(
            value == (row.parsed_level.get(name) or "") for name, value in found.fields.items()
        ):
            continue
        calculation = session.get_one(Calculation, row.id)
        old = calculation.level
        new = _apply(session, calculation, found, by_hand)
        if found.step is not None:
            counts["energies"] += _set_energy(calculation, found.step)
        if new is not None and old is not None:
            calculation.level_id = new.id
            moves.to[row.id] = new.id
            labels[(levels.label(old) or "", levels.label(new) or "")] += 1
            counts["levels"] += 1
    olds = {was[calculation_id] for calculation_id in moves.to}
    moves.at = {old: [row for row in rows if row.level_id == old] for old in olds}
    session.flush()
    left: list[str] = []
    if olds:
        for calculation in session.scalars(
            select(Calculation).where(Calculation.geometry_level_id.in_(olds))
        ).all():
            stored = calculation.geometry_level_id or ""
            new_id = moves.follow(calculation, stored, optimizations=True)
            if new_id is not None:
                calculation.geometry_level_id = new_id
                counts["geometry_levels"] += 1
            elif levels.linked_source(calculation) is None:
                counts["left"] += 1
        _follow_set_aside(session, moves)
        session.flush()
        unused = energies.unused_levels(session, sorted(olds))
        together = {old: moves.together(moves.at[old]) for old in unused}
        # D251: a saved analysis moves only when its level's calculations all went one way.
        energies.rekey_saved(session, {old: new for old, new in together.items() if new})
        session.flush()
        saved = _saved_level_ids(session)
        for old_id in unused:
            level = session.get_one(LevelOfTheory, old_id)
            if old_id in saved:
                left.append(levels.label(level) or "")
            else:
                session.delete(level)
    _record(session, source, counts, labels, left)
    return counts


def _record(
    session: Session,
    source: str,
    counts: dict[str, int],
    labels: Counter[tuple[str, str]],
    left: list[str],
) -> None:
    """One entry for the whole repair, as a sentence; none when nothing changed."""
    said = [
        f"{old} → {new} ({_count(number, 'calculation')})"
        for (old, new), number in sorted(labels.items())
    ]
    if counts["geometry_levels"]:
        said.append(f"the geometry level of {_count(counts['geometry_levels'], 'calculation')}")
    if counts["energies"]:
        said.append(f"the excited state's energy of {_count(counts['energies'], 'calculation')}")
    if counts["atoms"]:
        said.append(f"no frequencies asked of {_count(counts['atoms'], 'single atom')}")
    if not said:
        return
    if counts["unread"]:
        said.append(f"left: {_count(counts['unread'], 'calculation')} whose file cannot be read")
    if counts["left"]:
        said.append(f"left: the geometry level of {_count(counts['left'], 'calculation')}")
    said += [f"left: saved analyses at {name}, whose calculations went several ways"
             for name in left]  # fmt: skip
    history.record(
        session, RECORD_TYPE, RECORD_ID, "update", FIELD, None, "; ".join(said), source=source
    )
