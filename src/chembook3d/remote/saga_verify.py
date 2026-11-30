"""D272d–e: whether a finished Saga node job is a verified TS or minimum.

The app checks the output it copied home, the same bytes it imports, against fixed criteria
and records the verdict with that output's SHA-256 (`api/hpc_jobs.py`), so a changed file is
checked again rather than trusted.

- A TS child (D272d) is verified when every step terminated normally, its optimization
  converged with nothing constrained, its frequency step at the converged geometry has exactly
  one imaginary frequency, and that mode passes the D269 floor (`preopt_modes.MIN_ALIGNMENT`,
  `MIN_BOND_SHARE`) on the bond the parent froze. Named bonds only add to what is checked: the
  frozen bond is always among them. When bonds are named as forming or breaking, those that
  form must shorten along the mode while those that break lengthen, or all the other way round
  (the mode's sign is arbitrary).
- D273 (Q116a): a further named bond with a change, when at least two named bonds carry one,
  needs only that direction, with its stretch above the printed rounding and a bond share of at
  least `DIRECTION_SHARE`; in a 1,2-shift the migrating atom moves mostly across the bond that
  breaks, so the D269 alignment would refuse the right TS. A further bond named without a
  change, or with the only change, has no direction to check and keeps the D269 floor.
- An unconstrained parent is a minimum (D272e): verified with no imaginary frequency. With one,
  the verdict carries the geometry displaced along it, 0.1 Å for the atom moving most (as
  D261 starts), for one more minimum.
- A constrained parent is a TS guess and a single point moves nothing: no verdict.
- A TS child from the top of a relaxed scan (D277b, A202) is checked as other children, with a
  scanned bond in the frozen bond's place. For a scanned angle or dihedral the imaginary mode
  must change that coordinate by more than the printed rounding of its displacements could;
  named bonds are checked as above, and with none only that rule applies. A scan itself is a
  TS guess: no verdict.
"""

from __future__ import annotations

import hashlib
import math
import re
from datetime import UTC, datetime
from typing import Any

from chembook3d.parsers import gaussian
from chembook3d.remote import preopt_modes, saga_prepare
from chembook3d.remote.checkpoint_ts import LINK

DISPLACEMENT = 0.1  # Å for the atom moving most along the imaginary mode (D261's first try)
_NORMAL_END = re.compile(r"^ Normal termination of Gaussian [^\r\n]+", re.M)
CHANGES = ("forms", "breaks")
DIRECTION_SHARE = 0.1  # D273: a further bond checked by its direction must move this much


def _bonds(record: dict, named: list[dict] | None) -> list[dict]:
    """The frozen bond first, then the agent's, each once; a named change of the frozen bond
    is kept."""
    frozen = record.get("freeze_distance") or (record.get("mode_evidence") or {}).get(
        "freeze_distance"
    )
    out: dict[tuple[int, int], dict] = {}
    if frozen:
        out[tuple(sorted(frozen))] = {"atoms": list(frozen), "change": None}
    for bond in named or []:
        key = tuple(sorted(bond["atoms"]))
        change = bond.get("change")
        if key in out and change is None:
            continue
        out[key] = {"atoms": list(bond["atoms"]), "change": change}
    return list(out.values())


def _fmt(value: float) -> str:
    return f"{value:.2f}"


def _steps(record: dict, text: str):
    """The parsed steps when every one terminated normally, or the reason they did not."""
    expected = len(LINK.split(record["input"].replace("\r\n", "\n")))
    endings = list(_NORMAL_END.finditer(text))
    steps = gaussian.parse(text).steps
    if (
        len(endings) != expected
        or len(steps) != expected
        or re.search(r"^[ \t]*Error termination\b", text, re.M)
        or any(step.termination != "normal" for step in steps)
    ):
        return None, endings, f"not all {expected} steps terminated normally"
    return steps, endings, None


def verify(record: dict, data: bytes, bonds: list[dict] | None = None) -> dict[str, Any] | None:
    """The verdict on one Saga node output's bytes, or None when the kind has none."""
    kind = record.get("kind", "parent")
    if kind == "child":
        what = "TS"
    elif kind == "parent" and not record.get("freeze_distance"):
        what = "minimum"
    else:
        return None
    checked = _bonds(record, bonds) if what == "TS" else []
    verdict: dict[str, Any] = {
        "kind": what,
        "verified": False,
        "output_sha256": hashlib.sha256(data).hexdigest(),
        "checked": datetime.now(UTC).isoformat(timespec="seconds"),
        "imaginary_cm1": [],
        "bonds": [],
        "frequency_geometry": None,
        "displaced_xyz": None,
    }

    def fail(reason: str) -> dict[str, Any]:
        verdict["reason"] = f"not a verified {what}: {reason}"
        return verdict

    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    steps, endings, problem = _steps(record, text)
    if problem:
        return fail(problem)
    wanted = "ts_optimization" if what == "TS" else "optimization"
    optimizations = [n for n, s in enumerate(steps) if s.job_type == wanted]
    if not optimizations:
        return fail(
            "the output has no "
            + ("TS optimization" if what == "TS" else "optimization to a minimum")
        )
    at = optimizations[-1]
    opt = steps[at]
    if not opt.optimization_converged or not opt.converged_geometries:
        return fail("the optimization did not converge")
    if opt.constraints:
        return fail("the optimization was constrained (" + ", ".join(opt.constraints) + ")")
    freq = steps[-1]
    if at == len(steps) - 1 or not freq.frequencies:
        return fail("no frequency step follows the optimization")
    imaginary = [f for f in freq.frequencies if f < 0]
    verdict["imaginary_cm1"] = imaginary
    optimized = opt.geometries[opt.converged_geometries[-1]]
    elements = [atom.element for atom in optimized]
    lines = text[endings[at].end() :].splitlines()
    point_group = freq.thermo.get("point_group")
    pairs = [b["atoms"] for b in checked] or [[1, 2]]
    try:
        evidence = [
            preopt_modes._frequency_evidence(lines, elements, pair, optimized, point_group)
            for pair in pairs
        ]
    except ValueError as exc:
        return fail(str(exc))
    verdict["frequency_geometry"] = evidence[0]["frequency_geometry"]
    listed = ", ".join(f"{f:g} cm⁻¹" for f in imaginary)
    if what == "minimum":
        if not imaginary:
            verdict["verified"] = True
            verdict["reason"] = (
                "verified minimum: converged with normal termination and no imaginary frequency"
            )
            return verdict
        if len(imaginary) == 1:
            verdict["displaced_xyz"] = _displaced(freq, evidence[0]["frequency_geometry"])
            return fail(
                f"one imaginary frequency ({listed}); run one more minimum from the geometry "
                f"displaced along it ({DISPLACEMENT:g} Å for the atom moving most)"
            )
        return fail(f"{len(imaginary)} imaginary frequencies ({listed})")
    if len(imaginary) != 1:
        return fail(f"{len(imaginary)} imaginary frequencies ({listed or 'none'}); a TS has one")
    scanned = record.get("coordinate_atoms") or []
    if len(scanned) > 2:  # A202: a TS child from an angle or dihedral scan
        found = _coordinate_change(freq, evidence[0]["frequency_geometry"], scanned)
        verdict["coordinate"] = found
        if found is None:
            return fail("the imaginary mode's displacements are missing")
        if not found["resolved"]:
            return fail(
                f"the imaginary mode ({listed}) does not change the {found['type']} of atoms "
                f"{_atoms(scanned)} above the printed rounding ({found['change']:.2f}° per unit "
                f"of the mode, rounding {found['rounding']:.2f}°; A202)"
            )
    for bond, found in zip(checked, evidence[: len(checked)], strict=True):
        [mode] = found["modes"]
        verdict["bonds"].append(
            {
                **bond,
                **{
                    k: mode[k]
                    for k in ("bond_projection", "alignment", "bond_share", "resolved", "eligible")
                },
            }
        )
    directed = sum(1 for b in verdict["bonds"] if b["change"] in CHANGES) >= 2
    for n, bond in enumerate(verdict["bonds"]):
        first, second = bond["atoms"]
        # D273: the frozen bond (first) always meets the D269 floor; a further one with a
        # direction to check needs only to move
        bond["rule"] = "direction" if n and directed and bond["change"] in CHANGES else "D269"
        if bond["rule"] == "D269" and not bond["eligible"]:
            return fail(
                f"the imaginary mode ({listed}) does not move atoms {first} and {second} enough "
                f"(alignment {_fmt(bond['alignment'])}, bond share {_fmt(bond['bond_share'])}; "
                f"D269 needs {preopt_modes.MIN_ALIGNMENT:g} and {preopt_modes.MIN_BOND_SHARE:g})"
            )
        if bond["rule"] == "direction" and not (
            bond["resolved"] and bond["bond_share"] >= DIRECTION_SHARE
        ):
            return fail(
                f"the imaginary mode ({listed}) moves atoms {first} and {second} too little to "
                f"tell whether their bond {bond['change'][:-1]}s (bond share "
                f"{_fmt(bond['bond_share'])}; D273 needs {DIRECTION_SHARE:g})"
            )
    signs = {
        math.copysign(1.0, b["bond_projection"]) * (1 if b["change"] == "breaks" else -1)
        for b in verdict["bonds"]
        if b["change"] in CHANGES
    }
    if len(signs) > 1:
        return fail(
            "the named bonds do not change together along the imaginary mode: "
            + "; ".join(
                f"atoms {b['atoms'][0]} and {b['atoms'][1]} {b['change']} but "
                + ("lengthen" if b["bond_projection"] > 0 else "shorten")
                for b in verdict["bonds"]
                if b["change"] in CHANGES
            )
            + " (or all the other way round)"
        )
    verdict["verified"] = True
    parts = []
    if verdict.get("coordinate"):
        found = verdict["coordinate"]
        parts.append(
            f"the {found['type']} of atoms {_atoms(scanned)} changes {found['change']:.2f}° per "
            f"unit of the mode, above the rounding of {found['rounding']:.2f}° (A202)"
            + ("" if verdict["bonds"] else "; no bond named, so only this rule applies")
        )
    verdict["reason"] = (
        f"verified TS: converged unconstrained with normal termination, one imaginary frequency "
        f"({listed}); "
        + "; ".join(parts)
        + ("; " if parts and verdict["bonds"] else "")
        + "; ".join(
            f"atoms {b['atoms'][0]} and {b['atoms'][1]}"
            + (f" ({b['change']})" if b["change"] else "")
            + f" alignment {_fmt(b['alignment'])}, bond share {_fmt(b['bond_share'])}"
            + (" (direction, D273)" if b["rule"] == "direction" else "")
            for b in verdict["bonds"]
        )
    )
    return verdict


def _atoms(atoms: list[int]) -> str:
    return ", ".join(str(a) for a in atoms[:-1]) + f" and {atoms[-1]}"


ROUNDING = 0.005  # half the last printed place of a normal mode's displacement (2 decimals)


def _coordinate_change(step, frame: list[list], atoms: list[int]) -> dict | None:
    """A202: how much an angle or dihedral changes along the imaginary mode, per unit of the
    printed displacements, and how much the printed rounding could account for (each
    component's rounding through the coordinate's gradient)."""
    index = next(n for n, f in enumerate(step.frequencies) if f < 0)
    if index >= len(step.normal_modes) or len(step.normal_modes[index]) != len(frame):
        return None
    mode = step.normal_modes[index]
    positions = [list(row[1:]) for row in frame]

    def value(moved: list[list[float]]) -> float:
        return saga_prepare.coordinate_value(moved, atoms)

    def turned(after: float, before: float) -> float:
        return (after - before + 180.0) % 360.0 - 180.0  # a dihedral across ±180°

    h = 1e-4
    start = value(positions)
    along = turned(
        value([[p[k] + h * m[k] for k in range(3)] for p, m in zip(positions, mode, strict=True)]),
        value([[p[k] - h * m[k] for k in range(3)] for p, m in zip(positions, mode, strict=True)]),
    ) / (2 * h)
    rounding = 0.0
    for atom in atoms:
        for k in range(3):
            moved = [p[:] for p in positions]
            moved[atom - 1][k] += h
            rounding += abs(turned(value(moved), start) / h) * ROUNDING
    letter = saga_prepare.SCAN_LETTERS[len(atoms)]
    return {
        "type": saga_prepare.SCAN_NAMES[letter],
        "atoms": list(atoms),
        "change": along,
        "rounding": rounding,
        "resolved": abs(along) > rounding,
    }


def _displaced(step, frame: list[list]) -> str | None:
    """The frequency geometry moved along the imaginary mode, DISPLACEMENT for the atom moving
    most, as XYZ text; None when the modes are missing."""
    index = next(n for n, f in enumerate(step.frequencies) if f < 0)
    if index >= len(step.normal_modes) or len(step.normal_modes[index]) != len(frame):
        return None
    mode = step.normal_modes[index]
    largest = max(math.hypot(*v) for v in mode)
    if not largest:
        return None
    scale = DISPLACEMENT / largest
    rows = [str(len(frame)), "Displaced along the imaginary mode (D272e)"]
    for (symbol, x, y, z), (dx, dy, dz) in zip(frame, mode, strict=True):
        rows.append(
            f"{symbol:<2} {x + scale * dx:14.8f} {y + scale * dy:14.8f} {z + scale * dz:14.8f}"
        )
    return "\n".join(rows) + "\n"


def note(verdict: dict) -> str:
    """The line the verdict adds to the imported calculations' notes."""
    return f"Saga check (D272, {verdict['checked']}): {verdict['reason']}."
