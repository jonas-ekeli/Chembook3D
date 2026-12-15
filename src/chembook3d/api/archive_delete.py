"""HTTP API of the delete script (D315d, A229-1, A231). The script is made by
`services/archive_delete.py` and only ever saved on this computer: the page downloads it, and
the panel agent saves it as a new file in the investigation's `archive/` folder. Neither route
reaches a server: this module imports nothing from `chembook3d.remote` and calls no keeper
operation, and none of the archive routes that send files to a server (`api/archive.py`) can
be given the script or its path. The person copies it to the cluster by hand, so that a
deletion is always a deliberate act (Jonas, Q157); tests/test_archive.py checks all this."""

import re
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from chembook3d.api import downloads
from chembook3d.api.claude import _refusal
from chembook3d.api.live import AGENT, CLIENT_HEADER
from chembook3d.api.routes import _investigation
from chembook3d.services import archive, archive_delete

router = APIRouter(prefix="/api/archive/delete-script")

FOLDER = "archive"  # in the investigation's folder; sync leaves it out (sync.IGNORED)


class DeleteScriptIn(BaseModel):
    server_id: str = Field(description="The work cluster the archived originals are on")
    run_id: int | None = Field(
        None, description="One applied archive run; left out, every applied run on that server"
    )


def _allowed(request: Request) -> bool:
    """True for the panel agent, False for the app's own page; anyone else is refused."""
    refusal = _refusal(request.scope, request.headers)
    if refusal is not None:
        raise HTTPException(403, refusal.replace("The Claude panel", "The delete script"))
    if request.headers.get(CLIENT_HEADER) == AGENT:
        return True
    if request.headers.get("origin") is None:
        raise HTTPException(403, "Only the app's own page or its panel agent can make it.")
    return False


def _made(request: Request, body: DeleteScriptIn) -> tuple[archive_delete.Listing, str, str]:
    """The listing, the script's base name (no `.sh`) and its text."""
    investigation = _investigation(request)
    with investigation.sessions() as session:
        try:
            archive.refuse_playground(session)
            listing = archive_delete.collect(session, body.server_id, body.run_id)
        except (archive.ArchiveError, archive_delete.DeleteError) as exc:
            raise HTTPException(422, str(exc)) from exc
    server = downloads.file_name(listing.server_name, "server")
    server = re.sub(r"[^A-Za-z0-9._-]+", "-", server).strip("-.")[:40] or "server"
    run = f"-run{body.run_id}" if body.run_id is not None else ""
    date = f"{datetime.now():%Y%m%d}"
    return listing, f"delete-{server}-{date}{run}", date


def _text(listing: archive_delete.Listing, date: str, name: str) -> str:
    try:
        return archive_delete.script(listing, date, name)
    except archive_delete.DeleteError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, f"The delete script could not be written safely: {exc}") from exc


@router.post("")
def download_archive_delete_script(body: DeleteScriptIn, request: Request) -> Response:
    """D315d, A229-1: the delete script as a download on this computer (the page's only)."""
    if _allowed(request):
        raise HTTPException(403, "The panel agent saves it with make_archive_delete_script.")
    listing, base, date = _made(request, body)
    name = downloads.file_name(f"{base}.sh", "delete.sh")
    return Response(
        _text(listing, date, name).encode("utf-8"),
        media_type="text/x-shellscript",
        headers={"Content-Disposition": downloads.attachment(name)},
    )


def _save(folder: Path, base: str, listing: archive_delete.Listing, date: str) -> Path:
    """A new file in the investigation's archive folder: never over a file (exclusive create),
    with LF line ends whatever this computer uses."""
    target = folder / FOLDER
    target.mkdir(exist_ok=True)
    number = 1
    while True:
        path = target / f"{base}-{number}.sh"
        text = _text(listing, date, path.name)
        try:
            with path.open("xb") as handle:
                handle.write(text.encode("utf-8"))
        except FileExistsError:
            number += 1
            continue
        return path


@router.post("/save")
def save_archive_delete_script(body: DeleteScriptIn, request: Request) -> dict[str, Any]:
    """D315d, A229-1: the delete script saved as a new file in the investigation's folder on
    this computer, for the person to copy to the cluster themselves. Sends nothing anywhere."""
    _allowed(request)
    listing, base, date = _made(request, body)
    path = _save(_investigation(request).folder, base, listing, date)
    return {
        **listing.as_dict(),
        "path": str(path),
        "file": f"{FOLDER}/{path.name}",
        "note": (
            "Saved on this computer only; nothing was sent to any server, and Claude cannot "
            "send it. The person copies it to the cluster themselves, runs "
            f"'bash {path.name}' there first (it only checks and lists what it would delete), "
            f"and deletes only with 'bash {path.name} --delete', typing the word delete when "
            "asked. Each file is checked against its archive copy's SHA-256 right before it "
            "goes; folders are never deleted."
        ),
    }
