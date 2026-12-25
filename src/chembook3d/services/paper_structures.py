"""The coordinate sets printed in a paper, its supporting information or a text file (D343,
A243, D346): found by the app, so that Claude never copies coordinates. A set is a run of
coordinate lines (`services/paper_lines.py`); what is printed above it says what it is. Page
headers and footers between its lines are passed over (`services/paper_pages.py`). A set that
may be wrong or incomplete says so (`services/paper_doubts.py`). Nothing is written anywhere.

The last few files read are kept, by path, size and time of change, as listing a file's sets and
making nodes of them read the same file."""

import hashlib
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from chembook3d import xyz
from chembook3d.services import inspection, paper_doubts, pdfs
from chembook3d.services.paper_doubts import Nearest
from chembook3d.services.paper_lines import (
    PLAIN_MINUS,
    Coordinate,
    coordinate,
    ends_with_atom,
    looks_like_atom,
)
from chembook3d.services.paper_pages import EDGE_LINES, PAGE_LABEL, without_furniture
from chembook3d.services.records import RecordError

HEADING_LINES = 6
MAX_HEADING = 200  # characters of one heading line
MAX_LINE = 500  # characters of any line that are read: an atom's line is never longer
COUNT_WITHIN = 3  # heading lines above the atoms in which a declared atom count is looked for
MAX_GAP = 5  # unrecognised lines a set short of its declared count may be interrupted by
MAX_NAME = 60  # characters of a line below the last set that may be a name
FRACTIONAL = 1.5  # coordinates within this, with atoms overlapping: a cell's fractions
PER_ANSWER = 60  # sets
ANSWER_CHARS = 30_000
CACHED_FILES = 4

_COUNT = re.compile(r"[0-9]{1,6}")
_MINUS = str.maketrans(dict.fromkeys(PLAIN_MINUS, "-"))
_CHARGE_MULTIPLICITY = re.compile(r"([+-]?\d{1,2})\s+([1-9])")
# "charge = -1", "charge: 1-"; not the 0 of a partial charge 0.35.
_CHARGE = re.compile(
    r"\bcharge\s*[=:]?\s*(?:(\d{1,3})\s?([+-])(?!\s*\d)|([+-]?\d{1,3})(?![\d]|[.,]\d))",
    re.IGNORECASE,
)
_MULTIPLICITY = re.compile(r"\bmultiplicity\s*[=:]?\s*(\d{1,2})(?![\d]|[.,]\d)", re.IGNORECASE)
_FORMULA = re.compile(r"(?:[A-Z][a-z]?\d*){2,}[+-]?")
_ENERGY_TAIL = re.compile(
    r"[,;]?\s*(?:(?<![\w-])(?:E|G|H|ZPE|SCF)(?:\([^)]*\))?\s*(?:[=:]|-?\d+[.,]\d{3})"
    r"|\b(?:total |free )?energy\b)"
    r".*$",
    re.IGNORECASE,
)
_LONG_NUMBER = re.compile(r"-?\d+[.,]\d{4,}(?:\s*(?:hartrees?|a\.?u\.?|Eh)\b)?", re.IGNORECASE)
_FREQUENCY = re.compile(r"\(?\s*-?\d+(?:\.\d+)?\s*i\s*cm.*$")  # a TS's "(275.02i cm-1)"
_NO_LABEL = re.compile(r"(?:END|TER\b.*|ENDMDL|REMARK\b.*|CONECT\b.*|MODEL\b.*|[-=_*#.\s]+)")
# A line of an output's energies, "Thermal correction to Enthalpy= 0.71" or "G (M06) = -886.1".
_QUANTITY = re.compile(
    r"(?:zero[- ]point|thermal|sum of electronic|electronic|solvent|solvation|enthalpy|entropy"
    r"|(?:gibbs )?free energy|imaginary|[EGH]\s*\()[^=:]*[=:]\s*[+-]?\d.*",
    re.IGNORECASE,
)
# A table's heading: "Center Atomic Atomic Coordinates (Angstroms)", "Atom X Y Z".
_COLUMN = r"(?:atoms?|atomic|cent(?:er|re)|number|no\.?|type|tag|symbol|element|coordinates"
_COLUMN += r"|\(?(?:angstroms?|Å)\)?|[xyz](?:\s*[/(]\s*(?:Å|angstroms?)\)?)?)"
_COLUMNS = re.compile(rf"{_COLUMN}(?:\s+{_COLUMN})+", re.IGNORECASE)
_CONTINUED = re.compile(r"\bcont(?:inued|['’.]?d)\b", re.IGNORECASE)
_GENERAL = re.compile(  # what may stand above the first set without naming it
    r"coordinates|geometr|optimi[sz]ed|structures|supporting|supplementary|computational|\bxyz\b",
    re.IGNORECASE,
)


class PaperFailed(RecordError):
    """The file cannot be read as asked; the message says why."""


@dataclass
class CoordinateSet:
    number: int  # 1-based in the file
    atoms: list[xyz.Atom]
    heading: list[str]
    page: int | None  # PDF only
    last_page: int | None
    declared_atoms: int | None
    doubts: list[str]
    label: str = ""
    charge: int | None = None
    multiplicity: int | None = None

    @property
    def formula(self) -> str:
        return xyz.formula(self.atoms)


@dataclass
class PaperFile:
    name: str
    sha256: str
    pages: int | None  # None: not a PDF
    sets: list[CoordinateSet]
    notes: list[str] = field(default_factory=list)


@dataclass
class _Line:
    page: int | None
    text: str
    found: Coordinate | None


@dataclass
class _Run:
    """The coordinate lines of one set."""

    rows: list[_Line]
    end: int  # the line after it
    declared: int | None
    interrupted: bool = False  # unrecognised lines stood among them
    repeats: bool = False  # sets of the declared count follow with nothing between

    @property
    def found(self) -> list[Coordinate]:
        return [row.found for row in self.rows]

    @property
    def atoms(self) -> list[xyz.Atom]:
        return [row.found.atom for row in self.rows]

    @property
    def complete(self) -> bool:
        return self.declared == len(self.rows)


# ---------- the lines of the file ----------


def _is_formula(text: str) -> bool:
    """'C30H38Cl2N2ORu': element symbols and counts only, so 'TS1' is none."""
    if not _FORMULA.fullmatch(text) or not any(c.isdigit() for c in text):
        return False
    return all(symbol in xyz.ELEMENTS for symbol in re.findall(r"[A-Z][a-z]?", text))


def _count(text: str) -> int | None:
    return int(text) if _COUNT.fullmatch(text) else None


def _states_charge(line: str) -> bool:
    text = line.strip().translate(_MINUS)
    return bool(
        _CHARGE_MULTIPLICITY.fullmatch(text) or _CHARGE.match(text) or _MULTIPLICITY.match(text)
    )


def _never_furniture(line: str) -> bool:
    """A line that says something about a set, though it be the same on every page. (A bare
    number that follows the page number is left out all the same.)"""
    if _count(line) is not None or coordinate(line) or _is_formula(line):
        return True
    return _states_charge(line)


def _rejoined(page: list[str]) -> list[str]:
    """The page with an atom line put together again where it was broken after a minus sign."""
    lines: list[str] = []
    for text in page:
        whole = f"{lines[-1]}{text.strip()}" if lines else ""
        broken = whole and len(text.split()) == 1 and not coordinate(lines[-1])
        if broken and lines[-1].translate(_MINUS).endswith(" -") and coordinate(whole):
            lines[-1] = whole
        else:
            lines.append(text.strip())
    return lines


def _lines(pages: list[str], numbered: bool) -> list[_Line]:
    split = [[line[:MAX_LINE] for line in page.splitlines()] for page in pages]
    if numbered:
        split = without_furniture(split, _never_furniture)
    return [
        _Line(number if numbered else None, text, coordinate(text))
        for number, page in enumerate(split, start=1)
        for text in _rejoined(page)
    ]


# ---------- the runs of coordinate lines ----------


def _run_length(lines: list[_Line], start: int) -> int:
    """How many coordinate lines follow each other from `start`."""
    end = start
    while end < len(lines) and lines[end].found:
        end += 1
    return end - start


def _declared_count(heading: list[str], lines: list[_Line], start: int) -> int | None:
    """The atom count printed above the coordinate lines from `start` on: a number that agrees
    with how many follow each other, else the nearest one."""
    counts = [_count(text) for text in reversed(heading[-COUNT_WITHIN:])]
    counts = [count for count in counts if count]
    if not counts:
        return None
    following = _run_length(lines, start)
    return following if following in counts else counts[0]


def _restarted(rows: list[_Line], after: Coordinate) -> bool:
    """Whether the atom numbers begin again, as another set's do. Numbers in the labels also
    begin again per element (C1 C2 H1 H2)."""
    first, before = rows[0].found, rows[-1].found
    if before.serial is None or after.serial is None:
        return False
    if after.serial > 1 or after.serial > before.serial:
        return False
    if not after.in_label:
        return True
    if (after.serial, after.atom.element) == (first.serial, first.atom.element):
        return True
    counted_on = all(row.found.serial == n for n, row in enumerate(rows, start=1))
    return counted_on and any(row.found.atom.element != first.atom.element for row in rows)


def _new_page(rows: list[_Line], line: _Line) -> bool:
    return line.page is not None and rows[-1].page != line.page


def _overlaps(rows: list[_Line], following: list[_Line]) -> bool:
    apart = paper_doubts.closest(
        [row.found.atom for row in rows], [row.found.atom for row in following]
    )
    return apart is not None and apart < paper_doubts.OVERLAP


def _begins_on_page(rows: list[_Line], lines: list[_Line], n: int) -> bool:
    """Whether the atoms at the top of a new page are another set: they lie on those before."""
    end = n
    while end < len(lines) and lines[end].found and lines[end].page == lines[n].page:
        end += 1
    return _overlaps(rows, lines[n:end])


def _resumes_at(lines: list[_Line], start: int, missing: int) -> int | None:
    """Where an interrupted set goes on: coordinate lines after a few other lines, none a new
    atom count, and no more of them than the set still misses."""
    passed = 0
    for n in range(start, len(lines)):
        line = lines[n]
        if line.found:
            return n if _run_length(lines, n) <= missing else None
        passed += bool(line.text)
        if _count(line.text) is not None or passed > MAX_GAP:
            return None
    return None


def _uncounted(lines: list[_Line], start: int, declared: int | None = None) -> _Run:
    """The set that begins at `start` when no count says where it ends: at the first other
    line, where the atom numbers begin again, or where a page begins another set."""
    rows, n = [lines[start]], start + 1
    while n < len(lines) and lines[n].found:
        if _restarted(rows, lines[n].found):
            break
        if _new_page(rows, lines[n]) and _begins_on_page(rows, lines, n):
            break
        rows.append(lines[n])
        n += 1
    return _Run(rows, n, declared)


def _repeats(rows: list[_Line], lines: list[_Line], n: int) -> bool:
    """Whether the lines that go on after the declared count are more sets of that count: a
    multiple of it, the next lying on this one. Else the number was no atom count."""
    count = len(rows)
    if count < 2 or _run_length(lines, n) % count:
        return False
    return _overlaps(rows, lines[n : n + count])


def _run(lines: list[_Line], start: int, declared: int | None, repeating: bool) -> _Run:
    """The set that begins at `start`. `repeating`: it follows one of the same count directly."""
    if declared is None:
        return _uncounted(lines, start)
    rows, n, interrupted = [lines[start]], start + 1, False
    while n < len(lines) and len(rows) < declared:
        if lines[n].found:
            rows.append(lines[n])
            n += 1
        elif not lines[n].text:
            n += 1
        else:
            resume = _resumes_at(lines, n, declared - len(rows))
            if resume is None:
                break
            n, interrupted = resume, True
    if len(rows) == declared and n < len(lines) and lines[n].found:
        if not repeating and not _repeats(rows, lines, n):
            return _uncounted(lines, start, declared)
        return _Run(rows, n, declared, interrupted, repeats=True)
    return _Run(rows, n, declared, interrupted)


# ---------- what a set is ----------


def _label_of(line: str) -> str:
    """The line as a label, or "" when it says something else: a count, a charge, a formula,
    an energy, a table's heading, an atom."""
    text = line.strip()
    if text.isdecimal() or _states_charge(text) or _is_formula(text) or looks_like_atom(text):
        return ""
    if any(p.fullmatch(text) for p in (_NO_LABEL, _QUANTITY, _COLUMNS)) or _CONTINUED.search(text):
        return ""
    if ends_with_atom(text):
        text = " ".join(text.split()[:-4])
    text = _LONG_NUMBER.sub("", _FREQUENCY.sub("", _ENERGY_TAIL.sub("", text)))
    text = re.sub(r"^TITLE\s+|\.pdb$", "", text.strip(" ,;:="))
    return text if any(c.isalpha() for c in text) else ""


def _label(heading: list[str]) -> str:
    """The nearest line above that names the set, else the formula printed there. A bare number
    names it when it stands too far above for an atom count: a compound's."""
    formula = ""
    for above, line in enumerate(reversed(heading), start=1):
        label = _label_of(line)
        if label:
            return label
        if above > COUNT_WITHIN and _count(line) is not None:
            return line
        if coordinate(line):  # a single atom, whose name is what stands above it
            break
        formula = formula or (line if above <= HEADING_LINES and _is_formula(line) else "")
    return formula


def _title_between(heading: list[str], new_page: bool) -> str | None:
    """What names a set that follows another: None when no line does, "" when that is not
    certain: a few lines at a page break may be a header or footer."""
    label = _label(heading)
    if label and new_page and len(heading) <= EDGE_LINES:
        return ""
    return label or None


def _charge_in(line: str) -> int | None:
    found = _CHARGE.search(line)
    if found is None:
        return None
    if found.group(1):  # as printed on a formula: "1-", "2+"
        return int(found.group(2) + found.group(1))
    return int(found.group(3))


def _charge_and_multiplicity(heading: list[str]) -> tuple[int | None, int | None]:
    """As printed just above the set: a line '0 1', or 'Charge = 0 Multiplicity = 1'."""
    charge = multiplicity = None
    for line in heading[-HEADING_LINES:]:
        line = line.strip().translate(_MINUS)
        pair = _CHARGE_MULTIPLICITY.fullmatch(line)
        if pair:
            charge, multiplicity = int(pair.group(1)), int(pair.group(2))
        found = _charge_in(line)
        if found is not None:
            charge = found
        found = _MULTIPLICITY.search(line)
        if found:
            multiplicity = int(found.group(1))
    return charge, multiplicity


def _lost_above(heading: list[str]) -> str | None:
    """The nearest line above that looks like an atom of the set, with no title between them:
    energies between may be a page's text in another order."""
    for text in reversed(heading):
        if looks_like_atom(text) or ends_with_atom(text):
            return text
        if _label_of(text) or _is_formula(text):
            return None
    return None


def _lost_below(lines: list[_Line], run: _Run) -> str | None:
    """The first line after the set, when it looks like an atom of it."""
    n = run.end
    while n < len(lines) and not lines[n].text:
        n += 1
    if n == len(lines) or lines[n].found:
        return None
    return lines[n].text if looks_like_atom(lines[n].text) else None


def _doubts(
    run: _Run, heading: list[str], nearest: Nearest | None, lines: list[_Line]
) -> list[str]:
    """Every doubt about the set by itself. One that has the atoms its count says misses none."""
    doubts, found = [], run.found
    if run.declared is not None and not run.complete:
        doubts.append(f"The file says {run.declared} atoms above it; {len(run.rows)} were read.")
    if run.interrupted:
        doubts.append(
            "Lines the app does not read as atoms stand inside the set: check on the page "
            "that none of them is one."
        )
    if not run.complete:
        doubts += paper_doubts.of_lost_line(_lost_above(heading), "above")
        doubts += paper_doubts.of_lost_line(_lost_below(lines, run), "below")
        doubts += paper_doubts.of_numbering(found)
        doubts += paper_doubts.of_page_breaks(found, [row.page for row in run.rows])
    doubts += paper_doubts.of_names(found)
    return doubts + paper_doubts.of_geometry(run.atoms, heading[-HEADING_LINES:], nearest)


def _is_fractional(atoms: list[xyz.Atom], nearest: Nearest | None) -> bool:
    """Fractional coordinates of a crystal's table, printed without uncertainties."""
    largest = max(max(abs(a.x), abs(a.y), abs(a.z)) for a in atoms)
    if len(atoms) <= 4 or largest > FRACTIONAL or nearest is None:
        return False
    return nearest[1].min() < paper_doubts.OVERLAP


def _make_set(number: int, run: _Run, heading: list[str], doubts: list[str]) -> CoordinateSet:
    charge, multiplicity = _charge_and_multiplicity(heading)
    return CoordinateSet(
        number=number,
        atoms=run.atoms,
        heading=heading[-HEADING_LINES:],
        page=run.rows[0].page,
        last_page=run.rows[-1].page,
        declared_atoms=run.declared,
        doubts=doubts,
        label=_label(heading),
        charge=charge,
        multiplicity=multiplicity,
    )


def _doubt_as_one(sets: list[CoordinateSet], before: _Run, run: _Run, heading: list[str]) -> None:
    """Doubts the last two sets when they may be one structure."""
    if before.complete or run.complete:
        return
    first, second = sets[-2:]
    new_page = second.page is not None and second.page > first.last_page
    title = _title_between(heading, new_page)
    why = paper_doubts.one_structure(before.found, run.found, heading, title, new_page)
    if why:
        first.doubts.append(f"It may go on in set {second.number}: {why}.")
        second.doubts.append(f"It may be the rest of set {first.number}: {why}.")


def _scan(pages: list[str], numbered: bool) -> tuple[list[CoordinateSet], list[str]]:
    """The coordinate sets, and the lines after the last."""
    lines = _lines(pages, numbered)
    sets: list[CoordinateSet] = []
    heading: list[str] = []
    before: _Run | None = None
    n = 0
    while n < len(lines):
        if not lines[n].found:
            if lines[n].text:
                heading.append(lines[n].text[:MAX_HEADING])
            n += 1
            continue
        repeating = before is not None and before.repeats and not heading
        declared = before.declared if repeating else _declared_count(heading, lines, n)
        run = _run(lines, n, declared, repeating)
        n = run.end
        nearest = paper_doubts.nearest(run.atoms)
        lone = len(run.rows) < 2 and declared != 1
        if lone or _is_fractional(run.atoms, nearest):
            heading.extend(row.text[:MAX_HEADING] for row in run.rows)
            continue
        sets.append(_make_set(len(sets) + 1, run, heading, _doubts(run, heading, nearest, lines)))
        if before is not None:
            _doubt_as_one(sets, before, run, heading)
        before, heading = run, []
    return sets, heading


def find_sets(pages: list[str], numbered: bool) -> list[CoordinateSet]:
    """The coordinate sets in the pages' text. `numbered`: the pages are a PDF's."""
    return _scan(pages, numbered)[0]


def _titles_below(sets: list[CoordinateSet], after: list[str]) -> list[str]:
    """A note when the names seem to stand below their sets, so that every label is the one of
    the set before: a name follows the last set, and only general text stands above the first."""
    if len(sets) < 2 or not after or len(after) > EDGE_LINES or PAGE_LABEL.fullmatch(after[0]):
        return []
    first, second = sets[0].label, sets[1].label
    general = not first or (_GENERAL.search(first) is not None and first != second)
    name = _label_of(after[0])
    if not general or not second or not name or len(name) > MAX_NAME:
        return []
    return [
        f"The names may stand below their coordinates in this file (“{name}” follows the last "
        "set, and only general text stands above the first). Then every label here belongs to "
        "the set before it: compare formula and label for at least two sets."
    ]


# ---------- reading the file ----------

_cache: OrderedDict[tuple[str, int, int], PaperFile] = OrderedDict()
_cache_lock = threading.Lock()


def _refuse_packed(path: Path) -> None:
    suffix = path.suffix.lower()
    if suffix in (".docx", ".doc"):
        raise PaperFailed(f"{path.name} is a Word file, which is not read: save it as PDF.")
    if suffix == ".zip":
        raise PaperFailed(f"{path.name} is a zip archive: unpack it first and name a file in it.")


def _text_notes(pages: list[tuple[str, bool]], sets: list[CoordinateSet]) -> list[str]:
    scanned = [str(n) for n, (_, picture) in enumerate(pages, start=1) if picture]
    if len(scanned) == len(pages):
        return [
            "The PDF has no text layer (a scan), so no coordinates can be read from it. Look "
            "for the authors' coordinate file, or see the pages with read_pdf and images."
        ]
    notes = []
    if scanned:
        more = " and more" if len(scanned) > 20 else ""
        notes.append(
            f"Pages {', '.join(scanned[:20])}{more} are pictures without text: coordinates on "
            "them are not listed."
        )
    if not sets:
        notes.append(
            "No coordinate sets were found. The coordinates may be in another file of the "
            "supporting information, or laid out in a way the app does not read: look with "
            "read_pdf."
        )
    return notes


def _parse(path: Path) -> PaperFile:
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if pdfs.is_pdf(path):
        pages = pdfs.page_texts(path)
        sets, after = _scan([text for text, _ in pages], numbered=True)
        notes = _text_notes(pages, sets) + _titles_below(sets, after)
        return PaperFile(path.name, digest, len(pages), sets, notes)
    try:
        text = inspection.read_text_of(path)
    except inspection.InspectFailed as exc:
        raise PaperFailed(str(exc)) from exc
    sets, after = _scan([text], numbered=False)
    notes = _titles_below(sets, after) if sets else ["No coordinate sets were found in this file."]
    return PaperFile(path.name, digest, None, sets, notes)


def read(path: Path) -> PaperFile:
    """The file's coordinate sets; a file read before and unchanged is not read again. The file
    is read without the lock, so that a long one holds up no other."""
    if not path.is_file():
        raise PaperFailed(f"{path} is not a file")
    _refuse_packed(path)
    stat = path.stat()
    if stat.st_size > pdfs.MAX_SIZE:
        raise PaperFailed(f"{path} is larger than {pdfs.MAX_SIZE // 1_000_000} MB")
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    with _cache_lock:
        found = _cache.get(key)
    if found is None:
        found = _parse(path)
    with _cache_lock:
        _cache[key] = found
        _cache.move_to_end(key)
        while len(_cache) > CACHED_FILES:
            _cache.popitem(last=False)
    return found


# ---------- the listing ----------


def _row(found: CoordinateSet) -> dict:
    """One set as `find_paper_structures` gives it: what it is, without its coordinates."""
    row = {
        "number": found.number,
        "page": found.page,
        "last_page": found.last_page if found.last_page != found.page else None,
        "label": found.label,
        "heading": found.heading,
        "charge": found.charge,
        "multiplicity": found.multiplicity,
        "formula": found.formula,
        "atoms": len(found.atoms),
        "declared_atoms": found.declared_atoms,
        "doubts": found.doubts,
    }
    return {name: value for name, value in row.items() if value not in (None, [])}


def listing(paper: PaperFile, find: str | None = None, offset: int = 0) -> dict:
    """The sets from `offset` on, as many as one answer holds; `more` is the offset of the
    next. `find` keeps those whose heading has the words."""
    sets, notes = paper.sets, list(paper.notes)
    if find is not None:
        pattern = pdfs.whole_words(find)
        sets = [s for s in sets if any(pattern.search(line) for line in s.heading)]
        if paper.sets and not sets:
            notes.append(f"No set has '{find}' in the lines above it.")
    rows: list[dict] = []
    size = 0
    for found in sets[max(offset, 0) :]:
        row = _row(found)
        size += len(str(row))
        if rows and (len(rows) == PER_ANSWER or size > ANSWER_CHARS):
            break
        rows.append(row)
    after = max(offset, 0) + len(rows)
    return {
        "file": paper.name,
        "sha256": paper.sha256,
        "pages": paper.pages,
        "count": len(sets),
        "sets": rows,
        "more": after if after < len(sets) else None,
        "notes": notes,
    }
