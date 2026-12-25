"""Energies a paper reports, kept on nodes (D343c-e, FR-MCP-33). The rules live in
`services/reported_energies.py`.

`POST /api/reported-energies` is Claude's write tool `record_reported_energies`, the two GETs its
read tools `list_reported_energies` and `compare_reported_energies`. Correcting or removing one
value or a whole set is the person's, from the app's own page only."""

import csv
import io
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from chembook3d.api.energies import relative_values, view_notes, view_values
from chembook3d.api.jobs import _local_page_only
from chembook3d.api.playgrounds import _from_the_page
from chembook3d.api.routes import ChangeSession, DbSession
from chembook3d.services import reported_energies, view_state
from chembook3d.services.energies import Energies, LevelKey

router = APIRouter(prefix="/api/reported-energies")


class ReportedValueIn(BaseModel):
    node_id: str = Field(description="The node or free species the paper gives this value for.")
    name: str = Field(description="The species as the paper names it, e.g. “TS2a”.")
    printed: str | None = Field(
        None,
        description="The number exactly as printed, e.g. “−12.3”. null when it cannot be read: "
        "say why in note, never estimate.",
    )
    unit: str | None = Field(None, description="Only when it is not the set's unit.")
    is_zero: bool = Field(False, description="This species is the paper's zero (value 0).")
    path: str | None = Field(
        None,
        description="Full path of the file the number was read from, when not the set's path.",
    )
    page: int | None = Field(None, description="The page of the PDF, counted as read_pdf does.")
    place: str = Field("", description="Where on the page, e.g. “Figure 3” or “Table S2, row 4”.")
    from_picture: bool = Field(
        False, description="Read off a figure or a scanned page, not from the page's text."
    )
    note: str = Field("", description="Anything else said of this value, or why it was not read.")


class ReportedSetIn(BaseModel):
    set_id: str | None = Field(
        None,
        description="Replace this set of values whole (from list_reported_energies): nodes left "
        "out lose their value, and the user's corrections of it go. Left out: a new set.",
    )
    citation: str = Field(description="Authors, journal, year, as the paper is cited.")
    doi: str | None = None
    path: str | None = Field(
        None,
        description="Full path of the paper or supporting information the numbers were read "
        "from (PDF, text or XYZ): the app looks for each number in it.",
    )
    quantity: str = Field("ΔG", description="The quantity as the paper writes it, e.g. “ΔG‡”.")
    energy_type: Literal["E", "H", "G", "G_qh"] | None = Field(
        None,
        description="Which of the app's energy types it is, for comparing: G_qh when the paper "
        "treats low frequencies as quasi-harmonic; null: unsaid.",
    )
    level: str = Field(description="The level of theory in the paper's words.")
    conditions: str = Field("", description="Temperature, solvent, standard state, as printed.")
    zero: str = Field("", description="What the values are relative to, in the paper's words.")
    unit: str = Field("kcal/mol", description="kcal/mol, kJ/mol or eV.")
    values: list[ReportedValueIn] = Field(description="One value per node.")


class CorrectionIn(BaseModel):
    printed: str | None = None
    note: str | None = None


@router.post("")
def record_reported_energies(body: ReportedSetIn, request: Request, session: ChangeSession) -> dict:
    _local_page_only(request)  # it reads files on this computer
    header = body.model_dump(exclude={"set_id", "path", "values"})
    values = [{**v.model_dump(), "path": v.path or body.path} for v in body.values]
    return reported_energies.record(session, header, values, body.set_id)


@router.get("")
def list_reported_energies(session: DbSession) -> dict[str, Any]:
    return {"sets": reported_energies.sets(session)}


def _default_level(options: list[dict], saved: str | None) -> dict | None:
    """D32: the level the app shows: the one last chosen, else the first with G, else the first."""
    return next(
        (o for o in options if o["key"] == saved),
        next((o for o in options if "G" in o["types"]), options[0] if options else None),
    )


def _level(options: list[dict], asked: str | None, saved: str | None) -> dict | None:
    if asked is None:
        return _default_level(options, saved)
    found = next((o for o in options if o["key"] == asked), None)
    if found is None:
        listed = "; ".join(f"{o['key']} = {o['label']}" for o in options) or "none yet"
        raise HTTPException(422, f"No values at level '{asked}'. The levels are: {listed}")
    return found


def _type(level: dict | None, *preferred: str | None) -> str:
    """The first of `preferred` the level has, else G, else the level's first."""
    types = level["types"] if level else ["G"]
    return next((t for t in (*preferred, "G") if t in types), types[0])


def _notes(found: dict, own_type: str, zero: str | None, rows: list[dict]) -> list[dict]:
    """What keeps the two columns from being read as the same thing."""
    notes = []
    paper_type = found["energy_type"]
    if paper_type != own_type:
        said = f"reports {paper_type}" if paper_type else "does not say which energy it reports"
        notes.append(f"The paper {said}; the own values are {own_type}.")
    if zero is None:
        notes.append(
            "No node that holds the paper's zero has a value at this level, so there are no own "
            "values: record the zero on your own node too, or give zero_node_id."
        )
    elif not any(row["own"] is not None for row in rows):
        notes.append("None of these species has a value of your own at this level.")
    return [{"code": None, "message": message} for message in notes]


@router.get("/{set_id}/compare")
def compare_reported_energies(
    set_id: str,
    session: DbSession,
    level: str | None = Query(
        None, description="Composite level key from get_energy_options; left out, the app's."
    ),
    type: Literal["E", "H", "G", "G_qh"] | None = Query(
        None, description="Own energy type; left out, the paper's when the level has it."
    ),
    zero_node_id: str | None = Query(
        None, description="The node the own values are relative to; left out, the paper's zero."
    ),
) -> dict[str, Any]:
    found = reported_energies.get_set(session, set_id)
    energies = Energies(session)
    shown = view_state.load(session)
    chosen = _level(energies.options(), level, shown["level"])
    own_type = _type(chosen, type, found["energy_type"], shown["energy_type"])
    key = LevelKey.decode(chosen["key"]) if chosen else None
    values = view_values(session, energies, key, own_type)[0] if key else {}
    zero = reported_energies.zero_node(session, found, values, zero_node_id)

    def relative_to(node_id: str) -> dict:
        if key is None:
            return {}
        return relative_values(session, energies, values, key, own_type, node_id)

    rows = reported_energies.rows(session, found, zero, values, relative_to)
    notes = _notes(found, own_type, zero, rows)
    if key:
        notes += [n.model_dump() for n in view_notes(session, energies, values, key, own_type)]
    return {
        "set_id": set_id,
        "citation": found["citation"],
        "quantity": found["quantity"],
        "paper_type": found["energy_type"],
        "paper_level": found["level"],
        "paper_conditions": found["conditions"],
        "paper_zero": found["zero"],
        "own_level": {"key": chosen["key"], "label": chosen["label"]} if chosen else None,
        "own_type": own_type,
        "zero_node": {"id": zero, "label": energies.nodes[zero].node.label} if zero else None,
        "unit": reported_energies.TABLE_UNIT,
        "rows": rows,
        "notes": notes,
    }


def _csv_cell(value: Any) -> Any:
    """A cell of the paper's text that a spreadsheet would run as a formula stays text."""
    return f"'{value}" if isinstance(value, str) and value.startswith(("=", "@")) else value


def _csv_rows(found: dict[str, Any]) -> list[list[Any]]:
    """The comparison as the table on screen shows it, each column headed with its level."""
    own = found["own_level"]["label"] if found["own_level"] else "no level"
    zero = found["zero_node"]["label"] if found["zero_node"] else "no zero"
    head = [
        "Species",
        "Node",
        f"Paper {found['quantity']} (kcal/mol), {found['paper_level']}",
        "Printed",
        "Check",
        f"Yours {found['own_type']} (kcal/mol), {own}, relative to {zero}",
        "Note on yours",
    ]
    rows = [head]
    for row in found["rows"]:
        paper = row["reported"]
        printed = f"{paper['printed']} {paper['unit']}" if paper["printed"] is not None else ""
        note = row["own_message"] or row["own_check"] or ""
        rows.append(
            [row["name"], row["node_label"], paper["value"], printed, paper["check"], row["own"]]
            + [note]
        )
    return rows


@router.post("/{set_id}/table.csv")
def reported_energies_csv(
    set_id: str,
    session: DbSession,
    level: str | None = None,
    type: Literal["E", "H", "G", "G_qh"] | None = None,
) -> Response:
    """The comparison as CSV, UTF-8 with a byte-order mark (as the energy table's)."""
    found = compare_reported_energies(set_id, session, level, type, None)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerows([_csv_cell(cell) for cell in row] for row in _csv_rows(found))
    return Response(
        content=("\ufeff" + buffer.getvalue()).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="reported-energies.csv"'},
    )


@router.patch("/nodes/{node_id}/{entry_id}")
def correct_reported_energy(
    node_id: str, entry_id: str, body: CorrectionIn, request: Request, session: ChangeSession
) -> dict[str, Any]:
    _from_the_page(request, "correct a reported energy")
    changes = body.model_dump(exclude_unset=True)
    return reported_energies.update_entry(session, node_id, entry_id, changes)


@router.delete("/nodes/{node_id}/{entry_id}", status_code=204)
def remove_reported_energy(
    node_id: str, entry_id: str, request: Request, session: ChangeSession
) -> Response:
    _from_the_page(request, "remove a reported energy")
    reported_energies.remove_entry(session, node_id, entry_id)
    return Response(status_code=204)


@router.delete("/{set_id}", status_code=204)
def remove_reported_set(set_id: str, request: Request, session: ChangeSession) -> Response:
    _from_the_page(request, "remove reported energies")
    reported_energies.remove_set(session, set_id)
    return Response(status_code=204)
