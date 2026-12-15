"""Read-only copy of an investigation to share (D79, A30, FR-SHARE).

The copy is one HTML file: the snapshot viewer built by `npm run build` (frontend/src/snapshot)
with every record it shows written into it as JSON. It opens from disk with no server, so
everything the viewer can show is computed here, by the same code the API answers with:
energies at every composite level and type, and the profiles and tables of the exported
pathways for each reference the reader may choose. It holds no copied output files, no
investigation folder and no history (FR-SHARE-04); each imported file's device and original
path are in it unless the user leaves them out (D310).
It opens on the view the app showed when it was made (D128):
the node view, energy level and type, filters, expanded groups and the drawer."""

import base64
import gzip
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from chembook3d import __version__, exports, units
from chembook3d.api import downloads
from chembook3d.api import energies as energy_api
from chembook3d.api import pathway as pathway_api
from chembook3d.api.routes import DbSession, _calculation_out, _investigation
from chembook3d.models import Calculation, CalculationType, EnergyProfile
from chembook3d.services import energy_profiles, pathways, species, thermo_settings, view_state
from chembook3d.services import nodes as node_service
from chembook3d.services import notes as note_service
from chembook3d.services.energies import Energies, LevelKey
from chembook3d.services.records import RecordError, get

router = APIRouter(prefix="/api")

# The viewer page marks where the data goes; `npm run build` writes it (vite.snapshot.config.ts).
DATA_MARK = "__CHEMBOOK3D_SNAPSHOT_DATA__"
TITLE_MARK = "__CHEMBOOK3D_SNAPSHOT_TITLE__"

# A30: the lowest real modes kept for animation, besides every imaginary one.
REAL_MODES = 10
# Displacements are unit vectors per mode; four decimals is far below what an animation shows.
MODE_DECIMALS = 4

# FR-SHARE-04: what a copy keeps of an imported file. The copy's own path in the investigation
# folder (`stored_path`) always stays on this computer.
SOURCE_FIELDS = ("original_name", "size", "checksum", "imported_at")
# D310: unless the user unticks it, the copy also names the device or server the file came
# from and its path there, as stored.
ORIGIN_FIELDS = ("origin_device", "origin_path", "archived_from")  # D315c: the old origin too

# The canvas's node views (canvasView.ts); the app keeps the one chosen in the browser.
MODES = ("compact", "energy", "structure")


class PathIn(BaseModel):
    ids: list[str]
    branch_id: str | None = None
    # D194: the steps moved along the axis, as the drawer's profile holds them.
    shifts: list[dict[str, Any]] = []
    colour: str | None = None  # D195: the colour chosen for it in the drawer


class SnapshotIn(BaseModel):
    paths: list[PathIn] = []  # the drawer's pathways; none: one per branch (A30)
    reference_id: str | None = None
    # D205: the reference of the drawer's open profile, which its pathways are relative to.
    profile_reference_id: str | None = None
    # D128: what the app shows, as saved for D105 plus the node view; none: the saved view.
    view: dict[str, Any] | None = None
    # D310: keep each imported file's device and original path (A225: ticked in the dialog
    # each time); false leaves them out, as before.
    include_origins: bool = True


def template_path() -> Path | None:
    """The built viewer page: packaged copy first, then the repo's frontend build."""
    here = Path(__file__).resolve()
    packaged = here.parents[1] / "static-snapshot"
    repo_build = here.parents[3] / "frontend" / "dist-snapshot"
    for folder in (packaged, repo_build):
        if (folder / "snapshot.html").is_file():
            return folder / "snapshot.html"
    return None


def _kept_modes(out: pathway_api.ModesOut) -> dict[str, Any]:
    imaginary = [i for i in out.order if out.frequencies[i] < 0]
    real = [i for i in out.order if out.frequencies[i] >= 0][:REAL_MODES]
    kept = imaginary + real
    return {
        "xyz": out.xyz,
        "frequencies": out.frequencies,
        "order": kept,
        # Only the kept modes carry vectors; the others are empty lists, so indices still match.
        "modes": [
            [[round(v, MODE_DECIMALS) for v in atom] for atom in mode] if i in kept else []
            for i, mode in enumerate(out.modes)
        ],
    }


def _calculation(
    request: Request, calculation: Calculation, source_fields: tuple[str, ...]
) -> dict[str, Any]:
    out = _calculation_out(request, calculation).model_dump(mode="json")
    source = out["source_file"]
    if source is not None:
        # D315c: `archived_from` only for an output the archive took
        out["source_file"] = {
            k: source[k] for k in source_fields if k != "archived_from" or source[k] is not None
        }
    return out


def _paths(session: Session, body: SnapshotIn) -> list[dict[str, Any]]:
    if body.paths:
        for path in body.paths:
            pathways.resolve(session, path.ids)  # refuses a pathway with a gap (INV-2)
        return [
            {
                "ids": p.ids,
                "branch_id": p.branch_id,
                "shifts": energy_profiles.clean_shifts(p.shifts, len(p.ids)),
                "colour": energy_profiles.clean_colour(p.colour),
            }
            for p in body.paths
        ]
    found = []
    for branch in pathway_api.list_branches(session):
        try:
            extended = pathways.branch_pathway(session, branch.id)
        except RecordError:
            continue  # a branch without nodes has no pathway
        found.append({"ids": extended.path, "branch_id": branch.id})
    return found


def _view(session: Session, body: SnapshotIn) -> dict[str, Any]:
    """D128: the view the copy opens on. The reference and the pathways come separately."""
    sent = body.view
    state = (
        view_state.current(session, view_state.clean(sent))
        if sent is not None
        else view_state.load(session)
    )
    mode = sent.get("mode") if sent is not None else None
    return {
        "mode": mode if mode in MODES else None,
        "level": state["level"],
        "energy_type": state["energy_type"],
        "edge_energies": state["edge_energies"],
        "filters": state["filters"],
        "expanded": state["expanded"],
        "canvas": state["canvas"],  # D193: the sub-investigation open
        "drawer": {"open": state["drawer"]["open"], "tab": state["drawer"]["tab"]},
    }


def _note_images(session: Session, notes: list[Any]) -> dict[str, str]:
    used = set().union(*(note_service.images_in(n.body) for n in notes)) if notes else set()
    return {
        image_id: f"data:{image.media_type};base64,{base64.b64encode(image.data).decode('ascii')}"
        for image_id, image in note_service.image_data(session, used).items()
    }


def snapshot_data(request: Request, session: Session, body: SnapshotIn) -> dict[str, Any]:
    investigation = _investigation(request)
    settings = thermo_settings.settings(session)  # D159: the investigation's G_qh
    canvas = pathway_api.canvas(request, session)
    records = [*canvas.nodes, *canvas.species]

    source_fields = SOURCE_FIELDS + ORIGIN_FIELDS if body.include_origins else SOURCE_FIELDS
    calculations: dict[str, list[dict[str, Any]]] = {}
    modes: dict[str, dict[str, Any]] = {}
    for record in records:
        node = node_service.get(session, record.id)
        ordered = sorted(node.calculations, key=lambda c: (c.created_at, c.step_index or 0))
        if ordered:
            calculations[record.id] = [_calculation(request, c, source_fields) for c in ordered]
        for c in ordered:
            checked = c.result is not None and (c.result.mode_check or {}).get("mode")
            if c.type != CalculationType.FREQUENCY and not checked:  # D242: a TS guess's mode
                continue
            try:
                out = pathway_api.calculation_modes(c.id, session)
            except HTTPException:
                continue  # no normal modes, or they do not match the geometry
            modes[c.id] = _kept_modes(out)

    options = energy_api.energy_options(session)
    paths = _paths(session, body)
    on_paths = list(dict.fromkeys(i for p in paths for i in p["ids"]))
    energies = Energies(session)
    known = {*energies.nodes, *energies.groups}
    # A30: the reader may pick a reference on the exported pathways, or keep the one chosen
    # when exporting.
    references = [*on_paths]
    if body.reference_id in known and body.reference_id not in references:
        references.append(body.reference_id)
    unit = settings.energy_unit
    # Worked out once per reference, not once per level and type: they depend on neither.
    balances = {ref: species.balances_from(session, ref) for ref in references if ref in known}
    ids = [p["ids"] for p in paths]
    prepared = {ref: pathways.prepare(session, ids, ref) for ref in on_paths} if ids else {}
    views: dict[str, Any] = {}
    profiles: dict[str, Any] = {}
    for option in options.levels:
        key = LevelKey.decode(option.key)
        for energy_type in option.types:
            name = f"{option.key}|{energy_type}"
            values, edges = energy_api.view_values(session, energies, key, energy_type)
            views[name] = {
                "values": {k: v.model_dump(mode="json") for k, v in values.items()},
                "edges": {k: v.model_dump(mode="json") for k, v in edges.items()},
                # D160: W-TEMP and W-STDSTATE of this view
                "notes": [
                    n.model_dump(mode="json")
                    for n in energy_api.view_notes(session, energies, values, key, energy_type)
                ],
                # D197
                "populations": {
                    k: v.model_dump(mode="json")
                    for k, v in energy_api.view_populations(
                        session, energies, values, energy_type, key
                    ).items()
                },
                "relative": {
                    ref: {
                        k: v.model_dump(mode="json")
                        for k, v in energy_api.relative_values(
                            session, energies, values, key, energy_type, ref, balances[ref]
                        ).items()
                    }
                    for ref in balances
                },
            }
            for ref, ready in prepared.items():
                shown = pathways.profiles(
                    session, ids, ref, key, energy_type, prepared=ready, energies=energies
                )
                profiles[f"{name}|{ref}"] = {
                    "profiles": shown,
                    "table": pathways.table(
                        session, ids, ref, key, energy_type, unit, data=shown, energies=energies
                    ),
                }

    return {
        "format": "chembook3d-snapshot",
        "version": 1,
        # D128: names this copy, so a reader's own choices are remembered for it alone.
        "copy_id": uuid.uuid4().hex,
        "app_version": __version__,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "investigation": {"name": investigation.name},
        "settings": {
            "energy_unit": unit,
            "energy_factors": units.HARTREE_IN,
            "energy_decimals": units.DECIMALS,
            "qh_temperature": settings.qh_temperature,
            "qh_cutoff": settings.qh_cutoff,
            "standard_state": settings.standard_state,
            "hydrogens": settings.hydrogens,
            "profile_style": settings.profile_style,
        },
        "canvas": canvas.model_dump(mode="json"),
        # D85: the pictures in the notes, as data URLs the viewer shows without a server.
        "note_images": _note_images(session, canvas.notes),
        # FR-OV-01 without its recent changes: the copy holds no history (FR-SHARE-04).
        "overview": pathway_api.overview(session).model_dump(mode="json") | {"recent": []},
        "calculations": calculations,
        "modes": modes,
        "energy_options": options.model_dump(mode="json"),
        "views": views,
        "paths": paths,
        "reference_id": body.reference_id if body.reference_id in known else None,
        "profile_reference_id": (
            body.profile_reference_id if body.profile_reference_id in on_paths else None
        ),
        "view": _view(session, body),
        "profiles": profiles,
    }


def encode(data: dict[str, Any]) -> str:
    """The data as gzip-compressed JSON in base64, which the viewer unpacks with the browser's
    DecompressionStream. Profiles for every reference repeat a lot, so this keeps the file
    small. Base64 has no '<', so no text in the investigation can close the <script> element
    that holds it."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return base64.b64encode(gzip.compress(text.encode("utf-8"), mtime=0)).decode("ascii")


def decode(text: str) -> dict[str, Any]:
    return json.loads(gzip.decompress(base64.b64decode(text)).decode("utf-8"))


def render(template: str, data: dict[str, Any], title: str) -> str:
    """The viewer page with the data in it."""
    if template.count(DATA_MARK) != 1 or template.count(TITLE_MARK) != 1:
        raise RecordError("The snapshot viewer is not built correctly; build the interface again")
    safe_title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return template.replace(TITLE_MARK, safe_title).replace(DATA_MARK, encode(data))


def file_name(name: str, when: datetime) -> str:
    """ "<name> read-only YYYY-MM-DD.html", named by the downloads rule."""
    return f"{downloads.file_name(name, 'investigation')} read-only {when:%Y-%m-%d}.html"


def _copy(body: SnapshotIn, request: Request, session: Session) -> tuple[str, str]:
    """The read-only copy as HTML, and its file name."""
    template = template_path()
    if template is None:
        raise HTTPException(
            409,
            "The read-only viewer has not been built. Build the interface again "
            "(uv run python scripts/build_frontend.py) and restart the app.",
        )
    data = snapshot_data(request, session, body)
    name = data["investigation"]["name"]
    html = render(template.read_text(encoding="utf-8"), data, f"{name} · Chembook3D (read-only)")
    return html, file_name(name, datetime.now())


@router.post("/snapshot")
def export_snapshot(body: SnapshotIn, request: Request, session: DbSession) -> Response:
    """FR-SHARE-01: the open investigation as one self-contained, read-only HTML file."""
    html, filename = _copy(body, request, session)
    return Response(
        content=html.encode("utf-8"),
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": downloads.attachment(filename)},
    )


class SavedCopyIn(BaseModel):
    profile_id: str | None = Field(
        None,
        description="The saved energy profile whose ticked pathways the copy's drawer shows; "
        "none: one pathway per branch.",
    )
    include_origins: bool = Field(
        True,
        description="Name each imported file's device or server and original path in the copy "
        "(D310); false leaves them out.",
    )


@router.post("/snapshot/save")
def save_snapshot(body: SavedCopyIn, request: Request, session: DbSession) -> dict[str, str]:
    """D226: the read-only copy as a new file in the investigation's `exports` folder, for
    Claude, which has no download: in the view the investigation remembers (D105)."""
    asked = SnapshotIn(include_origins=body.include_origins)
    if body.profile_id is not None:
        profile = get(session, EnergyProfile, body.profile_id, "Energy profile")
        paths = energy_profiles.current_paths(session, profile.paths or [])
        asked = SnapshotIn(
            paths=[
                PathIn(
                    ids=p["ids"], branch_id=p["branch_id"], shifts=p["shifts"], colour=p["colour"]
                )
                for p in paths
                if p.get("shown", True)
            ],
            profile_reference_id=energy_profiles.current_reference(profile, paths),
            include_origins=body.include_origins,
        )
    html, filename = _copy(asked, request, session)
    folder = _investigation(request).folder
    try:
        return {"file": exports.save(folder, filename, html.encode("utf-8"))}
    except exports.ExportError as exc:
        raise HTTPException(422, str(exc)) from exc
