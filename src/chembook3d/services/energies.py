"""Energies at one (composite level, energy type) selection (docs/spec/02 §5, FR-EN-01…09).

- A value belongs to a node at a composite level `level // geometry level` (D31). An
  optimization is at its own geometry level. A single point takes the geometry level recorded
  on it (FR-CALC-04), otherwise the node's latest optimization level; with neither, its
  geometry level is unknown. Any other calculation (a frequency job) takes the node's latest
  optimization level, or its own level when the node has no optimization (A11).
- E is the calculation's final SCF energy. H, G and G_qh add a thermal correction from the
  frequency calculation on the same node at the geometry level (EN-4, D35); there is no
  fallback to another level or type (EN-3, D27). G_qh is recomputed from that step's
  frequencies (EN-5, EN-6, `thermochem`); one atom has none and needs none (D328).
- With the 1 M standard state chosen in Settings (D95), G and G_qh of every node add
  RT ln(V_m / 1 L mol⁻¹); E and H never do. G is the file's, at its frequency job's
  temperature, so its shift is at that temperature; G_qh's is at the G_qh temperature (or an
  analysis's own) (D160). A free species with a concentration of its own is at it whatever the
  standard state (D160, `concentrations`).
- W-TEMP (D160): H and G read at a frequency job temperature other than the G_qh temperature
  (or the analysis's) are noted in the value's check; G_qh is recomputed at it, so it never is.
- Printed G at an explicit source pressure other than 1 atm is unavailable (W-PRESSURE):
  D57/D95/D160's standard-state handling assumes a 1 atm source. G_qh recomputes translation
  at 1 atm independently, so it needs no source-pressure correction.
- W-ML-THERMO (D245): H, G and G_qh whose thermal correction is from a MACE-OMOL-0 frequency
  job are noted in the value's check as approximate; the value is unchanged.
- A group node's value is its representative's; with none, it has no value (EN-7).
- D161: a counterpoise job's stored energy is its corrected total; here it counts as the
  complex's uncorrected energy (that total minus its BSSE), like every other calculation at its
  level. Only with "with BSSE" chosen (`bsse=True`, off by default) does a node with a
  counterpoise job at the composite level have that job's BSSE added to E, H, G and G_qh (the
  counterpoise correction, which raises the complex's energy).
- Values are only read from calculation results, never typed (EN-1), and are never used to
  pick nodes, representatives or pathways (EN-10).
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session, defer, object_session, selectinload, undefer

from chembook3d import settings as app_settings
from chembook3d import thermochem
from chembook3d.models import (
    Calculation,
    CalculationType,
    ConformerEquilibrium,
    GroupNode,
    InvestigationInfo,
    LevelOfTheory,
    Node,
    NodeKind,
    Role,
    Selectivity,
    Transition,
    Turnover,
)
from chembook3d.parsers import joined
from chembook3d.parsers.common import BSSE, NOT_STATIONARY
from chembook3d.services import (
    concentrations,
    energy_memo,
    history,
    levels,
    spin,
    thermo_model,
    thermo_settings,
)
from chembook3d.services import transitions as transition_service
from chembook3d.services.records import RecordError

ENERGY_TYPES = ("E", "H", "G", "G_qh")
KEY_SEPARATOR = "~"
# D160: temperatures closer than this are the same (Gaussian prints 298.150 Kelvin).
TEMPERATURE_TOLERANCE = 0.01


def same_temperature(a: float, b: float) -> bool:
    return abs(a - b) < TEMPERATURE_TOLERANCE


def temperatures_text(temperatures: list[float]) -> str:
    """ "298.15 K", "298.15 K and 353.15 K", "298.15 K, 323.15 K and 353.15 K"."""
    shown = [f"{t:g} K" for t in temperatures]
    return shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]


def distinct_temperatures(temperatures) -> list[float]:
    """The temperatures given, sorted, each only once (within TEMPERATURE_TOLERANCE)."""
    found: list[float] = []
    for t in sorted(t for t in temperatures if t is not None):
        if not found or not same_temperature(found[-1], t):
            found.append(t)
    return found


def check_text(check: dict[str, Any] | None, leave_out: tuple[str, ...] = ()) -> str | None:
    """A check's messages without the codes left out (an analysis notes W-TEMP once for all
    its values, D160); None when nothing is left."""
    if check is None:
        return None
    shown = [i["message"] for i in check.get("issues", []) if i["code"] not in leave_out]
    return "; ".join(shown) or None


@dataclass(frozen=True, order=True)
class LevelKey:
    """A composite level: the level of the energy and the level the geometry came from."""

    level_id: str
    geometry_level_id: str | None

    def encode(self) -> str:
        return f"{self.level_id}{KEY_SEPARATOR}{self.geometry_level_id or ''}"

    @classmethod
    def decode(cls, text: str) -> "LevelKey":
        level_id, separator, geometry = text.partition(KEY_SEPARATOR)
        if not separator or not level_id:
            raise RecordError(f"unknown level '{text}'")
        return cls(level_id, geometry or None)


# D251: the records that keep a composite level key, each in its `level` column, and the
# remembered view (`InvestigationInfo.view_state["level"]`). Whatever moves or removes a level
# (repairs, a level override, a playground merge and its undo) uses this one list.
LEVEL_KEY_TABLES = ("selectivities", "turnovers", "conformer_equilibria")
# Each model with the record type its history entries use.
LEVEL_KEY_MODELS = (
    (Selectivity, "selectivity"),
    (Turnover, "turnover"),
    (ConformerEquilibrium, "equilibrium"),
)


def key_level_ids(text: str | None) -> list[str]:
    """The level ids a stored composite key names (the geometry level's when there is one)."""
    if not text:
        return []
    return [part for part in str(text).split(KEY_SEPARATOR) if part]


def rekeyed(text: str | None, moved: dict[str, str]) -> str | None:
    """A stored composite key with the levels in `moved` replaced; the separator kept."""
    if not text:
        return text
    return KEY_SEPARATOR.join(moved.get(part, part) for part in str(text).split(KEY_SEPARATOR))


def rekey_saved(
    session: Session, moved: dict[str, str], source: str | None = None
) -> list[tuple[str, str]]:
    """D251: every saved selectivity, turnover and conformer equilibrium, and the remembered
    view, moved from the levels in `moved` to their replacements. With `source`, each record
    changed is in the history (the view is not a record). Returns (record type, id) of each."""
    changed: list[tuple[str, str]] = []
    for model, record_type in LEVEL_KEY_MODELS:
        for record in session.scalars(select(model)):
            new = rekeyed(record.level, moved)
            if new == record.level:
                continue
            if source is not None:
                history.record(
                    session,
                    record_type,
                    record.id,
                    "update",
                    "level",
                    record.level,
                    new,
                    source=source,
                )
            record.level = new
            changed.append((model.__tablename__, record.id))
    info = session.get(InvestigationInfo, 1)
    if info is not None and isinstance(info.view_state, dict) and info.view_state.get("level"):
        new = rekeyed(info.view_state["level"], moved)
        if new != info.view_state["level"]:
            info.view_state = {**info.view_state, "level": new}
    return changed


def unused_levels(session: Session, ids: list[str]) -> list[str]:
    """The levels among `ids` that no calculation is at, as its level or geometry level."""
    found = []
    for level_id in ids:
        used = session.scalar(
            select(Calculation.id)
            .where((Calculation.level_id == level_id) | (Calculation.geometry_level_id == level_id))
            .limit(1)
        )
        if used is None:
            found.append(level_id)
    return found


def level_gone(session: Session, key: LevelKey) -> str | None:
    """Why a saved analysis's level has no values, when the level itself is the reason: it
    is no longer in the investigation, or D251 no calculation is at it any more (a level
    override gave them another level), which otherwise reads as a quiet "No G at this level"."""
    ids = [key.level_id, *([key.geometry_level_id] if key.geometry_level_id else [])]
    if any(session.get(LevelOfTheory, level_id) is None for level_id in ids):
        return "This level of theory is no longer in the investigation."
    if unused_levels(session, ids):
        return (
            "No calculation is at this level any more: its calculations were given another "
            "level. Choose the level again."
        )
    return None


def key_label(session: Session, key: LevelKey) -> str:
    level = session.get(LevelOfTheory, key.level_id)
    if key.geometry_level_id is None:
        return f"{levels.label(level)} // unknown geometry level"
    return levels.composite_label(level, session.get(LevelOfTheory, key.geometry_level_id))


@dataclass
class Value:
    """One energy of one node or group in hartree, or None with the reason (`code` is a
    warning code such as W-NOFREQ when there is one)."""

    value: float | None
    code: str | None = None
    message: str | None = None
    energy_calculation_id: str | None = None
    thermo_calculation_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    # D154: what the frequency job at the geometry level says against the node's role (a
    # transition state without exactly one imaginary frequency, or without a frequency job; a
    # minimum with any); D158: also that job not at a stationary point, the optimization at
    # the geometry level unfinished, a calculation ended abnormally. As {"code", "message",
    # "issues"}; None when nothing.
    check: dict[str, Any] | None = None
    # D250: the frequency job `check` judged the value by (`frequency_at`), also for E, which
    # has no thermo calculation; None when the node has none. The node panel shows its count.
    check_calculation_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "code": self.code,
            "message": self.message,
            "energy_calculation_id": self.energy_calculation_id,
            "thermo_calculation_id": self.thermo_calculation_id,
            "details": self.details,
            "check": self.check,
            "check_calculation_id": self.check_calculation_id,
        }


def _order(calculation: Calculation) -> tuple:
    return (calculation.created_at, calculation.step_index or 0)


def set_aside_at(calculation: Calculation, key: LevelKey) -> bool:
    """D262d: a merge set this calculation aside at this composite level."""
    return key.encode() in (calculation.set_aside or [])


def counted(calculations: list[Calculation], key: LevelKey) -> list[Calculation]:
    """D262d, A181: the calculations that count at this composite level: those a merge did
    not set aside there, or all of them when none is left (the other node's were removed)."""
    kept = [c for c in calculations if not set_aside_at(c, key)]
    return kept or calculations


def calculation_key(
    calculation: Calculation,
    node_geometry_level_id: str | None,
    tolerance: float | None = None,
) -> LevelKey | None:
    if calculation.level_id is None:
        return None
    if calculation.type in levels.OPTIMIZATION_TYPES:
        return LevelKey(calculation.level_id, calculation.level_id)
    # D255: the calculation it is stored as being at, whose level follows an override (Q80).
    linked = levels.linked_source(calculation)
    if linked is not None:
        return LevelKey(calculation.level_id, linked.level_id)
    geometry = calculation.geometry_level_id
    node = calculation.node
    if geometry is None and node is not None:
        # D253: the shared rule (levels.Sources), as the import preview and commit apply it:
        # the optimization that ended on its geometry (D100); without coordinates (A15), or a
        # frequency job whose coordinates match none (A11), the node's geometry level.
        if tolerance is None:
            tolerance = thermo_settings.tolerance(object_session(node))
        found = levels.Sources(node, lambda c: c.level_id).source(
            calculation.type,
            calculation.geometry,
            node.geometry,
            tolerance,
            node_source=node_geometry_level_id,
        )
        geometry = found
        if geometry is None and calculation.type == CalculationType.SINGLE_POINT:
            return LevelKey(calculation.level_id, None)  # unknown until set by hand (D100)
    if geometry is None:
        if calculation.type == CalculationType.SINGLE_POINT:
            return LevelKey(calculation.level_id, None)
        geometry = calculation.level_id  # A11: taken to be at its own geometry level
    return LevelKey(calculation.level_id, geometry)


def quasi_harmonic(
    calculation: Calculation, temperature: float, cutoff: float
) -> thermochem.QuasiHarmonic:
    result = calculation.result
    single_atom = thermo_model.is_single_atom(calculation)  # D328
    if result is None or not (result.frequencies or single_atom):
        raise thermochem.NotComputable("W-NOFREQ", "the calculation has no frequencies")
    return thermochem.quasi_harmonic(
        frequencies=list(result.frequencies or []),
        scf_energy=result.energy,
        molecular_mass=result.molecular_mass,
        multiplicity=calculation.multiplicity,
        rotational_temperatures=result.rotational_temperatures,
        symmetry_number=result.symmetry_number,
        point_group=result.point_group,
        temperature=temperature,
        cutoff=cutoff,
        single_atom=single_atom,
    )


def bsse_of(calculation: Calculation | None) -> float | None:
    """D161: a counterpoise job's BSSE in hartree, as printed; None for any other job."""
    result = calculation.result if calculation is not None else None
    printed = (result.printed or {}).get(BSSE) if result is not None else None
    try:
        return float(printed) if printed is not None else None
    except ValueError:
        return None


def _state(calculation: Calculation) -> tuple[int, int | None] | None:
    """D155: a calculation's charge and multiplicity, None when the file did not say."""
    if calculation.charge is None:
        return None
    return (calculation.charge, calculation.multiplicity)


def _state_text(state: tuple[int | None, int | None]) -> str:
    return f"charge {state[0]}, multiplicity {state[1]}"


def not_stationary(calculation: Calculation) -> str | None:
    """D158: the criteria a frequency job's stationary-point check did not meet, as
    "Maximum displacement 0.000083 > 0.000060"; None when it found one or printed none."""
    result = calculation.result
    printed = (result.printed or {}).get(NOT_STATIONARY) if result is not None else None
    if not printed:
        return None
    shown = []
    for item in printed.split("; "):
        words = item.split()
        if len(words) == 5 and words[-1] == "NO":
            shown.append(f"{words[0]} {words[1].lower()} {words[2]} > {words[3]}")
        else:
            shown.append(item)
    return ", ".join(shown)


def frequency_issues(role: str, frequency: Calculation, where: str) -> list[dict[str, str]]:
    """D154, D158: a frequency job against the node's role (a transition state needs exactly
    one imaginary frequency, a minimum none) and whether it is at a stationary point. `where`
    says which level, as "at the geometry level" or "at B3LYP/def2-SVP"."""
    issues = []
    count = frequency.result.imaginary_count if frequency.result is not None else None
    if count is not None and role in (Role.TRANSITION_STATE, Role.MINIMUM):
        if count != (1 if role == Role.TRANSITION_STATE else 0):  # D154: a minimum has none
            imaginary = [f for f in frequency.result.frequencies if f < 0]
            shown = ", ".join(f"{f:.1f}" for f in imaginary)
            plural = "frequency" if count == 1 else "frequencies"
            message = f"{count} imaginary {plural} {where}"
            if role == Role.TRANSITION_STATE:
                message += ", not 1"
            issues.append(
                {
                    "code": "W-IMAG-TS" if role == Role.TRANSITION_STATE else "W-IMAG-MIN",
                    "message": f"{message} ({shown} cm⁻¹)" if shown else message,
                }
            )
    unmet = not_stationary(frequency)
    if unmet is not None:
        issues.append(
            {
                "code": "W-FREQ-NONSTAT",
                "message": f"the frequency job {where} is not at a stationary point ({unmet})",
            }
        )
    return issues


def check_of(issues: list[dict[str, str]]) -> dict[str, Any] | None:
    """D154, D158: a value's check from its issues: the first one's code, every message joined
    and each issue; None when there are none."""
    if not issues:
        return None
    return {
        "code": issues[0]["code"],
        "message": "; ".join(i["message"] for i in issues),
        "issues": issues,
    }


def printed_g_pressure_issue(pressure: float | None) -> dict[str, str] | None:
    """D57/D95/D160 assume 1 atm input; guard explicit other pressures without choosing a
    new normalization convention. Missing pressure keeps the existing input convention."""
    if pressure is None or pressure == 1.0:
        return None
    return {
        "code": "W-PRESSURE",
        "message": f"printed G is unavailable: the frequency job used {pressure:g} atm, while "
        "standard-state or concentration handling assumes 1 atm input; source-pressure "
        "conversion is not supported. G_qh is unaffected, as it is recomputed independently "
        "at 1 atm",
    }


@dataclass(frozen=True)
class Correction:
    """What a frequency job adds to E for H, G or G_qh, before any standard state, or the
    reason there is none (`code`, `message`)."""

    value: float | None
    temperature: float | None = None  # what the value is at, for its standard state (D160)
    code: str | None = None
    message: str | None = None
    qh: thermochem.QuasiHarmonic | None = None  # G_qh's terms
    # D57: the printed G correction not used, being at another pressure than 1 atm.
    refused: float | None = None


def correction_of(
    frequency: Calculation,
    energy_type: str,
    qh: Callable[[Calculation], thermochem.QuasiHarmonic],
    temperature: float,
) -> Correction:
    """The one reading of a frequency job's H, G or G_qh correction, for a node's values and an
    IRC end point's (D325). `temperature` stands in where the job printed none."""
    if energy_type == "G_qh":
        try:
            found = qh(frequency)
        except thermochem.NotComputable as exc:
            return Correction(None, code=exc.code, message=exc.message)
        return Correction(found.g_corr, found.temperature, qh=found)
    result = frequency.result
    printed = result.h_corr if energy_type == "H" else result.g_corr
    if printed is None:
        message = f"the frequency calculation has no printed {energy_type} correction"
        return Correction(None, code="W-PARSE", message=message)
    if energy_type == "G":
        issue = printed_g_pressure_issue(result.pressure)
        if issue is not None:
            return Correction(None, code=issue["code"], message=issue["message"], refused=printed)
    return Correction(printed, result.temperature or temperature)


# D245: frequency programs whose thermal corrections are approximate, with what was measured.
MACHINE_LEARNED_THERMO = {
    "MACE": "2.5 kcal/mol off DFT's on a tested Ru TS and metallacyclobutane pair",
}


def machine_learned_thermo_issue(thermo: Calculation | None) -> dict[str, str] | None:
    """D245: H, G and G_qh whose thermal correction is from a machine-learned potential's
    frequency job (MACE-OMOL-0) are approximate; noted on the value's check, never changing the
    value or any status (D19)."""
    level = thermo.level if thermo is not None else None
    if level is None or level.program not in MACHINE_LEARNED_THERMO:
        return None
    return {
        "code": "W-ML-THERMO",
        "message": f"approximate: the thermal correction is from {level.method or level.program} "
        f"frequencies ({MACHINE_LEARNED_THERMO[level.program]})",
    }


class NodeEnergies:
    """Every energy one node has, by composite level."""

    def __init__(
        self,
        node: Node,
        temperature: float,
        cutoff: float,
        standard_state: str = "1 atm",
        bsse: bool = False,
        tolerance: float | None = None,
        entry: energy_memo.Entry | None = None,
    ):
        self.node = node
        self.bsse = bsse  # D161: add a counterpoise job's BSSE at the level
        self.temperature = temperature
        self.cutoff = cutoff
        self.standard_state = standard_state
        # D160: a free species' own concentration, whatever the standard state.
        self.concentration = node.concentration if node.kind == NodeKind.SPECIES else None
        self._tolerance = tolerance
        # D257: what is kept of this node's energies between requests; its calculations are
        # read (`_sorted`) only for what is not kept.
        self._entry = entry
        self._by_key: dict[LevelKey, list[Calculation]] | None = None
        self._other_state: dict[LevelKey, tuple[int, int | None]] = {}
        self._qh: dict[str, thermochem.QuasiHarmonic | thermochem.NotComputable] = {}
        # Reads the calculations of every node lacking this kept answer (None: any) at once.
        self.reader: Callable[[Any], None] | None = None

    @property
    def by_key(self) -> dict[LevelKey, list[Calculation]]:
        if self._by_key is None:
            self._sort()
        assert self._by_key is not None
        return self._by_key

    @property
    def other_state(self) -> dict[LevelKey, tuple[int, int | None]]:
        """D155: calculations for another charge or multiplicity than the node's are another
        electronic state; they stay on the node (W-CHG) but give none of its energies."""
        if self._by_key is None:
            self._sort()
        return self._other_state

    def _sort(self) -> None:
        node = self.node
        if self.reader is not None and "calculations" in inspect(node).unloaded:
            self.reader(None)
        tolerance = self._tolerance
        if tolerance is None:
            tolerance = thermo_settings.tolerance(object_session(node))  # D252
        geometry = levels.node_geometry_level(node, tolerance)
        by_key: dict[LevelKey, list[Calculation]] = {}
        own = (node.charge, node.multiplicity) if node.charge is not None else None
        for calculation in sorted(node.calculations, key=_order):
            if calculation.type == CalculationType.OTHER and calculation.route.startswith(
                joined.ROUTE
            ):
                continue  # D137: a joined scan's energies stay on its own chart
            key = calculation_key(calculation, geometry.id if geometry else None, tolerance)
            if key is None or calculation.result is None:
                continue
            state = _state(calculation)
            if own is not None and state is not None and state != own:
                self._other_state[key] = state
                continue
            by_key.setdefault(key, []).append(calculation)
        self._by_key = by_key

    def _kept(self, name: Any, compute: Callable[[], Any]) -> Any:
        """D257: `compute()`, or what was kept of it."""
        if self._entry is None:
            return compute()
        if name in self._entry.found:
            return energy_memo.kept(self._entry.found[name])
        if self.reader is not None and "calculations" in inspect(self.node).unloaded:
            self.reader(name)
        found = compute()
        self._entry.found[name] = energy_memo.kept(found)
        return found

    def keeps(self, name: Any) -> bool:
        return name is not None and self._entry is not None and name in self._entry.found

    @property
    def kept(self) -> bool:
        """D257: whether what the energy view and options read of this node is kept."""
        return self._entry is not None and "available" in self._entry.found

    def energy(self, key: LevelKey) -> Calculation | None:
        """The latest calculation with an SCF energy at this composite level; none when they
        are for different charges or multiplicities (D155: never the latest of two states)."""
        found = [c for c in self.by_key.get(key, []) if c.result.energy is not None]
        if len({_state(c) for c in found} - {None}) > 1:
            return None
        found = counted(found, key)
        return found[-1] if found else None

    def counterpoise(self, key: LevelKey) -> Calculation | None:
        """D161: the latest counterpoise job with a BSSE at this composite level."""
        found = counted([c for c in self.by_key.get(key, []) if bsse_of(c) is not None], key)
        return found[-1] if found else None

    def _no_energy(self, key: LevelKey) -> Value:
        """Why there is no energy at this level (D155: another electronic state's)."""
        found = [c for c in self.by_key.get(key, []) if c.result.energy is not None]
        states = sorted({_state(c) for c in found} - {None}, key=str)
        if len(states) > 1:
            listed = " and ".join(_state_text(s) for s in states)
            return Value(None, "W-CHG", f"the calculations at this level are for {listed}")
        if key in self.other_state and not found:
            return Value(
                None,
                "W-CHG",
                f"the calculations at this level are for {_state_text(self.other_state[key])}, "
                f"not the node's {_state_text((self.node.charge, self.node.multiplicity))}",
            )
        return Value(None, None, "no energy at this level")

    def thermo_source(self, key: LevelKey) -> Calculation | None:
        """EN-4: the latest frequency calculation on this node at the geometry level. D262d:
        after a merge, from the same node's calculations as the energy at this level, never a
        single point of one node with the correction of the other."""
        if key.geometry_level_id is None:
            return None
        at_geometry = LevelKey(key.geometry_level_id, key.geometry_level_id)
        found = [
            c
            for c in self.by_key.get(at_geometry, [])
            if c.type == CalculationType.FREQUENCY and thermo_model.has_thermochemistry(c)
        ]
        if any(set_aside_at(c, key) for c in found):
            energy = self.energy(key)
            aside = energy is not None and set_aside_at(energy, key)
            # Only the energy's own node's (A181: set-aside ones count again together).
            found = [c for c in found if set_aside_at(c, key) == aside]
        return found[-1] if found else None

    def qh(self, calculation: Calculation) -> thermochem.QuasiHarmonic:
        if calculation.id not in self._qh:
            try:
                self._qh[calculation.id] = quasi_harmonic(
                    calculation, self.temperature, self.cutoff
                )
            except thermochem.NotComputable as exc:
                self._qh[calculation.id] = exc
        found = self._qh[calculation.id]
        if isinstance(found, thermochem.NotComputable):
            raise found
        return found

    def frequency_at(self, key: LevelKey) -> Calculation | None:
        """The frequency job a value at this composite level is judged by (D154): the one at
        its geometry level, or the node's latest when that level is not known."""
        if key.geometry_level_id is not None:
            return self.thermo_source(key)
        return next(
            (
                c
                for c in sorted(self.node.calculations, key=_order, reverse=True)
                if c.type == CalculationType.FREQUENCY and c.result is not None
            ),
            None,
        )

    def frequency_jobs(self) -> list[tuple[LevelKey, Calculation]]:
        """D158: per composite level a frequency job is at, the latest one there (the one the
        energies at that geometry level use)."""
        found: dict[LevelKey, Calculation] = {}
        for key, calculations in self.by_key.items():
            for calculation in counted(calculations, key):
                if calculation.type == CalculationType.FREQUENCY:
                    found[key] = calculation
        return list(found.items())

    def optimization_at(self, key: LevelKey) -> Calculation | None:
        """D158: the latest optimization at this composite level's geometry level."""
        if key.geometry_level_id is None:
            return None
        at_geometry = LevelKey(key.geometry_level_id, key.geometry_level_id)
        found = [c for c in self.by_key.get(at_geometry, []) if c.type in levels.OPTIMIZATION_TYPES]
        found = counted(found, at_geometry)  # D262d
        # D253: the geometry comes from a free optimization (D157); a held one at the same
        # level (a scan, a restrained pre-optimization) is only a fallback.
        free = [c for c in found if levels.is_geometry_source(c)]
        found = free or found
        return found[-1] if found else None

    def check(self, key: LevelKey, energy_type: str = "E") -> dict[str, Any] | None:
        """D154, D158: what the calculations behind this value say against using it, shown
        wherever the value is used (profiles, the table, selectivities, turnovers) and never
        changing it or any status (D19): the frequency job at the geometry level against the
        node's role, that job not at a stationary point, the optimization at the geometry
        level unfinished, and the energy calculation (and for H, G and G_qh the frequency job)
        ended abnormally or with a contaminated ⟨S²⟩ (D162), and the structure held or not the
        node's (D299, `_geometry_issues`). `code` and `message` are the
        first issue and all messages joined; `issues` lists each."""
        issues: list[dict[str, str]] = []
        frequency = self.frequency_at(key)
        if frequency is None:
            if self.node.role == Role.TRANSITION_STATE:
                issues.append(
                    {
                        "code": "W-TS-NOFREQ",
                        "message": "no frequency calculation at the geometry level shows it "
                        "is a transition state",
                    }
                )
        else:
            issues += frequency_issues(self.node.role, frequency, "at the geometry level")
        optimization = self.optimization_at(key)
        if optimization is not None and optimization.result.optimization_converged is False:
            issues.append(
                {
                    "code": "W-OPT-INC",
                    "message": "the optimization at the geometry level did not finish",
                }
            )
        source = self.energy(key)
        issues += self._geometry_issues(source, optimization)
        ended = [("energy", source)]
        if energy_type != "E" and frequency is not None and frequency is not source:
            ended.append(("frequency", frequency))
        for name, calculation in ended:
            if calculation is not None and calculation.termination == "abnormal":
                issues.append(
                    {
                        "code": "W-TERM",
                        "message": f"the {name} calculation did not terminate normally",
                    }
                )
        for name, calculation in ended:
            # D162: a contaminated ⟨S²⟩ of the calculations the value is made of.
            found = spin.contamination(calculation, self.node.multiplicity) if calculation else None
            if found is not None:
                issues.append(
                    {"code": "W-SPIN", "message": spin.message(found, f"of the {name} calculation")}
                )
        job = self.job_temperature(key) if energy_type in ("H", "G") else None
        if job is not None and not same_temperature(job, self.temperature):
            # D160: H and G are the file's, at its temperature; G_qh is at self.temperature.
            issues.append(
                {
                    "code": "W-TEMP",
                    "message": f"{energy_type} is at the frequency job's {job:g} K, not at "
                    f"{self.temperature:g} K like G_qh",
                }
            )
        if energy_type == "G" and frequency is not None:
            issue = printed_g_pressure_issue(frequency.result.pressure)
            if issue is not None:
                issues.append(issue)
        return check_of(issues)

    def _geometry_issues(
        self, source: Calculation | None, optimization: Calculation | None
    ) -> list[dict[str, str]]:
        """D299: an optimization's W-CONSTRAINED and W-GEOM warn on the node only when its
        geometry is the node's; otherwise they are said here, on the values at its level: the
        structure the value is at was held (D157), or is none of the node's optimized
        geometries (a pre-optimization a free optimization continued is not, D168)."""
        issues: list[dict[str, str]] = []
        held = next(
            (
                c
                for c in (source, optimization)
                if c is not None and c.type in levels.OPTIMIZATION_TYPES and c.constraints
            ),
            None,
        )
        if held is not None:
            issues.append(
                {
                    "code": "W-CONSTRAINED",
                    "message": "the structure at this level is from a scan or constrained job "
                    f"({', '.join(held.constraints)}), no free stationary point",
                }
            )
        if source is not None and source.geometry:
            tolerance = self._tolerance
            if tolerance is None:
                tolerance = thermo_settings.tolerance(object_session(self.node))
            if levels.off_node_geometries(source, self.node, tolerance) and (
                levels.continued_by(source, tolerance) is None
            ):
                issues.append(
                    {
                        "code": "W-GEOM",
                        "message": "the energy calculation's geometry matches none of the "
                        "node's optimized geometries",
                    }
                )
        return issues

    def thermo_of(self, key: LevelKey) -> thermo_model.Thermo | None:
        """D163: the model and scale factor of the frequency job this node's H, G and G_qh at
        this composite level are made from; None when it has no energy or no such job."""
        return self._kept(("thermo_of", key), lambda: self._thermo_of(key))

    def _thermo_of(self, key: LevelKey) -> thermo_model.Thermo | None:
        if self.energy(key) is None:
            return None
        return thermo_model.of(self.thermo_source(key))

    def job_temperature(self, key: LevelKey) -> float | None:
        """D160: the temperature of the frequency job H and G at this level are read from."""
        return self._kept(("job_temperature", key), lambda: self._job_temperature(key))

    def _job_temperature(self, key: LevelKey) -> float | None:
        thermo = self.thermo_source(key)
        return thermo.result.temperature if thermo is not None else None

    def has_counterpoise(self, key: LevelKey) -> bool:
        """D161: whether a counterpoise job has a BSSE at this composite level."""
        return self._kept(("counterpoise", key), lambda: self.counterpoise(key) is not None)

    def value(self, key: LevelKey, energy_type: str) -> Value:
        return self._kept(("value", key, energy_type), lambda: self._checked(key, energy_type))

    def _checked(self, key: LevelKey, energy_type: str) -> Value:
        found = self._value(key, energy_type)
        check = self.check(key, energy_type)
        if energy_type != "E" and found.value is not None:
            # D245: after the check's other issues, and only on a value there is.
            note = machine_learned_thermo_issue(self.thermo_source(key))
            if note is not None:
                check = check_of([*(check["issues"] if check else []), note])
        found.check = check
        frequency = self.frequency_at(key)
        found.check_calculation_id = frequency.id if frequency is not None else None
        return found

    def _value(self, key: LevelKey, energy_type: str) -> Value:
        found = self._value_before_bsse(key, energy_type)
        counterpoise = self.counterpoise(key)
        if counterpoise is None or found.value is None:
            return found
        # D161: the counterpoise job's BSSE at this level, added (the correction) only if chosen.
        bsse = bsse_of(counterpoise)
        found.details = {
            **found.details,
            "bsse": bsse,
            "bsse_calculation_id": counterpoise.id,
            "bsse_applied": self.bsse,
        }
        if self.bsse:
            found.value += bsse
        return found

    def _value_before_bsse(self, key: LevelKey, energy_type: str) -> Value:
        source = self.energy(key)
        if source is None:
            return self._no_energy(key)
        energy = source.result.energy
        if bsse_of(source) is not None:
            energy -= bsse_of(source)  # D161: the complex's uncorrected energy
        if energy_type == "E":
            return Value(energy, energy_calculation_id=source.id)
        if key.geometry_level_id is None:
            return Value(
                None,
                "W-NOFREQ",
                "the geometry level of this single point is not known",
                source.id,
            )
        thermo = self.thermo_source(key)
        if thermo is None:
            return Value(
                None,
                "W-NOFREQ",
                "no frequency calculation at the geometry level",
                source.id,
            )
        if None not in (_state(source), _state(thermo)) and _state(source) != _state(thermo):
            # D155: only for a node whose own state is not known; otherwise both match it.
            return Value(
                None,
                "W-CHG",
                f"the energy is for {_state_text(_state(source))} and the frequency calculation "
                f"for {_state_text(_state(thermo))}",
                source.id,
                thermo.id,
            )
        result = thermo.result
        details: dict[str, Any] = {
            "job_temperature": result.temperature,
            "job_pressure": result.pressure,
        }
        model = thermo_model.of(thermo)
        if model is not None:
            # D163: the printed G's model and the frequency scale factor behind the value.
            details["thermo"] = model.as_dict()
        found = correction_of(thermo, energy_type, self.qh, self.temperature)
        if found.value is None:
            if found.refused is not None:
                # Keep the source correction and pressure accessible, but never label or
                # shift this value as though it were the 1 atm input D57/D95 require.
                details["printed_correction"] = found.refused
            return Value(None, found.code, found.message, source.id, thermo.id, details)
        if found.qh is None:
            correction = found.value
            if energy_type == "G":
                # D160: the file's G is at its job temperature, and so is its 1 M shift.
                correction += self._standard_state(details, found.temperature)
            return Value(energy + correction, None, None, source.id, thermo.id, details)
        qh = found.qh
        details.update(
            temperature=qh.temperature,
            cutoff=qh.cutoff,
            correction=qh.g_corr,
            printed_correction=result.g_corr,
            raised_modes=qh.raised_modes,
            imaginary_excluded=qh.imaginary_excluded,
        )
        shift = self._standard_state(details, qh.temperature)
        return Value(energy + qh.g_corr + shift, None, None, source.id, thermo.id, details)

    def _standard_state(self, details: dict[str, Any], temperature: float) -> float:
        """D95: the 1 atm → 1 M shift of a free energy (0 at 1 atm), noted in `details`, at the
        temperature of the value (D160). A free species with its own concentration is at it:
        the 1 M shift plus RT ln(c / 1 M) (D160)."""
        if self.concentration is not None:
            shift = concentrations.correction(temperature, self.concentration)
            details.update(
                standard_state=concentrations.describe(self.concentration),
                concentration=self.concentration,
                standard_state_correction=shift,
                standard_state_temperature=temperature,
            )
            return shift
        if self.standard_state != "1 M":
            return 0.0
        shift = thermochem.standard_state_correction(temperature)
        details.update(
            standard_state="1 M",
            standard_state_correction=shift,
            standard_state_temperature=temperature,
        )
        return shift

    def available(self) -> dict[LevelKey, set[str]]:
        return self._kept("available", self._available)

    def _available(self) -> dict[LevelKey, set[str]]:
        found: dict[LevelKey, set[str]] = {}
        for key in self.by_key:
            if self.energy(key) is None:
                continue
            types = found.setdefault(key, set())
            for energy_type in ENERGY_TYPES:
                if self.value(key, energy_type).value is not None:
                    types.add(energy_type)
        return found


class Energies:
    """Energies of every node and group in the investigation, for one request."""

    def __init__(
        self,
        session: Session,
        settings: app_settings.Settings | None = None,
        temperature: float | None = None,
        bsse: bool = False,
    ):
        """`temperature` overrides the G_qh temperature setting (a selectivity's own, S4); it
        is also the temperature of the 1 M standard state (D95). The settings are the
        investigation's (D159). `bsse` adds each node's counterpoise BSSE at the level
        (D161, off by default)."""
        settings = settings or thermo_settings.settings(session)
        self.session = session
        self.bsse = bsse
        self.temperature = settings.qh_temperature if temperature is None else temperature
        self.cutoff = settings.qh_cutoff
        self.standard_state = settings.standard_state
        tolerance = settings.geometry_tolerance  # read once, not once per node
        # D257: the nodes' energies kept since their last change; only the other nodes'
        # calculations are read, all in one query.
        memo = energy_memo.memo_of(session)
        kept = (self.temperature, self.cutoff, self.standard_state, bsse, tolerance)
        self.nodes = {}
        # A node's geometry is read with its calculations, only where they are read.
        for n in session.scalars(select(Node).options(defer(Node.geometry))):
            entry = memo.entry(session, n.id, kept) if memo is not None else None
            self.nodes[n.id] = NodeEnergies(
                n, self.temperature, self.cutoff, self.standard_state, bsse, tolerance, entry
            )
            self.nodes[n.id].reader = self._read_rest
        self._read_calculations([n for n in self.nodes.values() if not n.kept])
        self.groups = {g.id: g for g in session.scalars(select(GroupNode))}
        self._models: dict[LevelKey, dict[str, thermo_model.Thermo]] = {}  # D163
        self._kinds: dict[tuple[LevelKey, str], tuple[set[float], list[thermo_model.Thermo]]] = {}
        self._transitions: list[Transition] | None = None

    def _read_calculations(self, nodes: list[NodeEnergies]) -> None:
        """The nodes' calculations, results and geometries, in one query rather than one per
        node (the identity map fills the nodes already read)."""
        ids = [n.node.id for n in nodes]
        for chunk in range(0, len(ids), 500):  # SQLite's limit on bound parameters
            self.session.scalars(
                select(Node)
                .where(Node.id.in_(ids[chunk : chunk + 500]))
                .options(
                    undefer(Node.geometry),
                    selectinload(Node.calculations).selectinload(Calculation.result),
                )
            ).all()

    def _read_rest(self, name: Any) -> None:
        """D257: a kept node lacks an answer (`name`, or None for anything): read the
        calculations of every node that lacks it too, at once rather than node by node."""
        self._read_calculations(
            [
                n
                for n in self.nodes.values()
                if "calculations" in inspect(n.node).unloaded and not n.keeps(name)
            ]
        )

    def transitions(self) -> list[Transition]:
        """Every transition with its species, listed once for the request (the energy view
        reads them for its edges and again for its notes, the read-only copy per level)."""
        if self._transitions is None:
            self._transitions = transition_service.list_transitions(self.session)
        return self._transitions

    def options(self) -> list[dict[str, Any]]:
        """FR-EN-01: composite levels with the energy types that have at least one value, and
        (D160) the temperatures of the frequency jobs H and G there are read at."""
        found: dict[LevelKey, set[str]] = {}
        bsse: set[LevelKey] = set()  # D161: levels where a node has a counterpoise BSSE
        temperatures: dict[LevelKey, set[float]] = {}
        for node in self.nodes.values():
            for key, types in node.available().items():
                found.setdefault(key, set()).update(types)
                if node.has_counterpoise(key):
                    bsse.add(key)
                job = node.job_temperature(key) if "G" in types or "H" in types else None
                if job is not None:
                    temperatures.setdefault(key, set()).add(job)
        listed = [
            {
                "key": key.encode(),
                "label": key_label(self.session, key),
                "types": [t for t in ENERGY_TYPES if t in types],
                "bsse": key in bsse,
                "job_temperatures": distinct_temperatures(temperatures.get(key, ())),
                # D163: the models of the printed G there, as "Gaussian's RRHO"
                "g_models": self.g_models(key),
            }
            for key, types in found.items()
        ]
        return sorted(listed, key=lambda o: o["label"])

    def temperature_note(self, temperatures: list[float], energy_type: str) -> dict | None:
        """D160: W-TEMP where H or G values read at different job temperatures, or at one other
        than the G_qh temperature, meet in one view; None otherwise."""
        if energy_type not in ("H", "G") or not temperatures:
            return None
        if len(temperatures) == 1 and same_temperature(temperatures[0], self.temperature):
            return None
        if len(temperatures) > 1:
            message = (
                f"{energy_type} values here come from frequency jobs at "
                f"{temperatures_text(temperatures)}"
            )
        else:
            message = f"{energy_type} values here are at the frequency jobs' {temperatures[0]:g} K"
        message += f"; G_qh is at {self.temperature:g} K"
        return {"code": "W-TEMP", "message": message}

    def value(self, record_id: str, key: LevelKey, energy_type: str) -> Value:
        if energy_type not in ENERGY_TYPES:
            raise RecordError(f"unknown energy type '{energy_type}'")
        if record_id in self.nodes:
            found = self.nodes[record_id].value(key, energy_type)
            return self._mixed(found, record_id, key, energy_type)
        group = self.groups.get(record_id)
        if group is None:
            raise RecordError("not a node or group node")
        if group.representative_id is None or group.representative_id not in self.nodes:
            return Value(None, None, "the group has no representative (EN-7)")
        found = self.nodes[group.representative_id].value(key, energy_type)
        found.details = {**found.details, "representative_id": group.representative_id}
        return self._mixed(found, group.representative_id, key, energy_type)

    def thermo_models(self, key: LevelKey) -> dict[str, thermo_model.Thermo]:
        """D163: per node with an energy and a frequency job at this composite level, that
        job's G model and scale factor."""
        if key not in self._models:
            found = {}
            for node_id, node in self.nodes.items():
                model = node.thermo_of(key)
                if model is not None:
                    found[node_id] = model
            self._models[key] = found
        return self._models[key]

    def mixing(self, node_id: str, key: LevelKey, energy_type: str) -> list[dict[str, str]]:
        """D163: W-SCALE when this node's H, G or G_qh at the level comes from frequencies
        scaled otherwise than another node's there, and W-G-MODEL when its printed G comes from
        another thermochemistry model than another node's there. "There" is the composite level
        across the investigation: what the energy view, a profile, the table and the analyses
        compare at once."""
        if energy_type == "E":
            return []
        models = self.thermo_models(key)
        mine = models.get(node_id)
        if mine is None or mine.single_atom:  # D328: neither matters for one atom
            return []
        # Compared with the few distinct scales and models at the level, not with every other
        # node: that was each node against all the others, 90,000 comparisons for 300 nodes.
        # The node's own scale and model are never "different", so it needs no leaving out.
        scales_there, models_there = self._kinds_at(key, energy_type)
        issues = []
        own = mine.scale_for(energy_type)
        scales = [s for s in scales_there if not thermo_model.same_scale(s, own)]
        if scales:
            issues.append(thermo_model.scale_issue(own, scales, energy_type))
        if energy_type == "G":
            different = [m for m in models_there if m.model != mine.model]
            if different:
                issues.append(thermo_model.model_issue(mine, different))
        return issues

    def _kinds_at(
        self, key: LevelKey, energy_type: str
    ) -> tuple[set[float], list[thermo_model.Thermo]]:
        """The distinct scale factors behind `energy_type` at the level, and one model of each
        distinct (model, label) there: all `mixing` needs to know of the other nodes."""
        found = self._kinds.get((key, energy_type))
        if found is None:
            scales: set[float] = set()
            kinds: dict[tuple[str | None, str], thermo_model.Thermo] = {}
            for model in self.thermo_models(key).values():
                if model.single_atom:
                    continue  # D328
                scales.add(model.scale_for(energy_type))
                kinds.setdefault((model.model, model.model_label), model)
            found = self._kinds[(key, energy_type)] = (scales, list(kinds.values()))
        return found

    def g_models(self, key: LevelKey) -> list[str]:
        """D163: the models of the printed G at this composite level, as "Gaussian's RRHO"."""
        return sorted({m.model_label for m in self.thermo_models(key).values()})

    def _mixed(self, found: Value, node_id: str, key: LevelKey, energy_type: str) -> Value:
        """D163: the value with W-SCALE and W-G-MODEL added to its check (D154)."""
        if found.value is None:
            return found
        issues = self.mixing(node_id, key, energy_type)
        if issues:
            found.check = check_of([*((found.check or {}).get("issues") or []), *issues])
        return found
