"""Automatic, non-blocking findings (docs/spec/02 §4, D19). Warnings are computed from the
records each time and never change a status."""

from dataclasses import asdict, dataclass

from sqlalchemy.orm import object_session

from chembook3d import settings as app_settings
from chembook3d.models import Calculation, CalculationType, Node, Role
from chembook3d.services import energies, geometry, levels, spin, thermo_settings

OPTIMIZATION_INCOMPLETE = "optimization-incomplete"  # system tag (D26)
FREQUENCY_TYPES = (CalculationType.FREQUENCY,)


@dataclass
class Finding:
    code: str
    message: str
    calculation_id: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


def calculation_warnings(
    calculation: Calculation, node: Node, tolerance: float | None = None, on_node: bool = False
) -> list[Finding]:
    """The calculation's own findings; `on_node` leaves out those its node does not show
    (D168: the W-CONSTRAINED of a held pre-optimization a free optimization continued)."""
    found = []
    if tolerance is None:
        tolerance = thermo_settings.tolerance(object_session(calculation))  # D252
    # D168: a pre-optimization ended where a later optimization started, not on the node.
    continued = levels.continued_by(calculation, tolerance) is not None
    if calculation.termination == "abnormal":
        found.append(Finding("W-TERM", "did not terminate normally", calculation.id))
    if calculation.parse_warnings:
        missing = ", ".join(calculation.parse_warnings)
        found.append(Finding("W-PARSE", f"not read from the file: {missing}", calculation.id))
    if calculation.type == CalculationType.FREQUENCY and calculation.result is not None:
        # D57/D95/D160's printed-G convention requires 1 atm input. Keep the reason visible
        # on the calculation and node even when no G value remains in the energy options.
        issue = energies.printed_g_pressure_issue(calculation.result.pressure)
        if issue is not None:
            found.append(Finding(issue["code"], issue["message"], calculation.id))
    if calculation.constraints and not (on_node and continued):
        # D157: a scan or an optimization held by frozen coordinates or atoms.
        held = ", ".join(calculation.constraints)
        found.append(
            Finding(
                "W-CONSTRAINED",
                f"scan or constrained job ({held}): its structure is no free stationary "
                "point and gives no geometry level",
                calculation.id,
            )
        )
    unmet = energies.not_stationary(calculation)
    if unmet is not None:
        # D158: Gaussian's check after the frequency job did not find a stationary point.
        level = levels.label(calculation.level) or "an unknown level"
        found.append(
            Finding(
                "W-FREQ-NONSTAT",
                f"the frequency job at {level} is not at a stationary point ({unmet})",
                calculation.id,
            )
        )
    contaminated = spin.contamination(calculation, node.multiplicity)
    if contaminated is not None:
        # D162: ⟨S²⟩ far from S(S+1) of the calculation's multiplicity.
        found.append(Finding("W-SPIN", spin.message(contaminated), calculation.id))
    if (
        not continued
        and levels.off_node_geometries(calculation, node, tolerance)
        and not levels.frequency_of_held(calculation, node, tolerance)
    ):
        found.append(
            Finding(
                "W-GEOM", "geometry matches none of the node's optimized geometries", calculation.id
            )
        )
    found += _link_warnings(calculation, tolerance)
    return found


def superseded(node: Node, tolerance: float) -> set[str]:
    """D299: the node's optimizations its geometry did not come from: pre-optimizations (D168),
    held ones a free optimization replaced, and those added beside it at another level (D246).
    Their own warnings stay on their rows and on the values at their levels (`energies.check`),
    never on the node. Empty while the node's geometry came from no free optimization (only held
    ones, or records made before D100): then every optimization still warns on the node."""
    if levels.node_line(node, tolerance) is None:
        return set()
    own = levels.node_geometry_optimization(node, tolerance)
    return {
        c.id
        for c in node.calculations
        if c.type in levels.OPTIMIZATION_TYPES and (own is None or c.id != own.id)
    }


def _link_warnings(calculation: Calculation, tolerance: float) -> list[Finding]:
    """D255, Q80, W-LINK: a single point or frequency job whose stored geometry no longer fits
    its coordinates (the calculation it is at ended elsewhere), or whose geometry level was set
    by hand to a level none of whose calculations ended on its coordinates. Nothing is matched
    again; the warning says the link should be looked at."""
    if calculation.type not in levels.LINKED_TYPES or not calculation.geometry:
        return []
    linked = levels.linked_source(calculation)
    if linked is not None:
        if linked.geometry and not geometry.matches(
            calculation.geometry, linked.geometry, tolerance
        ):
            where = levels.label(linked.level) or "another level"
            return [
                Finding(
                    "W-LINK",
                    f"it is taken at the geometry of the {str(linked.type).replace('_', ' ')} "
                    f"at {where}, but its coordinates are not that geometry",
                    calculation.id,
                )
            ]
        return []
    if calculation.geometry_level is None or calculation.node is None:
        return []
    # Set by hand to a level while its coordinates are another of the node's geometries.
    actual = levels.Sources(calculation.node, lambda c: c).at(calculation.geometry, tolerance)
    if actual is None or actual.level_id == calculation.geometry_level_id:
        return []
    where = levels.label(calculation.geometry_level)
    return [
        Finding(
            "W-LINK",
            f"its geometry level is set to {where}, but its coordinates are the geometry of "
            f"the {str(actual.type).replace('_', ' ')} at {levels.label(actual.level)}",
            calculation.id,
        )
    ]


def _frequency_jobs(
    node: Node, settings: app_settings.Settings | None = None
) -> list[tuple[str, Calculation]]:
    """D158: the latest frequency job at each composite level of the node, with the level's
    label, as `energies.NodeEnergies` uses them (another state's are left out, D155)."""
    if not any(c.type in FREQUENCY_TYPES for c in node.calculations):
        return []
    session = object_session(node)
    if settings is None:
        settings = thermo_settings.settings(session)  # D159: the investigation's
    found = energies.NodeEnergies(
        node, settings.qh_temperature, settings.qh_cutoff, tolerance=settings.geometry_tolerance
    )
    jobs = []
    for key, calculation in found.frequency_jobs():
        if calculation.result is None:
            continue
        if session is not None:
            label = energies.key_label(session, key)
        else:
            label = levels.label(calculation.level)
        jobs.append((label, calculation))
    return jobs


def node_warnings(node: Node, settings: app_settings.Settings | None = None) -> list[Finding]:
    """`settings`: `thermo_settings.settings(session)`, read once by a caller that asks for
    many nodes; without it they are read here."""
    found: list[Finding] = []
    calculations = list(node.calculations)
    if OPTIMIZATION_INCOMPLETE in node.tags:
        found.append(Finding("W-OPT-INC", "the optimization did not finish"))

    # D158: every frequency job the energies use (the latest per composite level) is judged
    # against the node's role, naming its level, so a good job at one level never hides a
    # wrong one at another. A job not at a stationary point is each calculation's own warning.
    frequencies = _frequency_jobs(node, settings)
    for label, frequency in frequencies:
        for issue in energies.frequency_issues(node.role, frequency, f"at {label}"):
            if issue["code"] == "W-FREQ-NONSTAT":
                continue  # every frequency job's own, below
            message = issue["message"]
            if issue["code"] == "W-IMAG-MIN":
                message = f"minimum with {message}"
            elif issue["code"] == "W-IMAG-TS":
                message = f"transition state with {message.replace(', not 1', '')} (expected 1)"
            found.append(Finding(issue["code"], message, frequency.id))

    if not frequencies and node.role == Role.TRANSITION_STATE and calculations:
        if not any(c.type in FREQUENCY_TYPES for c in calculations):
            # D154: a TS with calculations but no frequency job is not shown to be one.
            found.append(Finding("W-TS-NOFREQ", "transition state with no frequency calculation"))

    states = {(c.charge, c.multiplicity) for c in calculations if c.charge is not None}
    own = (node.charge, node.multiplicity) if node.charge is not None else None
    if own is not None and states - {own}:
        # D155: those calculations are another electronic state and give no energies here.
        listed = ", ".join(f"charge {c} mult {m}" for c, m in sorted(states - {own}, key=str))
        found.append(
            Finding(
                "W-CHG",
                f"calculations for {listed} are left out of the energies of this node "
                f"(charge {own[0]} mult {own[1]})",
            )
        )
    elif len(states) > 1:
        listed = ", ".join(f"charge {c} mult {m}" for c, m in sorted(states, key=str))
        found.append(Finding("W-CHG", f"charge or multiplicity disagree ({listed})"))

    tolerance = None
    if calculations:
        tolerance = (settings or thermo_settings.settings(object_session(node))).geometry_tolerance
    # D299: only the optimization the node's geometry came from warns on the node.
    replaced = superseded(node, tolerance) if calculations else set()
    for calculation in calculations:
        if calculation.id not in replaced:
            found += calculation_warnings(calculation, node, tolerance, on_node=True)
    return found
