"""HTTP API for energies (phase 4): the level and energy-type choices, values for the canvas,
pathways, profiles and the energy table with its CSV export. The rules are in
`services/energies.py` and `services/pathways.py`; these handlers only translate."""

import csv
import io
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from chembook3d import settings as app_settings
from chembook3d.api.routes import DbSession
from chembook3d.services import group_populations, pathways, thermo_settings
from chembook3d.services import species as species_service
from chembook3d.services import transitions as transition_service
from chembook3d.services.energies import Energies, LevelKey, distinct_temperatures
from chembook3d.services.records import RecordError

router = APIRouter(prefix="/api")


class EnergyOptionOut(BaseModel):
    key: str
    label: str
    types: list[str]
    bsse: bool = False  # D161: a node has a counterpoise BSSE at this level
    # D160: the temperatures of the frequency jobs H and G at this level are read at
    job_temperatures: list[float] = []
    g_models: list[str] = []  # D163: the printed G's models there ("Gaussian's RRHO")


class EnergyOptionsOut(BaseModel):
    levels: list[EnergyOptionOut]
    temperature: float
    cutoff: float
    standard_state: str  # D95: "1 atm", or "1 M" when G and G_qh include RT ln(V_m)


class ThermochemistryIn(BaseModel):
    qh_temperature: float | None = None  # K
    qh_cutoff: float | None = None  # cm⁻¹
    standard_state: str | None = None  # one of `settings.STANDARD_STATES`


class ThermochemistryOut(BaseModel):
    qh_temperature: float
    qh_cutoff: float
    standard_state: str


class IssueOut(BaseModel):
    code: str
    message: str


class EnergyCheckOut(BaseModel):
    """D154, D158: the first issue's code, every issue's message joined, and each issue."""

    code: str
    message: str
    issues: list[IssueOut] = []


class ValueOut(BaseModel):
    value: float | None
    code: str | None
    message: str | None
    energy_calculation_id: str | None
    thermo_calculation_id: str | None
    details: dict[str, Any]
    # D154: what the frequency job at the geometry level says against the node's role; D158:
    # also a frequency job not at a stationary point, an unfinished optimization, W-TERM
    check: EnergyCheckOut | None = None
    check_calculation_id: str | None = None  # D250: the frequency job `check` judged it by


class EdgeValueOut(BaseModel):
    delta: float | None
    direct: bool
    message: str | None = None  # why delta is missing, when a free species has no value
    # D249: what the calculations of the free species joining or leaving here say (D154).
    check: str | None = None


class SpeciesCountOut(BaseModel):
    species_id: str
    label: str
    count: int  # added this many times; negative: subtracted
    concentration: str | None = None  # D160: its own ("1 M", "neat THF, 12.3 M"), if any


class RelativeOut(BaseModel):
    """ΔX from the reference for a node card, with the free species that keep its atoms
    equal to the reference's (D69, D72)."""

    value: float | None
    species: list[SpeciesCountOut]
    message: str | None  # why value is missing
    joined: bool  # joined to the reference by transitions; if not, no species are counted
    # D249: what the calculations of the free species balancing it say (D154).
    check: str | None = None


class PopulationOut(BaseModel):
    percent: float | None
    message: str | None


class GroupPopulationOut(BaseModel):
    """D197: a group's members' Boltzmann shares at the view's level and type."""

    status: str  # "ok", "incomplete" or "refused"
    message: str | None
    kind: str  # "conformers" or "transition_states"
    type: str
    temperature: float
    counted: int
    total: int
    members: dict[str, PopulationOut]
    notes: list[str]


class EnergyViewOut(BaseModel):
    level: str
    type: str
    bsse: bool = False  # D161: counterpoise BSSE added
    values: dict[str, ValueOut]  # nodes and group nodes by id
    edges: dict[str, EdgeValueOut]
    reference_id: str | None = None
    relative: dict[str, RelativeOut] = {}  # by id, when a reference is given
    # D160: W-TEMP (H or G read at different temperatures) and W-STDSTATE (free species at
    # 1 atm in a solvation model)
    notes: list[IssueOut] = []
    # D197: by group id, for the groups that show their members' populations
    populations: dict[str, GroupPopulationOut] = {}


class PathIn(BaseModel):
    path: list[str]
    branch_id: str | None = None
    # D189: off lists the ways on from the last id without walking (the drawer's Undo step).
    follow: bool = True
    # D228: grow at the start instead, along the transitions that lead in to the first id.
    back: bool = False


class ChoiceOut(BaseModel):
    transition_id: str
    node_id: str  # a node or a group
    label: str
    status: str
    kind: str = "node"  # "node" or "group"
    group_label: str | None = None  # the group a node is in (D108)
    against: bool = False  # D228: its transition is drawn the other way


class PathOut(BaseModel):
    path: list[str]
    choices: list[ChoiceOut]  # the ways on from the last id
    closed: bool  # the last node closed a cycle (A13)
    before: list[ChoiceOut] = []  # D228: the ways in to the first id
    transitions: list[str] = []  # D344: between each pair of neighbours of `path`


def _path_out(found: pathways.Extended) -> PathOut:
    return PathOut(
        path=found.path,
        choices=[ChoiceOut(**c) for c in found.choices],
        closed=found.closed,
        before=[ChoiceOut(**c) for c in found.before],
        transitions=found.transitions,
    )


class StepIn(BaseModel):
    path: list[str]
    at: int  # the step's index in `path`


class AlternativeOut(BaseModel):
    node_id: str  # a node or a group
    label: str
    kind: str  # "node" or "group"
    group_label: str | None = None
    path: list[str]  # the pathway with the step swapped for it


class PlacePathIn(BaseModel):
    path: list[str]
    branch_id: str | None = None


class PlacementsIn(BaseModel):
    paths: list[PlacePathIn]
    node_id: str  # the node or group to add


class PlacementOut(BaseModel):
    after: list[str] | None  # the ids to add after the last step, the node last
    before: list[str] | None  # the ids to add before the first step, the node first
    why: str | None  # fits neither way: why not


class ProfileIn(BaseModel):
    paths: list[list[str]]
    reference_id: str | None = None
    level: str
    type: str
    unit: str | None = None
    bsse: bool = False  # D161: add each node's counterpoise BSSE at the level


class CandidateIn(BaseModel):
    """A247: a pathway with one way added, in the place of the pathway `replaces` of `paths`."""

    path: list[str]
    replaces: int | None = None  # None: the pathway it grows is not in `paths`
    follow: Literal["after", "before"] | None = None  # walk on from the end it was added at
    branch_id: str | None = None


class ProfileWithCandidatesIn(ProfileIn):
    candidates: list[CandidateIn] = []  # A247: for the interface's way buttons


class TableRowOut(BaseModel):
    """D177: what the screen shows beside a table row; the CSV leaves it out."""

    id: str
    branch_id: str | None
    is_ts: bool
    barrier: str | None  # ΔX‡ of the step, in the table's unit, on a TS row


class TableOut(BaseModel):
    columns: list[str]
    rows: list[list[str]]
    points: list[TableRowOut] = []  # D177: one per row
    notes: list[IssueOut] = []  # D160: the profile's W-TEMP and W-STDSTATE


def _key(text: str) -> LevelKey:
    return LevelKey.decode(text)


@router.get("/energies/options", response_model=EnergyOptionsOut)
def energy_options(session: DbSession):
    """FR-EN-01: the composite levels and, for each, the types with at least one value."""
    energies = Energies(session)
    return EnergyOptionsOut(
        levels=[EnergyOptionOut(**o) for o in energies.options()],
        temperature=energies.temperature,
        cutoff=energies.cutoff,
        standard_state=energies.standard_state,
    )


@router.put("/thermochemistry", response_model=ThermochemistryOut)
def set_thermochemistry(body: ThermochemistryIn, session: DbSession):
    """D227: the investigation's thermochemistry (D159) alone, for Claude's tool: the values
    given change, each one entry in the history; the app's defaults are never touched."""
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(422, "Give at least one value to change")
    return ThermochemistryOut(**thermo_settings.update(session, changes))


def _species_check(session, energies: Energies, balance, key: LevelKey, type: str) -> str | None:
    """D249: the free species' checks as one line, None when they have none."""
    found = species_service.issues(session, energies, balance, key, type)
    return "; ".join(i["message"] for i in found) or None


def view_values(
    session, energies: Energies, key: LevelKey, type: str
) -> tuple[dict[str, ValueOut], dict[str, EdgeValueOut]]:
    """Every node's and group's value at one selection, and ΔX on every edge (FR-EN-02)."""
    values = {
        record_id: ValueOut(**energies.value(record_id, key, type).as_dict())
        for record_id in [*energies.nodes, *energies.groups]
    }
    edges = {}
    for transition in energies.transitions():
        source = values[transition.source_id].value
        target = values[transition.target_id].value
        # D69: the free species that join or leave on the edge keep the atoms equal.
        change = species_service.change(transition, forward=True)
        added, message = species_service.energy(session, energies, change, key, type)
        known = source is not None and target is not None and added is not None
        edges[transition.id] = EdgeValueOut(
            delta=target - source + added if known else None,
            direct=transition_service.describe(session, transition)["direct"],
            message=message,
            check=_species_check(session, energies, change, key, type) if known else None,
        )
    return values, edges


def view_notes(
    session, energies: Energies, values: dict[str, ValueOut], key: LevelKey, type: str
) -> list[IssueOut]:
    """D160: W-TEMP where H or G values on the canvas are read at different temperatures (or
    at one other than G_qh's), W-STDSTATE where a free species joins or leaves on an edge at
    1 atm in a solvation model."""
    temperatures = distinct_temperatures(
        v.details.get("job_temperature") for v in values.values() if v.value is not None
    )
    changes = [species_service.change(t, forward=True) for t in energies.transitions()]
    found = [
        energies.temperature_note(temperatures, type),
        species_service.standard_state_note(session, energies, changes, key, type),
    ]
    return [IssueOut(**note) for note in found if note is not None]


def view_populations(
    session, energies: Energies, values: dict[str, ValueOut], type: str, key: LevelKey
) -> dict[str, GroupPopulationOut]:
    """D197: the members' populations of every group that shows them."""
    settings = thermo_settings.settings(session)
    found = group_populations.of_groups(
        session, energies, values, type, settings, key.geometry_level_id
    )
    return {group_id: GroupPopulationOut(**shares) for group_id, shares in found.items()}


def relative_values(
    session,
    energies: Energies,
    values: dict[str, ValueOut],
    key: LevelKey,
    type: str,
    reference: str,
    balances: dict[str, species_service.Balance] | None = None,
) -> dict[str, RelativeOut]:
    """Every node's and group's ΔX from the reference, balanced by the free species along the
    route from the reference (D72). `balances` is `balances_from` the reference, when the
    caller has it already."""
    relative = {}
    # A reference deleted meanwhile leaves every card without a value, not an error.
    base = values[reference].value if reference in values else None
    if reference not in values:
        balances = {}
    elif balances is None:
        balances = species_service.balances_from(session, reference)
    for record_id, own in values.items():
        balance = balances.get(record_id, {})
        added, message = species_service.energy(session, energies, balance, key, type)
        if own.value is None:
            message = own.message or "no value at this level"
        elif reference not in values:
            message = "the reference is no longer on the canvas"
        elif base is None:
            message = "the reference has no value at this level"
        elif record_id in balances and record_id != reference:
            # D221, D254: as on a profile, no relative energy across other atoms or another
            # charge than the reference's, balanced by the free species on the route.
            different = species_service.mismatch(session, record_id, balance, reference)
            if different is not None:
                message = f"not the reference's atoms or charge: {different}"
        known = message is None
        relative[record_id] = RelativeOut(
            value=own.value + added - base if known else None,
            species=[SpeciesCountOut(**s) for s in species_service.describe(session, balance)],
            message=message,
            joined=record_id in balances,
            check=_species_check(session, energies, balance, key, type) if known else None,
        )
    return relative


@router.get("/energies/view", response_model=EnergyViewOut)
def energy_view(
    level: str, type: str, session: DbSession, reference: str | None = None, bsse: bool = False
):
    """Every node's and group's value at one selection, and ΔX on every edge (FR-EN-02).
    With a reference, also every node's and group's ΔX from it, balanced by the free species
    along the route from the reference (D72). With `bsse`, each node's counterpoise BSSE at
    the level is added (D161, off by default)."""
    key = _key(level)
    energies = Energies(session, bsse=bsse)
    values, edges = view_values(session, energies, key, type)
    relative = (
        relative_values(session, energies, values, key, type, reference)
        if reference is not None
        else {}
    )
    return EnergyViewOut(
        level=level,
        type=type,
        bsse=bsse,
        values=values,
        edges=edges,
        reference_id=reference,
        relative=relative,
        notes=view_notes(session, energies, values, key, type),
        populations=view_populations(session, energies, values, type, key),
    )


@router.post("/pathways/extend", response_model=PathOut)
def extend_pathway(body: PathIn, session: DbSession):
    return _path_out(pathways.extend(session, body.path, body.branch_id, body.follow, body.back))


@router.post("/pathways/alternatives", response_model=list[AlternativeOut])
def pathway_alternatives(body: StepIn, session: DbSession):
    """D228: what one step of a pathway can be swapped for."""
    return pathways.alternatives(session, body.path, body.at)


@router.post("/pathways/placements", response_model=list[PlacementOut])
def pathway_placements(body: PlacementsIn, session: DbSession):
    """D314 (d): where a node or group fits on each pathway of a profile."""
    paths = [(p.path, p.branch_id) for p in body.paths]
    found = pathways.placements(session, paths, body.node_id)
    return [PlacementOut(after=p.after, before=p.before, why=p.why) for p in found]


@router.get("/branches/{branch_id}/pathway", response_model=PathOut)
def branch_pathway(branch_id: str, session: DbSession):
    return _path_out(pathways.branch_pathway(session, branch_id))


@router.post("/energies/profile")
def energy_profile(body: ProfileWithCandidatesIn, session: DbSession) -> dict[str, Any]:
    key, energies = _key(body.level), Energies(session, bsse=body.bsse)
    if not body.candidates:
        return pathways.profiles(
            session, body.paths, body.reference_id, key, body.type, energies=energies
        )
    candidates = [pathways.Candidate(**c.model_dump()) for c in body.candidates]
    return pathways.profiles_with_candidates(
        session, body.paths, candidates, body.reference_id, key, body.type, energies=energies
    )


def _table(body: ProfileIn, session) -> dict[str, Any]:
    unit = body.unit or app_settings.load().energy_unit
    if unit not in app_settings.ENERGY_UNITS:
        raise RecordError(f"unknown energy unit '{unit}'")
    return pathways.table(
        session,
        body.paths,
        body.reference_id,
        _key(body.level),
        body.type,
        unit,
        energies=Energies(session, bsse=body.bsse),
    )


@router.post("/energies/table", response_model=TableOut)
def energy_table(body: ProfileIn, session: DbSession):
    return TableOut(**_table(body, session))


@router.post("/energies/table.csv")
def energy_table_csv(body: ProfileIn, session: DbSession) -> Response:
    """FR-EN-06: the same text as the table on screen (T-EN-08). UTF-8 with a byte-order
    mark, so spreadsheet programs read Δ and the unit names correctly."""
    data = _table(body, session)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(data["columns"])
    writer.writerows(data["rows"])
    return Response(
        content=("﻿" + buffer.getvalue()).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="energy-table.csv"'},
    )
