"""The lines of a paper's text as coordinate lines or not (D343, A243). Read by
`services/paper_structures.py`."""

import re
from dataclasses import dataclass

from chembook3d import xyz

# Characters a PDF may hold where a minus sign was typeset.
_MINUS = str.maketrans(dict.fromkeys("\u2212\u2013\u2012\u2010\u2011\ufe63\uff0d", "-"))
_NUMBER = re.compile(r"[+-]?(?:\d+\.(\d*)|\.(\d+))(?:[EeDd][+-]?\d+)?")
_INTEGER = re.compile(r"\d+")
_SYMBOL = re.compile(r"([A-Z][A-Za-z]?)(\d{0,5})")
_FREEZE_FLAGS = ("0", "-1")  # Gaussian's "El 0 x y z"
MIN_DECIMALS = 3  # a coordinate is printed to at least this; table values usually are not
NUMBERED_DECIMALS = 4  # stricter where only an atomic number says the line is an atom
MAX_EXTRA_COLUMNS = 2  # after x y z: a repeated element, a charge


@dataclass(frozen=True)
class Coordinate:
    atom: xyz.Atom
    serial: int | None  # the atom's number where the line prints one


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
    """'Ru' or 'Ru12' as the element and its number."""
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


def _coordinate(element: str, serial: int | None, values: tuple[float, float, float]):
    return Coordinate(xyz.Atom(element, *values), serial)


def _plain(tokens: list[str]) -> Coordinate | None:
    for lead in (1, 2, 3):
        head, rest = tokens[:lead], tokens[lead + 3 :]
        named = _named(head)
        if named:
            values = _values(tokens[lead : lead + 3], MIN_DECIMALS)
            if values and _extra_columns(rest):
                return _coordinate(*named, values)
        numbered = _numbered(head)
        if numbered and not rest:
            values = _values(tokens[lead : lead + 3], NUMBERED_DECIMALS)
            if values:
                return _coordinate(*numbered, values)
    return None


def _pdb_element(name: str, after: list[str]) -> str | None:
    """The element column after the numbers, else the atom's name without its digits."""
    if after:
        element = xyz.element_of(after[-1].rstrip("+-0123456789"))
        if element and not after[-1][0].isdigit():
            return element
    letters = re.sub(r"[^A-Za-z]", "", name)
    return xyz.element_of(letters) if letters else None


def _pdb(line: str) -> Coordinate | None:
    """An ATOM or HETATM line; its columns may run into each other before a minus sign."""
    tokens = re.sub(r"(?<=\.\d{3})(?=-)", " ", line).split()
    for start in range(3, len(tokens) - 2):
        values = _values(tokens[start : start + 3], MIN_DECIMALS)
        if values:
            element = _pdb_element(tokens[2], tokens[start + 3 :])
            serial = int(tokens[1]) if _INTEGER.fullmatch(tokens[1]) else None
            return _coordinate(element, serial, values) if element else None
    return None


def coordinate(line: str) -> Coordinate | None:
    """The atom a line gives, or None when it is no coordinate line."""
    text = line.translate(_MINUS).strip()
    if text.startswith(("ATOM ", "HETATM")):
        return _pdb(text)
    if text.count(",") >= 3:  # El,x,y,z and El,0,x,y,z
        return _plain([t.strip() for t in text.split(",")])
    return _plain(text.split())
