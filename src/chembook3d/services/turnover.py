"""Turnover (D86, FR-TOF-01…05): the TOF of a closed catalytic cycle from the energetic-span
model (Kozuch and Shaik, Acc. Chem. Res. 2011, 44, 101).

- A turnover is one closed pathway (A13): its last node returns to an earlier one. The cycle
  runs from that node round to it again; points before it (an activation, say) are left out.
- Every point is valued at one composite level and energy type, with no fallback (EN-3, D27),
  relative to the cycle's first node and balanced by the free species along the way (D69), so
  the closing point is the reaction energy ΔG_r. One point without a value makes it n/a.
- TOF = (k_BT/h)·(e^(−ΔG_r/RT) − 1) / Σ_ij e^((T_i − I_j − δG'_ij)/RT), with δG'_ij = ΔG_r
  when TS i comes after intermediate j in the cycle and 0 otherwise. The degree of TOF control
  of each TS and intermediate is its share of that sum.
- The energetic span δE is the largest T_i − I_j (plus ΔG_r when TS i comes before
  intermediate j), and the TDTS and TDI are that pair (D328). With states close in energy
  each need not be the one with the largest degree of control.
- A point is a TS when its node (or a group's representative, EN-7) is marked as one; every
  other point is an intermediate. A "no TS" connection (D53) adds no barrier, so the TOF is
  an upper bound there, and the result says so.
- G_qh is recomputed at the turnover's temperature (as S4). The app never picks the pathway
  from energies (X5), and the result says what was computed, not whether it is right (X6).
"""

import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from chembook3d import settings as app_settings
from chembook3d.models import GroupNode, Node, NodeKind, Role, Turnover
from chembook3d.services import history, pathways, thermo_settings
from chembook3d.services import species as species_service
from chembook3d.services import transitions as transition_service
from chembook3d.services.energies import (
    ENERGY_TYPES,
    Energies,
    LevelKey,
    check_text,
    distinct_temperatures,
    key_label,
    level_gone,
    same_temperature,
    temperatures_text,
)
from chembook3d.services.records import RecordError, get, number_value, text_value, unique_name
from chembook3d.units import K_OVER_H, R_HARTREE

FIELDS = ("name", "path", "level", "energy_type", "temperature", "compare_id", "notes")


def list_all(session: Session) -> list[Turnover]:
    return list(session.scalars(select(Turnover).order_by(Turnover.seq)))


def _snapshot(turnover: Turnover) -> dict[str, Any]:
    return {field: getattr(turnover, field) for field in FIELDS}


def _path(session: Session, value: Any) -> list[str]:
    """T1: a closed pathway along existing transitions, or none yet."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise RecordError("the pathway must be a list of node and group ids")
    if not value:
        return []
    for record_id in value:
        node = session.get(Node, record_id)
        if node is not None and node.kind != NodeKind.NODE:
            raise RecordError("a free species cannot be a point of the cycle")
    pathways.resolve(session, value)
    if not pathways.closed(value):
        raise RecordError(
            "A turnover needs a closed cycle: a pathway whose last node returns to an earlier "
            "one (A13)"
        )
    return list(value)


def _field(session: Session, turnover: Turnover, field: str, value: Any) -> Any:
    if field == "name":
        return unique_name(session, Turnover, value, "a turnover", turnover.id)
    if field == "path":
        return _path(session, value)
    if field == "level":
        if value is None:
            return None
        LevelKey.decode(text_value("level", value))
        return value
    if field == "energy_type":
        if value not in ENERGY_TYPES:
            raise RecordError(f"unknown energy type '{value}'")
        return value
    if field == "temperature":
        if value is None:
            return None
        temperature = number_value("temperature", value)
        if temperature <= 0:
            raise RecordError("the temperature must be above zero")
        return temperature
    if field == "compare_id":
        if value is None:
            return None
        other = get(session, Turnover, text_value("compare_id", value), "Turnover")
        if other.id == turnover.id:
            raise RecordError("a turnover cannot be compared with itself")
        return other.id
    if field == "notes":
        return text_value("notes", value)
    raise RecordError(f"'{field}' cannot be edited")


def create(session: Session, fields: dict[str, Any]) -> Turnover:
    turnover = Turnover(name=unique_name(session, Turnover, fields.get("name", ""), "a turnover"))
    session.add(turnover)
    session.flush()
    for field, value in fields.items():
        setattr(turnover, field, _field(session, turnover, field, value))
    session.flush()
    history.record(session, "turnover", turnover.id, "create", new=_snapshot(turnover))
    return turnover


def update(session: Session, turnover_id: str, changes: dict[str, Any]) -> Turnover:
    """Every changed field is one history entry (as S7)."""
    turnover = get(session, Turnover, turnover_id, "Turnover")
    for field, value in changes.items():
        old = getattr(turnover, field, None)
        new = _field(session, turnover, field, value)
        setattr(turnover, field, new)
        if old != new:
            history.record(session, "turnover", turnover.id, "update", field, old, new)
    session.flush()
    return turnover


def delete(session: Session, turnover_id: str) -> None:
    turnover = get(session, Turnover, turnover_id, "Turnover")
    history.record(session, "turnover", turnover.id, "delete", old=_snapshot(turnover))
    session.delete(turnover)
    session.flush()


# ---------- the result (T1–T5) ----------


def _log_sum(exponents: list[float]) -> float:
    """ln Σ e^x, written so that no term overflows."""
    top = max(exponents)
    return top + math.log(sum(math.exp(x - top) for x in exponents))


def _exp(x: float) -> float:
    return math.inf if x > 709 else math.exp(x)


def _role(session: Session, point: dict[str, Any]) -> str | None:
    """The role of a point's node, or of a group's representative (EN-7)."""
    if point["kind"] == "node":
        return session.get(Node, point["id"]).role
    group = session.get(GroupNode, point["id"])
    representative = session.get(Node, group.representative_id) if group.representative_id else None
    return representative.role if representative else None


def span_model(
    values: list[float], is_ts: list[bool], reaction: float, temperature: float
) -> dict[str, Any]:
    """T2: the energetic-span model for the states of one cycle in order (hartree, relative to
    the first) and the reaction energy ΔG_r (the first state one turnover later). `tdts` and
    `tdi` are the pair with the largest energetic span, the first one on a tie (D328)."""
    rt = R_HARTREE * temperature
    states = range(len(values))
    tss = [i for i in states if is_ts[i]]
    intermediates = [j for j in states if not is_ts[j]]
    exponent = {
        (i, j): (values[i] - values[j] - (reaction if i > j else 0.0)) / rt
        for i in tss
        for j in intermediates
    }
    total = _log_sum(list(exponent.values()))
    control = [0.0 for _ in states]
    for i in tss:
        control[i] = math.exp(_log_sum([exponent[i, j] for j in intermediates]) - total)
    for j in intermediates:
        control[j] = math.exp(_log_sum([exponent[i, j] for i in tss]) - total)
    # D328: the pair with the largest term, so δE is the span that limits the TOF; the TS and
    # the intermediate of largest control can belong to two different pairs.
    tdts, tdi = max(exponent, key=lambda pair: exponent[pair])
    span = values[tdts] - values[tdi] + (reaction if tdts < tdi else 0.0)
    # (e^x − 1) with x = −ΔG_r/RT, in logs so a very exergonic cycle does not overflow.
    x = -reaction / rt
    prefactor = K_OVER_H * temperature
    if x > 0:
        tof = prefactor * _exp(x + math.log1p(-math.exp(-x)) - total)
    elif x < 0:
        tof = -prefactor * _exp(math.log(-math.expm1(x)) - total)
    else:
        tof = 0.0
    return {
        "tof": tof,
        "tof_span": prefactor * _exp(-span / rt),
        "span": span,
        "control": control,
        "tdts": tdts,
        "tdi": tdi,
    }


def _table(found: dict[str, Any], points: list[dict[str, Any]], unit: str) -> dict[str, Any]:
    """T4: one row per state of the cycle and one for its closing point, already formatted so
    the screen and the CSV show the same text (as T-EN-08)."""
    columns = [
        "Label",
        "Kind",
        "Step",
        "Level",
        "Free species",
        f"Δ{found['energy_type']} ({unit})",
        "Degree of TOF control (%)",
        "Determining",
    ]
    rows = []
    for index, point in enumerate(points):
        closing = index == len(points) - 1
        state = None if closing else found["points"][index]
        determining = ""
        if state is not None and index == found["tdts"]:
            determining = "TDTS"
        elif state is not None and index == found["tdi"]:
            determining = "TDI"
        rows.append(
            [
                point["label"] + (" (cycle closed)" if closing else ""),
                "" if closing else ("TS" if state["is_ts"] else "intermediate"),
                point["step_name"] or "",
                found["level_label"],
                species_service.text(point["species"]),
                pathways.relative_text(point["relative"], unit),
                "" if closing else f"{100.0 * state['control']:.1f}",
                determining,
            ]
        )
    return {"columns": columns, "rows": rows}


def _empty_result(
    turnover: Turnover, settings: app_settings.Settings, temperature: float
) -> dict[str, Any]:
    """The result before anything is computed; what stays empty could not be."""
    return {
        "status": "ok",
        "message": None,
        "level": turnover.level,
        "level_label": None,
        "energy_type": turnover.energy_type,
        "temperature": temperature,
        "temperature_from_settings": turnover.temperature is None,
        "cutoff": settings.qh_cutoff,
        "standard_state": settings.standard_state,
        "job_temperatures": [],  # D160: of the frequency jobs H and G are read from
        "unit": settings.energy_unit,
        "cycle": [],  # ids from the closing node round to it again
        "points": [],  # one per state of the cycle (the closing repeat left out)
        "reaction": None,
        "tof": None,
        "tof_span": None,
        "span": None,
        "tdts": None,  # index into points
        "tdi": None,
        "profile": None,
        "table": None,
        "comparison": None,
        "notes": [],
    }


def _problem_with_path(session: Session, path: list[str]) -> tuple[str, str] | None:
    """The status and message when the pathway is not a closed cycle that is still there, or
    None."""
    if not path:
        return (
            "incomplete",
            "Choose a closed pathway: take a branch's, or use “Turnover” on a closed pathway "
            "in the energy drawer.",
        )
    for record_id in path:
        if session.get(Node, record_id) is None and session.get(GroupNode, record_id) is None:
            return "refused", "A node on the pathway was deleted; choose the pathway again."
    try:
        pathways.resolve(session, path)
    except RecordError as error:
        return "refused", f"{error}. Choose the pathway again."
    if not pathways.closed(path):
        return "refused", "The pathway does not close a cycle (A13)."
    return None


def _cycle_of(session: Session, path: list[str], notes: list[str]) -> list[str]:
    """The part of a closed pathway that goes round: from the node it returns to, to that node
    again. The points before it are named in a note."""
    start = path.index(path[-1])
    if start > 0:
        before = [transition_service.endpoint(session, record_id) for record_id in path[:start]]
        names = ", ".join(f"“{end.label or 'Untitled node'}”" for end in before)
        notes.append(f"{names} come before the cycle closes and are left out.")
    return path[start:]


def _states_of(
    session: Session, points: list[dict[str, Any]], notes: list[str]
) -> list[dict[str, Any]]:
    """The states of the cycle, one for every point but the closing one, which is the first
    state again."""
    states = []
    for point in points[:-1]:
        role = _role(session, point)
        states.append(
            {
                "id": point["id"],
                "label": point["label"],
                "kind": point["kind"],
                "is_ts": role == Role.TRANSITION_STATE,
                "relative": point["relative"],
                "control": None,
                "check": point["check"],
            }
        )
        # D154: what the frequency job says against the node's role. D160: a job at another
        # temperature (W-TEMP) is noted once for every point, by `_note_energy_type`.
        shown = check_text(point["check"], ("W-TEMP",))
        if shown is not None:
            notes.append(f"“{point['label']}”: {shown}.")
        if role == Role.UNSPECIFIED:
            notes.append(
                f"“{point['label']}” is not marked as a minimum or a transition state; it "
                "counts as an intermediate."
            )
    return states


def _why_no_value(point: dict[str, Any]) -> str:
    """Why a point of the cycle has no energy relative to the first one."""
    if point["value"] is None:
        reason = point["message"]
    elif point["mismatch"]:
        # D221, W-COMPARE: not the atoms or the charge of the cycle's first node.
        reason = f"not the atoms or charge of the cycle's first node: {point['mismatch']}"
    else:
        reason = point["species_message"]
    return reason or "no value"


def _points_without_value(points: list[dict[str, Any]]) -> list[str]:
    """The points without a relative energy, each with the reason. The closing point is the
    first one again, so what both lack is listed once."""
    missing = []
    for point in points:
        if point["relative"] is None:
            entry = f"“{point['label']}” ({_why_no_value(point)})"
            if entry not in missing:
                missing.append(entry)
    return missing


def _job_temperatures(points: list[dict[str, Any]]) -> list[float]:
    """D160: the temperatures of the frequency jobs behind the points that have a value."""
    return distinct_temperatures(
        point["details"].get("job_temperature") for point in points if point["relative"] is not None
    )


def _note_direct_steps(
    segments: list[dict[str, Any]], points: list[dict[str, Any]], notes: list[str]
) -> None:
    """D53: a step drawn without a TS has no barrier in the model, which makes the TOF an upper
    bound. Name each."""
    steps = zip(points, points[1:], strict=False)
    for segment, (start, end) in zip(segments, steps, strict=True):
        if segment["direct"]:
            notes.append(
                f"“{start['label']}” → “{end['label']}” has no TS (D53): it adds no barrier, so "
                "the TOF is an upper bound."
            )


def _note_energy_type(
    energy_type: str, job_temperatures: list[float], temperature: float, notes: list[str]
) -> None:
    """Note what the energy type leaves out: E the thermal correction, H and G the turnover's
    own temperature when the frequency jobs ran at another one."""
    if energy_type == "E":
        notes.append("E is the electronic energy, with no thermal correction.")
    elif energy_type in ("H", "G"):
        other = [t for t in job_temperatures if not same_temperature(t, temperature)]
        if other:
            notes.append(
                f"W-TEMP: {energy_type} is read from the files at the job "
                f"temperature ({temperatures_text(other)}); only the rate expression uses "
                f"{temperature:g} K. G_qh is recomputed at {temperature:g} K."
            )


def _problem_with_states(states: list[dict[str, Any]]) -> str | None:
    """Why the energetic span is not defined for these states, or None: it needs both a TS and
    an intermediate."""
    if not any(state["is_ts"] for state in states):
        return (
            "The cycle has no transition state, so its energetic span is not defined. Mark the "
            "TSs on the cycle as transition states."
        )
    if all(state["is_ts"] for state in states):
        return "The cycle has no intermediate, only transition states."
    return None


def _add_turnover_frequency(found: dict[str, Any], reaction: float) -> None:
    """The energetic-span model's TOF, span and determining states for the cycle in `found`,
    and the degree of control of each of its states."""
    states = found["points"]
    found["reaction"] = reaction
    model = span_model(
        [state["relative"] for state in states],
        [state["is_ts"] for state in states],
        reaction,
        found["temperature"],
    )
    for state, control in zip(states, model["control"], strict=True):
        state["control"] = control
    for field in ("tof", "tof_span", "span", "tdts", "tdi"):
        found[field] = model[field]
    if reaction >= 0:
        size = "zero" if reaction == 0 else "negative (the reverse cycle runs)"
        found["notes"].append(
            "ΔG_r is not negative, so the cycle as drawn does not turn over forward: the TOF is "
            f"{size}."
        )


def result(
    session: Session,
    turnover: Turnover,
    settings: app_settings.Settings | None = None,
    *,
    compare: bool = True,
) -> dict[str, Any]:
    """The TOF of a saved turnover with the states that control it, and unless `compare` is
    False beside the turnover it is compared with. When it cannot be computed, "status" is
    "incomplete", "refused" or "n/a", "message" says why and the rest holds what was found
    until then."""
    settings = settings or thermo_settings.settings(session)  # D159: the investigation's
    temperature = turnover.temperature or settings.qh_temperature
    energy_type = turnover.energy_type
    found = _empty_result(turnover, settings, temperature)
    notes: list[str] = found["notes"]

    def stop(status: str, message: str) -> dict[str, Any]:
        found["status"] = status
        found["message"] = message
        return found

    path = list(turnover.path)
    problem = _problem_with_path(session, path)
    if problem is not None:
        return stop(*problem)
    cycle = _cycle_of(session, path, notes)
    found["cycle"] = cycle
    if turnover.level is None:
        return stop("incomplete", "Choose a level of theory.")
    key = LevelKey.decode(turnover.level)
    gone = level_gone(session, key)  # D251: also a level no calculation is at any more
    if gone is not None:
        return stop("n/a", gone)
    found["level_label"] = key_label(session, key)

    # T1: one level and type, no fallback, relative to the cycle's first node and balanced
    # by the free species along the cycle (D69), so the closing point is ΔG_r.
    energies = Energies(session, settings, temperature=temperature)
    data = pathways.profiles(session, [cycle], cycle[0], key, energy_type, energies=energies)
    found["profile"] = data
    points = data["profiles"][0]["points"]
    segments = data["profiles"][0]["segments"]
    found["points"] = _states_of(session, points, notes)
    if energy_type in ("H", "G"):
        found["job_temperatures"] = _job_temperatures(points)
    # D160: free species at 1 atm in a solvation model.
    notes.extend(note["message"] for note in data["notes"] if note["code"] == "W-STDSTATE")
    if data["reference_value"] is None:
        first = points[0]
        reason = first["message"] or "no value"
        return stop("n/a", f"No {energy_type} at this level for “{first['label']}” ({reason}).")
    missing = _points_without_value(points)
    if missing:
        return stop("n/a", f"No {energy_type} at this level for {', '.join(missing)}.")
    _note_direct_steps(segments, points, notes)
    _note_energy_type(energy_type, found["job_temperatures"], temperature, notes)

    refused = _problem_with_states(found["points"])
    if refused:
        return stop("refused", refused)
    _add_turnover_frequency(found, reaction=points[-1]["relative"])
    found["table"] = _table(found, points, settings.energy_unit)
    if compare and turnover.compare_id is not None:
        other = session.get(Turnover, turnover.compare_id)
        found["comparison"] = _compare(session, found, other, settings)
    return found


def _compare(
    session: Session, found: dict[str, Any], other: Turnover, settings: app_settings.Settings
) -> dict[str, Any]:
    """T5: the TOF ratio of two cycles read as a selectivity: this one's share, and the
    effective ΔΔG‡ = RT ln(TOF_this / TOF_other)."""
    theirs = result(session, other, settings, compare=False)
    comparison: dict[str, Any] = {
        "id": other.id,
        "name": other.name,
        "tof": theirs["tof"],
        "ratio": None,
        "percent": None,
        "ddg": None,
        "message": None,
    }
    if theirs["status"] != "ok":
        comparison["message"] = f"“{other.name}” has no result: {theirs['message']}"
        return comparison
    same = (
        theirs["level"] == found["level"]
        and theirs["energy_type"] == found["energy_type"]
        and abs(theirs["temperature"] - found["temperature"]) < 1e-9
    )
    if not same:
        comparison["message"] = (
            f"“{other.name}” is at another level of theory, energy type or temperature; "
            "turnovers are compared only at the same ones (EN-3)."
        )
        return comparison
    mine, yours = found["tof"], theirs["tof"]
    if not (mine > 0 and yours > 0 and math.isfinite(mine) and math.isfinite(yours)):
        comparison["message"] = "Both cycles need a positive, finite TOF to be compared."
        return comparison
    ratio = mine / yours
    comparison["ratio"] = ratio
    comparison["percent"] = 100.0 * mine / (mine + yours)
    comparison["ddg"] = R_HARTREE * found["temperature"] * math.log(ratio)
    return comparison
