"""The lines of a paper's text as coordinate lines or not (D343, A243). Read by
`services/paper_structures.py`."""

import re
from dataclasses import dataclass

from chembook3d import xyz

# Characters a PDF may hold where a minus sign was typeset. The second group are long dashes and
# what PDFium gives for a hyphen it has no character for: between two digits they are no sign.
PLAIN_MINUS = "\u2212\u2013\u2012\u2010\u2011\ufe63\uff0d"
RARE_MINUS = "\u2014\u2015\xad\x02\ufffe"
_MINUS = str.maketrans(dict.fromkeys(PLAIN_MINUS + RARE_MINUS, "-"))
# A minus sign apart from its number, and two columns joined by a minus sign: read in one way only.
_DETACHED_MINUS = re.compile(r"(?<!\S)-\s+(?=\d*\.\d)")
_JOINED_COLUMNS = re.compile(r"(\.\d+)(?=-\d*\.\d)")
_NUMBER = re.compile(r"[+-]?(?:\d+\.(\d*)|\.(\d+))(?:[EeDd][+-]?\d+)?")
_INTEGER = re.compile(r"[0-9]{1,9}")
# An atom line with decimal commas: no other comma or point, and x y z at its end.
_COMMA_DECIMALS = re.compile(r"[^,.]*?(?:\s[+-]?\d+,\d{3,}){3}")
_SYMBOL = re.compile(r"([A-Z][A-Za-z]?)([0-9]{0,5})")
_HYDROGEN = re.compile(r"H[0-9]{1,5}[A-Da-d]")  # "H12A", as crystallographers number them
# What a line that starts like an atom starts with, readable or not: "H", "C12", "HO5'", "7 H".
_ATOM_NAME = re.compile(
    r"(?:[0-9]{1,5}\s+)?([A-Z][A-Za-z]?)([0-9]{0,5}(?:[A-DP-Za-z][A-Za-z]?)?'{0,2})"
)
_ANY_NUMBER = re.compile(r"[+-]?(?:\d+(?:[.,]\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?")
_LONG_DECIMALS = re.compile(r"[.,]\d{3}")
_PDB_ATOM = ("ATOM ", "HETATM")
_FREEZE_FLAGS = ("0", "-1")  # Gaussian's "El 0 x y z"
MIN_DECIMALS = 3  # a coordinate is printed to at least this; table values usually are not
NUMBERED_DECIMALS = 4  # stricter where only an atomic number says the line is an atom
MAX_EXTRA_COLUMNS = 2  # after x y z: a repeated element, a charge


@dataclass(frozen=True)
class Coordinate:
    atom: xyz.Atom
    serial: int | None  # the atom's number where the line prints one
    in_label: bool = False  # the number is part of the atom's label ("C12"), not a column
    guessed: bool = False  # the element is read from an atom name that could mean another


def _decimals(token: str) -> int | None:
    """How many decimals the number has; None when the token is no decimal number."""
    match = _NUMBER.fullmatch(token)
    if match is None:
        return None
    return len(match.group(1) or match.group(2) or "")


def _values(tokens: list[str], needed: int) -> tuple[float, float, float] | None:
    """x, y and z from three tokens, when they look like coordinates."""
    decimals = [_decimals(t) for t in tokens]
    if len(tokens) != 3 or None in decimals:
        return None
    x, y, z = (float(t.replace("D", "E").replace("d", "e")) for t in tokens)
    if max(decimals) < needed and (x, y, z) != (0.0, 0.0, 0.0):
        return None
    if max(abs(x), abs(y), abs(z)) > xyz.MAX_COORDINATE:
        return None
    return x, y, z


def _symbol(token: str) -> tuple[str, int | None] | None:
    """'Ru' or 'Ru12' as the element and its number; 'H12A' has none of its own."""
    if _HYDROGEN.fullmatch(token):
        return "H", None
    match = _SYMBOL.fullmatch(token)
    element = xyz.element_of(match.group(1)) if match else None
    if element is None:
        return None
    return element, int(match.group(2)) if match.group(2) else None


def _atomic_number(token: str) -> str | None:
    return xyz.element_of(token) if _INTEGER.fullmatch(token) else None


def _named(head: list[str]) -> tuple[str, int | None] | None:
    """The atom named before x y z by its symbol: 'El', 'El 0' or '12 El'."""
    if len(head) == 1:
        return _symbol(head[0])
    if len(head) != 2:
        return None
    if head[1] in _FREEZE_FLAGS:
        return _symbol(head[0])
    named = _symbol(head[1])
    if named is None or not _INTEGER.fullmatch(head[0]):
        return None
    return named[0], int(head[0])


def _numbered(head: list[str]) -> tuple[str, int | None] | None:
    """The atom named by its atomic number: 'Z', or Gaussian's orientation row 'n Z type'."""
    if len(head) == 1:
        element, serial = _atomic_number(head[0]), None
    elif len(head) == 3 and all(_INTEGER.fullmatch(t) for t in head):
        element, serial = _atomic_number(head[1]), int(head[0])
    else:
        return None
    return None if element is None else (element, serial)


def _extra_columns(tokens: list[str]) -> bool:
    """Whether what follows x y z may be there: a repeated element, a charge, not more numbers
    of a table."""
    if len(tokens) > MAX_EXTRA_COLUMNS:
        return False
    return all(_symbol(t) or _INTEGER.fullmatch(t.lstrip("+-")) or _decimals(t) for t in tokens)


def _plain(tokens: list[str]) -> Coordinate | None:
    for lead in (1, 2, 3):
        head, rest = tokens[:lead], tokens[lead + 3 :]
        named = _named(head)
        if named:
            values = _values(tokens[lead : lead + 3], MIN_DECIMALS)
            if values and _extra_columns(rest):
                return Coordinate(xyz.Atom(named[0], *values), named[1], in_label=lead == 1)
        numbered = _numbered(head)
        if numbered and not rest:
            values = _values(tokens[lead : lead + 3], NUMBERED_DECIMALS)
            if values:
                return Coordinate(xyz.Atom(numbered[0], *values), numbered[1])
    return None


def _pdb_element(name: str, after: list[str]) -> tuple[str | None, bool]:
    """The element column after the numbers, else the atom's name without its digits, and
    whether that is a guess: "CA" is an alpha carbon as often as calcium."""
    if after and not after[-1][0].isdigit():
        element = xyz.element_of(after[-1].rstrip("+-0123456789"))
        if element:
            return element, False
    letters = re.sub(r"[^A-Za-z]", "", name)
    element = xyz.element_of(letters) if letters else None
    return element, len(letters) > 1 and xyz.element_of(letters[0]) is not None


def _pdb(line: str) -> Coordinate | None:
    """An ATOM or HETATM line; its columns may run into each other before a minus sign."""
    tokens = re.sub(r"(?<=\.\d{3})(?=-)", " ", line).split()
    for start in range(3, len(tokens) - 2):
        values = _values(tokens[start : start + 3], MIN_DECIMALS)
        if values:
            element, guessed = _pdb_element(tokens[2], tokens[start + 3 :])
            serial = int(tokens[1]) if _INTEGER.fullmatch(tokens[1]) else None
            if element is None:
                return None
            return Coordinate(xyz.Atom(element, *values), serial, guessed=guessed)
    return None


def _clean(line: str) -> str:
    """The line with decimal points, and every minus sign as "-", joined to its number and
    apart from the number before it."""
    text = line.translate(_MINUS).strip()
    if _COMMA_DECIMALS.fullmatch(text):
        text = text.replace(",", ".")
    text = _DETACHED_MINUS.sub("-", text)
    return _JOINED_COLUMNS.sub(r"\1 ", text)


def coordinate(line: str) -> Coordinate | None:
    """The atom a line gives, or None when it is no coordinate line."""
    text = _clean(line)
    if text.startswith(_PDB_ATOM):
        return _pdb(text)
    if text.count(",") >= 3:  # El,x,y,z and El,0,x,y,z
        return _plain([t.strip() for t in text.split(",")])
    return _plain(text.split())


def looks_like_atom(line: str) -> bool:
    """Whether a line that may not be readable starts like an atom and holds two numbers or
    more, with at most one word among them: what a damaged coordinate line looks like."""
    text = _clean(line)
    if text.startswith(_PDB_ATOM):
        return True
    name = re.match(_ATOM_NAME.pattern + r"(?=[\s,])", text)
    if name is None:
        return _numbers_like_atom(text)
    rest = text[name.end() :]
    numbers = _ANY_NUMBER.findall(rest)
    words = re.findall(r"[A-Za-z]+", _ANY_NUMBER.sub(" ", rest))
    if xyz.element_of(name.group(1)) is None or len(numbers) < 2 or len(words) > 1:
        return False
    return not words or _LONG_DECIMALS.search(rest) is not None


def _numbers_like_atom(text: str) -> bool:
    """The same for an atom named by its number: a whole number, then two or three coordinates."""
    first, *rest = text.split() or [""]
    if not _INTEGER.fullmatch(first) or re.search(r"[A-Za-z]", text):
        return False
    return 2 <= sum(_LONG_DECIMALS.search(t) is not None for t in rest) <= 3


def ends_with_atom(line: str) -> bool:
    """Whether an atom line has run into the text before it: 'intermediate 3 Ru 0.1 0.2 0.3'."""
    tokens = _clean(line).split()
    return len(tokens) > 4 and _symbol(tokens[-4]) is not None and bool(_plain(tokens[-4:]))
