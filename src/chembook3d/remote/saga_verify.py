"""D272d–e: whether a finished Saga node job is a verified TS or minimum.

The app checks the output it copied home, the same bytes it imports, against fixed criteria
and records the verdict with that output's SHA-256 (`api/hpc_jobs.py`), so a changed file is
checked again rather than trusted.

- A TS child (D272d) is verified when every step terminated normally, its optimization
  converged with nothing constrained, its frequency step at the converged geometry has exactly
  one imaginary frequency, and that mode passes the D269 floor (`preopt_modes.MIN_ALIGNMENT`,
  `MIN_BOND_SHARE`) on a bond the parent froze. D302d: a parent freezes up to four bonds,
  angles or dihedrals; the mode must meet the floor on at least one frozen bond, and the
  verdict reports every frozen bond, with whether it met the floor (A215). With no frozen bond,
  the A202 rule of a scanned angle or dihedral applies: the mode changes at least one frozen
  angle or dihedral by more than the printed rounding. A record from before D302 freezes its
  one `freeze_distance` pair. Named bonds only add to what is checked: the frozen bonds are
  always among them. When bonds are named as forming or breaking, those that form must
  shorten along the mode while those that break lengthen, or all the other way round (the
  mode's sign is arbitrary).
- D273 (Q116a): a further named bond with a change, when at least two named bonds carry one,
  needs only that direction, with its stretch above the printed rounding and a bond share of at
  least `DIRECTION_SHARE`; in a 1,2-shift the migrating atom moves mostly across the bond that
  breaks, so the D269 alignment would refuse the right TS. A further bond named without a
  change, or with the only change, has no direction to check and keeps the D269 floor. A frozen
  bond with a change that does not meet the floor, beside one that does, is checked by its
  direction the same way (D302d).
- An unconstrained parent (no frozen coordinate) is a minimum (D272e): verified with no
  imaginary frequency. With one,
  the verdict carries the geometry displaced along it, 0.1 Å for the atom moving most (as
  D261 starts), for one more minimum.
- A single point (D272f, A221) is verified when every step terminated normally, its SCF
  converged (an "SCF Done" energy, no convergence failure), its geometry is the node's, its
  charge and multiplicity are the node's, and its energy is finite and negative. A spin
  contamination of <S**2> more than `SPIN_TOLERANCE` from s(s+1) only adds a warning.
- A constrained parent is a TS guess: no verdict.
- A TS child from the top of a relaxed scan (D277b, A202) is checked as other children, with a
  scanned bond in the frozen bond's place. For a scanned angle or dihedral the imaginary mode
  must change that coordinate by more than the printed rounding of its displacements could;
  named bonds are checked as above, and with none only that rule applies. A scan itself is a
  TS guess: no verdict.
- D320d: a TS child rebuilt from Saga's receipt does not say which further bonds were named for
  it (`bonds` None), so passing every other check does not verify it: the verdict says so
  (`bonds_unknown`) until they are named at a later check, an empty list too. Nor is one
  verified whose frozen coordinates are not known.
"""

from __future__ import annotations

import hashlib
import math
import re
from datetime import UTC, datetime
from typing import Any

from chembook3d import settings as app_settings
from chembook3d.parsers import gaussian
from chembook3d.remote import preopt_modes, saga_prepare
from chembook3d.services import geometry

DISPLACEMENT = 0.1  # Å for the atom moving most along the imaginary mode (D261's first try)
_NORMAL_END = re.compile(r"^ Normal termination of Gaussian [^\r\n]+", re.M)
CHANGES = ("forms", "breaks")
SPIN_TOLERANCE = 0.1  # A221: <S**2> may differ from s(s+1) by this much before a warning
DIRECTION_SHARE = 0.1  # D273: a further bond checked by its direction must move this much


def frozen(record: dict) -> list[list[int]]:
    """D302: the coordinates a record's job or its parent froze, in their order: its own
    `freeze`, else those its mode evidence names (a TS child from before D302 kept its parent's
    pair there), each read as one frozen bond when stored as `freeze_distance` (A215)."""
    found = saga_prepare.frozen_coordinates(record)
    if found is None and "freeze" not in record:
        found = saga_prepare.frozen_coordinates(record.get("mode_evidence") or {})
    return [list(atoms) for atoms in found or []]


def _bonds(record: dict, named: list[dict] | None) -> list[dict]:
    """The frozen bonds first, then the agent's, each once; a named change of a frozen bond
    is kept."""
    out: dict[tuple[int, ...], dict] = {}
    for atoms in frozen(record):
        if len(atoms) == 2:
            out[tuple(sorted(atoms))] = {"atoms": atoms, "change": None, "frozen": True}
    for bond in named or []:
        key = tuple(sorted(bond["atoms"]))
        change = bond.get("change")
        if key in out and change is None:
            continue
        out[key] = {"atoms": list(bond["atoms"]), "change": change, "frozen": key in out}
    return list(out.values())


def _fmt(value: float) -> str:
    return f"{value:.2f}"


def _steps(record: dict, text: str):
    """The parsed steps when every one terminated normally, or the reason they did not."""
    expected = saga_prepare.output_step_count(record["input"])  # D279d: Opt Freq prints two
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


def _verify_sp(
    record: dict, data: bytes, node_geometry: list | None, tolerance: float | None
) -> dict:
    """D272f, A221: the verdict on a single point's output. `node_geometry` is the node's
    rows (element, x, y, z) as stored."""
    if tolerance is None:
        tolerance = app_settings.load().geometry_tolerance
    label = record.get("node_label") or record.get("node_id")
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    steps, _, problem = _steps(record, text)
    problems = [problem] if problem else []
    warnings: list[str] = []
    parsed = steps or gaussian.parse(text).steps
    if any(step.scf_failed for step in parsed):
        problems.append("SCF did not converge")
    elif not parsed or parsed[-1].scf_energy is None:
        problems.append("no SCF energy")
    else:
        energy = parsed[-1].scf_energy
        if not math.isfinite(energy) or energy >= 0:
            problems.append(f"energy {energy:g} is not finite and negative")
    wanted = (record.get("charge"), record.get("multiplicity"))
    found = {(s.charge, s.multiplicity) for s in parsed if s.charge is not None}
    if found - {wanted}:
        problems.append(
            f"charge and multiplicity {sorted(found - {wanted})[0]} are not the node's {wanted}"
        )
    firsts = [s.geometries[0] for s in parsed if s.geometries]
    rows = [[[a.element, a.x, a.y, a.z] for a in atoms] for atoms in firsts]
    if not node_geometry:
        problems.append("the node's geometry is not known")
    elif not rows:
        problems.append("the output has no geometry")
    elif not all(geometry.matches(r, node_geometry, tolerance) for r in rows):
        problems.append("the geometry is not the node's")
    spin = parsed[-1].printed.get("s2") if parsed else None  # printed by unrestricted SCFs only
    if spin is not None and wanted[1]:
        expected = (wanted[1] - 1) / 2 * ((wanted[1] - 1) / 2 + 1)
        if abs(float(spin) - expected) > SPIN_TOLERANCE:
            warnings.append(f"spin contamination <S**2>={float(spin):g}, expected {expected:g}")
    verified = not problems
    detail = "; ".join(problems if problems else warnings)
    verdict = {
        "kind": "single point",
        "verified": verified,
        "output_sha256": hashlib.sha256(data).hexdigest(),
        "checked": datetime.now(UTC).isoformat(timespec="seconds"),
        "imaginary_cm1": [],
        "bonds": [],
        "frequency_geometry": None,
        "displaced_xyz": None,
        "warnings": warnings,
        "reason": f"Single point on {label}: "
        + ("verified" if verified else "not verified")
        + (f" ({detail})" if detail else ""),
    }
    return verdict


def verify(  # noqa: C901
    record: dict,
    data: bytes,
    bonds: list[dict] | None = None,
    node_geometry: list | None = None,
    tolerance: float | None = None,
) -> dict[str, Any] | None:
    """The verdict on one Saga node output's bytes, or None when the kind has none."""
    kind = record.get("kind", "parent")
    if kind == "sp":  # D272f, A221
        return _verify_sp(record, data, node_geometry, tolerance)
    if kind == "child":
        what = "TS"
    elif kind == "parent" and not frozen(record):  # D272e, D302e
        what = "minimum"
    else:
        return None
    checked = _bonds(record, bonds) if what == "TS" else []
    held_unknown = what == "TS" and (  # D320d: a receipt from before D302 names none
        not {"freeze", "freeze_distance"} & record.keys()
        and record.get("mode_evidence", {}) is None
    )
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
    if held_unknown:
        return fail("which coordinates its parent froze is not known (recovered from Saga)")
    held = [atoms for atoms in frozen(record) if len(atoms) > 2]
    if held:  # D302d: every frozen angle and dihedral, reported
        positions = evidence[0]["frequency_geometry"]
        verdict["coordinates"] = [_coordinate_change(freq, positions, atoms) for atoms in held]
        if None in verdict["coordinates"]:
            return fail("the imaginary mode's displacements are missing")
        if not any(b["frozen"] for b in checked) and not any(
            c["resolved"] for c in verdict["coordinates"]
        ):  # with no frozen bond, the A202 rule on at least one of them
            return fail(
                f"the imaginary mode ({listed}) changes no frozen angle or dihedral above the "
                "printed rounding ("
                + "; ".join(
                    f"the {c['type']} of atoms {_atoms(c['atoms'])} {c['change']:.2f}° per unit "
                    f"of the mode, rounding {c['rounding']:.2f}°"
                    for c in verdict["coordinates"]
                )
                + "; A202, D302d)"
            )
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
    held_bonds = [b for b in verdict["bonds"] if b["frozen"]]
    met = [b for b in held_bonds if b["eligible"]]
    several = len(held_bonds) > 1
    if held_bonds:
        verdict["met_by"] = [b["atoms"] for b in met]  # A215: the frozen bonds that met it
    if held_bonds and not met:  # D302d: at least one frozen bond meets the D269 floor
        if not several:
            [bond] = held_bonds
            return fail(
                f"the imaginary mode ({listed}) does not move atoms {_atoms(bond['atoms'])} "
                f"enough (alignment {_fmt(bond['alignment'])}, bond share "
                f"{_fmt(bond['bond_share'])}; D269 needs {preopt_modes.MIN_ALIGNMENT:g} and "
                f"{preopt_modes.MIN_BOND_SHARE:g})"
            )
        return fail(
            f"the imaginary mode ({listed}) moves no frozen bond enough ("
            + "; ".join(
                f"atoms {_atoms(b['atoms'])} alignment {_fmt(b['alignment'])}, bond share "
                f"{_fmt(b['bond_share'])}"
                for b in held_bonds
            )
            + f"; D269 needs {preopt_modes.MIN_ALIGNMENT:g} and "
            f"{preopt_modes.MIN_BOND_SHARE:g} on at least one, D302d)"
        )
    for bond in verdict["bonds"]:
        first, second = bond["atoms"]
        # D273: a frozen bond meets the D269 floor; a further one with a direction to check
        # needs only to move. D302d: one frozen bond meeting the floor is enough, so another
        # with a direction is checked by it, and one without is only reported.
        if bond["frozen"]:
            bond["rule"] = (
                "direction"
                if directed and bond["change"] in CHANGES and not bond["eligible"]
                else "D269"
            )
        else:
            bond["rule"] = "direction" if directed and bond["change"] in CHANGES else "D269"
        if bond["rule"] == "D269" and not bond["eligible"] and not bond["frozen"]:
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
    if record.get("bonds", []) is None:  # D320d: unknown is never read as "none named"
        verdict["bonds_unknown"] = True
        return fail(
            f"one imaginary frequency ({listed}) and every known check passed, but whether "
            "further bonds were named to check is not known (recovered from Saga)"
        )
    verdict["verified"] = True
    parts = []
    if verdict.get("coordinates") and not held_bonds:
        parts.append(
            "; ".join(
                f"the frozen {c['type']} of atoms {_atoms(c['atoms'])} changes "
                f"{c['change']:.2f}° per unit of the mode, "
                + ("above" if c["resolved"] else "not above")
                + f" the rounding of {c['rounding']:.2f}°"
                for c in verdict["coordinates"]
            )
            + " (A202, D302d)"
        )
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
            + (
                (", frozen, meets the D269 floor" if b["eligible"] else ", frozen, below it")
                if several and b["frozen"]
                else ""
            )
            for b in verdict["bonds"]
        )
    )
    return verdict


def _atoms(atoms: list[int]) -> str:
    return ", ".join(str(a) for a in atoms[:-1]) + f" and {atoms[-1]}"


ROUNDING = preopt_modes.ROUNDING  # half the last printed place of a displacement (2 decimals)


def _coordinate_change(step, frame: list[list], atoms: list[int]) -> dict | None:
    """A202: how much an angle or dihedral changes along the imaginary mode, per unit of the
    printed displacements, and how much the printed rounding could account for (each
    component's rounding through the coordinate's gradient). `frame` is the orientation the
    modes are printed in (`preopt_modes._frequency_frame`), so the modes are the printed ones,
    never those turned onto the step's geometry (D325)."""
    index = next(n for n, f in enumerate(step.frequencies) if f < 0)
    if index >= len(step.printed_modes) or len(step.printed_modes[index]) != len(frame):
        return None
    positions = [list(row[1:]) for row in frame]
    return preopt_modes.coordinate_change(positions, step.printed_modes[index], atoms, ROUNDING)


def _displaced(step, frame: list[list]) -> str | None:
    """The frequency geometry moved along the imaginary mode, DISPLACEMENT for the atom moving
    most, as XYZ text; None when the modes are missing. The modes as printed, for `frame` is
    the orientation they are printed in (D325)."""
    index = next(n for n, f in enumerate(step.frequencies) if f < 0)
    if index >= len(step.printed_modes) or len(step.printed_modes[index]) != len(frame):
        return None
    mode = step.printed_modes[index]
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
