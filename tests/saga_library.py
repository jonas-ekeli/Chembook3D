"""The "true" structures the simulated Saga (`tests/saga_cluster.py`) relaxes a guess to: a
small, invented model of olefin metathesis at a ruthenium carbene.

    [Ru]=CHF + Z-CHF=CHF -> pi complex -> TS1 -> metallacycle -> TS2 -> pi complex' ->
    [Ru]=CHF + E-CHF=CHF

One turnover isomerizes the olefin and gives the carbene back, so the cycle closes on its first
node with a net change that is not zero. [Ru] is RuCl2(PH3). Every structure of the pathway has
the same 16 atoms in the same order: Ru, Cl, Cl, P, H, H, H, then three CHF units (C, F, H)
called a, b and c. The free carbene is the first ten atoms, an olefin the last six.

All coordinates, energies and frequencies here are made up. They are only plausible enough for
the app's bond detection, mode checks and thermochemistry; nothing is a computed result.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from chembook3d.remote.saga_prepare import coordinate_value

NUMBERS = {"H": 1, "C": 6, "F": 9, "P": 15, "Cl": 17, "Ru": 44}
# The most abundant isotopes, which Gaussian uses (amu)
MASSES = {
    "H": 1.00783,
    "C": 12.0,
    "F": 18.99840,
    "P": 30.97376,
    "Cl": 34.96885,
    "Ru": 101.90435,
}
KCAL = 627.509474  # kcal/mol per hartree
CA, CB, CC, RU = 8, 11, 14, 1  # atom numbers of the reacting atoms, from 1

Rows = list[tuple[str, int, float, float, float]]  # as tests/gaussian_text.py takes atoms


@dataclass(frozen=True)
class Structure:
    """One structure of the library. `energies` are in hartree by level: HF (the first step of
    each job), DZ (the optimization) and QZ (the single point)."""

    key: str
    elements: tuple[str, ...]
    positions: np.ndarray
    energies: dict[str, float]
    frequencies: tuple[float, ...]  # imaginary ones first
    mode: np.ndarray | None = None  # a TS's imaginary mode
    reacting: tuple[tuple[int, int, str], ...] = ()  # a TS's bonds: (atom, atom, change)
    falls_to: str | None = None  # where an unwatched optimization slips to

    @property
    def is_ts(self) -> bool:
        return self.mode is not None


# ---------- building the structures ----------

# Each carbon's place in the plane that holds Ru, P and all carbons (y, z in Å); the chlorides
# lie on the x axis and each CHF unit has one substituent on either side of the plane.
PLANE = {
    "carbene": {"a": (1.83, 0.0)},
    "pi": {"a": (1.83, -0.10), "b": (0.45, 2.25), "c": (-0.92, 2.15)},
    "ts1": {"a": (1.72, 0.80), "b": (0.30, 2.25), "c": (-1.07, 1.85)},
    "metallacycle": {"a": (1.29, 1.487), "b": (0.0, 2.40), "c": (-1.29, 1.487)},
    "ts2": {"a": (1.10, 1.84), "b": (-0.28, 2.27), "c": (-1.71, 0.83)},
    "pi2": {"a": (0.93, 2.17), "b": (-0.44, 2.28), "c": (-1.82, -0.12)},
}
# Which side of the plane each unit's fluorine is on: b and c the same (Z), a and b not (E)
SIDE = {"a": -1.0, "b": 1.0, "c": 1.0}
RUTHENIUM = "Ru Cl Cl P H H H".split()
BONDED = {  # the neighbours each carbon's substituents point away from; "ru" is the origin
    "carbene": {"a": ["ru"]},
    "pi": {"a": ["ru"], "b": ["c"], "c": ["b"]},
    "ts1": {"a": ["ru", "b"], "b": ["a", "c"], "c": ["b", "ru"]},
    "metallacycle": {"a": ["ru", "b"], "b": ["a", "c"], "c": ["b", "ru"]},
    "ts2": {"a": ["ru", "b"], "b": ["a", "c"], "c": ["b", "ru"]},
    "pi2": {"a": ["b"], "b": ["a"], "c": ["ru"]},
}


def _unit(vector: np.ndarray) -> np.ndarray:
    return vector / np.linalg.norm(vector)


def _ruthenium_part() -> list[np.ndarray]:
    """Ru, two chlorides and a PH3 turned a little, so that nothing is quite symmetric."""
    atoms = [np.zeros(3), np.array([2.36, 0.08, -0.05]), np.array([-2.35, 0.05, -0.02])]
    phosphorus = np.array([0.03, -0.12, -2.31])
    atoms.append(phosphorus)
    for turn in (20.0, 140.0, 260.0):
        angle = math.radians(turn)
        step = np.array([1.24 * math.cos(angle), 1.24 * math.sin(angle), -0.68])
        atoms.append(phosphorus + step)
    return atoms


def _chf(place: np.ndarray, neighbours: list[np.ndarray], side: float) -> list[np.ndarray]:
    """A carbon with its fluorine and hydrogen, both pointing away from its neighbours."""
    outward = _unit(sum((_unit(place - n) for n in neighbours), np.zeros(3)))
    half = math.radians(57.0)
    found = [place]
    for length, sign in ((1.35, side), (1.09, -side)):
        along = np.array([sign * math.sin(half), 0.0, 0.0]) + math.cos(half) * outward
        found.append(place + length * along)
    return found


def _complex(key: str) -> tuple[tuple[str, ...], np.ndarray]:
    plane = {name: np.array([0.0, *yz]) for name, yz in PLANE[key].items()}
    plane["ru"] = np.zeros(3)
    elements, atoms = list(RUTHENIUM), _ruthenium_part()
    for name, neighbours in BONDED[key].items():
        elements += ["C", "F", "H"]
        atoms += _chf(plane[name], [plane[n] for n in neighbours], SIDE[name])
    return tuple(elements), np.array(atoms)


def _olefin(first_side: float) -> tuple[tuple[str, ...], np.ndarray]:
    ends = [np.array([0.0, 0.665, 0.0]), np.array([0.0, -0.665, 0.0])]
    atoms = _chf(ends[0], [ends[1]], first_side) + _chf(ends[1], [ends[0]], 1.0)
    return ("C", "F", "H") * 2, np.array(atoms)


def vibrations(atoms: int, lowest: float, imaginary: float | None = None) -> tuple[float, ...]:
    """3N-6 made-up frequencies, spread from `lowest` to 3150 cm-1, an imaginary one first."""
    count = 3 * atoms - 6 - (imaginary is not None)
    real = [round(lowest * (3150.0 / lowest) ** (n / (count - 1)) ** 0.8, 4) for n in range(count)]
    return tuple(([imaginary] if imaginary is not None else []) + real)


# Energies in hartree at the optimization (DZ) and single-point (QZ) level. Those of the
# pathway are the separated reactants' plus the kcal/mol given here.
CARBENE = {"HF": -1373.412000, "DZ": -1376.118400, "QZ": -1376.940200}
OLEFIN_Z = {"HF": -275.655000, "DZ": -277.021300, "QZ": -277.318800}
RELATIVE = {  # kcal/mol: DZ, QZ
    "pi": (-16.4, -14.2),
    "ts1": (-9.1, -6.8),
    "metallacycle": (-19.6, -16.9),
    "ts2": (-8.0, -5.5),
    "pi2": (-17.3, -15.0),
}
OLEFIN_E_SHIFT = (0.9, 0.7)  # kcal/mol above Z, as measured for difluoroethene, roughly
LOWEST = {"carbene": 41.0, "pi": 28.0, "ts1": 33.0, "metallacycle": 46.0, "ts2": 35.0, "pi2": 27.0}


def _energies(key: str) -> dict[str, float]:
    dz, qz = RELATIVE[key]
    return {
        "HF": CARBENE["HF"] + OLEFIN_Z["HF"] + 0.02,
        "DZ": CARBENE["DZ"] + OLEFIN_Z["DZ"] + dz / KCAL,
        "QZ": CARBENE["QZ"] + OLEFIN_Z["QZ"] + qz / KCAL,
    }


def _minimum(key: str, falls_to: str | None = None) -> Structure:
    elements, positions = _complex(key)
    energies = CARBENE if key == "carbene" else _energies(key)
    frequencies = vibrations(len(elements), LOWEST[key])
    return Structure(key, elements, positions, energies, frequencies, falls_to=falls_to)


def _transition_state(key: str, before: str, after: str, imaginary: float, reacting) -> Structure:
    """A TS whose imaginary mode leads from the minimum before it to the one after."""
    elements, positions = _complex(key)
    mode = _complex(after)[1] - _complex(before)[1]
    mode = mode / np.linalg.norm(mode, axis=1).max() * 0.6
    frequencies = vibrations(len(elements), LOWEST[key], imaginary)
    return Structure(
        key, elements, positions, _energies(key), frequencies, mode, reacting, falls_to=after
    )


def _olefins() -> list[Structure]:
    above = [shift / KCAL for shift in OLEFIN_E_SHIFT]
    energies = {**OLEFIN_Z, "DZ": OLEFIN_Z["DZ"] + above[0], "QZ": OLEFIN_Z["QZ"] + above[1]}
    z, e = _olefin(1.0), _olefin(-1.0)
    return [
        Structure("olefin-z", *z, OLEFIN_Z, vibrations(6, 225.0), falls_to="olefin-e"),
        Structure("olefin-e", *e, energies, vibrations(6, 240.0), falls_to="olefin-z"),
    ]


def metathesis() -> dict[str, Structure]:
    """Every structure of the cycle and its two olefins, by key."""
    first = ((CA, CB, "forms"), (RU, CC, "forms"))
    second = ((RU, CA, "breaks"), (CB, CC, "breaks"))
    found = [
        _minimum("carbene"),
        _minimum("pi", falls_to="metallacycle"),
        _transition_state("ts1", "pi", "metallacycle", -286.4, first),
        _minimum("metallacycle", falls_to="pi"),
        _transition_state("ts2", "metallacycle", "pi2", -301.7, second),
        _minimum("pi2", falls_to="metallacycle"),
        *_olefins(),
    ]
    return {structure.key: structure for structure in found}


# ---------- finding and moving structures ----------


def rows(elements, positions) -> Rows:
    return [(e, NUMBERS[e], *map(float, p)) for e, p in zip(elements, positions, strict=True)]


def distances(positions: np.ndarray) -> np.ndarray:
    return np.linalg.norm(positions[:, None, :] - positions[None, :, :], axis=-1)


def nearest(library: dict[str, Structure], elements, positions, ts: bool | None = None):
    """The structure with the same atoms in the same order whose interatomic distances are
    nearest; only transition states with `ts` true, only minima with it false. None when the
    library has no such structure."""
    same = [
        s
        for s in library.values()
        if s.elements == tuple(elements) and (ts is None or s.is_ts == ts)
    ]
    wanted = distances(np.asarray(positions))
    return min(
        same, key=lambda s: float(np.sum((distances(s.positions) - wanted) ** 2)), default=None
    )


def placed_on(moving: np.ndarray, still: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """`moving` turned and shifted onto `still`, and the rotation, so that an optimization
    ends in the frame it started in."""
    a, b = moving - moving.mean(axis=0), still - still.mean(axis=0)
    u, _, vt = np.linalg.svd(a.T @ b)
    keep = np.diag([1.0, 1.0, np.sign(np.linalg.det(u @ vt))])
    turn = u @ keep @ vt
    return a @ turn + still.mean(axis=0), turn


def coordinate(positions: np.ndarray, atoms: list[int]) -> float:
    """A bond length (Å), angle or dihedral (degrees) by atom numbers from 1."""
    return coordinate_value([list(p) for p in positions], list(atoms))


def held(positions: np.ndarray, wanted: list[tuple[list[int], float]]) -> np.ndarray:
    """The geometry moved as little as needed for each coordinate to have its wanted value:
    what a constrained optimization keeps. By the coordinates' numerical gradients."""
    found = positions.copy()
    for _ in range(200):
        worst = 0.0
        for atoms, value in wanted:
            error = value - coordinate(found, atoms)
            if len(atoms) == 4:
                error = (error + 180.0) % 360.0 - 180.0
            worst = max(worst, abs(error))
            gradient = _gradient(found, atoms)
            found = found + error * gradient / float(np.sum(gradient**2))
        if worst < 1e-9:
            return found
    raise ValueError("The held coordinates cannot be met together.")


def _gradient(positions: np.ndarray, atoms: list[int], step: float = 1e-5) -> np.ndarray:
    found = np.zeros_like(positions)
    for atom in atoms:
        for axis in range(3):
            ends = []
            for sign in (1, -1):
                moved = positions.copy()
                moved[atom - 1, axis] += sign * step
                ends.append(coordinate(moved, atoms))
            change = ends[0] - ends[1]
            if len(atoms) == 4:
                change = (change + 180.0) % 360.0 - 180.0
            found[atom - 1, axis] = change / (2 * step)
    return found


def distorted(positions: np.ndarray, size: float, seed: int = 0) -> np.ndarray:
    """A guess: the structure with every atom moved by up to `size` Å, always the same way."""
    return positions + np.random.default_rng(seed).uniform(-size, size, positions.shape)


# ---------- rigid-rotor, harmonic-oscillator thermochemistry ----------

R_GAS, K_B, H_PLANCK, C_LIGHT = 8.314462618, 1.380649e-23, 6.62607015e-34, 2.99792458e10
AVOGADRO, AMU, ATM = 6.02214076e23, 1.66053906660e-27, 101325.0
J_PER_MOL_HARTREE = 4.3597447222071e-18 * AVOGADRO


def mass(elements) -> float:
    return sum(MASSES[e] for e in elements)


def rotational_temperatures(elements, positions) -> list[float]:
    """Of a non-linear molecule, in kelvin, from its moments of inertia."""
    weights = np.array([MASSES[e] for e in elements])
    centred = positions - np.average(positions, axis=0, weights=weights)
    square = np.sum(centred**2, axis=1)
    inertia = np.diag([float(weights @ square)] * 3) - (centred.T * weights) @ centred
    moments = np.linalg.eigvalsh(inertia) * AMU * 1e-20
    return [H_PLANCK**2 / (8 * math.pi**2 * K_B * moment) for moment in moments]


def corrections(elements, positions, frequencies, cutoff: float = 0.0) -> dict[str, float]:
    """The zero-point, energy, enthalpy and free-energy corrections in hartree of a non-linear
    singlet at 298.15 K and 1 atm. Imaginary frequencies are left out. With `cutoff`, lower
    frequencies count as the cutoff in the entropy (Truhlar), as the app's quasi-harmonic G
    does. Written from the textbook formulas, apart from the app's own code."""
    t = 298.15
    thetas = [H_PLANCK * C_LIGHT * f / K_B for f in frequencies if f > 0]
    raised = [H_PLANCK * C_LIGHT * max(f, cutoff) / K_B for f in frequencies if f > 0]
    zpe = sum(R_GAS * theta / 2 for theta in thetas)
    thermal = zpe + sum(R_GAS * theta / math.expm1(theta / t) for theta in thetas) + 3 * R_GAS * t
    s_vib = sum(
        R_GAS * ((x / t) / math.expm1(x / t) - math.log(-math.expm1(-x / t))) for x in raised
    )
    weight = mass(elements) * AMU
    q_trans = (2 * math.pi * weight * K_B * t / H_PLANCK**2) ** 1.5 * K_B * t / ATM
    q_rot = math.sqrt(math.pi * t**3 / math.prod(rotational_temperatures(elements, positions)))
    entropy = R_GAS * (math.log(q_trans) + 2.5 + math.log(q_rot) + 1.5) + s_vib
    enthalpy = thermal + R_GAS * t
    found = {"zpe": zpe, "e": thermal, "h": enthalpy, "g": enthalpy - t * entropy}
    return {key: value / J_PER_MOL_HARTREE for key, value in found.items()}
