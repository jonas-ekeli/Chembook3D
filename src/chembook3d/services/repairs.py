"""One-off corrections of records an earlier version of the app got wrong. Each repair runs
once per investigation, when it is opened by a version that has it; its name is then kept in
`InvestigationInfo.repairs`. The database is backed up first: by the migration when one ran,
else by `investigation._run_repairs` (D248).

A repair that writes per-atom data read back from a stored file (geometries, modes, held
coordinates) must put it through the calculation's `atom_map` first (`atom_maps.mapped_step`):
a merged calculation keeps its node's numbering, not its file's (D262c)."""

import logging
import re
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from chembook3d.models import (
    Calculation,
    CalculationType,
    CustomDispersion,
    HistoryEntry,
    InvestigationInfo,
    LevelOfTheory,
    Node,
    NormalModes,
    pack_modes,
)
from chembook3d.parsers.common import (
    BSSE,
    FREQUENCY_SCALE,
    NOT_STATIONARY,
    SPIN_KEYS,
    THERMO_MODEL_KEYS,
)
from chembook3d.services import (
    archive,
    atom_maps,
    calculation_removal,
    energies,
    energy_profiles,
    geometry,
    history,
    imports,
    level_repair,
    levels,
    thermo_settings,
)

log = logging.getLogger(__name__)
SOURCE = "repair"


def _start_geometries(folder: Path, calculations: list[Calculation]) -> dict[str, list[Any]]:
    """The geometry each optimization started from, read again from its copied file."""
    parsed: dict[str, Any] = {}
    found: dict[str, list[Any]] = {}
    for calculation in calculations:
        source = calculation.source_file
        if source is None or calculation.step_index is None:
            continue
        if source.id not in parsed:
            try:
                data = (folder / source.stored_path).read_bytes()
                parsed[source.id] = imports.read_file(
                    data.decode("utf-8", errors="replace"), source.original_name
                )
            except (OSError, imports.ImportFailed):
                parsed[source.id] = None
        steps = getattr(parsed[source.id], "steps", None) or []
        step = next((s for s in steps if s.index == calculation.step_index), None)
        if step is not None and step.geometries:
            found[calculation.id] = imports._rows(step.geometries[0])
    return found


def _continue_pre_optimizations(
    session: Session, folder: Path, node: Node, tolerance: float
) -> bool:
    """D100: a node kept on its pre-optimization's geometry when a later optimization at
    another level started from it takes that optimization's result, as an import now does."""
    optimizations = [c for c in levels.optimizations(node) if c.geometry]
    if len({c.level_id for c in optimizations}) < 2:
        return False
    starts = _start_geometries(folder, optimizations)
    changed = False
    for _ in optimizations:  # a chain xTB → DFT → DFT moves at most once per optimization
        current = levels.optimization_at(node, node.geometry, tolerance)
        if current is None:
            break
        following = next(
            (
                c
                for c in optimizations
                if c.level_id != current.level_id
                and geometry.matches(starts.get(c.id), current.geometry, tolerance)
                and not geometry.matches(c.geometry, node.geometry, tolerance)
            ),
            None,
        )
        if following is None:
            break
        history.record(
            session,
            "node",
            node.id,
            "update",
            "geometry",
            node.geometry,
            following.geometry,
            source=SOURCE,
        )
        node.geometry = following.geometry
        changed = True
    return changed


def _set_by_hand(session: Session) -> set[str]:
    """Calculations whose geometry level the user (or Claude) set."""
    return set(
        session.scalars(
            select(HistoryEntry.record_id).where(
                HistoryEntry.record_type == "calculation",
                HistoryEntry.field == "geometry_level",
                HistoryEntry.source != SOURCE,
            )
        )
    )


def geometry_levels(session: Session, folder: Path) -> dict[str, int]:
    """D100: before it, a node kept a lower-level pre-optimization's geometry when a higher
    level optimization continued from it, and a single point took the level of the node's
    latest optimization rather than the one that ended on its geometry (DFT//xTB instead of
    SP//DFT). Fix both; a geometry level set by hand is kept, and a single point that no
    optimization of its node ended on is left for the user to set."""
    tolerance = thermo_settings.tolerance(session)
    by_hand = _set_by_hand(session)
    nodes = session.scalars(
        select(Node).options(
            selectinload(Node.calculations).selectinload(Calculation.source_file),
            selectinload(Node.calculations).selectinload(Calculation.level),
        )
    ).all()
    counts = {"nodes": 0, "single_points": 0}
    for node in nodes:
        if _continue_pre_optimizations(session, folder, node, tolerance):
            counts["nodes"] += 1
        counts["single_points"] += _single_point_levels(session, node, tolerance, by_hand)
    return counts


def _single_point_levels(session: Session, node: Node, tolerance: float, by_hand: set[str]) -> int:
    """D100: set each single point's geometry level to the optimization ending on its geometry
    (none when none does), except one set by hand; the number changed."""
    changed = 0
    for calculation in node.calculations:
        if (
            calculation.type != CalculationType.SINGLE_POINT
            or not calculation.geometry
            or calculation.id in by_hand
        ):
            continue
        found = levels.optimization_at(node, calculation.geometry, tolerance)
        new = found.level if found else None
        if calculation.geometry_level_id == (new.id if new else None):
            continue
        history.record(
            session,
            "calculation",
            calculation.id,
            "update",
            "geometry_level",
            levels.label(calculation.geometry_level),
            levels.label(new),
            source=SOURCE,
        )
        calculation.geometry_level_id = new.id if new else None
        changed += 1
    return changed


# D157: text that may mark a scan or a constraint in a Gaussian, ORCA or xTB output; only a
# file that has one is parsed again.
_MAY_BE_HELD = re.compile(
    rb"ModRedundant input section|\bScan\b|Frozen|NQMF=\s*[1-9]|NMMIF=\s*[1-9]|SURFACE SCAN|"
    rb"Parameter Scan|constrain|RELAXED SCAN|frozen atoms in %\s*:\s*\S+\s+[1-9]",
    re.IGNORECASE,
)


def constrained_steps(session: Session, folder: Path) -> dict[str, int]:
    """D157: before it, an optimization held by a scan, frozen coordinates or frozen atoms was
    imported like a free one and could give single points their geometry level. Read each
    calculation's copied file again for what held it, and set again the geometry level of the
    single points on the nodes that had one (not those set by hand). The node's role is left
    as it is; W-CONSTRAINED now shows on the calculation."""
    tolerance = thermo_settings.tolerance(session)
    calculations = session.scalars(
        select(Calculation).options(selectinload(Calculation.source_file))
    ).all()
    parsed: dict[str, Any] = {}
    counts = {"calculations": 0, "single_points": 0}
    affected: dict[str, Node] = {}
    for calculation in calculations:
        source = calculation.source_file
        if source is None or calculation.step_index is None or calculation.constraints:
            continue
        if source.id not in parsed:
            parsed[source.id] = None
            try:
                data = (folder / source.stored_path).read_bytes()
                if _MAY_BE_HELD.search(data):
                    parsed[source.id] = imports.read_file(
                        data.decode("utf-8", errors="replace"), source.original_name
                    )
            except (OSError, imports.ImportFailed):
                pass
        steps = getattr(parsed[source.id], "steps", None) or []
        step = next((s for s in steps if s.index == calculation.step_index), None)
        if step is None or not step.constraints:
            continue
        calculation.constraints = list(step.constraints)
        counts["calculations"] += 1
        if calculation.type in levels.OPTIMIZATION_TYPES and calculation.irc_part is None:
            affected[calculation.node_id] = calculation.node
    session.flush()
    by_hand = _set_by_hand(session)
    for node in affected.values():
        counts["single_points"] += _single_point_levels(session, node, tolerance, by_hand)
    return counts


def scan_path_edges(session: Session, folder: Path) -> dict[str, int]:
    """D121: scan path nodes imported from cloud jobs before they remembered their edge."""
    from chembook3d.services import scan_edges  # it imports the parsers through trajectory

    return scan_edges.link_imported(session, folder)


def _steps_again(
    session: Session,
    folder: Path,
    query,
    needle: bytes | None = None,
    unread: list[Calculation] | None = None,
) -> Iterator[tuple[Calculation, Any]]:
    """Each calculation the query finds with the step it came from, read again from its copied
    file (each file read once, and only when it holds `needle`); calculations whose file or
    step is gone are left out, and added to `unread` when it is given."""
    parsed: dict[str, Any] = {}
    without = set()  # the files that do not hold `needle`
    for calculation in session.scalars(
        query.options(selectinload(Calculation.result), selectinload(Calculation.source_file))
    ):
        source, result = calculation.source_file, calculation.result
        if source is None or result is None or calculation.step_index is None:
            if unread is not None:
                unread.append(calculation)
            continue
        if source.id not in parsed:
            parsed[source.id] = None
            try:
                data = (folder / source.stored_path).read_bytes()
                if needle is not None and needle not in data:
                    without.add(source.id)
                else:
                    parsed[source.id] = imports.read_file(
                        data.decode("utf-8", errors="replace"), source.original_name
                    )
            except (OSError, imports.ImportFailed):
                pass
        steps = getattr(parsed[source.id], "steps", None) or []
        step = next((s for s in steps if s.index == calculation.step_index), None)
        if step is not None:
            yield calculation, step
        elif unread is not None and source.id not in without:
            unread.append(calculation)


def frequency_stationary(session: Session, folder: Path) -> dict[str, int]:
    """D158: Gaussian frequency jobs imported before the app kept the stationary-point check
    printed after them (W-FREQ-NONSTAT), read again from their copied files."""
    query = select(Calculation).where(
        Calculation.type == CalculationType.FREQUENCY, Calculation.program == "Gaussian"
    )
    counts = {"checked": 0, "not_stationary": 0}
    for calculation, step in _steps_again(session, folder, query):
        counts["checked"] += 1
        if NOT_STATIONARY in step.printed:
            unmet = step.printed[NOT_STATIONARY]
            result = calculation.result
            result.printed = {**(result.printed or {}), NOT_STATIONARY: unmet}
            counts["not_stationary"] += 1
    return counts


def spin_values(session: Session, folder: Path) -> dict[str, int]:
    """D162: Gaussian and ORCA calculations imported before the app kept the ⟨S²⟩ they printed
    (W-SPIN), read again from their copied files."""
    query = select(Calculation).where(Calculation.program.in_(("Gaussian", "ORCA")))
    counts = {"checked": 0, "with_s2": 0}
    for calculation, step in _steps_again(session, folder, query, b"S**2"):
        counts["checked"] += 1
        found = {key: step.printed[key] for key in SPIN_KEYS if key in step.printed}
        if found:
            result = calculation.result
            kept = {k: v for k, v in (result.printed or {}).items() if k not in SPIN_KEYS}
            result.printed = {**kept, **found}
            counts["with_s2"] += 1
    return counts


def geometry_tolerance(session: Session, folder: Path) -> bool:
    """D252: an investigation saved before it kept its own geometry tolerance takes the app's
    value once, recorded in its history, so no calculation moves to another geometry."""
    return thermo_settings.seed(session, source=SOURCE)


def thermochemistry(session: Session, folder: Path) -> bool:
    """D159: an investigation saved before it kept its own G_qh temperature, cutoff and
    standard state takes the app's settings once, recorded in its history, so nothing shifts."""
    return thermo_settings.seed(session, source=SOURCE)


def counterpoise_energies(session: Session, folder: Path) -> dict[str, int]:
    """D161: Gaussian counterpoise jobs imported before the app read the corrected total kept
    the last fragment's SCF energy; their energy, BSSE and W-PARSE are read again from their
    copied files."""
    query = select(Calculation).where(Calculation.program == "Gaussian")
    counts = {"checked": 0, "corrected": 0, "missing": 0}
    for calculation, step in _steps_again(session, folder, query, b"Counterpoise"):
        if step.route is None or not step.route.counterpoise:
            continue
        counts["checked"] += 1
        result = calculation.result
        kept = {k: v for k, v in (result.printed or {}).items() if k not in (BSSE, "energy")}
        found = {k: step.printed[k] for k in (BSSE, "energy") if k in step.printed}
        result.printed = {**kept, **found, "energy_label": step.energy_label}
        result.energy = step.scf_energy
        warnings = [w for w in calculation.parse_warnings if w != "SCF energy"]
        if step.energy_missing:
            warnings.append(step.energy_missing)
            counts["missing"] += 1
        else:
            counts["corrected"] += 1
        calculation.parse_warnings = list(dict.fromkeys(warnings))
    return counts


def thermo_models(session: Session, folder: Path) -> dict[str, int]:
    """D163: frequency jobs imported before the app kept the model of their printed G and the
    frequency scale factor (W-SCALE, W-G-MODEL), read again from their copied files. One whose
    file is gone keeps its program's model and a scale of 1."""
    query = select(Calculation).where(Calculation.type == CalculationType.FREQUENCY)
    counts = {"checked": 0, "scaled": 0}
    for calculation, step in _steps_again(session, folder, query):
        found = {key: step.printed[key] for key in THERMO_MODEL_KEYS if key in step.printed}
        if not found:
            continue
        counts["checked"] += 1
        result = calculation.result
        result.printed = {**(result.printed or {}), **found}
        if float(found.get(FREQUENCY_SCALE, "1")) != 1.0:
            counts["scaled"] += 1
    return counts


def start_geometries(session: Session, folder: Path) -> dict[str, int]:
    """D168: optimizations imported before they kept their start geometry. It matters only on
    a node with an optimization that did not end on the node's geometry (a pre-optimization a
    later optimization may have continued), so only those nodes' files are read again."""
    tolerance = thermo_settings.tolerance(session)
    nodes = session.scalars(
        select(Node).options(selectinload(Node.calculations).selectinload(Calculation.source_file))
    ).all()
    counts = {"nodes": 0, "optimizations": 0}
    for node in nodes:
        optimizations = [
            c
            for c in node.calculations
            if c.type in levels.OPTIMIZATION_TYPES and c.start_geometry is None
        ]
        if len(optimizations) < 2 or all(
            geometry.matches(c.geometry, node.geometry, tolerance) for c in optimizations
        ):
            continue
        starts = _start_geometries(folder, optimizations)
        for calculation in optimizations:
            if calculation.id in starts:
                calculation.start_geometry = starts[calculation.id]
                counts["optimizations"] += 1
        counts["nodes"] += 1
    return counts


def drawer_profiles(session: Session, folder: Path) -> int:
    """D190: the pathways an investigation's drawer held before saved profiles become
    "Profile 1"; the count of pathways moved."""
    return energy_profiles.from_drawer(session)


def dispersion_without_model(session: Session, folder: Path) -> dict[str, int]:
    """D203: a Gaussian route with dispersion parameters set by IOp(3/174–179) but no
    dispersion model (no EmpiricalDispersion and no IOp(3/124)) adds no dispersion, yet the
    app named those IOps as a dispersion (D59). Each such level becomes the same level
    without dispersion, for every calculation and every saved level key (selectivities,
    turnovers, conformer equilibria and the remembered view); the name and the old levels go."""
    names = [
        d
        for d in session.scalars(select(CustomDispersion))
        if not d.base and "3/124" not in (d.iops or {})
    ]
    counts = {"dispersions": 0, "levels": 0, "calculations": 0}
    moved: dict[str, str] = {}
    for dispersion in names:
        for level in session.scalars(
            select(LevelOfTheory).where(LevelOfTheory.dispersion == dispersion.name)
        ).all():
            plain = levels.get_or_create(session, {**levels.fields_of(level), "dispersion": ""})
            moved[level.id] = plain.id
            counts["levels"] += 1
        counts["dispersions"] += 1
    if not moved:
        return counts
    for calculation in session.scalars(
        select(Calculation).where(
            Calculation.level_id.in_(moved) | Calculation.geometry_level_id.in_(moved)
        )
    ).all():
        for field in ("level", "geometry_level"):
            old = getattr(calculation, field)
            if old is None or old.id not in moved:
                continue
            new = session.get(LevelOfTheory, moved[old.id])
            history.record(
                session,
                "calculation",
                calculation.id,
                "update",
                field,
                levels.label(old),
                levels.label(new),
                source=SOURCE,
            )
            setattr(calculation, f"{field}_id", new.id)
        counts["calculations"] += 1
    energies.rekey_saved(session, moved)  # D251
    session.flush()
    for level_id in moved:
        level = session.get(LevelOfTheory, level_id)
        if level is not None:
            session.delete(level)
    for dispersion in names:
        session.delete(dispersion)
    return counts


def mode_frames(session: Session, folder: Path) -> dict[str, int]:
    """D325: Gaussian prints normal modes in the standard orientation, and the app kept them
    beside the input orientation's geometry, so the arrows and every check of a mode against
    the geometry used directions of another frame. The modes of such a calculation are read
    again from its copied file, turned as an import now turns them, and set in the numbering
    and the frame of the calculation's geometry; nothing else changes. One whose file no
    longer gives its frequencies or its structure is left as it is, and so is one whose file
    is gone; both are counted. The stored modes are never read."""
    tolerance = thermo_settings.tolerance(session)
    query = select(Calculation).where(
        Calculation.program == "Gaussian",
        Calculation.id.in_(select(NormalModes.calculation_id)),
    )
    counts = {"turned": 0, "left": 0, "unread": 0}
    unread: list[Calculation] = []
    for calculation, step in _steps_again(session, folder, query, b"Standard orientation:", unread):
        if step.printed_modes is step.normal_modes:
            continue  # printed in the geometry's own frame (NoSymm)
        rows, modes = calculation.geometry, None
        if rows and step.frequencies == calculation.result.frequencies:
            mapped = atom_maps.mapped_step(step, calculation.atom_map)
            modes = geometry.turned(
                mapped.normal_modes, imports._rows(mapped.final_geometry), rows, tolerance
            )
        if not modes or any(len(mode) != len(rows) for mode in modes):
            counts["left"] += 1
            continue
        session.execute(
            update(NormalModes)
            .where(NormalModes.calculation_id == calculation.id)
            .values(data=pack_modes(modes))
        )
        counts["turned"] += 1
    counts["unread"] = len(unread)
    return counts


def geometry_links(session: Session, folder: Path) -> dict[str, int]:
    """D255: every single point and frequency job stores the calculation it is at, chosen by
    the rule it was read with until now (D253), so no value moves: a single point with a
    stored geometry level is at the latest calculation at that level on its coordinates (none
    when nothing there fits, and its stored level still counts); any other at what the rule
    gives. A geometry level cleared by hand stays unknown."""
    tolerance = thermo_settings.tolerance(session)
    cleared = _set_by_hand(session)
    counts = {"linked": 0, "unlinked": 0}
    query = select(Calculation).where(
        Calculation.type.in_(levels.LINKED_TYPES), Calculation.level_id.is_not(None)
    )
    for calculation in session.scalars(query):
        if calculation.geometry_source_id is not None or calculation.irc_part is not None:
            continue
        if calculation.type == CalculationType.SINGLE_POINT and calculation.geometry_level_id:
            found = levels.source_at_level(calculation, calculation.geometry_level_id, tolerance)
        elif calculation.type == CalculationType.SINGLE_POINT and calculation.id in cleared:
            found = None
        else:
            found = levels.rule_source(calculation, tolerance)
        calculation.geometry_source = found
        counts["linked" if found is not None else "unlinked"] += 1
    return counts


def setup_steps(session: Session, folder: Path) -> dict[str, int]:
    """D307: steps that only prepared a later optimization of their file (an SCF guess, a
    single point or stability check at its start geometry) and were attached to a node as
    single points at the pre-optimization's level, because the file was imported onto a node
    holding that geometry, are removed as a calculation is removed (D259, a history entry on
    the node), keeping the node's coordinates. A step at the geometry the file ended on stays
    (an optimization that did not move). The copied file stays on disk."""
    tolerance = thermo_settings.tolerance(session)
    query = (
        select(Calculation)
        .where(
            Calculation.type.not_in(levels.OPTIMIZATION_TYPES),
            Calculation.irc_part.is_(None),
            Calculation.step_index < Calculation.step_count,  # a later step of its file follows
        )
        .options(selectinload(Calculation.source_file))
    )
    going: dict[str, list[Calculation]] = {}
    files: dict[str, tuple[dict[int, int], list[Any] | None]] = {}
    for calculation in session.scalars(query):
        source = calculation.source_file
        if source is None or not calculation.geometry:
            continue
        if source.id not in files:
            files[source.id] = ({}, None)
            try:
                text = (folder / source.stored_path).read_bytes().decode("utf-8", errors="replace")
                steps = getattr(imports.read_file(text, source.original_name), "steps", None)
            except (OSError, imports.ImportFailed):
                steps = None
            if steps:
                with_geometry = [s for s in steps if s.final_geometry]
                files[source.id] = (
                    imports.setup_steps(steps, tolerance),
                    imports._rows(with_geometry[-1].final_geometry) if with_geometry else None,
                )
        setup, result = files[source.id]
        if calculation.step_index not in setup:
            continue
        if result and geometry.matches(calculation.geometry, result, tolerance):
            continue  # at the geometry the file ended on: an optimization that did not move
        going.setdefault(calculation.node_id, []).append(calculation)
    removed = added = 0
    for calculations in going.values():
        added += _finish_saga_parent(session, folder, calculations, tolerance)
        removal = calculation_removal.plan_many(session, calculations)
        removed += len(removal.all)
        calculation_removal.apply(session, removal, keep_coordinates=True)
    return {"removed": removed, "added": added, "nodes": len(going)}


def _finish_saga_parent(
    session: Session, folder: Path, calculations: list[Calculation], tolerance: float
) -> int:
    """D307e: a Saga parent imported before D304 and D305 kept only its setup steps: its
    constrained pre-optimization ended elsewhere and was left out with its frequency job. Its
    stored file is imported onto the node again as a Saga parent is now, the constrained
    optimization kept beside the node's geometry (D305) and the setup steps left out. Only
    when every optimization and frequency step of the file that no calculation holds would go
    onto the node; no derived node is made. Returns the calculations added."""
    added = 0
    node = calculations[0].node
    for source in {c.source_file_id: c.source_file for c in calculations}.values():
        if source is None:
            continue
        # D315c: an output the archive took is judged by its import-time origin (its record's);
        # the copy imported again names where the file is now
        if not archive.import_origin(session, source)[1].startswith("saga:"):
            continue
        held = set(
            session.scalars(
                select(Calculation.step_index).where(Calculation.source_file_id == source.id)
            )
        )
        try:
            data = (folder / source.stored_path).read_bytes()
            staged = imports.Staging().add(
                data, source.original_name, source.origin_path, device=source.origin_device
            )
        except (OSError, imports.ImportFailed):
            continue
        try:
            missing = [
                s.index
                for s in staged.parsed.steps
                if s.index not in held
                and s.job_type in (*levels.OPTIMIZATION_TYPES, CalculationType.FREQUENCY)
            ]
            if not missing:
                continue
            options = imports.ImportOptions(
                target_node_id=node.id, create_derived=False, constrained_beside=True
            )
            found = imports.plan(session, staged, options)
            going_on = {p.index for p in found.steps if p.assignment == "node"}
            if found.blockers or not set(missing) <= going_on or going_on - set(missing):
                continue
            added += len(imports.commit(session, folder, staged, options).calculation_ids)
        except imports.ImportBlocked:
            continue
        finally:
            shutil.rmtree(staged.folder, ignore_errors=True)
    return added


def level_names(session: Session, folder: Path) -> dict[str, int]:
    """D327: levels of theory read wrongly before (solvents with a comma, generic solvents,
    ORCA's relativistic Hamiltonians, rare Gaussian routes, TD-DFT on an excited state's
    surface), with that state's energy."""
    return level_repair.run(session, folder, SOURCE)


REPAIRS: dict[str, Callable[[Session, Path], Any]] = {
    # D252: first, so the repairs after it match geometries with the investigation's tolerance.
    "geometry_tolerance": geometry_tolerance,
    "geometry_levels": geometry_levels,
    "scan_path_edges": scan_path_edges,
    "constrained_steps": constrained_steps,
    "frequency_stationary": frequency_stationary,
    "spin_values": spin_values,
    "thermochemistry": thermochemistry,
    "counterpoise_energies": counterpoise_energies,
    "thermo_models": thermo_models,
    "start_geometries": start_geometries,
    "energy_profiles": drawer_profiles,
    "dispersion_without_model": dispersion_without_model,
    "setup_steps": setup_steps,  # D307
    "mode_frames": mode_frames,  # D325
    "geometry_links": geometry_links,  # D255: by the levels the links were read with until now
    # D327: after the links, which say which optimization a geometry level follows.
    "level_names": level_names,
}


def pending(session: Session) -> list[str]:
    """The repairs this investigation has not had yet, in REPAIRS' order."""
    info = session.get(InvestigationInfo, 1)
    if info is None:
        return []
    done = set(info.repairs or [])
    return [name for name in REPAIRS if name not in done]


def run(session: Session, folder: Path) -> dict[str, Any]:
    """Run the repairs this investigation has not had yet, in the caller's transaction."""
    info = session.get(InvestigationInfo, 1)
    if info is None:
        return {}
    done = list(info.repairs or [])
    results: dict[str, Any] = {}
    for name, repair in REPAIRS.items():
        if name in done:
            continue
        results[name] = repair(session, folder)
        done.append(name)
        log.info("repair %s: %s", name, results[name])
    # In REPAIRS' order, whichever ran first; names this version does not know are kept.
    info.repairs = [n for n in REPAIRS if n in done] + [n for n in done if n not in REPAIRS]
    return results
