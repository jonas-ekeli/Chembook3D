"""The coordinate sets printed in a paper, its supporting information or a text file (D343,
A243): found by the app, so that Claude never copies coordinates. A set is a run of coordinate
lines (`services/paper_lines.py`); what is printed above it says what it is. Page headers and
footers between its lines are passed over. Nothing is written anywhere.

The last few files read are kept, by path, size and time of change, as listing a file's sets and
making nodes of them read the same file."""

import hashlib
import re
import threading
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from chembook3d import xyz
from chembook3d.services import inspection, pdfs
from chembook3d.services.paper_lines import Coordinate, coordinate
from chembook3d.services.records import RecordError

HEADING_LINES = 6
MAX_HEADING = 200  # characters of one heading line
COUNT_WITHIN = 3  # heading lines above the atoms in which a declared atom count is looked for
MAX_GAP = 5  # unrecognised lines a set short of its declared count may be interrupted by
EDGE_LINES = 3  # lines at the top and foot of a page that may be its header or footer
SAME_OFFSET_PAGES = 3  # pages whose bare numbers must agree to be read as page numbers
OVERLAP = 0.5  # Å: two atoms closer than this cannot be
ALONE = 4.0  # Å: an atom farther than this from every other is suspect
FRACTIONAL = 1.5  # coordinates within this, with atoms overlapping: a cell's fractions
PER_ANSWER = 60  # sets
ANSWER_CHARS = 30_000
CACHED_FILES = 4

_PAGE_LABEL = re.compile(r"(?:S|SI|Page)\s*-?\s*\d+(?:\s+of\s+\d+)?", re.IGNORECASE)
_CHARGE_MULTIPLICITY = re.compile(r"(-?\d{1,2})\s+([1-9])")
_CHARGE = re.compile(r"\bcharge\s*[=:]?\s*([+-]?\d+)", re.IGNORECASE)
_MULTIPLICITY = re.compile(r"\bmultiplicity\s*[=:]?\s*(\d+)", re.IGNORECASE)
_FORMULA = re.compile(r"(?:[A-Z][a-z]?\d*){2,}[+-]?")
_ENERGY_TAIL = re.compile(
    r"[,;]?\s*(?:(?<![\w-])(?:E|G|H|ZPE|SCF)(?:\([^)]*\))?\s*(?:[=:]|-?\d+[.,]\d{3})"
    r"|\b(?:total |free )?energy\b)"
    r".*$",
    re.IGNORECASE,
)
_LONG_NUMBER = re.compile(r"-?\d+[.,]\d{4,}(?:\s*(?:hartrees?|a\.?u\.?|Eh)\b)?", re.IGNORECASE)
_FREQUENCY = re.compile(r"\(?\s*-?\d+(?:\.\d+)?\s*i\s*cm.*$")  # a TS's "(275.02i cm-1)"
_NO_LABEL = re.compile(r"(?:END|ENDMDL|REMARK\b.*|CONECT\b.*|MODEL\b.*|[-=_*#\s]+)")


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


# ---------- the lines of the file, without page headers and footers ----------


def _edges(page: list[str]) -> list[int]:
    """Where the top and foot lines of a page are, blank lines left out."""
    filled = [n for n, line in enumerate(page) if line.strip()]
    return sorted(set(filled[:EDGE_LINES] + filled[-EDGE_LINES:]))


def _number_offset(pages: list[list[str]]) -> int | None:
    """What the bare numbers at the pages' tops or feet differ from their page by, when enough
    pages agree: then they are page numbers."""
    offsets: Counter[int] = Counter()
    for number, page in enumerate(pages, start=1):
        filled = [line.strip() for line in page if line.strip()]
        offsets.update({int(t) - number for t in filled[:1] + filled[-1:] if t.isdigit()})
    common = offsets.most_common(1)
    return common[0][0] if common and common[0][1] >= SAME_OFFSET_PAGES else None


def _shape(text: str) -> str:
    return re.sub(r"\d+", "#", text.strip())


def _is_formula(text: str) -> bool:
    """'C30H38Cl2N2ORu': element symbols and counts only, so 'TS1' is none."""
    if not _FORMULA.fullmatch(text) or not any(c.isdigit() for c in text):
        return False
    return all(symbol in xyz.ELEMENTS for symbol in re.findall(r"[A-Z][a-z]?", text))


def _could_be_title(text: str) -> bool:
    text = text.strip()
    return not (
        text.isdigit()
        or coordinate(text)
        or _is_formula(text)
        or _CHARGE_MULTIPLICITY.fullmatch(text)
    )


def _running_titles(pages: list[list[str]]) -> set[str]:
    """The lines, numbers apart, that stand at the top or foot of half of the pages."""
    seen: Counter[str] = Counter()
    for page in pages:
        seen.update({_shape(page[n]) for n in _edges(page) if _could_be_title(page[n])})
    needed = max(SAME_OFFSET_PAGES, len(pages) // 2)
    return {shape for shape, count in seen.items() if count >= needed}


def _without_furniture(pages: list[list[str]]) -> list[list[str]]:
    """The pages without their page numbers, running titles and outer blank lines."""
    offset, titles = _number_offset(pages), _running_titles(pages)
    cleaned = []
    for number, page in enumerate(pages, start=1):
        edges = _edges(page)
        outer = {edges[0], edges[-1]} if edges else set()
        furniture = {
            n
            for n in edges
            if _PAGE_LABEL.fullmatch(page[n].strip())
            or _shape(page[n]) in titles
            or (n in outer and offset is not None and page[n].strip() == str(number + offset))
        }
        kept = [line for n, line in enumerate(page) if n not in furniture]
        cleaned.append("\n".join(kept).strip("\n").split("\n"))
    return cleaned


def _lines(pages: list[list[str]], numbered: bool) -> list[_Line]:
    return [
        _Line(number if numbered else None, text.strip(), coordinate(text))
        for number, page in enumerate(pages, start=1)
        for text in page
    ]


# ---------- the runs of coordinate lines ----------


def _declared_count(heading: list[str]) -> int | None:
    for text in reversed(heading[-COUNT_WITHIN:]):
        if text.isdigit() and 0 < int(text) <= 100_000:
            return int(text)
    return None


def _run_length(lines: list[_Line], start: int) -> int:
    """How many coordinate lines follow each other from `start`."""
    end = start
    while end < len(lines) and lines[end].found:
        end += 1
    return end - start


def _restarted(before: Coordinate, after: Coordinate) -> bool:
    if before.serial is None or after.serial is None:
        return False
    return after.serial == 1 and before.serial >= 1


def _resumes_at(lines: list[_Line], start: int, missing: int) -> int | None:
    """Where an interrupted set goes on: coordinate lines after a few other lines, none a new
    atom count, and no more of them than the set still misses."""
    passed = 0
    for n in range(start, len(lines)):
        line = lines[n]
        if line.found:
            return n if _run_length(lines, n) <= missing else None
        passed += bool(line.text)
        if line.text.isdigit() or passed > MAX_GAP:
            return None
    return None


def _run(lines: list[_Line], start: int, declared: int | None) -> tuple[list[_Line], int, bool]:
    """The coordinate lines of the set that begins at `start`, where the reading goes on, and
    whether unrecognised lines stood among them."""
    atoms, n, interrupted = [lines[start]], start + 1, False
    while n < len(lines):
        line = lines[n]
        # A second set may follow with nothing in between: at least as long as the first.
        full = declared is not None and len(atoms) == declared
        if full and (not line.found or _run_length(lines, n) >= declared):
            break
        if line.found:
            if declared is None and _restarted(atoms[-1].found, line.found):
                break
            atoms.append(line)
            n += 1
        elif declared is None or len(atoms) >= declared:
            break
        elif not line.text:
            n += 1
        else:
            resume = _resumes_at(lines, n, declared - len(atoms))
            if resume is None:
                break
            n, interrupted = resume, True
    return atoms, n, interrupted


# ---------- what a set is ----------


def _label_of(line: str) -> str:
    """The line as a label, or "" when it says something else: a count, a charge, a formula,
    an energy."""
    text = line.strip()
    if text.isdigit() or _CHARGE_MULTIPLICITY.fullmatch(text) or _NO_LABEL.fullmatch(text):
        return ""
    if _CHARGE.match(text) or _MULTIPLICITY.match(text):
        return ""
    if _is_formula(text):
        return ""
    text = _LONG_NUMBER.sub("", _FREQUENCY.sub("", _ENERGY_TAIL.sub("", text)))
    text = re.sub(r"^TITLE\s+|\.pdb$", "", text.strip(" ,;:="))
    return text if any(c.isalpha() for c in text) else ""


def _charge_and_multiplicity(heading: list[str]) -> tuple[int | None, int | None]:
    """As printed above the set: a line '0 1', or 'Charge = 0 Multiplicity = 1'."""
    charge = multiplicity = None
    for line in heading:
        pair = _CHARGE_MULTIPLICITY.fullmatch(line.strip())
        if pair:
            charge, multiplicity = int(pair.group(1)), int(pair.group(2))
        found = _CHARGE.search(line)
        if found:
            charge = int(found.group(1))
        found = _MULTIPLICITY.search(line)
        if found:
            multiplicity = int(found.group(1))
    return charge, multiplicity


def _nearest(atoms: list[xyz.Atom]) -> tuple[np.ndarray, np.ndarray]:
    """Each atom's nearest other atom and how far it is, a block of atoms at a time."""
    points = np.array([(a.x, a.y, a.z) for a in atoms])
    partners = np.zeros(len(atoms), dtype=int)
    distances = np.zeros(len(atoms))
    for start in range(0, len(atoms), 500):
        block = points[start : start + 500]
        apart = np.linalg.norm(block[:, None, :] - points[None, :, :], axis=2)
        rows = np.arange(len(block))
        apart[rows, rows + start] = np.inf
        partners[start : start + 500] = apart.argmin(axis=1)
        distances[start : start + 500] = apart.min(axis=1)
    return partners, distances


def _geometry_doubts(atoms: list[xyz.Atom]) -> list[str]:
    if len(atoms) < 2:
        return []
    partners, distances = _nearest(atoms)
    doubts = []
    closest = int(distances.argmin())
    if distances[closest] < OVERLAP:
        doubts.append(
            f"Atoms {closest + 1} and {partners[closest] + 1} are {distances[closest]:.2f} Å "
            "apart: a sign or digit may be lost in the text."
        )
    farthest = int(distances.argmax())
    if distances[farthest] > ALONE:
        doubts.append(
            f"Atom {farthest + 1} ({atoms[farthest].element}) is {distances[farthest]:.1f} Å "
            "from every other atom: a sign or digit may be lost in the text."
        )
    return doubts


def _doubts(atoms: list[xyz.Atom], declared: int | None, interrupted: bool) -> list[str]:
    doubts = []
    if declared is not None and declared != len(atoms):
        doubts.append(f"The file says {declared} atoms above it; {len(atoms)} were read.")
    if interrupted:
        doubts.append(
            "Lines the app does not read as atoms stand inside the set: check on the page "
            "that none of them is one."
        )
    return doubts + _geometry_doubts(atoms)


def _is_fractional(atoms: list[xyz.Atom]) -> bool:
    """Fractional coordinates of a crystal's table, printed without uncertainties."""
    largest = max(max(abs(a.x), abs(a.y), abs(a.z)) for a in atoms)
    return len(atoms) > 4 and largest <= FRACTIONAL and _nearest(atoms)[1].min() < OVERLAP


def _make_set(
    number: int, rows: list[_Line], heading: list[str], declared: int | None, interrupted: bool
) -> CoordinateSet:
    atoms = [row.found.atom for row in rows]
    charge, multiplicity = _charge_and_multiplicity(heading)
    found = CoordinateSet(
        number=number,
        atoms=atoms,
        heading=[line[:MAX_HEADING] for line in heading[-HEADING_LINES:]],
        page=rows[0].page,
        last_page=rows[-1].page,
        declared_atoms=declared,
        doubts=_doubts(atoms, declared, interrupted),
        charge=charge,
        multiplicity=multiplicity,
    )
    labels = (_label_of(line) for line in reversed(heading))
    found.label = next((label for label in labels if label), "")[:MAX_HEADING]
    return found


def find_sets(pages: list[str], numbered: bool) -> list[CoordinateSet]:
    """The coordinate sets in the pages' text. `numbered`: the pages are a PDF's."""
    split = [page.splitlines() for page in pages]
    lines = _lines(_without_furniture(split) if numbered else split, numbered)
    sets: list[CoordinateSet] = []
    heading: list[str] = []
    n = 0
    while n < len(lines):
        if not lines[n].found:
            if lines[n].text:
                heading.append(lines[n].text)
            n += 1
            continue
        declared = _declared_count(heading)
        rows, n, interrupted = _run(lines, n, declared)
        lone = len(rows) < 2 and declared != 1
        if lone or _is_fractional([row.found.atom for row in rows]):
            heading.extend(row.text for row in rows)
            continue
        sets.append(_make_set(len(sets) + 1, rows, heading, declared, interrupted))
        heading = []
    return sets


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
        sets = find_sets([text for text, _ in pages], numbered=True)
        return PaperFile(path.name, digest, len(pages), sets, _text_notes(pages, sets))
    try:
        text = inspection.read_text_of(path)
    except inspection.InspectFailed as exc:
        raise PaperFailed(str(exc)) from exc
    sets = find_sets([text], numbered=False)
    notes = [] if sets else ["No coordinate sets were found in this file."]
    return PaperFile(path.name, digest, None, sets, notes)


def read(path: Path) -> PaperFile:
    """The file's coordinate sets; a file read before and unchanged is not read again."""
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
            found = _cache[key] = _parse(path)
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
