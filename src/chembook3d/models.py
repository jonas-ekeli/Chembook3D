"""Database records for one investigation (docs/spec/05 §1): nodes, calculations with their
levels of theory, results and copied source files, named custom basis sets and dispersions,
reaction steps, branches, transitions and group nodes, and the change history."""

import json
import uuid
import zlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, foreign, mapped_column, relationship


def new_id() -> str:
    return uuid.uuid4().hex


def utcnow() -> datetime:
    """Naive UTC: SQLite has no time-zone type, so all stored times are UTC by convention."""
    return datetime.now(UTC).replace(tzinfo=None)


class Status(StrEnum):
    """D19: one status per node, transition and branch; set only by the user."""

    PLANNED = "planned"
    RUNNING_EXTERNALLY = "running_externally"
    DONE = "done"
    FAILED = "failed"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class Role(StrEnum):
    """P1: drives imaginary-frequency warnings and direct-connection marking."""

    MINIMUM = "minimum"
    TRANSITION_STATE = "transition_state"
    UNSPECIFIED = "unspecified"


class NodeKind(StrEnum):
    """D69: a pathway node, or a free species (a substrate or a fragment that joins or leaves
    on a transition). A free species is not drawn on the canvas and has no step, branch,
    group or edges."""

    NODE = "node"
    SPECIES = "species"


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


class InvestigationInfo(Base):
    __tablename__ = "investigation_info"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    # Names of the one-off repairs (services/repairs.py) this investigation has had (D100).
    repairs: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")
    # D105: what the notebook showed when last used (energy level, type, reference, filters,
    # expanded groups, the energy drawer's pathways); view only, not in the history.
    view_state: Mapped[dict[str, Any]] = mapped_column(default=dict, server_default="{}")
    # D159: the investigation's G_qh temperature (K) and cutoff (cm⁻¹) and the standard state
    # of G and G_qh, every change in the history (services/thermo_settings.py). None until set
    # from the app's settings (at creation, or by the repair `thermochemistry`).
    qh_temperature: Mapped[float | None] = mapped_column(default=None)
    qh_cutoff: Mapped[float | None] = mapped_column(default=None)
    standard_state: Mapped[str | None] = mapped_column(String(16), default=None)
    # D252: the RMSD (Å) within which a calculation is at a geometry (ID-7), the investigation's
    # own so matching is the same on every computer; None until set from the app's settings
    # (at creation, or by the repair `geometry_tolerance`).
    geometry_tolerance: Mapped[float | None] = mapped_column(default=None)
    # D235: the investigation's own id, apart from its folder (a playground merges only into the
    # investigation whose id it holds). Set by migration 0032 for older investigations.
    uuid: Mapped[str | None] = mapped_column(String(32), default=new_id)
    # D235: set only in a playground, a working copy at <original>/playgrounds/<name>/: the
    # original's uuid, the path back to it (relative, NFR-PORT-01), the playground's name, when
    # it was made, the original's last history entry then (to count its changes since) and,
    # once merged, when (playgrounds.py).
    playground_of: Mapped[str | None] = mapped_column(String(32), default=None)
    playground_original: Mapped[str | None] = mapped_column(String(200), default=None)
    playground_name: Mapped[str | None] = mapped_column(String(200), default=None)
    playground_created_at: Mapped[datetime | None] = mapped_column(default=None)
    playground_history_id: Mapped[int | None] = mapped_column(default=None)
    playground_merged_at: Mapped[datetime | None] = mapped_column(default=None)


class Node(Base):
    __tablename__ = "nodes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    # Creation order. Timestamps can tie (the Windows clock ticks every ~15 ms) and ids are
    # random, so neither gives a stable order.
    seq: Mapped[int] = mapped_column(
        Integer, index=True, default=text("(SELECT COALESCE(MAX(seq), 0) + 1 FROM nodes)")
    )
    label: Mapped[str] = mapped_column(String(200), default="")
    kind: Mapped[str] = mapped_column(String(16), default=NodeKind.NODE, server_default="node")
    role: Mapped[str] = mapped_column(String(32), default=Role.UNSPECIFIED)
    charge: Mapped[int | None] = mapped_column(Integer, default=None)
    multiplicity: Mapped[int | None] = mapped_column(Integer, default=None)
    status: Mapped[str] = mapped_column(String(32), default=Status.PLANNED)
    tags: Mapped[list[Any]] = mapped_column(default=list)
    notes: Mapped[str] = mapped_column(Text, default="")
    # Geometry as [[element, x, y, z], ...] in Å; None until coordinates are entered.
    geometry: Mapped[list[Any] | None] = mapped_column(default=None)
    derived_from_id: Mapped[str | None] = mapped_column(
        ForeignKey("nodes.id", ondelete="SET NULL"), default=None
    )
    # Pathway structure (phase 3). A node has at most one step (FR-STEP-02) and at most one
    # branch (P5). Group members have no branch; `origin_branch_id` records the branch a member
    # came from, as information only (D13, P4).
    step_id: Mapped[str | None] = mapped_column(
        ForeignKey("reaction_steps.id", ondelete="SET NULL"), default=None, index=True
    )
    branch_id: Mapped[str | None] = mapped_column(
        ForeignKey("branches.id", ondelete="SET NULL"), default=None, index=True
    )
    group_id: Mapped[str | None] = mapped_column(
        ForeignKey("group_nodes.id", ondelete="SET NULL"), default=None, index=True
    )
    origin_branch_id: Mapped[str | None] = mapped_column(
        ForeignKey("branches.id", ondelete="SET NULL"), default=None
    )
    # D89: a member's place in its group's order, which every member layout follows.
    group_position: Mapped[int | None] = mapped_column(default=None)
    # D193: the sub-investigation whose canvas the node is drawn on; None is the main canvas.
    # A group member is always on its group's canvas. `pos_x`/`pos_y` are on that canvas.
    canvas_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "sub_investigations.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_nodes_canvas_id",
        ),
        default=None,
        index=True,
    )
    pos_x: Mapped[float] = mapped_column(default=0.0)
    pos_y: Mapped[float] = mapped_column(default=0.0)
    # The orientation saved from the 3D view as a unit quaternion [x, y, z, w] turning the
    # coordinates (about their centre) into the picture: x right, y up, z towards the viewer.
    # Structure-mode cards draw the node this way; None means the default (principal axes).
    view_rotation: Mapped[list[Any] | None] = mapped_column(default=None)
    # D121: the edge a scan path node was run on, shown there as a chip; the link is in the
    # history. `on_edge_only` takes the box off the canvas while the chip stands for it
    # (layout, no history, like A29).
    path_edge_id: Mapped[str | None] = mapped_column(
        # use_alter: nodes and transitions point at each other.
        ForeignKey(
            "transitions.id", ondelete="SET NULL", use_alter=True, name="fk_nodes_path_edge_id"
        ),
        default=None,
    )
    on_edge_only: Mapped[bool] = mapped_column(default=False, server_default=text("0"))
    # D160: a free species' concentration ({"kind": "1 M" | "neat" | "molar", ...}, see
    # `services/concentrations.py`); None follows the investigation's standard state.
    concentration: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    # D343c: the relative energies papers report for this node, apart from its calculations; no
    # energy of the app reads them. Entries as `services/reported_energies.py` writes them.
    reported: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)

    # D131: a TS's IRC parts are calculations of the node too, kept apart so they never give
    # the node an energy, a geometry or a calculation to match: `calculations` leaves them out.
    calculations: Mapped[list["Calculation"]] = relationship(
        back_populates="node",
        cascade="all, delete-orphan",
        passive_deletes=True,
        primaryjoin="and_(Node.id == Calculation.node_id, Calculation.irc_part.is_(None))",
    )
    irc_calculations: Mapped[list["Calculation"]] = relationship(
        primaryjoin="and_(Node.id == Calculation.node_id, Calculation.irc_part.is_not(None))",
        viewonly=True,
        order_by="Calculation.created_at",
    )


class CalculationType(StrEnum):
    """FR-CALC-01."""

    OPTIMIZATION = "optimization"
    TS_OPTIMIZATION = "ts_optimization"
    FREQUENCY = "frequency"
    SINGLE_POINT = "single_point"
    CONFORMER_SEARCH = "conformer_search"
    OTHER = "other"


class LevelOfTheory(Base):
    """FR-CALC-02: two levels are equal only if all five parts match. A custom basis set or
    IOp-modified dispersion is stored by its user-given name (FR-CALC-03, D59). Empty text
    means "none" (no dispersion, gas phase)."""

    __tablename__ = "levels_of_theory"
    __table_args__ = (
        UniqueConstraint("program", "method", "basis", "dispersion", "solvation_model", "solvent"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    program: Mapped[str] = mapped_column(String(32))
    method: Mapped[str] = mapped_column(String(64), default="")
    basis: Mapped[str] = mapped_column(String(64), default="")
    dispersion: Mapped[str] = mapped_column(String(64), default="")
    solvation_model: Mapped[str] = mapped_column(String(32), default="")
    solvent: Mapped[str] = mapped_column(String(64), default="")


class CustomBasis(Base):
    """A named GEN/GENECP basis (FR-CALC-03). `definition` holds the basis and ECP text per
    element as Gaussian printed it; `fingerprints` its hashes, used to recognise the same
    basis in later imports, also for molecules with other elements."""

    __tablename__ = "custom_bases"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    definition: Mapped[dict[str, Any]] = mapped_column(default=dict)
    fingerprints: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class CustomDispersion(Base):
    """A named IOp-modified dispersion, e.g. GD3BJ with IOp(3/174–178) = "GD3MBJ" (D59)."""

    __tablename__ = "custom_dispersions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    base: Mapped[str] = mapped_column(String(64), default="")
    iops: Mapped[dict[str, Any]] = mapped_column(default=dict)
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class SourceFile(Base):
    """A copy of an imported file inside the investigation (D16, FR-FILE-01/02). The copy
    lives at `stored_path`, relative to the investigation folder with '/' separators, and is
    never modified. One file can hold several calculations (one per job step)."""

    __tablename__ = "source_files"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    stored_path: Mapped[str] = mapped_column(String(512))
    original_name: Mapped[str] = mapped_column(String(255), default="")
    origin_device: Mapped[str] = mapped_column(String(200), default="")
    origin_path: Mapped[str] = mapped_column(Text, default="")
    checksum: Mapped[str] = mapped_column(String(64), index=True)  # SHA-256
    size: Mapped[int] = mapped_column(Integer, default=0)
    imported_at: Mapped[datetime] = mapped_column(default=utcnow)


class Calculation(Base):
    __tablename__ = "calculations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    node_id: Mapped[str] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(32), default=CalculationType.OTHER)
    program: Mapped[str] = mapped_column(String(32), default="")
    program_version: Mapped[str] = mapped_column(String(32), default="", server_default=text("''"))
    level_id: Mapped[str | None] = mapped_column(
        ForeignKey("levels_of_theory.id", ondelete="SET NULL"), default=None
    )
    # FR-CALC-04: for single points, the level the node's geometry was optimized at.
    geometry_level_id: Mapped[str | None] = mapped_column(
        ForeignKey("levels_of_theory.id", ondelete="SET NULL"), default=None
    )
    # The level as parsed from the file; `level_id` may later point to a user override (P13).
    parsed_level: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    route: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    title: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    step_index: Mapped[int | None] = mapped_column(Integer, default=None)  # 1-based, in file
    step_count: Mapped[int | None] = mapped_column(Integer, default=None)
    termination: Mapped[str] = mapped_column(
        String(16), default="unknown", server_default="unknown"
    )
    charge: Mapped[int | None] = mapped_column(Integer, default=None)
    multiplicity: Mapped[int | None] = mapped_column(Integer, default=None)
    # The geometry this calculation ended on, [[element, x, y, z], ...] (W-GEOM, INV-6).
    geometry: Mapped[list[Any] | None] = mapped_column(default=None)
    # D168: the geometry an optimization started from, so a later optimization that started
    # where an earlier one ended shows that one as its pre-optimization (D100, D165).
    start_geometry: Mapped[list[Any] | None] = mapped_column(default=None)
    # W-PARSE fields
    parse_warnings: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")
    # D157: what held the structure (a scan, frozen coordinates or atoms), as the parser
    # describes it; such an optimization is never a geometry level (W-CONSTRAINED).
    constraints: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")
    source_file_id: Mapped[str | None] = mapped_column(
        ForeignKey("source_files.id", ondelete="SET NULL"), default=None, index=True
    )
    notes: Mapped[str] = mapped_column(Text, default="")
    # D117: the scan points (1-based) a scan path leaves out; its file is never changed.
    removed_points: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")
    # D131: an IRC part of a TS node ("path", "end_opt" or "end_freq"), never one of the node's
    # own calculations, and its direction: the path's as the file states it ("forward",
    # "reverse" or "both"), or the end of the path an end point's job was run from.
    irc_part: Mapped[str | None] = mapped_column(String(16), default=None)
    irc_direction: Mapped[str | None] = mapped_column(String(16), default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    # D262c: a calculation merged from another node keeps its node's numbering in the database;
    # for each atom in that numbering, the atom (0-based) of its stored file's step. Frames read
    # from the file go through it (services/atom_maps.py). None: the file's own order.
    atom_map: Mapped[list[Any] | None] = mapped_column(default=None)
    # D262h: where a merge brought it from, {"node_id", "label", "at", "entry_id"}; None for one
    # imported onto its node.
    merged_from: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    # D262d: the composite level keys (`levelId~geometryLevelId`) at which a merge set it aside:
    # shown, not counted, while calculations not set aside remain there (A181).
    set_aside: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")

    # D255: for a single point or frequency job, the calculation whose geometry it is at (a
    # free optimization, or on a node without one its frequency job, D204), stored at import
    # by the shared rule (levels.Sources) and kept when levels are overridden (Q80). None when
    # it is at no known geometry, or the calculation was removed (then the rule applies).
    geometry_source_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "calculations.id", ondelete="SET NULL", name="fk_calculations_geometry_source_id"
        ),
        default=None,
    )

    node: Mapped[Node] = relationship(back_populates="calculations")
    level: Mapped[LevelOfTheory | None] = relationship(foreign_keys=[level_id])
    geometry_level: Mapped[LevelOfTheory | None] = relationship(foreign_keys=[geometry_level_id])
    geometry_source: Mapped["Calculation | None"] = relationship(
        remote_side=[id], foreign_keys=[geometry_source_id]
    )
    source_file: Mapped[SourceFile | None] = relationship()
    result: Mapped["CalculationResult | None"] = relationship(
        back_populates="calculation", cascade="all, delete-orphan", passive_deletes=True
    )


class CalculationResult(Base):
    """Parsed results of one calculation (docs/spec/05 §1), in hartree, K and atm. Printed
    thermochemistry lines are kept verbatim in `printed`."""

    __tablename__ = "calculation_results"

    calculation_id: Mapped[str] = mapped_column(
        ForeignKey("calculations.id", ondelete="CASCADE"), primary_key=True
    )
    energy: Mapped[float | None] = mapped_column(default=None)  # final SCF energy
    zpe: Mapped[float | None] = mapped_column(default=None)
    e_corr: Mapped[float | None] = mapped_column(default=None)
    h_corr: Mapped[float | None] = mapped_column(default=None)
    g_corr: Mapped[float | None] = mapped_column(default=None)
    e_zpe: Mapped[float | None] = mapped_column(default=None)
    e_thermal: Mapped[float | None] = mapped_column(default=None)
    h: Mapped[float | None] = mapped_column(default=None)
    g: Mapped[float | None] = mapped_column(default=None)
    temperature: Mapped[float | None] = mapped_column(default=None)
    pressure: Mapped[float | None] = mapped_column(default=None)
    molecular_mass: Mapped[float | None] = mapped_column(default=None)
    symmetry_number: Mapped[int | None] = mapped_column(Integer, default=None)
    point_group: Mapped[str | None] = mapped_column(String(16), default=None)
    rotational_constants: Mapped[list[Any] | None] = mapped_column(default=None)  # GHz
    rotational_temperatures: Mapped[list[Any] | None] = mapped_column(default=None)  # K
    frequencies: Mapped[list[Any]] = mapped_column(default=list)  # cm⁻¹, imaginary negative
    # Large; loaded only when used (the 3D mode animation in phase 3).
    reduced_masses: Mapped[list[Any]] = mapped_column(default=list, deferred=True)
    imaginary_count: Mapped[int | None] = mapped_column(Integer, default=None)
    # D242: a TS guess's check of its saddle, a Hessian over the reacting region only: its
    # imaginary wavenumbers (cm⁻¹, negative), the region (0-based atoms), the level and the
    # first imaginary mode [atom][xyz] (zero outside the region). Kept apart from `frequencies`
    # so it never gives a ZPE or G and never counts as a frequency job (EN-4).
    mode_check: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    optimization_converged: Mapped[bool | None] = mapped_column(default=None)
    geometry_count: Mapped[int] = mapped_column(Integer, default=0)
    printed: Mapped[dict[str, Any]] = mapped_column(default=dict)

    calculation: Mapped[Calculation] = relationship(back_populates="result")
    # D247: the normal modes, [mode][atom][xyz], live in a table of their own, compressed;
    # loaded only when `normal_modes` is read (the 3D mode animation, a TS's imaginary mode).
    modes: Mapped["NormalModes | None"] = relationship(
        primaryjoin=lambda: CalculationResult.calculation_id == foreign(NormalModes.calculation_id),
        cascade="all, delete-orphan",
        passive_deletes=True,
        uselist=False,
    )

    @property
    def normal_modes(self) -> list[Any]:
        return [] if self.modes is None else self.modes.value

    @normal_modes.setter
    def normal_modes(self, value: list[Any] | None) -> None:
        self.modes = NormalModes.of(value) if value else None


class NormalModes(Base):
    """D247: a frequency job's normal modes, [mode][atom][xyz] in the numbering and the frame
    of the calculation's geometry (D325: Gaussian may print them in another), kept as
    zlib-compressed JSON. They are three quarters of a database stored as plain JSON on
    the results row (0.3 to 0.5 MB for a 90-atom job), about eight times smaller this way,
    and read only when a mode is shown or a TS's imaginary mode is followed."""

    __tablename__ = "normal_modes"

    calculation_id: Mapped[str] = mapped_column(
        ForeignKey("calculations.id", ondelete="CASCADE"), primary_key=True
    )
    data: Mapped[bytes] = mapped_column(LargeBinary)

    @classmethod
    def of(cls, modes: list[Any]) -> "NormalModes":
        return cls(data=pack_modes(modes))

    @property
    def value(self) -> list[Any]:
        return unpack_modes(self.data)


def pack_modes(modes: list[Any]) -> bytes:
    """D247: normal modes as stored, zlib-compressed compact JSON. No number is rounded."""
    return zlib.compress(json.dumps(modes, separators=(",", ":")).encode(), 9)


def unpack_modes(data: bytes) -> list[Any]:
    return json.loads(zlib.decompress(data))


class ReactionStep(Base):
    """A conceptual position in the mechanism shared by all branches (D3, P2), in a
    user-defined order (FR-STEP-01)."""

    __tablename__ = "reaction_steps"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    position: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(200), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


branch_parents = Table(
    "branch_parents",
    Base.metadata,
    Column("branch_id", ForeignKey("branches.id", ondelete="CASCADE"), primary_key=True),
    Column("parent_id", ForeignKey("branches.id", ondelete="CASCADE"), primary_key=True),
)


class Branch(Base):
    """A named, coloured lineage (D12). Parents: one for a split, several for the outgoing
    branch of a reconnection (02 §2)."""

    __tablename__ = "branches"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    seq: Mapped[int] = mapped_column(
        Integer, default=text("(SELECT COALESCE(MAX(seq), 0) + 1 FROM branches)")
    )
    name: Mapped[str] = mapped_column(String(200), default="")
    colour: Mapped[str] = mapped_column(String(16), default="#2459c6")
    status: Mapped[str] = mapped_column(String(32), default=Status.PLANNED)
    notes: Mapped[str] = mapped_column(Text, default="")
    # FR-BR-02: the node whose branch was split into this one.
    # use_alter breaks the nodes ↔ branches foreign-key cycle for table sorting only.
    split_node_id: Mapped[str | None] = mapped_column(
        ForeignKey("nodes.id", ondelete="SET NULL", use_alter=True), default=None
    )
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    parents: Mapped[list["Branch"]] = relationship(
        secondary=branch_parents,
        primaryjoin=lambda: Branch.id == branch_parents.c.branch_id,
        secondaryjoin=lambda: Branch.id == branch_parents.c.parent_id,
        order_by=lambda: Branch.seq,
    )


group_incoming_branches = Table(
    "group_incoming_branches",
    Base.metadata,
    Column("group_id", ForeignKey("group_nodes.id", ondelete="CASCADE"), primary_key=True),
    Column("branch_id", ForeignKey("branches.id", ondelete="CASCADE"), primary_key=True),
)


class GroupNode(Base):
    """A canvas node holding several member nodes and at most one representative chosen by
    the user (D18, FR-GRP-02). Used for reconnections (D13) and later CREST ensembles (D46)."""

    __tablename__ = "group_nodes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    seq: Mapped[int] = mapped_column(
        Integer, default=text("(SELECT COALESCE(MAX(seq), 0) + 1 FROM group_nodes)")
    )
    label: Mapped[str] = mapped_column(String(200), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    step_id: Mapped[str | None] = mapped_column(
        ForeignKey("reaction_steps.id", ondelete="SET NULL"), default=None
    )
    representative_id: Mapped[str | None] = mapped_column(
        ForeignKey("nodes.id", ondelete="SET NULL", use_alter=True), default=None
    )
    outgoing_branch_id: Mapped[str | None] = mapped_column(
        ForeignKey("branches.id", ondelete="SET NULL"), default=None
    )
    # D193: the canvas the group and all its members are on (None: the main canvas).
    canvas_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "sub_investigations.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_group_nodes_canvas_id",
        ),
        default=None,
        index=True,
    )
    pos_x: Mapped[float] = mapped_column(default=0.0)
    pos_y: Mapped[float] = mapped_column(default=0.0)
    # How expanded members are laid out: "grid", "vertical" or "horizontal" (A21).
    layout: Mapped[str] = mapped_column(String(16), default="grid", server_default="grid")
    # D197: its members' cards show their Boltzmann population % (a view choice, no history).
    show_populations: Mapped[bool] = mapped_column(default=False, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    incoming_branches: Mapped[list[Branch]] = relationship(
        secondary=group_incoming_branches, order_by=lambda: Branch.seq
    )


class SubInvestigation(Base):
    """D193, FR-SUB-01: a box on a canvas that holds a canvas of its own, for a side mechanism
    (a conformer interconversion, a decomposition path) kept out of the main canvas. Nodes and
    groups on it have `canvas_id` set to it; a sub-investigation inside it has it as `parent_id`.
    The box has no energy and no edges of its own: edges end at the real nodes inside, and
    the canvas draws them to the box (Q59). Its face is one node inside, shown as a picture."""

    __tablename__ = "sub_investigations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    seq: Mapped[int] = mapped_column(
        Integer, default=text("(SELECT COALESCE(MAX(seq), 0) + 1 FROM sub_investigations)")
    )
    label: Mapped[str] = mapped_column(String(200), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    # The canvas the box is drawn on: another sub-investigation (Q61), or None for the main one.
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("sub_investigations.id", ondelete="SET NULL"), default=None, index=True
    )
    pos_x: Mapped[float] = mapped_column(default=0.0)
    pos_y: Mapped[float] = mapped_column(default=0.0)
    # The node whose structure the closed box shows; a node inside it, at any depth.
    face_id: Mapped[str | None] = mapped_column(
        ForeignKey("nodes.id", ondelete="SET NULL", use_alter=True), default=None
    )
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Transition(Base):
    """A directed edge between two nodes or group nodes (D3, FR-EDGE-01). Each end is either a
    node or a group. Whether it is a direct connection ("no TS", D53) is computed from the
    endpoints' roles, so it follows role changes."""

    __tablename__ = "transitions"
    __table_args__ = (
        CheckConstraint("(source_node_id IS NULL) != (source_group_id IS NULL)", name="one_source"),
        CheckConstraint("(target_node_id IS NULL) != (target_group_id IS NULL)", name="one_target"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    seq: Mapped[int] = mapped_column(
        Integer, default=text("(SELECT COALESCE(MAX(seq), 0) + 1 FROM transitions)")
    )
    source_node_id: Mapped[str | None] = mapped_column(
        ForeignKey("nodes.id", ondelete="CASCADE"), default=None, index=True
    )
    source_group_id: Mapped[str | None] = mapped_column(
        ForeignKey("group_nodes.id", ondelete="CASCADE"), default=None, index=True
    )
    target_node_id: Mapped[str | None] = mapped_column(
        ForeignKey("nodes.id", ondelete="CASCADE"), default=None, index=True
    )
    target_group_id: Mapped[str | None] = mapped_column(
        ForeignKey("group_nodes.id", ondelete="CASCADE"), default=None, index=True
    )
    status: Mapped[str] = mapped_column(String(32), default=Status.PLANNED)
    notes: Mapped[str] = mapped_column(Text, default="")
    # D76: the side of each box the arrow leaves from and arrives at; display only.
    source_side: Mapped[str] = mapped_column(String(8), default="right", server_default="right")
    target_side: Mapped[str] = mapped_column(String(8), default="left", server_default="left")
    # D264: an edge Claude proposed (`services/proposals.py`): its confidence (high, medium,
    # low; A184), the evidence that settled it, and "open" until the user accepts it, then
    # "accepted". `review` is None on an ordinary edge, never proposed (migration 0039).
    confidence: Mapped[str | None] = mapped_column(String(8), default=None)
    evidence: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    review: Mapped[str | None] = mapped_column(String(16), default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    species: Mapped[list["TransitionSpecies"]] = relationship(
        back_populates="transition",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by=lambda: (TransitionSpecies.created_at, TransitionSpecies.id),
    )

    @property
    def source_id(self) -> str:
        return self.source_node_id or self.source_group_id  # type: ignore[return-value]

    @property
    def target_id(self) -> str:
        return self.target_node_id or self.target_group_id  # type: ignore[return-value]


class TransitionSpecies(Base):
    """D69: a free species that joins (association) or leaves (dissociation) on a transition,
    `count` times. Profiles, the energy table and edge differences add or subtract its energy
    so every point on a pathway has the same atoms."""

    __tablename__ = "transition_species"
    __table_args__ = (
        UniqueConstraint("transition_id", "species_id", name="one_entry_per_species"),
        CheckConstraint("direction IN ('joins', 'leaves')", name="direction_known"),
        CheckConstraint("count >= 1", name="count_positive"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    transition_id: Mapped[str] = mapped_column(
        ForeignKey("transitions.id", ondelete="CASCADE"), index=True
    )
    species_id: Mapped[str] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"), index=True)
    direction: Mapped[str] = mapped_column(String(8))
    count: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    transition: Mapped[Transition] = relationship(back_populates="species")


class HistoryEntry(Base):
    """FR-HIST-01: append-only record of every change."""

    __tablename__ = "history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    record_type: Mapped[str] = mapped_column(String(32))
    record_id: Mapped[str] = mapped_column(String(32), index=True)
    # create | update | delete, and split | reconnect | add_members | remove_member | dissolve
    # for the structural actions that INV-3 requires to be recorded as one explicit entry each.
    action: Mapped[str] = mapped_column(String(16))
    field: Mapped[str | None] = mapped_column(String(64), default=None)
    old_value: Mapped[Any] = mapped_column(JSON, nullable=True, default=None)
    new_value: Mapped[Any] = mapped_column(JSON, nullable=True, default=None)
    source: Mapped[str] = mapped_column(String(16), default="manual")  # manual | import
    # D235h: an entry a playground's merge copied into the original points to the merge's own
    # entry ("Merged from playground"), written first; None for every other entry.
    merge_entry_id: Mapped[int | None] = mapped_column(Integer, default=None, index=True)


class AlignmentSet(Base):
    """D80, FR-3D-07: a named set of alignment atoms ("Ru–CAAC core"), one list per node, for
    overlays. Layout-like data: saved in the investigation but not in the history (A31)."""

    __tablename__ = "alignment_sets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    entries: Mapped[list["AlignmentSetAtoms"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by=lambda: (AlignmentSetAtoms.created_at, AlignmentSetAtoms.node_id),
    )


class AlignmentSetAtoms(Base):
    """One node's alignment atoms in a set: 1-based numbers of the full structure, paired in
    order with the other nodes' lists. Deleting the node removes it from the set."""

    __tablename__ = "alignment_set_atoms"

    set_id: Mapped[str] = mapped_column(
        ForeignKey("alignment_sets.id", ondelete="CASCADE"), primary_key=True
    )
    node_id: Mapped[str] = mapped_column(
        ForeignKey("nodes.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    atoms: Mapped[list[Any]] = mapped_column(default=list)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class StericProfile(Base):
    """D81, FR-STER-01: a named, saved parameter set for buried volume and steric maps
    (SambVca-style). Its atoms are kept per node, as alignment sets keep theirs (D80).
    Layout-like data: saved in the investigation but not in the history (A32)."""

    __tablename__ = "steric_profiles"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    radius: Mapped[float] = mapped_column(default=3.5)  # sphere radius, Å
    radii: Mapped[str] = mapped_column(String(16), default="bondi")  # bondi | crc
    radii_scale: Mapped[float] = mapped_column(default=1.17)
    include_hydrogens: Mapped[bool] = mapped_column(default=False)
    mesh: Mapped[float] = mapped_column(default=0.1)  # grid step for the volume and map, Å
    # The map's colour scale runs from -map_limit to +map_limit Å; None means the radius.
    map_limit: Mapped[float | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    entries: Mapped[list["StericProfileAtoms"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by=lambda: (StericProfileAtoms.created_at, StericProfileAtoms.node_id),
    )


class StericProfileAtoms(Base):
    """One node's atoms in a steric profile (1-based numbers of the full structure), and the
    last result computed for it together with the inputs it was computed from, so the app
    can tell when the result is out of date. Deleting the node removes it from the profile."""

    __tablename__ = "steric_profile_atoms"

    profile_id: Mapped[str] = mapped_column(
        ForeignKey("steric_profiles.id", ondelete="CASCADE"), primary_key=True
    )
    node_id: Mapped[str] = mapped_column(
        ForeignKey("nodes.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    centre: Mapped[list[Any]] = mapped_column(default=list)  # one atom, or a centroid's atoms
    z_axis: Mapped[list[Any]] = mapped_column(default=list)  # empty: not oriented
    xz_plane: Mapped[list[Any]] = mapped_column(default=list)
    excluded: Mapped[list[Any]] = mapped_column(default=list)
    result: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    result_inputs: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    computed_at: Mapped[datetime | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Selectivity(Base):
    """D83, FR-SEL-01: a saved selectivity: two or more named outcomes, each realised by one
    or more transition states, compared at one composite level and energy type. Unlike
    alignment sets and steric profiles it is in the history (S7)."""

    __tablename__ = "selectivities"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    seq: Mapped[int] = mapped_column(
        Integer, default=text("(SELECT COALESCE(MAX(seq), 0) + 1 FROM selectivities)")
    )
    name: Mapped[str] = mapped_column(String(200), unique=True)
    # A composite level key `levelId~geometryLevelId`; None until one is chosen.
    level: Mapped[str | None] = mapped_column(String(80), default=None)
    energy_type: Mapped[str] = mapped_column(String(8), default="G_qh")
    # K; None follows the investigation's G_qh temperature setting (D159).
    temperature: Mapped[float | None] = mapped_column(default=None)
    # "boltzmann": every TS of an outcome counts (Curtin–Hammett); "lowest": only its lowest.
    conformers: Mapped[str] = mapped_column(String(16), default="boltzmann")
    excess: Mapped[str] = mapped_column(String(8), default="ee")  # ee | de | none
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    # D103: a node or group id; every TS is then balanced by the free species along its route
    # from it (D72). No foreign key, as it may be either; a deleted one makes the result n/a.
    reference_id: Mapped[str | None] = mapped_column(String(32), default=None)

    outcomes: Mapped[list["SelectivityOutcome"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by=lambda: SelectivityOutcome.position,
    )


class SelectivityOutcome(Base):
    """One outcome ("R", "Z") of a selectivity, with an optional experimental amount on any
    scale (the amounts of all outcomes are normalised to a ratio)."""

    __tablename__ = "selectivity_outcomes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    selectivity_id: Mapped[str] = mapped_column(
        ForeignKey("selectivities.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(200), default="")
    experimental: Mapped[float | None] = mapped_column(default=None)

    members: Mapped[list["SelectivityMember"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by=lambda: SelectivityMember.position,
    )


class SelectivityMember(Base):
    """A node (one TS) or a group (all its members) in an outcome. Deleting the node or
    group takes it out of the outcome."""

    __tablename__ = "selectivity_members"
    __table_args__ = (
        CheckConstraint("(node_id IS NULL) != (group_id IS NULL)", name="one_member"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    outcome_id: Mapped[str] = mapped_column(
        ForeignKey("selectivity_outcomes.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0)
    node_id: Mapped[str | None] = mapped_column(
        ForeignKey("nodes.id", ondelete="CASCADE"), default=None, index=True
    )
    group_id: Mapped[str | None] = mapped_column(
        ForeignKey("group_nodes.id", ondelete="CASCADE"), default=None, index=True
    )


class EnergyProfile(Base):
    """D190, FR-EN-19: a saved energy profile, a named figure of pathways the drawer opens.
    Layout-like data: saved in the investigation but not in the history (A127)."""

    __tablename__ = "energy_profiles"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    seq: Mapped[int] = mapped_column(
        Integer, default=text("(SELECT COALESCE(MAX(seq), 0) + 1 FROM energy_profiles)")
    )
    name: Mapped[str] = mapped_column(String(200), unique=True)
    # Each pathway as {"ids": node and group ids in order, "branch_id": the branch it was
    # added for or None, "shown": drawn on the figure}. A pathway through a deleted node
    # is left out when the profile is read and handed over as `lost` (D221,
    # services/energy_profiles.py).
    paths: Mapped[list[Any]] = mapped_column(default=list)
    # D205: the node or group every pathway of the profile is relative to, apart from the
    # node cards' reference; None (or one no longer on its pathways): the first node shown.
    reference_id: Mapped[str | None] = mapped_column(String(32), default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Turnover(Base):
    """D86, FR-TOF-01: a saved turnover: the TOF of a closed catalytic cycle (A13) from the
    energetic-span model, at one composite level and energy type. Like selectivities it is in
    the history (S7)."""

    __tablename__ = "turnovers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    seq: Mapped[int] = mapped_column(
        Integer, default=text("(SELECT COALESCE(MAX(seq), 0) + 1 FROM turnovers)")
    )
    name: Mapped[str] = mapped_column(String(200), unique=True)
    # Node and group ids along the pathway, in order; the last returns to an earlier one,
    # closing the cycle (A13). Empty until a pathway is chosen. A deleted node stays listed,
    # so the result can say the pathway lost it.
    path: Mapped[list[Any]] = mapped_column(default=list)
    # A composite level key `levelId~geometryLevelId`; None until one is chosen.
    level: Mapped[str | None] = mapped_column(String(80), default=None)
    energy_type: Mapped[str] = mapped_column(String(8), default="G_qh")
    # K; None follows the investigation's G_qh temperature setting (D159).
    temperature: Mapped[float | None] = mapped_column(default=None)
    # T5: another turnover to compare with; deleting it clears the comparison.
    compare_id: Mapped[str | None] = mapped_column(
        ForeignKey("turnovers.id", ondelete="SET NULL"), default=None
    )
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ConformerEquilibrium(Base):
    """D171, FR-EQ-01: a saved conformer equilibrium: the populations of conformers the user
    chose, the rates of the TSs between them and the time they take to reach equilibrium, at
    one composite level and energy type. Like turnovers it is in the history."""

    __tablename__ = "conformer_equilibria"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    seq: Mapped[int] = mapped_column(
        Integer, default=text("(SELECT COALESCE(MAX(seq), 0) + 1 FROM conformer_equilibria)")
    )
    name: Mapped[str] = mapped_column(String(200), unique=True)
    # [{"id": node or group id, "count": n}, ...] in the user's order; a TS node is a barrier,
    # any other node a conformer, a group counts with its members (D171a). The count is the
    # number of equivalent structures the member stands for (D171d). A deleted id stays
    # listed, so the result can say a member was lost.
    members: Mapped[list[Any]] = mapped_column(default=list)
    # A composite level key `levelId~geometryLevelId`; None until one is chosen.
    level: Mapped[str | None] = mapped_column(String(80), default=None)
    energy_type: Mapped[str] = mapped_column(String(8), default="G_qh")
    # K; None follows the investigation's G_qh temperature setting (D159).
    temperature: Mapped[float | None] = mapped_column(default=None)
    # D171f: the conformer the populations start from over time; None: the start that takes
    # longest to reach equilibrium (A112).
    start_id: Mapped[str | None] = mapped_column(String(32), default=None)
    # D173: TS nodes and groups of the step that follows, for the Curtin–Hammett check; each is
    # balanced by the free species along its route from the lowest conformer.
    next_ids: Mapped[list[Any]] = mapped_column(default=list, server_default="[]")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class NodeNote(Base):
    """D85, FR-NOTE-01: a note pinned to one corner of a node's card on the canvas, holding
    formatted text and pictures. `body` is the cleaned HTML of `services/notes.py`; a picture
    in it is `<img data-note-image="…">`, naming a `NoteImage`. Its text, title, corner and
    colour are in the history (on the node, record type "note"); whether it is collapsed and
    its width are layout and are not (A35). D87: it can float apart from the card instead
    (`placement` "line" or "free"), its corner facing the card's corner at `offset_x`,
    `offset_y` px outward from it, and moves with the card; with "line" a line joins the two.
    `height` is set once it is resized (none: it fits its text). These are layout too (A37)."""

    __tablename__ = "node_notes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    # Creation order, which is the order of the notes stacked in one corner.
    seq: Mapped[int] = mapped_column(
        Integer, default=text("(SELECT COALESCE(MAX(seq), 0) + 1 FROM node_notes)")
    )
    node_id: Mapped[str] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"), index=True)
    corner: Mapped[str] = mapped_column(String(16), default="top-right")
    colour: Mapped[str] = mapped_column(String(16), default="yellow")
    title: Mapped[str] = mapped_column(String(200), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    collapsed: Mapped[bool] = mapped_column(default=False)
    width: Mapped[int] = mapped_column(Integer, default=260)  # px on the canvas at zoom 1
    placement: Mapped[str] = mapped_column(String(16), default="corner", server_default="corner")
    offset_x: Mapped[int] = mapped_column(Integer, default=40, server_default="40")
    offset_y: Mapped[int] = mapped_column(Integer, default=40, server_default="40")
    height: Mapped[int | None] = mapped_column(Integer, default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class NoteImage(Base):
    """A picture pasted or dropped into a note (PNG, JPEG, GIF, WebP, or SVG cleaned of
    scripts and outside links). Named by the SHA-256 of its bytes, so the same picture is
    kept once and a stored picture never changes."""

    __tablename__ = "note_images"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    media_type: Mapped[str] = mapped_column(String(32))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ArchiveLocation(Base):
    """D315h: the archive folder remembered for one server in this investigation: a folder the
    server's login can write (`/nird/datapeak/NS1234K`) or another host as `host:/path`. A
    setting, not in the history."""

    __tablename__ = "archive_locations"

    server_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    location: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class ArchiveRun(Base):
    """D315a: one archive script the app wrote on a server (services/archive.py): its plan, the
    token its report must carry, and where the script is. Only a report of this run is applied
    to it (D315c)."""

    __tablename__ = "archive_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(64))
    server_id: Mapped[str] = mapped_column(String(40))
    location: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    # Full path of the script on the server, as the keeper created it (exclusive create).
    script_path: Mapped[str] = mapped_column(Text, default="")
    # The last report read for it, full path on the server; "" until one is read.
    report_path: Mapped[str] = mapped_column(Text, default="")
    # The jobs and files of the script, as `archive.Plan.stored` keeps them.
    plan: Mapped[dict[str, Any]] = mapped_column(default=dict)
    state: Mapped[str] = mapped_column(String(16), default="written")  # written | applied


class ArchiveRecord(Base):
    """D315c: an output whose origin the archive took: the old origin device and path (the
    import-time ones, which `archive.import_origin` gives every reader that needs them) and the
    new. Removed again when its apply is undone, so a later run takes the file again."""

    __tablename__ = "archive_records"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    # One record per output while it stands (unique): two applies can never both take a file.
    source_file_id: Mapped[str] = mapped_column(
        ForeignKey("source_files.id", ondelete="CASCADE"), index=True, unique=True
    )
    run_id: Mapped[int] = mapped_column(ForeignKey("archive_runs.id", ondelete="CASCADE"))
    node_id: Mapped[str | None] = mapped_column(String(32), default=None)  # its node then
    old_device: Mapped[str] = mapped_column(String(200), default="")
    old_path: Mapped[str] = mapped_column(Text, default="")
    new_device: Mapped[str] = mapped_column(String(200), default="")
    new_path: Mapped[str] = mapped_column(Text, default="")
    # The job's folder below the archive location, '/'-separated (a node keeps its folder, D315f).
    job_folder: Mapped[str] = mapped_column(Text, default="")
    sha256: Mapped[str] = mapped_column(String(64), default="")  # of the archived copy
    # A229-4: the copy is not the file imported (often a job still running at import).
    differs_from_import: Mapped[bool] = mapped_column(default=False)
    entry_id: Mapped[int | None] = mapped_column(Integer, default=None, index=True)  # the apply
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ArchiveFile(Base):
    """D315d, A231: every file of a job an apply took (the outputs and their siblings), with
    the SHA-256 that the report showed for the original and its copy alike. Only the delete
    script reads them (`services/archive_delete.py`): it lists a file only with the sum kept
    here and checks both sides against it again. Removed with their apply's records by Undo."""

    __tablename__ = "archive_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entry_id: Mapped[int] = mapped_column(Integer, index=True)  # the apply's history entry
    run_id: Mapped[int] = mapped_column(ForeignKey("archive_runs.id", ondelete="CASCADE"))
    job_folder: Mapped[str] = mapped_column(Text)  # below the archive location
    # Full path on the run's server, or archive_script.PC for a file this computer sent.
    source: Mapped[str] = mapped_column(Text)
    destination: Mapped[str] = mapped_column(Text)  # below the archive location
    sha256: Mapped[str] = mapped_column(String(64))
