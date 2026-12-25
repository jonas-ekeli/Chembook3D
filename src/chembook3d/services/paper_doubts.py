"""Why the app doubts a coordinate set read from a paper (D343, D346): what its distances, its
printed atom numbers, the lines around it and the set next to it say. A set with doubts is made
a node only with a reason. Read by `services/paper_structures.py`."""

import re
from itertools import pairwise

import numpy as np

from chembook3d import xyz
from chembook3d.services.paper_lines import Coordinate

OVERLAP = 0.5  # Å: two atoms closer than this cannot be
ALONE = 4.0  # Å: an atom farther than this from every other is suspect
BONDED = (0.85, 1.9)  # Å: how near the two parts of one broken structure come to each other
MAX_ATOMS = 5000  # above this the distances are not looked at: the work grows with the square
# Å: a hydrogen or carbon atom of a molecule has a neighbour nearer than this. In bohr the
# numbers are 1.89 times larger (C-H 2.06, C-C 2.4 to 2.9), so none has.
NEAREST_IN_ANGSTROM = {"H": 1.5, "C": 2.0}
BOHR_ATOMS = 3  # atoms of the element needed to say so
SHOWN = 80  # characters of a line shown in a doubt

_BOHR = re.compile(r"\bbohrs?\b", re.IGNORECASE)
_ATOMIC_UNITS = re.compile(r"\ba\.\s?u\.|\batomic units\b|\(au\)", re.IGNORECASE)
_COORDINATES = re.compile(r"coordinate|geometr", re.IGNORECASE)
_OTHER_UNIT = re.compile(r"Å|\u212b|angstr|energ", re.IGNORECASE)  # the a.u. are the energies'

Nearest = tuple[np.ndarray, np.ndarray]


# ---------- distances ----------


def _points(atoms: list[xyz.Atom]) -> np.ndarray:
    return np.array([(a.x, a.y, a.z) for a in atoms])


def nearest(atoms: list[xyz.Atom]) -> Nearest | None:
    """Each atom's nearest other atom and how far it is, a block of atoms at a time; None for
    one atom and for more than MAX_ATOMS."""
    if not 2 <= len(atoms) <= MAX_ATOMS:
        return None
    points = _points(atoms)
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


def closest(first: list[xyz.Atom], second: list[xyz.Atom]) -> float | None:
    """How near two groups of atoms come to each other; None when they are too large."""
    few, many = sorted((first, second), key=len)
    if len(many) > MAX_ATOMS:
        return None
    points = _points(many)
    return min(float(np.linalg.norm(points - point, axis=1).min()) for point in _points(few))


def _too_near_or_far(atoms: list[xyz.Atom], found: Nearest) -> list[str]:
    partners, distances = found
    doubts = []
    near = int(distances.argmin())
    if distances[near] < OVERLAP:
        doubts.append(
            f"Atoms {near + 1} and {partners[near] + 1} are {distances[near]:.2f} Å "
            "apart: a sign or digit may be lost in the text."
        )
    far = int(distances.argmax())
    if distances[far] > ALONE:
        doubts.append(
            f"Atom {far + 1} ({atoms[far].element}) is {distances[far]:.1f} Å "
            "from every other atom: a sign or digit may be lost in the text."
        )
    return doubts


def _in_bohr(atoms: list[xyz.Atom], found: Nearest) -> bool:
    """Whether the distances themselves show bohr: at least BOHR_ATOMS hydrogen atoms (else
    carbon atoms) have carbon, nitrogen or oxygen as their nearest atom, and not one of them is
    as near to it as in any molecule in Å. Hydrides of metals, boron or silicon do not count."""
    partners, distances = found
    for element, limit in NEAREST_IN_ANGSTROM.items():
        near = [
            distances[n]
            for n, atom in enumerate(atoms)
            if atom.element == element and atoms[partners[n]].element in ("C", "N", "O")
        ]
        if len(near) >= BOHR_ATOMS:
            return min(near) > limit
    return False


def _says_bohr(line: str) -> bool:
    if _OTHER_UNIT.search(line):
        return False
    return bool(_BOHR.search(line) or (_ATOMIC_UNITS.search(line) and _COORDINATES.search(line)))


def of_geometry(atoms: list[xyz.Atom], heading: list[str], found: Nearest | None) -> list[str]:
    if len(atoms) > MAX_ATOMS:
        return [f"The set has {len(atoms)} atoms, too many for the app to check their distances."]
    doubts = _too_near_or_far(atoms, found) if found else []
    said = next((line for line in heading if _says_bohr(line)), None)
    if said:
        doubts.append(f"The coordinates may be in bohr, not Å: “{said[:SHOWN]}” stands above them.")
    elif found and _in_bohr(atoms, found):
        doubts.append(
            "The coordinates may be in bohr, not Å: every distance is about 1.9 times a bond's."
        )
    return doubts


# ---------- atom numbers and names ----------


def _numbers(rows: list[Coordinate]) -> list[int]:
    """The atom numbers when they should run on from line to line. Numbers in the atoms' labels
    (C12) count only when they do so in general: they may also be counted per element, or be
    a crystal structure's."""
    serials = [row.serial for row in rows]
    if len(serials) < 2 or None in serials:
        return []
    if rows[0].in_label:
        steps = [after - before for before, after in pairwise(serials)]
        running = min(steps) > 0 and steps.count(1) * 2 > len(steps)
        if not running or len({row.atom.element for row in rows}) < 2:
            return []
    return serials


def of_numbering(rows: list[Coordinate]) -> list[str]:
    serials = _numbers(rows)
    if not serials:
        return []
    doubts = []
    if serials[0] > 1:
        doubts.append(f"The printed atom numbers begin at {serials[0]}: atoms may be missing.")
    for before, after in pairwise(serials):
        if after != before + 1:
            doubts.append(
                f"The printed atom numbers go from {before} to {after}: an atom may be missing."
            )
            break
    return doubts


def of_names(rows: list[Coordinate]) -> list[str]:
    guessed = next((row for row in rows if row.guessed), None)
    if guessed is None:
        return []
    return [
        "The PDB lines have no column for the element, so it is read from the atoms' names, "
        f"which may mean another (CA is calcium or an alpha carbon): check {guessed.atom.element}."
    ]


# ---------- what stands around a set ----------


def of_lost_line(line: str | None, where: str) -> list[str]:
    if line is None:
        return []
    return [
        f"The line {where} the set looks like an atom that is not in it, “{line[:SHOWN]}”: "
        "atoms may be missing."
    ]


def of_page_breaks(rows: list[Coordinate], pages: list[int | None]) -> list[str]:
    """Atoms after a page break that are far from all before it may be another structure."""
    atoms = [row.atom for row in rows]
    starts = [n for n in range(1, len(rows)) if pages[n] != pages[n - 1]]
    for n, end in pairwise([*starts, len(rows)]):
        apart = closest(atoms[:n], atoms[n:end])
        if apart is not None and apart > ALONE:
            return [
                f"The atoms from number {n + 1} on stand on the next page, {apart:.1f} Å from "
                "those before: they may be another structure."
            ]
    return []


def one_structure(
    before: list[Coordinate],
    after: list[Coordinate],
    between: list[str],
    title: str | None,
    new_page: bool,
) -> str | None:
    """Why two sets that follow each other may be one structure, or None. `title`: what the lines
    `between` them name the second; None when they do not, "" when that is not certain."""
    first, second = before[-1].serial, after[0].serial
    if first is not None and second is not None and not after[0].in_label:
        if second <= 1:
            return None
        if second > first:
            return f"the printed atom numbers go on from {first} to {second}"
    if title:
        return None
    apart = closest([row.atom for row in before], [row.atom for row in after])
    clash = apart is not None and apart < OVERLAP
    if title is None and new_page and not (between and clash):
        return "a page break and no title stand between them"
    if apart is not None and BONDED[0] <= apart <= BONDED[1]:
        return f"no certain title stands between them and they are {apart:.1f} Å apart, as bonded"
    return None
