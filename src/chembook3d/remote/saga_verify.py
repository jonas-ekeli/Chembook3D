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


class _Refused(Exception):
    """The output did not pass a check; the text says why, for the verdict's reason."""


class _OutputCheck:
    """Judges the output of a TS child or of a minimum, and keeps the verdict while it does.

    `run` goes through the checks in a fixed order. Each adds what it found to `self.verdict`,
    and raises `_Refused` when the output does not pass, so the first check that fails gives
    the verdict's reason. `_read_modes` comes first: the later checks use what it reads."""

    def __init__(self, kind: str, record: dict, data: bytes, named: list[dict] | None):
        """`kind`: "TS" or "minimum"; `named`: the bonds the agent named to be checked."""
        self.kind = kind
        self.record = record
        self.bonds = _bonds(record, named) if kind == "TS" else []
        self.verdict: dict[str, Any] = {
            "kind": kind,
            "verified": False,
            "output_sha256": hashlib.sha256(data).hexdigest(),
            "checked": datetime.now(UTC).isoformat(timespec="seconds"),
            "imaginary_cm1": [],
            "bonds": [],
            "frequency_geometry": None,
            "displaced_xyz": None,
        }
        self.text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")

        # What `_read_modes` finds in the frequency step: the parsed step, its imaginary
        # frequencies and the same as text for the reasons, the geometry in the orientation
        # the modes are printed in, and how each imaginary mode moves each of `self.bonds`.
        self.frequency_step: gaussian.ParsedStep | None = None
        self.imaginary: list[float] = []
        self.listed = ""
        self.frame: list[list] = []
        self.evidence: list[dict] = []

    def run(self) -> dict[str, Any]:
        """The verdict, with its reason."""
        try:
            self._read_modes()
            if self.kind == "minimum":
                self._check_minimum()
            else:
                self._check_ts()
        except _Refused as refusal:
            self.verdict["reason"] = f"not a verified {self.kind}: {refusal}"
        return self.verdict

    # ---------- the optimization and its frequency step ----------

    def _read_modes(self) -> None:
        """Finds the converged optimization and the imaginary modes at its geometry."""
        steps, endings, problem = _steps(self.record, self.text)
        if problem:
            raise _Refused(problem)
        at = self._converged_optimization(steps)
        optimization = steps[at]
        self.frequency_step = steps[-1]
        if at == len(steps) - 1 or not self.frequency_step.frequencies:
            raise _Refused("no frequency step follows the optimization")
        self.imaginary = [value for value in self.frequency_step.frequencies if value < 0]
        self.verdict["imaginary_cm1"] = self.imaginary
        self.listed = ", ".join(f"{value:g} cm⁻¹" for value in self.imaginary)

        optimized = optimization.geometries[optimization.converged_geometries[-1]]
        elements = [atom.element for atom in optimized]
        self._check_bonds_in_molecule(len(elements))
        lines = self.text[endings[at].end() :].splitlines()
        point_group = self.frequency_step.thermo.get("point_group")
        # Reading the evidence of a bond also checks the frequency table and its geometry, so
        # with no bond to check it is read for the first two atoms.
        pairs = [bond["atoms"] for bond in self.bonds] or [[1, 2]]
        try:
            evidence = [
                preopt_modes._frequency_evidence(lines, elements, pair, optimized, point_group)
                for pair in pairs
            ]
        except ValueError as exc:
            raise _Refused(str(exc)) from exc
        self.frame = evidence[0]["frequency_geometry"]
        self.verdict["frequency_geometry"] = self.frame
        self.evidence = evidence[: len(self.bonds)]

    def _check_bonds_in_molecule(self, count: int) -> None:
        """Every bond to check joins two of the molecule's `count` atoms. The verdict keeps the
        numbers that do not, so that the app can tell a mistyped bond from a failed check."""
        unknown = sorted({a for bond in self.bonds for a in bond["atoms"] if a > count})
        if unknown:
            self.verdict["unknown_atoms"] = unknown
            numbers = ", ".join(str(atom) for atom in unknown)
            raise _Refused(
                f"a bond to check names atom {numbers}, but the molecule has {count} atoms"
            )

    def _converged_optimization(self, steps: list[gaussian.ParsedStep]) -> int:
        """The index of the last optimization of the kind this job runs, which must have
        converged with nothing constrained."""
        if self.kind == "TS":
            job_type, described = "ts_optimization", "TS optimization"
        else:
            job_type, described = "optimization", "optimization to a minimum"
        found = [index for index, step in enumerate(steps) if step.job_type == job_type]
        if not found:
            raise _Refused(f"the output has no {described}")
        optimization = steps[found[-1]]
        if not optimization.optimization_converged or not optimization.converged_geometries:
            raise _Refused("the optimization did not converge")
        if optimization.constraints:
            constraints = ", ".join(optimization.constraints)
            raise _Refused(f"the optimization was constrained ({constraints})")
        return found[-1]

    # ---------- a minimum ----------

    def _check_minimum(self) -> None:
        """D272e: no imaginary frequency. With exactly one, the verdict carries the geometry
        to start one more minimum from."""
        if len(self.imaginary) == 1:
            self.verdict["displaced_xyz"] = _displaced(self.frequency_step, self.frame)
            raise _Refused(
                f"one imaginary frequency ({self.listed}); run one more minimum from the geometry "
                f"displaced along it ({DISPLACEMENT:g} Å for the atom moving most)"
            )
        if self.imaginary:
            raise _Refused(f"{len(self.imaginary)} imaginary frequencies ({self.listed})")
        self.verdict["verified"] = True
        self.verdict["reason"] = (
            "verified minimum: converged with normal termination and no imaginary frequency"
        )

    # ---------- a TS ----------

    def _check_ts(self) -> None:
        """D272d: exactly one imaginary frequency, whose mode moves what the parent froze or
        scanned and changes the named bonds together."""
        if len(self.imaginary) != 1:
            raise _Refused(
                f"{len(self.imaginary)} imaginary frequencies ({self.listed or 'none'}); "
                "a TS has one"
            )
        if self._frozen_unknown():
            raise _Refused("which coordinates its parent froze is not known (recovered from Saga)")
        self._check_frozen_angles()
        self._check_scanned_angle()
        self._report_bonds()
        self._check_frozen_bonds()
        self._check_each_bond()
        self._check_bonds_change_together()
        if self.record.get("bonds", []) is None:  # D320d: unknown is never read as "none named"
            self.verdict["bonds_unknown"] = True
            raise _Refused(
                f"one imaginary frequency ({self.listed}) and every known check passed, but "
                "whether further bonds were named to check is not known (recovered from Saga)"
            )
        self.verdict["verified"] = True
        self.verdict["reason"] = self._ts_reason()

    def _frozen_unknown(self) -> bool:
        """D320d: whether the record was rebuilt from a receipt from before D302, which does
        not say what the parent froze."""
        named_here = {"freeze", "freeze_distance"} & self.record.keys()
        return not named_here and self.record.get("mode_evidence", {}) is None

    def _check_frozen_angles(self) -> None:
        """D302d: reports how the mode changes every frozen angle and dihedral. With no frozen
        bond, it must change at least one of them (the A202 rule)."""
        frozen_angles = [atoms for atoms in frozen(self.record) if len(atoms) > 2]
        if not frozen_angles:
            return
        changes = [
            _coordinate_change(self.frequency_step, self.frame, atoms) for atoms in frozen_angles
        ]
        self.verdict["coordinates"] = changes
        if None in changes:
            raise _Refused("the imaginary mode's displacements are missing")
        if any(bond["frozen"] for bond in self.bonds):
            return
        if not any(change["resolved"] for change in changes):
            listed_changes = "; ".join(
                f"the {change['type']} of atoms {_atoms(change['atoms'])} "
                f"{change['change']:.2f}° per unit of the mode, "
                f"rounding {change['rounding']:.2f}°"
                for change in changes
            )
            raise _Refused(
                f"the imaginary mode ({self.listed}) changes no frozen angle or dihedral above "
                f"the printed rounding ({listed_changes}; A202, D302d)"
            )

    def _check_scanned_angle(self) -> None:
        """A202: the mode of a TS child from an angle or dihedral scan changes the scanned
        coordinate. A scanned bond is checked with the frozen bonds instead."""
        scanned = self.record.get("coordinate_atoms") or []
        if len(scanned) <= 2:
            return
        change = _coordinate_change(self.frequency_step, self.frame, scanned)
        self.verdict["coordinate"] = change
        if change is None:
            raise _Refused("the imaginary mode's displacements are missing")
        if not change["resolved"]:
            raise _Refused(
                f"the imaginary mode ({self.listed}) does not change the {change['type']} of "
                f"atoms {_atoms(scanned)} above the printed rounding ({change['change']:.2f}° "
                f"per unit of the mode, rounding {change['rounding']:.2f}°; A202)"
            )

    def _report_bonds(self) -> None:
        """Adds every bond to the verdict, with how the one imaginary mode moves it."""
        reported = ("bond_projection", "alignment", "bond_share", "resolved", "eligible")
        for bond, found in zip(self.bonds, self.evidence, strict=True):
            [mode] = found["modes"]
            self.verdict["bonds"].append({**bond, **{key: mode[key] for key in reported}})

    def _frozen_bonds(self) -> list[dict]:
        """The verdict's bonds that the parent froze."""
        return [bond for bond in self.verdict["bonds"] if bond["frozen"]]

    def _changing_bonds(self) -> list[dict]:
        """The verdict's bonds that were named as forming or breaking."""
        return [bond for bond in self.verdict["bonds"] if bond["change"] in CHANGES]

    def _check_frozen_bonds(self) -> None:
        """D302d: at least one frozen bond meets the D269 floor, when any is frozen. The
        verdict names those that do (A215)."""
        frozen_bonds = self._frozen_bonds()
        if not frozen_bonds:
            return
        self.verdict["met_by"] = [bond["atoms"] for bond in frozen_bonds if bond["eligible"]]
        if self.verdict["met_by"]:
            return
        if len(frozen_bonds) == 1:
            raise self._bond_below_floor(frozen_bonds[0])
        listed_bonds = "; ".join(
            f"atoms {_atoms(bond['atoms'])} {_alignment_and_share(bond)}" for bond in frozen_bonds
        )
        raise _Refused(
            f"the imaginary mode ({self.listed}) moves no frozen bond enough ({listed_bonds}; "
            f"D269 needs {preopt_modes.MIN_ALIGNMENT:g} and {preopt_modes.MIN_BOND_SHARE:g} "
            "on at least one, D302d)"
        )

    def _bond_below_floor(self, bond: dict) -> _Refused:
        """The refusal for one bond that had to meet the D269 floor and does not."""
        return _Refused(
            f"the imaginary mode ({self.listed}) does not move atoms {_atoms(bond['atoms'])} "
            f"enough ({_alignment_and_share(bond)}; D269 needs {preopt_modes.MIN_ALIGNMENT:g} "
            f"and {preopt_modes.MIN_BOND_SHARE:g})"
        )

    def _check_each_bond(self) -> None:
        """Gives each bond the rule it is checked by and checks it. D273: when at least two
        bonds are named with a change, such a bond needs only to move enough to show its
        direction. Any other bond has the D269 floor to meet, but a frozen one below it is
        only reported, since `_check_frozen_bonds` found another that meets it (D302d)."""
        several_changes = len(self._changing_bonds()) >= 2
        for bond in self.verdict["bonds"]:
            has_direction = several_changes and bond["change"] in CHANGES
            meets_floor_as_frozen = bond["frozen"] and bond["eligible"]
            if has_direction and not meets_floor_as_frozen:
                bond["rule"] = "direction"
                self._check_direction_shows(bond)
            else:
                bond["rule"] = "D269"
                if not bond["eligible"] and not bond["frozen"]:
                    raise self._bond_below_floor(bond)

    def _check_direction_shows(self, bond: dict) -> None:
        """D273: the bond's stretch is above the printed rounding and a large enough share of
        the mode to tell whether it forms or breaks."""
        if not (bond["resolved"] and bond["bond_share"] >= DIRECTION_SHARE):
            raise _Refused(
                f"the imaginary mode ({self.listed}) moves atoms {_atoms(bond['atoms'])} too "
                f"little to tell whether their bond {bond['change']} (bond share "
                f"{bond['bond_share']:.2f}; D273 needs {DIRECTION_SHARE:g})"
            )

    def _check_bonds_change_together(self) -> None:
        """The bonds that form shorten along the mode while those that break lengthen, or all
        the other way round, for the mode's sign is arbitrary."""
        changing = self._changing_bonds()
        signs = set()
        for bond in changing:
            stretch = math.copysign(1.0, bond["bond_projection"])
            signs.add(stretch if bond["change"] == "breaks" else -stretch)
        if len(signs) > 1:
            listed_changes = "; ".join(
                f"atoms {_atoms(bond['atoms'])} {bond['change']} but "
                + ("lengthen" if bond["bond_projection"] > 0 else "shorten")
                for bond in changing
            )
            raise _Refused(
                "the named bonds do not change together along the imaginary mode: "
                f"{listed_changes} (or all the other way round)"
            )

    # ---------- the reason of a verified TS ----------

    def _ts_reason(self) -> str:
        """What the verified TS passed: its angles and dihedrals, then each bond."""
        findings = [
            *self._frozen_angle_findings(),
            *self._scanned_angle_findings(),
            *self._bond_findings(),
        ]
        return (
            "verified TS: converged unconstrained with normal termination, one imaginary "
            f"frequency ({self.listed}); " + "; ".join(findings)
        )

    def _frozen_angle_findings(self) -> list[str]:
        """The frozen angles and dihedrals, when they decided because no bond was frozen."""
        changes = self.verdict.get("coordinates")
        if not changes or self._frozen_bonds():
            return []
        listed_changes = "; ".join(
            f"the frozen {change['type']} of atoms {_atoms(change['atoms'])} changes "
            f"{change['change']:.2f}° per unit of the mode, "
            + ("above" if change["resolved"] else "not above")
            + f" the rounding of {change['rounding']:.2f}°"
            for change in changes
        )
        return [listed_changes + " (A202, D302d)"]

    def _scanned_angle_findings(self) -> list[str]:
        """The angle or dihedral the parent scanned, if it scanned one."""
        change = self.verdict.get("coordinate")
        if not change:
            return []
        finding = (
            f"the {change['type']} of atoms {_atoms(change['atoms'])} changes "
            f"{change['change']:.2f}° per unit of the mode, above the rounding of "
            f"{change['rounding']:.2f}° (A202)"
        )
        if not self.verdict["bonds"]:
            finding += "; no bond named, so only this rule applies"
        return [finding]

    def _bond_findings(self) -> list[str]:
        """Each bond with its evidence; of several frozen bonds, which meet the floor."""
        several_frozen = len(self._frozen_bonds()) > 1
        findings = []
        for bond in self.verdict["bonds"]:
            finding = f"atoms {_atoms(bond['atoms'])}"
            if bond["change"]:
                finding += f" ({bond['change']})"
            finding += f" {_alignment_and_share(bond)}"
            if bond["rule"] == "direction":
                finding += " (direction, D273)"
            if several_frozen and bond["frozen"]:
                finding += (
                    ", frozen, meets the D269 floor" if bond["eligible"] else ", frozen, below it"
                )
            findings.append(finding)
        return findings


def verify(
    record: dict,
    data: bytes,
    bonds: list[dict] | None = None,
    node_geometry: list | None = None,
    tolerance: float | None = None,
) -> dict[str, Any] | None:
    """The verdict on one Saga node output's bytes, or None when the kind has none. `bonds`
    are the bonds named to be checked in a TS; `node_geometry` and `tolerance` are for a
    single point."""
    kind = record.get("kind", "parent")
    if kind == "sp":  # D272f, A221
        return _verify_sp(record, data, node_geometry, tolerance)
    if kind == "child":
        return _OutputCheck("TS", record, data, bonds).run()
    if kind == "parent" and not frozen(record):  # D272e, D302e: a constrained one is a guess
        return _OutputCheck("minimum", record, data, bonds).run()
    return None


def _alignment_and_share(bond: dict) -> str:
    return f"alignment {bond['alignment']:.2f}, bond share {bond['bond_share']:.2f}"


def _atoms(atoms: list[int]) -> str:
    """The atom numbers as a sentence names them: "2, 1 and 3"."""
    return ", ".join(str(atom) for atom in atoms[:-1]) + f" and {atoms[-1]}"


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
