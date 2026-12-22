"""HTTP API used by the web interface. One investigation is open at a time (single user, D42)."""

import asyncio
import math
import os
import string
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import nullcontext
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from threading import RLock
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import AfterValidator, BaseModel, Field, field_validator
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session, object_session

from chembook3d import investigation as investigation_module
from chembook3d import playgrounds, sync, thermochem, units, xyz
from chembook3d import settings as app_settings
from chembook3d.api import builds, downloads
from chembook3d.api.identity import check_investigation_identity
from chembook3d.investigation import (
    DB_NAME,
    Investigation,
    InvestigationError,
    InvestigationLocked,
    NeedsUpgrade,
    acquire_ownership,
    create_investigation,
    is_busy,
    open_investigation,
)
from chembook3d.models import (
    Calculation,
    CalculationType,
    CustomBasis,
    CustomDispersion,
    HistoryEntry,
    LevelOfTheory,
    Node,
    SourceFile,
    Transition,
)
from chembook3d.parsers import local_result
from chembook3d.services import (
    archive,
    basis_sets,
    concentrations,
    energies,
    geometry,
    history,
    import_undo,
    imports,
    irc_ends,
    levels,
    node_merge_undo,
    playground_merge_undo,
    scan_edges,
    spin,
    thermo_model,
    thermo_settings,
)
from chembook3d.services import files as file_service
from chembook3d.services import nodes as node_service
from chembook3d.services import species as species_service
from chembook3d.services import transitions as transition_service
from chembook3d.services import warnings as warning_service

router = APIRouter(prefix="/api")


# ---------- schemas ----------

# Stored times are naive UTC (models.utcnow); send them with an explicit zone.
UtcDatetime = Annotated[
    datetime, AfterValidator(lambda d: d.replace(tzinfo=UTC) if d.tzinfo is None else d)
]


class CommitOut(BaseModel):
    when: str
    summary: str


class SyncOut(BaseModel):
    """Git sync state of an investigation (D71, FR-SYNC-05)."""

    state: str
    message: str
    remote: str | None = None
    local: CommitOut | None = None
    upstream: CommitOut | None = None
    size_warning: str | None = None  # FR-SYNC-10 (D247)


class PlaygroundOut(BaseModel):
    """D235: what the playground band shows; the investigation is a copy of `original_folder`."""

    name: str
    original_folder: str
    original_name: str
    # the original's folder still holds the investigation it was made from
    original_found: bool
    created_at: UtcDatetime | None = None
    merged_at: UtcDatetime | None = None


class InvestigationOut(BaseModel):
    name: str
    folder: str
    linked: bool = False
    sync: SyncOut | None = None  # the outcome of the pull on open, if linked
    playground: PlaygroundOut | None = None  # D235: set when this is a playground
    read_only: bool = False  # D235h: a merged playground, which takes no changes (Q64)


class CreateInvestigationIn(BaseModel):
    folder: str
    name: str


class OpenInvestigationIn(BaseModel):
    folder: str
    force: bool = False
    upgrade: bool = False  # the user confirmed upgrading a linked investigation (D71c)


class CloneInvestigationIn(BaseModel):
    url: str
    folder: str


class LinkIn(BaseModel):
    url: str


class ResolveIn(BaseModel):
    folder: str
    keep: str  # "this" or "github"


class WarningOut(BaseModel):
    code: str
    message: str
    calculation_id: str | None = None


class NodeOut(BaseModel):
    id: str
    label: str
    kind: str  # "node" or "species" (D69)
    role: str
    charge: int | None
    multiplicity: int | None
    status: str
    tags: list[str]
    notes: str
    formula: str | None
    atom_count: int
    xyz: str | None
    derived_from_id: str | None
    calculation_count: int
    warnings: list[WarningOut]
    step_id: str | None
    branch_id: str | None
    group_id: str | None
    origin_branch_id: str | None
    canvas_id: str | None = None  # D193: the sub-investigation it is drawn in; none: main canvas
    pos_x: float
    pos_y: float
    view_rotation: list[float] | None
    # D121: the edge a scan path node is shown on; set to show only there; and whether its box
    # is off the canvas now (set so, and still only a scan path with no edges or group).
    scan_path: bool = False  # D112, D200: a scan path or a scan, so it can be shown on an edge
    path_edge_id: str | None = None
    on_edge_only: bool = False
    on_edge: bool = False
    # D160: a free species' own concentration ({"kind": "1 M"}, {"kind": "neat", "solvent",
    # "molarity"} or {"kind": "molar", "molarity"} in mol/L); null follows the standard state
    concentration: dict[str, Any] | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class NodeIn(BaseModel):
    label: str | None = None
    kind: str | None = None  # only when creating; PUT /nodes/{id}/kind changes it
    role: str | None = None
    charge: int | None = None
    multiplicity: int | None = None
    status: str | None = None
    tags: list[str] | None = None
    notes: str | None = None
    step_id: str | None = None
    branch_id: str | None = None
    pos_x: float | None = None
    pos_y: float | None = None
    view_rotation: list[float] | None = None
    # D160: a free species only: {"kind": "1 M"}, {"kind": "neat", "solvent": "THF"} (a solvent
    # of Settings' `solvents`, or any name with "molarity"), {"kind": "molar", "molarity": 0.1};
    # null: the investigation's standard state
    concentration: dict[str, Any] | None = None
    canvas_id: str | None = None  # D193: only when creating; the canvas it goes on
    xyz: str | None = None
    # D148: or the coordinates of a build_structure answer (and its charge and multiplicity
    # when these are not given); only when creating
    build_id: str | None = None


class GeometryIn(BaseModel):
    xyz: str | None = None  # empty: remove the coordinates (D90)
    build_id: str | None = None  # D148: or a build_structure answer's coordinates
    # D139: save as a new node derived from this one even when it has no calculations.
    new_node: bool = False


class GeometryOut(BaseModel):
    node: NodeOut
    derived: bool


class TransitionBrief(BaseModel):
    id: str
    source_id: str
    target_id: str


class DeletePreview(BaseModel):
    node: str
    calculations: int
    # INV-7: every transition touching the node is listed and deleted with it.
    transitions: list[TransitionBrief]
    # D69: a free species is taken off the transitions it joins or leaves on.
    species_on: list[TransitionBrief] = []


class SourceFileOut(BaseModel):
    id: str
    stored_path: str
    original_name: str
    origin_device: str
    origin_path: str
    checksum: str
    size: int
    imported_at: UtcDatetime
    exists: bool
    # D315c: where it was before the archive took it ({device, path, folder, run_id, at,
    # differs_from_import}), for the calculation list's "Was: ..." line; None when not archived
    archived_from: dict[str, Any] | None = None


class SourceFileIn(BaseModel):
    original_name: str | None = None
    origin_device: str | None = None
    origin_path: str | None = None


class LevelOut(BaseModel):
    id: str
    label: str
    program: str
    method: str
    basis: str
    dispersion: str
    solvation_model: str
    solvent: str


class ModeCheckOut(BaseModel):
    """D242: a TS guess's check of its saddle, a Hessian over the reacting region only; its
    mode itself comes from `/calculations/{id}/modes`."""

    level: str | None = None
    imaginary: list[float] = []  # cm⁻¹, negative
    lowest: list[float] = []
    region: list[int] = []  # 0-based atoms
    partial: bool = True
    on_reacting: bool | None = None
    has_mode: bool = False

    @classmethod
    def of(cls, found: dict[str, Any] | None) -> "ModeCheckOut | None":
        if not found:
            return None
        fields = {k: v for k, v in found.items() if k in cls.model_fields and k != "has_mode"}
        return cls(**fields, has_mode=bool(found.get("mode")))


class ResultOut(BaseModel):
    energy: float | None
    zpe: float | None
    e_corr: float | None
    h_corr: float | None
    g_corr: float | None
    e_zpe: float | None
    e_thermal: float | None
    h: float | None
    g: float | None
    temperature: float | None
    pressure: float | None
    molecular_mass: float | None
    symmetry_number: int | None
    point_group: str | None
    rotational_temperatures: list[float] | None
    frequencies: list[float]
    imaginary_count: int | None
    optimization_converged: bool | None
    geometry_count: int
    printed: dict[str, str]
    mode_check: ModeCheckOut | None = None  # D242

    @field_validator("mode_check", mode="before")
    @classmethod
    def _summary(cls, found: Any) -> Any:
        return ModeCheckOut.of(found) if isinstance(found, dict) else found


class QuasiHarmonicOut(BaseModel):
    """FR-EN-04: the G_qh correction recomputed from this frequency step, shown next to the
    job-printed G correction. `correction` is None with the reason when it cannot be made."""

    temperature: float
    cutoff: float
    correction: float | None
    code: str | None = None
    message: str | None = None
    raised_modes: int | None = None
    imaginary_excluded: int | None = None


class SpinOut(BaseModel):
    """D162: the ⟨S²⟩ the calculation printed (Gaussian's before annihilation, with the value
    after it), S(S+1) of its multiplicity, and whether it is contaminated (W-SPIN)."""

    s2: float
    after: float | None
    ideal: float | None
    multiplicity: int | None
    contaminated: bool


class ThermoModelOut(BaseModel):
    """D163: the model of the G a frequency job printed (RRHO, qRRHO, mRRHO, with what it
    means) and the frequency scale factor the program used, with whether the stored frequencies
    carry it (ORCA's) and so the one G_qh is computed with."""

    program: str
    model: str | None
    model_text: str | None
    scale: float
    frequencies_scaled: bool
    qh_scale: float


class CalculationOut(BaseModel):
    id: str
    node_id: str
    type: str
    program: str
    program_version: str
    level: LevelOut | None
    # D255: the level of the calculation it is at when it is linked to one, else the stored one
    geometry_level: LevelOut | None
    composite_label: str
    # D255: the calculation a single point or frequency job is at
    geometry_source_id: str | None = None
    parsed_level: dict[str, Any] | None
    level_edited: bool
    route: str
    title: str
    step_index: int | None
    step_count: int | None
    termination: str
    charge: int | None
    multiplicity: int | None
    parse_warnings: list[str]
    constraints: list[str] = []  # D157: a scan, frozen coordinates or atoms
    # D168: a later free optimization on the node started where this one ended.
    pre_optimization: bool = False
    # D308: the node's geometry is shown from this calculation (the "Node geometry" tag), and
    # whether another one's final structure (same atoms) can be made the node's geometry.
    node_geometry: bool = False
    can_be_node_geometry: bool = False
    # D319: "+" or "-" for a converged relaxation from following a TS's mode (the "Mode-follow
    # end" tag), read from the route text `parsers.local_result` writes.
    mode_follow_end: str | None = None
    warnings: list[WarningOut]
    source_file: SourceFileOut | None
    result: ResultOut | None
    quasi_harmonic: QuasiHarmonicOut | None
    spin: SpinOut | None = None  # D162
    thermo: ThermoModelOut | None = None  # D163
    notes: str
    removed_points: list[int] = []  # D117: scan points left out of a scan path
    # D262: where a merge brought it from ({node_id, label, at, entry_id}), whether its file
    # numbers the atoms otherwise (frames go through the map), and the composite levels at
    # which it is set aside: shown, not counted.
    merged_from: dict[str, Any] | None = None
    renumbered: bool = False
    set_aside: list[str] = []
    created_at: UtcDatetime


class CalculationIn(BaseModel):
    method: str | None = None
    basis: str | None = None
    dispersion: str | None = None
    solvation_model: str | None = None
    solvent: str | None = None
    geometry_level_id: str | None = None
    notes: str | None = None


class ImportFromPathIn(BaseModel):
    path: str
    node_id: str | None = None


class ImportOptionsIn(BaseModel):
    target_node_id: str | None = None
    step: int | None = None
    duplicate_action: str | None = None
    duplicate_node_id: str | None = None
    create_derived: bool = True
    beside: bool | None = None  # D246
    # D260: replace the node's geometry at the file's level; Claude's tools leave it out, so
    # only the user picks it in the import dialog
    replace: bool = False
    basis_names: dict[str, str] = Field(default_factory=dict)
    dispersion_names: dict[str, str] = Field(default_factory=dict)
    label: str | None = None
    kind: str | None = None
    role: str | None = None
    status: str | None = None
    origin_device: str | None = None
    origin_path: str | None = None
    original_name: str | None = None
    pos_x: float | None = None
    pos_y: float | None = None
    canvas_id: str | None = None  # D193: the canvas a new node goes on (none: the main one)
    irc_part: str | None = None  # D131: "path" or "end", onto the TS node target_node_id
    path_edge_id: str | None = None  # D137: a scan path shown on this edge (D121)
    on_edge_only: bool = False
    irc_direction: str | None = None
    # D268: false imports an IRC end's optimization as a node of its own, not into its TS's IRC
    irc_end: bool | None = None
    conformer_count: int | None = None
    conformers: list[int] | None = None
    method: str | None = None
    charge: int | None = None
    multiplicity: int | None = None


class ImportCommitOut(BaseModel):
    node_id: str | None
    derived_node_id: str | None
    calculation_ids: list[str]
    group_id: str | None = None


class HistoryOut(BaseModel):
    id: int
    timestamp: UtcDatetime
    record_type: str
    record_id: str
    action: str
    field: str | None
    old_value: Any
    new_value: Any
    source: str
    # D102: "import" or "batch" when the entry's import can still be undone; D235j: "merge"
    # for a playground's merge not undone yet
    undo: str | None = None


class RecentInfoOut(BaseModel):
    """D182: what the start page shows for a recent folder, as of its last open or close;
    each field is missing for a folder last opened by a version before D182."""

    name: str | None = None
    opened: UtcDatetime | None = None
    nodes: int | None = None
    branches: int | None = None


class SettingsOut(BaseModel):
    energy_unit: str
    energy_units: list[str]
    # hartree → unit factors (P17), so the interface converts with the backend's constants
    energy_factors: dict[str, float]
    recent: list[str]
    recent_info: dict[str, RecentInfoOut]
    # D229: the folders in `recent` that no longer hold an investigation
    recent_missing: list[str] = []
    last_device: str
    last_import_folder: str
    geometry_tolerance: float
    duplicate_tolerance: float
    energy_decimals: dict[str, int]
    # D159: the open investigation's G_qh temperature and cutoff and standard state ("scope"
    # "investigation"), or with none open the app's defaults for new investigations ("app")
    qh_temperature: float
    qh_cutoff: float
    standard_state: str
    standard_states: list[str]
    thermo_scope: str
    # D159: what a new investigation starts with (the app's settings)
    thermo_defaults: dict[str, Any]
    crest_count: int
    hydrogens: str
    hydrogen_modes: list[str]
    steric_colours: str
    # D209: room between joined boxes for Tidy with springs (px)
    tidy_arrow_room: int
    # D278e: hours without use before the keeper logs out of a server (A69), and its bounds
    idle_hours: int
    idle_hours_range: list[int]
    # D185: light, dark or follow the system
    theme: str
    themes: list[str]
    # D106: how energy profiles are drawn, and the presets the style dialog offers
    profile_style: dict[str, Any]
    profile_presets: dict[str, dict[str, Any]]
    # D160: the neat solvents a free species' concentration offers, with their molarity
    solvents: list[dict[str, Any]] = []


class SettingsIn(BaseModel):
    energy_unit: str | None = None
    last_device: str | None = None
    geometry_tolerance: float | None = None
    duplicate_tolerance: float | None = None
    # D159: the open investigation's (each change in its history), or with none open the
    # defaults for new investigations
    qh_temperature: float | None = None
    qh_cutoff: float | None = None
    standard_state: str | None = None
    # D159: the open investigation's three values become the defaults for new investigations
    thermo_as_default: bool = False
    crest_count: int | None = None
    hydrogens: str | None = None
    steric_colours: str | None = None
    tidy_arrow_room: int | None = None
    # D278e: set on the Settings page only; no MCP tool reaches this route
    idle_hours: int | None = None
    theme: str | None = None
    # D106: the keys given replace the current style's; unknown keys and values are dropped
    profile_style: dict[str, Any] | None = None


class FolderEntry(BaseModel):
    name: str
    path: str
    is_investigation: bool
    is_file: bool = False
    size: int | None = None


class FolderListing(BaseModel):
    path: str
    parent: str | None
    is_investigation: bool
    entries: list[FolderEntry]
    roots: list[str]


# ---------- helpers ----------


def _investigation(request: Request) -> Investigation:
    investigation = getattr(request.app.state, "investigation", None)
    check_investigation_identity(request, investigation)
    if investigation is None:
        raise HTTPException(409, "No investigation is open")
    return investigation


def session_dep(request: Request) -> Iterator[Session]:
    """One transaction per request (NFR-DATA-01): committed on success, rolled back on error."""
    investigation = _investigation(request)
    with investigation.sessions.begin() as session:
        yield session


# scope="function": the transaction commits before the answer is sent, so a request the UI makes
# right after (the canvas refresh after an import) sees the change. The default "request" scope
# commits only after the answer went out.
DbSession = Annotated[Session, Depends(session_dep, scope="function")]


async def change_turn(request: Request) -> AsyncIterator[None]:
    """D324: requests that check the records and then change them take turns, each until its
    transaction has committed, so the same import, undo, merge or name sent twice at once does
    not succeed twice. Waiting for the turn holds no worker thread."""
    changing = _investigation(request).changing
    try:
        async with asyncio.timeout(investigation_module.BUSY_TIMEOUT):
            await changing.acquire()
    except TimeoutError as exc:
        raise HTTPException(503, investigation_module.BUSY) from exc
    try:
        yield
    finally:
        changing.release()


ChangeTurn = Annotated[None, Depends(change_turn, scope="function")]


def change_dep(_turn: ChangeTurn, session: DbSession) -> Session:
    return session  # `_turn` comes first, so it ends last, after the commit


# The session of a route that changes records: nodes, edges, analyses, imports, undo, merges.
# Not for one that only computes, or that waits for a server or a program: it holds up the rest.
ChangeSession = Annotated[Session, Depends(change_dep, scope="function")]


def _node_out(
    session: Session,
    node: Node,
    settings: app_settings.Settings | None = None,
    counts: dict[str, int] | None = None,
) -> NodeOut:
    """`settings` (the investigation's, `thermo_settings.settings`) and `counts`
    (`calculation_counts`): read once by a caller that lists many nodes."""
    atoms = node_service.atoms_of(node)
    return NodeOut(
        id=node.id,
        label=node.label,
        kind=node.kind,
        role=node.role,
        charge=node.charge,
        multiplicity=node.multiplicity,
        status=node.status,
        tags=list(node.tags),
        notes=node.notes,
        formula=xyz.formula(atoms) if atoms else None,
        atom_count=len(atoms),
        xyz=node_service.to_xyz(node) if atoms else None,
        derived_from_id=node.derived_from_id,
        calculation_count=(
            counts.get(node.id, 0)
            if counts is not None
            else node_service.calculation_count(session, node.id, own=True)
        ),
        warnings=[WarningOut(**w.as_dict()) for w in warning_service.node_warnings(node, settings)],
        step_id=node.step_id,
        branch_id=node.branch_id,
        group_id=node.group_id,
        origin_branch_id=node.origin_branch_id,
        canvas_id=node.canvas_id,
        pos_x=node.pos_x,
        pos_y=node.pos_y,
        view_rotation=node.view_rotation,
        scan_path=scan_edges.has_scan_path(node),
        path_edge_id=node.path_edge_id,
        on_edge_only=node.on_edge_only,
        on_edge=scan_edges.on_edge(session, node),
        concentration=node.concentration,
        created_at=node.created_at,
        updated_at=node.updated_at,
    )


def _history_out(entry: HistoryEntry, undo: dict[int, str] | None = None) -> HistoryOut:
    out = HistoryOut.model_validate(entry, from_attributes=True)
    out.undo = (undo or {}).get(entry.id)
    return out


def _history_list(session: Session, entries: list[HistoryEntry]) -> list[HistoryOut]:
    undo = import_undo.undo_kinds(session, entries)
    undo.update(playground_merge_undo.undo_kinds(session, entries))  # D235j
    undo.update(node_merge_undo.undo_kinds(session, entries))  # D262h
    undo.update(archive.undo_kinds(session, entries))  # D315c
    return [_history_out(e, undo) for e in entries]


def _xyz_error(exc: xyz.XyzParseError) -> HTTPException:
    return HTTPException(
        422, {"xyz_errors": [{"line": e.line, "message": e.message} for e in exc.errors]}
    )


def _staging(request: Request) -> imports.Staging:
    return request.app.state.staging


def _sync_out(status: sync.SyncStatus | None) -> SyncOut | None:
    return None if status is None else SyncOut.model_validate(status, from_attributes=True)


def _investigation_out(investigation: Investigation, status=None) -> InvestigationOut:
    playground = playgrounds.describe(investigation)
    return InvestigationOut(
        name=investigation.name,
        folder=str(investigation.folder),
        linked=sync.is_linked(investigation.folder),
        sync=_sync_out(status),
        playground=PlaygroundOut(**playground) if playground else None,
        read_only=investigation.read_only,
    )


def _remember(investigation: Investigation, opened: bool) -> None:
    """D182: the recent list's name and counts, read from the open database: an investigation
    just opened goes first with the time, one being closed only has them brought up to date.
    A database that cannot be read leaves the details as they were."""
    name, nodes, branches = None, None, None
    try:
        playground = playgrounds.describe(investigation)
    except SQLAlchemyError:
        playground = None
    if playground is not None:
        # D235: a playground is listed under its original, never in the recent list itself;
        # opening one keeps its original on the list.
        if opened:
            app_settings.keep_recent(
                Path(playground["original_folder"]), playground["original_name"]
            )
        return
    try:
        name = investigation.name
        nodes, branches = investigation.counts()
    except SQLAlchemyError:
        pass
    remember = app_settings.remember_recent if opened else app_settings.refresh_recent
    remember(investigation.folder, name, nodes, branches)


def close_and_push(
    investigation: Investigation, timeout: float = sync.NETWORK_TIMEOUT
) -> sync.SyncStatus | None:
    """Close an investigation, then commit and push it if it is linked (FR-SYNC-05)."""
    try:
        with investigation.ownership.operation(investigation.folder):
            _remember(investigation, opened=False)
            investigation.close(release_ownership=False)
            try:
                if not sync.is_linked(investigation.folder):
                    return None
                return sync.push(
                    investigation.folder,
                    open_db=False,
                    timeout=timeout,
                    ownership=investigation.ownership,
                )
            finally:
                investigation.ownership.release()
    except InvestigationError as exc:
        return sync.SyncStatus("error", str(exc))
    except sync.SyncError as exc:
        return sync.SyncStatus("error", str(exc))


# Create, open and close each take a number when they start. A create or open that finishes
# after a later one has started was overtaken: it must not replace what the later one opened
# (or close what it left open), so it closes its own investigation again and reports 409.
_SWITCHING = RLock()
SUPERSEDED = (
    "A later create, open or close started while this one was running, so this investigation "
    "was closed again"
)


def _begin_switch(request: Request) -> int:
    with _SWITCHING:
        state = request.app.state
        state.switches = getattr(state, "switches", 0) + 1
        return state.switches


def _set_open(
    request: Request, investigation: Investigation, switch: int, status=None
) -> InvestigationOut:
    with _SWITCHING:
        superseded = getattr(request.app.state, "switches", 0) != switch
        if not superseded:
            current = getattr(request.app.state, "investigation", None)
            request.app.state.investigation = investigation
    if superseded:
        close_and_push(investigation)
        raise HTTPException(409, {"superseded": True, "message": SUPERSEDED})
    if current is not None:
        close_and_push(current)
    _staging(request).clear()
    _remember(investigation, opened=True)
    return _investigation_out(investigation, status)


# ---------- investigations ----------


def folder_path(text: str) -> Path:
    """D329: a folder as a request names it: the whole path, so nothing is ever made relative to
    where the server was started."""
    if "\0" in text:
        raise HTTPException(422, "The path contains a character that folder names cannot have")
    folder = Path(text)
    try:
        folder = folder.expanduser()
    except RuntimeError:  # "~someone" who has no home folder: refused below
        pass
    if not folder.is_absolute():
        raise HTTPException(
            422,
            "Give the whole path of the folder, such as ~/chemistry/my-study "
            f"(~ is your home folder). “{text}” is not one.",
        )
    return folder


def _not_possible(done: str, folder: Path, exc: OSError | OperationalError) -> HTTPException:
    """D329: the folder or its database refused by the system (no permission, a name too long,
    a full disk)."""
    if isinstance(exc, OperationalError):
        if is_busy(exc):
            raise exc  # the app's 503 answer (D324)
        why = str(exc.orig)
    else:
        why = exc.strerror or str(exc)
    return HTTPException(422, f"The investigation could not be {done} in {folder}: {why}")


@router.get("/investigation", response_model=InvestigationOut | None)
def current_investigation(request: Request):
    investigation = getattr(request.app.state, "investigation", None)
    if investigation is None:
        return None
    return _investigation_out(investigation)


@router.post("/investigations", response_model=InvestigationOut)
def create(body: CreateInvestigationIn, request: Request):
    folder = folder_path(body.folder)
    switch = _begin_switch(request)
    try:
        investigation = create_investigation(folder, body.name)
    except InvestigationError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (OSError, OperationalError) as exc:
        raise _not_possible("created", folder, exc) from exc
    return _set_open(request, investigation, switch)


def _conflict(folder: Path, status: sync.SyncStatus) -> HTTPException:
    out = _sync_out(status)
    assert out is not None
    return HTTPException(409, {"sync_conflict": {**out.model_dump(), "folder": str(folder)}})


def _open_folder(
    request: Request, folder: Path, force: bool, upgrade: bool, switch: int
) -> InvestigationOut:
    current = getattr(request.app.state, "investigation", None)
    try:
        if current is not None and folder.resolve() == current.folder.resolve():
            return _investigation_out(current)
    except OSError as exc:
        raise _not_possible("opened", folder, exc) from exc
    investigation, status = open_pulled(folder, force, upgrade)
    return _set_open(request, investigation, switch, status)


def open_pulled(
    folder: Path, force: bool = False, upgrade: bool = False
) -> tuple[Investigation, sync.SyncStatus | None]:
    """Open a folder as the Open button does, pulling first when it is linked (FR-SYNC-04), with
    its refusals as HTTP errors; the caller makes it the open investigation or closes it."""
    status = None
    ownership = None
    investigation = None
    try:
        ownership = acquire_ownership(folder, force)
        if sync.is_linked(folder):
            # FR-SYNC-04: the same lease covers pull, migration and the live database.
            try:
                status = sync.pull(folder, ownership=ownership)
            except sync.SyncError as exc:
                status = sync.SyncStatus("error", str(exc))
            if status.state == "diverged":
                raise _conflict(folder, status)
        investigation = open_investigation(
            folder,
            force=force,
            allow_upgrade=upgrade or status is None,
            ownership=ownership,
        )
    except InvestigationLocked as exc:
        raise HTTPException(409, {"locked": exc.lock, "message": str(exc)}) from exc
    except NeedsUpgrade as exc:
        raise HTTPException(
            409,
            {"needs_upgrade": {"from": exc.revision, "to": exc.head}, "message": str(exc)},
        ) from exc
    except InvestigationError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (OSError, OperationalError) as exc:
        raise _not_possible("opened", folder, exc) from exc
    finally:
        if ownership is not None and investigation is None:
            ownership.release()
    return investigation, status


@router.post("/investigations/open", response_model=InvestigationOut)
def open_(body: OpenInvestigationIn, request: Request):
    folder = folder_path(body.folder)
    switch = _begin_switch(request)
    return _open_folder(request, folder, body.force, body.upgrade, switch)


@router.post("/investigations/clone", response_model=InvestigationOut)
def clone(body: CloneInvestigationIn, request: Request):
    """FR-SYNC-03: Open from GitHub."""
    folder = folder_path(body.folder)
    switch = _begin_switch(request)
    try:
        sync.clone(body.url, folder)
    except sync.SyncError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError as exc:
        raise _not_possible("created", folder, exc) from exc
    return _open_folder(request, folder, force=False, upgrade=False, switch=switch)


@router.post("/investigations/close", response_model=SyncOut | None)
def close(request: Request):
    check_investigation_identity(request)
    with _SWITCHING:
        _begin_switch(request)
        investigation = getattr(request.app.state, "investigation", None)
        request.app.state.investigation = None
    status = None
    if investigation is not None:
        status = close_and_push(investigation)
    _staging(request).clear()
    return _sync_out(status)


# ---------- sync (D71) ----------


@router.get("/sync", response_model=SyncOut)
def sync_status(request: Request, fetch: bool = True):
    try:
        return _sync_out(sync.status(_investigation(request).folder, fetch=fetch))
    except sync.SyncError as exc:
        return SyncOut(state="error", message=str(exc))


@router.post("/sync", response_model=SyncOut)
def sync_now(request: Request):
    """The Sync button: commit and push while the investigation stays open."""
    try:
        investigation = _investigation(request)
        return _sync_out(
            sync.push(
                investigation.folder,
                open_db=True,
                ownership=investigation.ownership,
            )
        )
    except sync.SyncError as exc:
        return SyncOut(state="error", message=str(exc))
    except InvestigationError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/sync/link", response_model=SyncOut)
def sync_link(body: LinkIn, request: Request):
    investigation = _investigation(request)
    if playgrounds.describe(investigation) is not None:
        raise HTTPException(
            422,
            "A playground stays on this computer and is never synced (D235). Its original is "
            "synced instead.",
        )
    try:
        return _sync_out(
            sync.link(
                investigation.folder,
                body.url,
                investigation.name,
                ownership=investigation.ownership,
            )
        )
    except sync.SyncError as exc:
        raise HTTPException(422, str(exc)) from exc
    except InvestigationError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/sync/resolve", response_model=SyncOut)
def sync_resolve(body: ResolveIn, request: Request):
    """FR-SYNC-06: keep one copy. The investigation is closed first if it is open; the
    interface opens it again afterwards."""
    folder = folder_path(body.folder)
    current = getattr(request.app.state, "investigation", None)
    check_investigation_identity(request, current)
    ownership = None
    if current is not None and folder.resolve() == current.folder.resolve():
        ownership = current.ownership
    try:
        with ownership.operation(folder) if ownership is not None else nullcontext():
            try:
                if ownership is not None:
                    _begin_switch(request)
                    request.app.state.investigation = None
                    current.close(release_ownership=False)
                    _staging(request).clear()
                return _sync_out(sync.resolve(folder, body.keep, ownership=ownership))
            finally:
                if ownership is not None:
                    ownership.release()
    except InvestigationLocked as exc:
        raise HTTPException(409, {"locked": exc.lock, "message": str(exc)}) from exc
    except InvestigationError as exc:
        raise HTTPException(422, str(exc)) from exc
    except sync.SyncError as exc:
        raise HTTPException(422, str(exc)) from exc


def _is_investigation(folder: Path) -> bool:
    return (folder / DB_NAME).is_file()


def _roots() -> list[str]:
    if os.name == "nt":
        return [f"{d}:\\" for d in string.ascii_uppercase if os.path.isdir(f"{d}:\\")]
    return ["/"]


@router.get("/folders", response_model=FolderListing)
def list_folders(path: str | None = None, files: bool = False):
    """Browse local folders for the open and create dialogs, since a browser page cannot
    read local paths itself. The server listens on 127.0.0.1 only (NFR-SEC-01)."""
    folder = folder_path(path) if path else Path.home()
    try:
        folder = folder.resolve()
        if app_settings.inside_config(folder):  # D312b
            raise HTTPException(422, app_settings.CONFIG_REFUSED)
        if not folder.is_dir():
            raise HTTPException(422, f"{folder} is not a folder")
        is_investigation = _is_investigation(folder)
    except OSError as exc:
        raise HTTPException(422, f"Cannot read {path}: {exc.strerror or exc}") from exc
    entries = []
    try:
        children = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        children = []
    for child in children:
        if child.name.startswith("."):
            continue
        try:
            if files and child.is_file():
                entries.append(
                    FolderEntry(
                        name=child.name,
                        path=str(child),
                        is_investigation=False,
                        is_file=True,
                        size=child.stat().st_size,
                    )
                )
                continue
            if not child.is_dir():
                continue
            entries.append(
                FolderEntry(
                    name=child.name, path=str(child), is_investigation=_is_investigation(child)
                )
            )
        except OSError:
            continue
    return FolderListing(
        path=str(folder),
        parent=str(folder.parent) if folder.parent != folder else None,
        is_investigation=is_investigation,
        entries=entries,
        roots=[str(Path.home()), *_roots()],
    )


# ---------- nodes ----------


class NodeBrief(BaseModel):
    """D149: a node as list_nodes gives it to Claude, without notes, places and times."""

    id: str
    label: str
    kind: str
    role: str
    status: str
    charge: int | None
    multiplicity: int | None
    formula: str | None
    atom_count: int
    calculation_count: int
    tags: list[str]
    warnings: list[str]  # the codes only; get_node gives the messages
    step_id: str | None
    branch_id: str | None
    group_id: str | None
    derived_from_id: str | None
    xyz: str | None = None


@router.get("/nodes", response_model=list[NodeOut] | list[NodeBrief])
def list_nodes(session: DbSession, include_xyz: bool = True, brief: bool = False):
    """include_xyz false (D148): every node without its coordinates, a short list; brief (D149)
    also leaves out the fields a list does not need."""
    settings = thermo_settings.settings(session)
    counts = node_service.calculation_counts(session)
    listed = node_service.list_nodes(session, with_calculations=True)
    found = [_node_out(session, n, settings, counts) for n in listed]
    if not include_xyz:
        for node in found:
            node.xyz = None
    if brief:
        return [
            NodeBrief(
                **node.model_dump(include=set(NodeBrief.model_fields) - {"warnings"}),
                warnings=sorted({w.code for w in node.warnings}),
            )
            for node in found
        ]
    return found


def _built_xyz(request: Request, xyz_text: str | None, build_id: str | None) -> str | None:
    """D148: the coordinates of a build_structure answer, given instead of XYZ text."""
    if build_id is None:
        return xyz_text
    if xyz_text is not None:
        raise HTTPException(422, "Give xyz or build_id, not both")
    return builds.xyz_of(builds.get(request, build_id))


@router.post("/nodes", response_model=NodeOut, status_code=201)
def create_node(body: NodeIn, session: ChangeSession, request: Request):
    fields = body.model_dump(exclude_unset=True, exclude={"xyz", "build_id"})
    text = _built_xyz(request, body.xyz, body.build_id)
    if body.build_id is not None:
        build = builds.get(request, body.build_id)
        for name in ("charge", "multiplicity"):
            if name not in fields and getattr(build, name) is not None:
                fields[name] = getattr(build, name)
    try:
        node = node_service.create(session, fields, xyz_text=text)
    except xyz.XyzParseError as exc:
        raise _xyz_error(exc) from exc
    except node_service.NodeError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _node_out(session, node)


def _get_node(session: Session, node_id: str) -> Node:
    try:
        return node_service.get(session, node_id)
    except node_service.NodeNotFound as exc:
        raise HTTPException(404, "Node not found." + history.gone(session, node_id)) from exc


@router.get("/nodes/{node_id}", response_model=NodeOut)
def get_node(node_id: str, session: DbSession):
    return _node_out(session, _get_node(session, node_id))


@router.patch("/nodes/{node_id}", response_model=NodeOut)
def update_node(node_id: str, body: NodeIn, session: ChangeSession):
    _get_node(session, node_id)
    changes = body.model_dump(exclude_unset=True)
    if "xyz" in changes or "build_id" in changes:
        raise HTTPException(422, "Use PUT /api/nodes/{id}/geometry to change coordinates")
    try:
        node = node_service.update(session, node_id, changes)
    except node_service.NodeError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _node_out(session, node)


@router.put("/nodes/{node_id}/geometry", response_model=GeometryOut)
def set_geometry(node_id: str, body: GeometryIn, session: ChangeSession, request: Request):
    _get_node(session, node_id)
    text = _built_xyz(request, body.xyz, body.build_id)
    if text is None:
        raise HTTPException(422, "Give xyz or build_id")
    try:
        result = node_service.set_geometry(session, node_id, text, new_node=body.new_node)
    except xyz.XyzParseError as exc:
        raise _xyz_error(exc) from exc
    except node_service.NodeError as exc:
        raise HTTPException(422, str(exc)) from exc
    return GeometryOut(node=_node_out(session, result.node), derived=result.derived)


@router.post("/nodes/{node_id}/geometry-from/{calculation_id}", response_model=NodeOut)
def use_calculation_geometry(node_id: str, calculation_id: str, session: ChangeSession):
    """D308: the calculation's final structure becomes the node's geometry, for when the
    automatic choice (D100, D246, D305) picked the wrong one. In the history; no derived node."""
    node = _get_node(session, node_id)
    calculation = _get_calculation(session, calculation_id)
    try:
        node_service.use_calculation_geometry(session, node, calculation)
    except node_service.NodeError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _node_out(session, node)


@router.get("/nodes/{node_id}/xyz")
def download_xyz(node_id: str, session: DbSession):
    node = _get_node(session, node_id)
    try:
        text = node_service.to_xyz(node)
    except node_service.NodeError as exc:
        raise HTTPException(404, str(exc)) from exc
    name = downloads.file_name(node.label or "", node.id)
    return Response(
        text,
        media_type="chemical/x-xyz",
        headers={"Content-Disposition": downloads.attachment(f"{name}.xyz")},
    )


@router.get("/nodes/{node_id}/delete-preview", response_model=DeletePreview)
def delete_preview(node_id: str, session: DbSession):
    node = _get_node(session, node_id)
    edges = transition_service.touching(session, [node.id])
    carrying = [e.transition for e in species_service.usage(session, node.id)]
    return DeletePreview(
        node=node.id,
        calculations=node_service.calculation_count(session, node.id),
        transitions=[
            TransitionBrief(id=t.id, source_id=t.source_id, target_id=t.target_id) for t in edges
        ],
        species_on=[
            TransitionBrief(id=t.id, source_id=t.source_id, target_id=t.target_id) for t in carrying
        ],
    )


class KindIn(BaseModel):
    kind: str


@router.put("/nodes/{node_id}/kind", response_model=NodeOut)
def set_kind(node_id: str, body: KindIn, session: ChangeSession):
    """D69: turn a node into a free species, or back."""
    _get_node(session, node_id)
    return _node_out(session, species_service.set_kind(session, node_id, body.kind))


class PathEdgeIn(BaseModel):
    edge_id: str | None
    on_edge_only: bool | None = None


@router.put("/nodes/{node_id}/path-edge", response_model=NodeOut)
def set_path_edge(node_id: str, body: PathEdgeIn, session: ChangeSession):
    """D121: show a scan path node on an edge (or on none, unlinking it); `on_edge_only` takes
    its box off the canvas so the edge's chip stands for it, or puts it back."""
    return _node_out(session, scan_edges.link(session, node_id, body.edge_id, body.on_edge_only))


@router.delete("/nodes/{node_id}", response_model=DeletePreview)
def delete_node(node_id: str, session: ChangeSession):
    preview = delete_preview(node_id, session)
    node_service.delete(session, node_id)
    return preview


# ---------- history ----------


@router.get("/history", response_model=list[HistoryOut])
def get_history(session: DbSession, record_id: str | None = None, limit: int = 200):
    return _history_list(session, history.entries(session, record_id, min(limit, 1000)))


# ---------- settings ----------


def _with_investigation(request: Request, change: Callable[[Session | None], Any]) -> Any:
    """`change` run in a transaction of the open investigation, or with None when none is
    open (the settings routes work either way)."""
    investigation = getattr(request.app.state, "investigation", None)
    check_investigation_identity(request, investigation)
    if investigation is None:
        return change(None)
    with investigation.sessions.begin() as session:
        return change(session)


@router.get("/settings", response_model=SettingsOut)
def get_settings(request: Request):
    s = app_settings.load()
    thermo = _with_investigation(
        request,
        lambda session: (
            None
            if session is None
            else {
                **thermo_settings.values(session, s),
                "geometry_tolerance": thermo_settings.tolerance(session, s),  # D252
            }
        ),
    )
    own = thermo or {}
    return SettingsOut(
        energy_unit=s.energy_unit,
        energy_units=list(app_settings.ENERGY_UNITS),
        energy_factors=units.HARTREE_IN,
        recent=s.recent,
        recent_info=s.recent_info,
        recent_missing=app_settings.missing_recent(s.recent, DB_NAME),
        last_device=s.last_device,
        last_import_folder=app_settings.import_folder(s),
        geometry_tolerance=own.get("geometry_tolerance", s.geometry_tolerance),
        duplicate_tolerance=s.duplicate_tolerance,
        energy_decimals=units.DECIMALS,
        **{f: own.get(f, getattr(s, f)) for f in thermo_settings.FIELDS},
        standard_states=list(app_settings.STANDARD_STATES),
        thermo_scope="app" if thermo is None else "investigation",
        thermo_defaults={f: getattr(s, f) for f in thermo_settings.FIELDS},
        crest_count=s.crest_count,
        hydrogens=s.hydrogens,
        hydrogen_modes=list(app_settings.HYDROGEN_MODES),
        steric_colours=s.steric_colours,
        tidy_arrow_room=s.tidy_arrow_room,
        idle_hours=s.idle_hours,
        idle_hours_range=list(app_settings.IDLE_HOURS_RANGE),
        theme=s.theme,
        themes=list(app_settings.THEMES),
        profile_style=s.profile_style,
        profile_presets=app_settings.PROFILE_PRESETS,
        solvents=[{"name": x["name"], "molarity": x["molarity"]} for x in concentrations.SOLVENTS],
    )


@router.delete("/settings/recent", response_model=SettingsOut)
def forget_recent(folder: str, request: Request):
    """D229: take a folder off the start page's recent list; its files stay as they are."""
    app_settings.forget_recent(folder)
    return get_settings(request)


@router.put("/settings", response_model=SettingsOut)
def put_settings(body: SettingsIn, request: Request):
    # Checked first and saved at the end in one update, which holds the settings lock: the
    # investigation's session below must not be waited for while holding it.
    changes: dict[str, Any] = {}
    if body.energy_unit is not None:
        if body.energy_unit not in app_settings.ENERGY_UNITS:
            raise HTTPException(422, f"Unknown energy unit '{body.energy_unit}'")
        changes["energy_unit"] = body.energy_unit
    if body.last_device is not None:
        changes["last_device"] = body.last_device.strip()
    for key in ("geometry_tolerance", "duplicate_tolerance"):
        value = getattr(body, key)
        if value is not None:
            if not 0 < value < math.inf:  # D329: not nan either
                raise HTTPException(422, f"{key.replace('_', ' ')} must be above zero")
            if key == "duplicate_tolerance":
                changes[key] = value
    # D159, D252: the thermochemistry and the geometry tolerance are the open investigation's,
    # else the app's default for new ones
    thermo = {f: getattr(body, f) for f in thermo_settings.SAVED}

    def change_thermo(session: Session | None) -> None:
        try:
            if session is None:
                for field, value in thermo.items():
                    if value is not None:
                        changes[field] = thermo_settings.check(field, value)
                return
            found = thermo_settings.update(session, thermo)
        except thermo_settings.Invalid as exc:
            raise HTTPException(422, str(exc)) from exc
        if body.thermo_as_default:
            changes.update(found)

    if body.thermo_as_default or any(v is not None for v in thermo.values()):
        _with_investigation(request, change_thermo)
    if body.crest_count is not None:
        if body.crest_count < 1:
            raise HTTPException(422, "The number of CREST conformers must be at least 1")
        changes["crest_count"] = body.crest_count
    if body.hydrogens is not None:
        if body.hydrogens not in app_settings.HYDROGEN_MODES:
            raise HTTPException(422, f"Unknown hydrogen display '{body.hydrogens}'")
        changes["hydrogens"] = body.hydrogens
    if body.steric_colours is not None:
        if body.steric_colours not in app_settings.STERIC_COLOURS:
            raise HTTPException(422, f"Unknown steric map colours '{body.steric_colours}'")
        changes["steric_colours"] = body.steric_colours
    if body.tidy_arrow_room is not None:
        low, high = app_settings.TIDY_ARROW_ROOM_RANGE
        if not low <= body.tidy_arrow_room <= high:
            raise HTTPException(422, f"The arrow room must be from {low} to {high} px")
        changes["tidy_arrow_room"] = body.tidy_arrow_room
    if body.idle_hours is not None:
        low, high = app_settings.IDLE_HOURS_RANGE
        if not low <= body.idle_hours <= high:
            raise HTTPException(422, f"The login time must be from {low} to {high} hours")
        changes["idle_hours"] = body.idle_hours
    if body.theme is not None:
        if body.theme not in app_settings.THEMES:
            raise HTTPException(422, f"Unknown theme '{body.theme}'")
        changes["theme"] = body.theme

    def apply(s: app_settings.Settings) -> None:
        for field, value in changes.items():
            setattr(s, field, value)
        if body.profile_style is not None:
            s.profile_style = app_settings.clean_profile_style(
                {**s.profile_style, **body.profile_style}
            )

    app_settings.update(apply)
    return get_settings(request)


# ---------- import (FR-IMP, FR-FILE) ----------


def after_commit(session: Session, action: Callable[[], object]) -> None:
    event.listen(session, "after_commit", lambda _session: action(), once=True)


def remove_after_commit(session: Session, folder: Path, stored: list[str]) -> None:
    """D102, D259: remove stored copies once the transaction that removed their records has
    committed."""
    for path in stored:
        after_commit(session, partial(import_undo.remove_copy, folder, path))


def _options(body: ImportOptionsIn | None) -> imports.ImportOptions:
    return imports.ImportOptions(**body.model_dump()) if body else imports.ImportOptions()


def _plan(
    session: Session, staged: imports.StagedFile, options: imports.ImportOptions, folder: Path
):
    try:
        return irc_ends.plan(session, folder, staged, options)  # D268
    except imports.ImportFailed as exc:
        raise HTTPException(422, str(exc)) from exc


def _stage(request: Request, data: bytes, name: str, origin_path: str):
    try:
        return _staging(request).add(data, name, origin_path)
    except imports.ImportFailed as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/imports")
async def upload_import(request: Request, filename: str, node_id: str | None = None):
    """Stage an uploaded file (the browser cannot tell where it came from, so the origin path
    starts empty) and return the preview. Nothing is written to the investigation."""
    investigation = _investigation(request)
    data = await request.body()

    def stage_and_plan():
        staged = _stage(request, data, filename, "")
        with investigation.sessions.begin() as session:
            options = imports.ImportOptions(target_node_id=node_id)
            return _plan(session, staged, options, investigation.folder)

    return await run_in_threadpool(stage_and_plan)


@router.post("/imports/from-path")
def import_from_path(body: ImportFromPathIn, request: Request, session: DbSession):
    """Stage a file chosen in the app's own file browser; its path becomes the origin path."""
    path = Path(body.path).expanduser()
    if app_settings.inside_config(path):  # D312b
        raise HTTPException(422, app_settings.CONFIG_REFUSED)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise HTTPException(422, f"Cannot read {path}") from exc
    staged = _stage(request, data, path.name, str(path.resolve()))
    app_settings.remember_import_folder(path.resolve().parent)  # D78
    options = imports.ImportOptions(target_node_id=body.node_id)
    return _plan(session, staged, options, _investigation(request).folder)


def _staged(request: Request, token: str) -> imports.StagedFile:
    try:
        return _staging(request).get(token)
    except imports.ImportNotFound as exc:
        raise HTTPException(
            404, "This file was already imported or its preview has expired; choose it again"
        ) from exc


@router.post("/imports/{token}/preview")
def preview_import(token: str, body: ImportOptionsIn, request: Request, session: DbSession):
    return _plan(session, _staged(request, token), _options(body), _investigation(request).folder)


@router.post("/imports/{token}/commit", response_model=ImportCommitOut)
def commit_import(token: str, body: ImportOptionsIn, request: Request, session: ChangeSession):
    staged = _staged(request, token)
    if body.path_edge_id is not None and session.get(Transition, body.path_edge_id) is None:
        raise HTTPException(422, "The edge to show this path on no longer exists")
    folder = _investigation(request).folder
    try:
        options, _ = irc_ends.routed(session, folder, staged, _options(body))  # D268
        result = imports.commit(session, folder, staged, options)
    except imports.ImportBlocked as exc:
        raise HTTPException(422, {"blockers": exc.blockers, "message": str(exc)}) from exc
    except imports.ImportFailed as exc:
        raise HTTPException(422, str(exc)) from exc
    session.flush()
    staging = _staging(request)
    after_commit(session, lambda: staging.discard(token))  # a failed commit can be tried again
    remove_after_commit(session, _investigation(request).folder, result.removed_copies)
    return ImportCommitOut(
        node_id=result.node_id,
        derived_node_id=result.derived_node_id,
        calculation_ids=result.calculation_ids,
        group_id=result.group_id,
    )


@router.delete("/imports/{token}", status_code=204)
def cancel_import(token: str, request: Request):
    """FR-IMP-05, T-IMP-07: cancelling writes nothing."""
    _staging(request).discard(token)


# ---------- calculations (FR-CALC) ----------


def _level_out(level: LevelOfTheory | None) -> LevelOut | None:
    if level is None:
        return None
    return LevelOut(id=level.id, label=levels.label(level) or "", **levels.fields_of(level))


def _source_out(request: Request, source: SourceFile | None) -> SourceFileOut | None:
    if source is None:
        return None
    path = file_service.absolute_path(_investigation(request).folder, source)
    return SourceFileOut(
        id=source.id,
        stored_path=source.stored_path,
        original_name=source.original_name,
        origin_device=source.origin_device,
        origin_path=source.origin_path,
        checksum=source.checksum,
        size=source.size,
        imported_at=source.imported_at,
        exists=path.is_file(),
        archived_from=archive.archived_from(object_session(source), source),
    )


def _quasi_harmonic_out(calculation: Calculation) -> QuasiHarmonicOut | None:
    if calculation.type != CalculationType.FREQUENCY or calculation.result is None:
        return None
    s = thermo_settings.settings(object_session(calculation))  # D159: the investigation's
    out = QuasiHarmonicOut(temperature=s.qh_temperature, cutoff=s.qh_cutoff, correction=None)
    try:
        qh = energies.quasi_harmonic(calculation, s.qh_temperature, s.qh_cutoff)
    except thermochem.NotComputable as exc:
        out.code, out.message = exc.code, exc.message
        return out
    out.correction = qh.g_corr
    out.raised_modes = qh.raised_modes
    out.imaginary_excluded = qh.imaginary_excluded
    return out


def _thermo_out(calculation: Calculation) -> ThermoModelOut | None:
    found = thermo_model.of(calculation)
    return ThermoModelOut(**found.as_dict()) if found is not None else None


def _spin_out(calculation: Calculation) -> SpinOut | None:
    node = calculation.node
    found = spin.of(calculation, node.multiplicity if node is not None else None)
    return SpinOut(**found.as_dict()) if found is not None else None


def _calculation_out(request: Request, calculation: Calculation) -> CalculationOut:
    result = calculation.result
    parsed = calculation.parsed_level
    current = levels.fields_of(calculation.level)
    # D104: a basis set given at import for a file that names none is not an edit.
    expected = (
        {**parsed, "basis": parsed.get("basis_given") or parsed.get("basis", "")}
        if parsed
        else None
    )
    edited = bool(
        expected and current and any(expected.get(k, "") != v for k, v in current.items())
    )
    # D255: a frequency job shows the geometry level it is read at too, as energies key it
    linked = levels.linked_source(calculation) if calculation.type in levels.LINKED_TYPES else None
    shown = linked.level if linked is not None else calculation.geometry_level
    is_node_geometry = levels.node_geometry_calculation(calculation.node) is calculation
    return CalculationOut(
        id=calculation.id,
        node_id=calculation.node_id,
        type=calculation.type,
        program=calculation.program,
        program_version=calculation.program_version,
        level=_level_out(calculation.level),
        geometry_level=_level_out(shown),
        composite_label=levels.composite_label(calculation.level, shown),
        geometry_source_id=linked.id if linked is not None else None,
        parsed_level=parsed,
        level_edited=edited,
        route=calculation.route,
        title=calculation.title,
        step_index=calculation.step_index,
        step_count=calculation.step_count,
        termination=calculation.termination,
        charge=calculation.charge,
        multiplicity=calculation.multiplicity,
        parse_warnings=list(calculation.parse_warnings),
        constraints=list(calculation.constraints or []),
        pre_optimization=levels.continued_by(calculation) is not None,
        node_geometry=is_node_geometry,
        can_be_node_geometry=levels.can_give_node_geometry(calculation),
        mode_follow_end=local_result.mode_follow_end(calculation.route),
        warnings=[
            WarningOut(**w.as_dict())
            for w in warning_service.calculation_warnings(calculation, calculation.node)
        ],
        source_file=_source_out(request, calculation.source_file),
        result=ResultOut.model_validate(result, from_attributes=True) if result else None,
        quasi_harmonic=_quasi_harmonic_out(calculation),
        spin=_spin_out(calculation),
        thermo=_thermo_out(calculation),
        notes=calculation.notes,
        removed_points=calculation.removed_points or [],
        merged_from=calculation.merged_from,
        renumbered=calculation.atom_map is not None,
        set_aside=[
            energies.key_label(object_session(calculation), energies.LevelKey.decode(key))
            for key in calculation.set_aside or []
        ],
        created_at=calculation.created_at,
    )


@router.get("/nodes/{node_id}/calculations", response_model=list[CalculationOut])
def node_calculations(node_id: str, request: Request, session: DbSession):
    node = _get_node(session, node_id)
    ordered = sorted(node.calculations, key=lambda c: (c.created_at, c.step_index or 0))
    return [_calculation_out(request, c) for c in ordered]


class NodeGeometryOut(BaseModel):
    calculation_id: str
    level_label: str | None
    node_geometry: bool  # the node's own geometry
    pre_optimization: bool


@router.get("/nodes/{node_id}/geometries", response_model=list[NodeGeometryOut])
def node_geometries(node_id: str, session: DbSession):
    """D246: the optimized geometries the node holds, its own first, each by the optimization
    that ended on it; a local single point can be run at any of them."""
    node = _get_node(session, node_id)
    tolerance = thermo_settings.tolerance(session)  # D252
    return [
        NodeGeometryOut(
            calculation_id=c.id,
            level_label=levels.label(c.level),
            node_geometry=geometry.matches(c.geometry, node.geometry, tolerance),
            pre_optimization=levels.continued_by(c, tolerance) is not None,
        )
        for c in levels.node_geometries(node, tolerance)
    ]


def _get_calculation(session: Session, calculation_id: str) -> Calculation:
    calculation = session.get(Calculation, calculation_id)
    if calculation is None:
        raise HTTPException(404, "Calculation not found")
    return calculation


@router.get("/calculations/{calculation_id}", response_model=CalculationOut)
def get_calculation(calculation_id: str, request: Request, session: DbSession):
    return _calculation_out(request, _get_calculation(session, calculation_id))


@router.patch("/calculations/{calculation_id}", response_model=CalculationOut)
def update_calculation(
    calculation_id: str, body: CalculationIn, request: Request, session: ChangeSession
):
    """FR-CALC-05: level fields and the geometry level can be edited; the parsed values stay
    in parsed_level and every change is in the history (P13)."""
    calculation = _get_calculation(session, calculation_id)
    changes = body.model_dump(exclude_unset=True)
    before = (calculation.level_id, calculation.geometry_level_id)
    level_changes = {k: v for k, v in changes.items() if k in levels.LEVEL_FIELDS}
    if level_changes:
        fields = levels.fields_of(calculation.level) or {
            "program": calculation.program,
            **{k: "" for k in levels.LEVEL_FIELDS if k != "program"},
        }
        fields.update({k: (v or "").strip() for k, v in level_changes.items()})
        level = levels.get_or_create(session, fields)
        if level.id != calculation.level_id:
            history.record(
                session,
                "calculation",
                calculation.id,
                "update",
                "level",
                levels.label(calculation.level),
                levels.label(level),
            )
            calculation.level_id = level.id
            _follow_source(session, calculation, level)
    if "geometry_level_id" in changes and changes["geometry_level_id"] != (
        calculation.geometry_level_id
    ):
        new_level = None
        if changes["geometry_level_id"] is not None:
            new_level = session.get(LevelOfTheory, changes["geometry_level_id"])
            if new_level is None:
                raise HTTPException(422, "Unknown level of theory")
        history.record(
            session,
            "calculation",
            calculation.id,
            "update",
            "geometry_level",
            levels.label(calculation.geometry_level),
            levels.label(new_level),
        )
        calculation.geometry_level_id = new_level.id if new_level else None
        # D255: the calculation at that level it is at, when one there fits its coordinates;
        # else none, and the level set by hand counts (W-LINK says it fits no geometry).
        calculation.geometry_source = (
            levels.source_at_level(calculation, new_level.id)
            if new_level is not None and calculation.type in levels.LINKED_TYPES
            else None
        )
    if (
        "notes" in changes
        and changes["notes"] is not None
        and changes["notes"] != (calculation.notes)
    ):
        history.record(
            session,
            "calculation",
            calculation.id,
            "update",
            "notes",
            calculation.notes,
            changes["notes"],
        )
        calculation.notes = changes["notes"]
    session.flush()
    _follow_level(session, before, (calculation.level_id, calculation.geometry_level_id))
    session.expire(calculation)
    return _calculation_out(request, _get_calculation(session, calculation_id))


def _follow_source(session: Session, source: Calculation, level: LevelOfTheory) -> None:
    """D255, Q80: the single points at this calculation keep their link, and their stored
    geometry level follows its new level, each in the history; nothing is matched again."""
    linked = session.scalars(
        select(Calculation).where(
            Calculation.geometry_source_id == source.id,
            Calculation.type == CalculationType.SINGLE_POINT,
            Calculation.geometry_level_id.is_not(None),
            Calculation.geometry_level_id != level.id,
        )
    )
    for calculation in linked:
        history.record(
            session,
            "calculation",
            calculation.id,
            "update",
            "geometry_level",
            levels.label(calculation.geometry_level),
            levels.label(level),
        )
        calculation.geometry_level_id = level.id


def _follow_level(
    session: Session, before: tuple[str | None, str | None], after: tuple[str | None, str | None]
) -> None:
    """D251: once a level override leaves the old level with no calculation, the saved
    selectivities, turnovers and conformer equilibria and the remembered view on it move to
    the new one, each in the history, rather than showing a quiet "No G at this level"."""
    moved = {
        old: new
        for old, new in zip(before, after, strict=True)
        if old is not None and new is not None and old != new
    }
    moved = {old: new for old, new in moved.items() if energies.unused_levels(session, [old])}
    if moved:
        energies.rekey_saved(session, moved, source="manual")
        session.flush()


@router.get("/levels", response_model=list[LevelOut])
def list_levels(session: DbSession):
    found = sorted(levels.all_levels(session), key=lambda lv: levels.label(lv) or "")
    return [_level_out(level) for level in found]


# ---------- source files (FR-FILE) ----------


def _get_source(session: Session, source_id: str) -> SourceFile:
    source = session.get(SourceFile, source_id)
    if source is None:
        raise HTTPException(404, "File not found")
    return source


@router.patch("/source-files/{source_id}", response_model=SourceFileOut)
def update_source_file(
    source_id: str, body: SourceFileIn, request: Request, session: ChangeSession
):
    """FR-FILE-02: the origin name and path are user-editable. The copy itself never changes."""
    source = _get_source(session, source_id)
    for field, value in body.model_dump(exclude_unset=True).items():
        if value is None or getattr(source, field) == value.strip():
            continue
        history.record(
            session,
            "source_file",
            source.id,
            "update",
            field,
            getattr(source, field),
            value.strip(),
        )
        setattr(source, field, value.strip())
    session.flush()
    return _source_out(request, source)


@router.get("/source-files/{source_id}/download")
def download_source_file(source_id: str, request: Request, session: DbSession):
    source = _get_source(session, source_id)
    path = file_service.absolute_path(_investigation(request).folder, source)
    if not path.is_file():
        raise HTTPException(404, "The copied file is missing from the investigation folder")
    return FileResponse(path, filename=source.original_name or path.name)


@router.post("/source-files/{source_id}/open", status_code=204)
def open_source_file(source_id: str, request: Request, session: DbSession, reveal: bool = False):
    """FR-FILE-03: open the copy with the system's default program, or show it in the file
    manager. The server only runs on 127.0.0.1, so this acts on the user's own computer."""
    source = _get_source(session, source_id)
    path = file_service.absolute_path(_investigation(request).folder, source)
    if not path.is_file():
        raise HTTPException(404, "The copied file is missing from the investigation folder")
    try:
        file_service.launch(path, reveal=reveal)
    except OSError as exc:
        raise HTTPException(500, f"Could not open the file: {exc}") from exc


@router.get("/custom-names")
def custom_names(session: DbSession):
    bases = session.scalars(select(CustomBasis).order_by(CustomBasis.name))
    dispersions = session.scalars(select(CustomDispersion).order_by(CustomDispersion.name))
    return {
        "bases": [{"name": b.name, "elements": sorted(b.definition)} for b in bases],
        "dispersions": [{"name": d.name, "base": d.base, "iops": d.iops} for d in dispersions],
    }


# ---------- saved custom basis sets: inspect and download (D94) ----------


def _get_basis(session: Session, basis_id: str) -> CustomBasis:
    basis = session.get(CustomBasis, basis_id)
    if basis is None:
        raise HTTPException(404, "Basis set not found")
    return basis


def _basis_calculations(session: Session, name: str) -> list[dict[str, Any]]:
    """Gaussian calculations whose level, or geometry level, uses this basis set's name."""
    level_ids = set(
        session.scalars(
            select(LevelOfTheory.id).where(
                LevelOfTheory.basis == name, LevelOfTheory.program == "Gaussian"
            )
        )
    )
    if not level_ids:
        return []
    rows = session.execute(
        select(Calculation, Node)
        .join(Node, Node.id == Calculation.node_id)
        .where(Calculation.level_id.in_(level_ids) | Calculation.geometry_level_id.in_(level_ids))
        .order_by(Node.seq, Calculation.created_at)
    )
    return [
        {
            "id": calculation.id,
            "type": calculation.type,
            "node_id": node.id,
            "node_label": node.label,
            "geometry_level_only": calculation.level_id not in level_ids,
        }
        for calculation, node in rows
    ]


@router.get("/custom-bases")
def list_custom_bases(session: DbSession):
    """The saved custom basis sets with their elements and how many calculations use them."""
    return [
        {
            "id": b.id,
            "name": b.name,
            "description": b.description,
            "elements": basis_sets.sort_elements(b.definition),
            "created_at": b.created_at.replace(tzinfo=UTC),
            "calculation_count": len(_basis_calculations(session, b.name)),
        }
        for b in session.scalars(select(CustomBasis).order_by(CustomBasis.name))
    ]


@router.get("/custom-bases/{basis_id}")
def get_custom_basis(basis_id: str, session: DbSession):
    """One saved basis set in full: per element the contraction scheme, the shells with
    exponents and coefficients, the ECP and its Gaussian input text, and the calculations
    that use it."""
    basis = _get_basis(session, basis_id)
    return {
        "id": basis.id,
        "name": basis.name,
        "description": basis.description,
        "created_at": basis.created_at.replace(tzinfo=UTC),
        "elements": basis_sets.describe(basis.definition),
        "calculations": _basis_calculations(session, basis.name),
    }


@router.get("/custom-bases/{basis_id}/file")
def custom_basis_file(basis_id: str, session: DbSession, elements: str | None = None):
    """The basis set as a Gaussian Gen/GenECP basis file (.gbs); `elements` (comma-separated
    symbols) limits it to those elements."""
    basis = _get_basis(session, basis_id)
    chosen = [e.strip() for e in elements.split(",") if e.strip()] if elements else None
    if chosen is not None:
        unknown = [e for e in chosen if e not in basis.definition]
        if unknown or not chosen:
            raise HTTPException(
                422, f"{basis.name} does not define {', '.join(unknown) or 'these elements'}"
            )
    text = basis_sets.gaussian_file(basis.name, basis.definition, chosen)
    name = downloads.file_name(basis.name, "basis")
    return Response(
        content=text.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": downloads.attachment(f"{name}.gbs")},
    )
