"""Coordinates printed in a paper (D343, FR-MCP-32): `find_paper_structures` lists the sets in
a file on this computer without their coordinates, `create_paper_nodes` makes nodes of the sets
named, straight from the file. The rules live in `services/paper_structures.py` and
`services/paper_nodes.py`. Page and Claude on this computer only."""

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from chembook3d.api.jobs import _local_page_only
from chembook3d.api.routes import ChangeSession
from chembook3d.models import NodeKind, Role
from chembook3d.services import paper_nodes, paper_structures
from chembook3d.settings import CONFIG_REFUSED, inside_config

router = APIRouter(prefix="/api/papers")


def _paper(path: str) -> paper_structures.PaperFile:
    try:
        local = Path(path).expanduser().resolve()
    except (OSError, ValueError, RuntimeError) as exc:  # a NUL in it, "~" of an unknown user
        raise HTTPException(422, f"Cannot read {path!r}") from exc
    if inside_config(local):  # D312b
        raise HTTPException(422, CONFIG_REFUSED)
    return paper_structures.read(local)


@router.get("/structures")
async def find_paper_structures(
    request: Request, path: str, find: str | None = None, offset: int = 0
) -> dict:
    """The coordinate sets printed in a PDF, XYZ or text file: page, the lines above each,
    formula and doubts."""
    _local_page_only(request)
    paper = await asyncio.to_thread(_paper, path)
    return paper_structures.listing(paper, find, offset)


class PaperNodeIn(BaseModel):
    set: int = Field(description="The set's number in find_paper_structures")
    label: str | None = Field(None, description="The node's label; left out, the printed one")
    role: Role | None = None
    kind: NodeKind | None = None
    charge: int | None = None
    multiplicity: int | None = None
    anyway: str | None = Field(
        None, description="For a set with doubts: why it is taken, after looking at its page"
    )


class PaperNodesIn(BaseModel):
    path: str = Field(description="Full path of the file")
    sha256: str | None = Field(
        None, description="As find_paper_structures gave it: refused when the file has changed"
    )
    canvas_id: str | None = None
    nodes: list[PaperNodeIn] = Field(min_length=1, max_length=100)


@router.post("/structures/nodes", status_code=201)
def create_paper_nodes(body: PaperNodesIn, session: ChangeSession, request: Request) -> dict:
    """One planned node per set named, its coordinates read from the file; all or none."""
    _local_page_only(request)
    paper = _paper(body.path)
    if body.sha256 is not None and body.sha256.lower() != paper.sha256:
        raise HTTPException(
            422,
            "No node was made. The file has changed since its sets were listed: list them again.",
        )
    wanted = [paper_nodes.Wanted(**entry.model_dump()) for entry in body.nodes]
    return {"nodes": paper_nodes.create(session, paper, wanted, body.canvas_id)}
