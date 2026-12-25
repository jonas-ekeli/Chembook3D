"""Nodes made of coordinate sets printed in a paper (D343, A243): planned, tagged, with where
the coordinates come from in their notes. All the sets asked for, or none."""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from chembook3d import xyz
from chembook3d.models import Node, NodeKind, Role, SubInvestigation
from chembook3d.services import builder, imports, nodes
from chembook3d.services.batch_import import GRID_COLUMNS
from chembook3d.services.layout import COLUMN_WIDTH, ROW_HEIGHT
from chembook3d.services.paper_structures import CoordinateSet, PaperFailed, PaperFile

TAG = "from a paper"


def of_papers(session: Session) -> set[str]:
    """D347: the ids of the nodes that are a paper's, not the user's: tagged TAG, or on a canvas
    with a node that is, and nothing computed on them. A paper's node the user calculated is
    theirs, as is a calculated node of theirs on the paper's canvas. The main canvas is the
    user's, whatever stands on it."""
    bare = [
        node
        for node in nodes.list_nodes(session, with_calculations=True)
        if not node.calculations and not node.irc_calculations
    ]
    tagged = {node.id for node in bare if TAG in (node.tags or [])}
    canvases = {node.canvas_id for node in bare if node.id in tagged and node.canvas_id}
    return tagged | {node.id for node in bare if node.canvas_id in canvases}


def left_out_note(count: int) -> str:
    """What an answer says of the paper's nodes it did not look at (D347)."""
    many = "1 node from a paper was" if count == 1 else f"{count} nodes from a paper were"
    return (
        f"{many} left out, as nothing is computed on them (D347): the user's structures are "
        "never linked to a paper's. compare_structures compares the two by name."
    )


@dataclass
class Wanted:
    set: int
    label: str | None = None
    role: Role | None = None
    kind: NodeKind | None = None
    charge: int | None = None
    multiplicity: int | None = None
    anyway: str | None = None  # why a set with doubts is taken


@dataclass
class _Ready:
    wanted: Wanted
    found: CoordinateSet
    charge: int | None
    multiplicity: int | None


def _problems(ready: _Ready) -> list[str]:
    """Why this entry cannot be made a node."""
    found, problems = ready.found, []
    if found.doubts and not (ready.wanted.anyway or "").strip():
        problems.append(
            f"set {found.number} is doubted ({' '.join(found.doubts)}) Look at "
            f"{'page ' + str(found.page) if found.page else 'the file'} and, if it is right "
            "anyway, give `anyway` with the reason."
        )
    if ready.charge is not None and ready.multiplicity is not None:
        rows = [[a.element, a.x, a.y, a.z] for a in found.atoms]
        electrons = builder.electrons_of(rows, ready.charge)
        if electrons < 0 or (electrons + ready.multiplicity) % 2 == 0:
            problems.append(
                f"set {found.number}: {electrons} electrons with charge {ready.charge} cannot "
                f"have multiplicity {ready.multiplicity}."
            )
    return problems


def _checked(paper: PaperFile, wanted: list[Wanted]) -> list[_Ready]:
    """Every entry with its set; refused as a whole with every problem listed."""
    by_number = {found.number: found for found in paper.sets}
    ready, problems = [], []
    for entry in wanted:
        found = by_number.get(entry.set)
        if found is None:
            problems.append(f"set {entry.set} is not in the file, which has {len(paper.sets)}.")
            continue
        charge = found.charge if entry.charge is None else entry.charge
        multiplicity = found.multiplicity if entry.multiplicity is None else entry.multiplicity
        ready.append(_Ready(entry, found, charge, multiplicity))
        problems += _problems(ready[-1])
    if problems:
        raise PaperFailed("No node was made. " + " ".join(problems))
    return ready


def _note(file_name: str, ready: _Ready) -> str:
    found = ready.found
    where = "" if found.page is None else f" page {found.page},"
    if found.last_page != found.page:
        where = f" pages {found.page}-{found.last_page},"
    printed = f' ("{found.label}")' if found.label else ""
    lines = [f"Coordinates from {file_name},{where} set {found.number}{printed}, read by the app."]
    lines += [f"Doubt: {doubt}" for doubt in found.doubts]
    if found.doubts:
        lines.append(f"Taken anyway: {(ready.wanted.anyway or '').strip()}")
    return "\n".join(lines)


def _fields(file_name: str, ready: _Ready) -> dict:
    wanted = ready.wanted
    fields = {
        "label": wanted.label if wanted.label is not None else ready.found.label,
        "tags": [TAG],
        "notes": _note(file_name, ready),
        "charge": ready.charge,
        "multiplicity": ready.multiplicity,
    }
    if wanted.role is not None:
        fields["role"] = wanted.role
    return fields


def _electron_note(node: Node, atoms: list[xyz.Atom]) -> str | None:
    if node.charge is not None and node.multiplicity is not None:
        return None
    charge = node.charge or 0
    electrons = builder.electrons_of([[a.element] for a in atoms], charge)
    parity = "an even" if electrons % 2 else "an odd"
    return (
        f"{electrons} electrons at charge {charge}: {parity} multiplicity at least. Charge or "
        "multiplicity is not set; set them from the paper."
    )


def create(
    session: Session, paper: PaperFile, wanted: list[Wanted], canvas_id: str | None
) -> list[dict]:
    """One node per entry, laid out in a grid right of what is on the canvas."""
    ready = _checked(paper, wanted)
    if canvas_id is not None and session.get(SubInvestigation, canvas_id) is None:
        raise PaperFailed("unknown sub-investigation")
    x, y = imports.free_spot(session, canvas_id)
    made, placed = [], 0
    for entry in ready:
        fields = _fields(paper.name, entry)
        if entry.wanted.kind == NodeKind.SPECIES:
            fields["kind"] = NodeKind.SPECIES
        else:
            row, column = divmod(placed, GRID_COLUMNS)
            placed += 1
            fields |= {"pos_x": x + column * COLUMN_WIDTH, "pos_y": y + row * ROW_HEIGHT}
            fields["canvas_id"] = canvas_id
        atoms = entry.found.atoms
        node = nodes.create(session, fields, xyz_text=xyz.format_xyz(atoms))
        answer = {
            "node_id": node.id,
            "label": node.label,
            "set": entry.found.number,
            "formula": entry.found.formula,
        }
        if note := _electron_note(node, atoms):
            answer["electrons_note"] = note
        made.append(answer)
    return made
