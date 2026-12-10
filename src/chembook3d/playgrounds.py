"""Playgrounds (D235, FR-INV-04): a full working copy of an investigation to try things in, kept
inside the original so it moves, zips and copies with it:

    <original>/playgrounds/<name>/investigation.sqlite    the copy, worked in like any other
    <original>/playgrounds/<name>/files/                  the original's files, hard-linked
    <original>/playgrounds/<name>/playground/base.sqlite  the original as it was, never written

Records keep their ids, so a merge (a later PR) can compare base, playground and the original as
it is now record by record. The copy is the investigation's own: Git, Claude's folder, jobs,
exports and backups stay with the original (A165).
"""

import errno
import json
import logging
import os
import re
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from send2trash import send2trash

from chembook3d.investigation import (
    BACKUP_DIR,
    DB_NAME,
    FILES_DIR,
    LOCK_NAME,
    OWNER_NAME,
    Investigation,
    InvestigationError,
    acquire_ownership,
)
from chembook3d.models import new_id, utcnow

log = logging.getLogger(__name__)

PLAYGROUNDS_DIR = "playgrounds"
BASE_DIR = "playground"
BASE_NAME = "base.sqlite"
BACK = "../.."  # from <original>/playgrounds/<name>/ to the original
MAKING = ".making-"  # a playground being made; renamed to its name once whole
DETACHING = ".detaching-"  # a playground becoming its own investigation (D236)
# The UI tests' stand-in for the recycle bin: a folder discarded playgrounds are moved into, so a
# test run never fills the recycle bin of the computer it runs on.
TRASH_ENV = "CHEMBOOK3D_TRASH_DIR"
NAME_LIMIT = 100

# What a playground does not copy (D235, A165): Git and its files would push to the original's
# repository, Claude's folder and the jobs belong to the original (a running job keeps writing
# there), and exports and backups are the original's. The database is copied on its own.
LEFT_OUT = {
    DB_NAME,
    f"{DB_NAME}-journal",
    LOCK_NAME,
    OWNER_NAME,
    ".git",
    ".gitignore",
    ".gitattributes",
    ".claude",
    "local-jobs",
    "jobs",
    "exports",
    BACKUP_DIR,
    PLAYGROUNDS_DIR,
    BASE_DIR,
}

# Characters Windows refuses in a folder name, and its reserved names (NFR-PORT-01).
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.IGNORECASE)


class PlaygroundError(InvestigationError):
    pass


@dataclass
class Made:
    folder: Path
    copied: int  # files copied because the disk could not hard-link them (A166)
    linked: int


def next_name(original: Path) -> str:
    """ "Playground 1", or the first number whose folder is not taken (A165)."""
    n = 1
    while (Path(original) / PLAYGROUNDS_DIR / folder_name(f"Playground {n}")).exists():
        n += 1
    return f"Playground {n}"


def clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise PlaygroundError("Give the playground a name")
    if len(name) > NAME_LIMIT:
        raise PlaygroundError(f"A playground's name can have at most {NAME_LIMIT} characters")
    return name


def folder_name(name: str) -> str:
    """The folder a playground of this name lives in: the name with what Windows refuses in a
    folder name replaced by "-", so the folder opens on Windows and Linux alike."""
    folder = _BAD.sub("-", clean_name(name)).rstrip(" .")
    if not folder or folder.startswith("."):
        folder = "playground" + folder
    if _RESERVED.match(folder):
        folder += "-"
    return folder


def _read(db: Path, sql: str, params: tuple = ()) -> list[tuple] | None:
    """Rows from a database read without opening the investigation (another app may have it
    open; reading is safe with its rollback journal, P20). None when it cannot be read."""
    if not db.is_file():
        return None
    try:
        uri = db.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as connection:
            return connection.execute(sql, params).fetchall()
    except (sqlite3.Error, OSError, ValueError):
        return None


def _time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _stored(when: datetime) -> str:
    """A time as SQLAlchemy stores one in SQLite, so the models read it back."""
    return when.strftime("%Y-%m-%d %H:%M:%S.%f")


def original_folder(folder: Path, back: str | None) -> Path:
    return (Path(folder) / (back or BACK)).resolve()


def _link(source: Path, target: Path) -> bool:
    """A hard link where the disk allows one, else a copy (D235b). Stored files are never
    changed, so a second name for the same bytes is as safe as a copy, and deleting either
    leaves the other. True when linked."""
    try:
        os.link(source, target)
        return True
    except OSError:
        shutil.copy2(source, target)
        return False


def _link_tree(source: Path, target: Path) -> tuple[int, int]:
    linked = copied = 0
    for entry in sorted(source.iterdir()):
        if entry.name in LEFT_OUT or entry.is_symlink():
            continue
        if entry.is_file():
            done = _link(entry, target / entry.name)
            linked, copied = linked + done, copied + (not done)
            continue
        if not entry.is_dir():
            continue
        for root, dirs, files in os.walk(entry):
            dirs[:] = sorted(d for d in dirs if not (Path(root) / d).is_symlink())
            here = target / Path(root).relative_to(source)
            here.mkdir(parents=True, exist_ok=True)
            for name in sorted(files):
                path = Path(root) / name
                if path.is_symlink():
                    continue
                done = _link(path, here / name)
                linked, copied = linked + done, copied + (not done)
    return linked, copied


def make(original: Investigation, name: str) -> Made:
    """Make a playground of an open investigation: its database copied twice with SQLite's
    online backup (the playground's own and the frozen base), its other files hard-linked.
    Made under a hidden name and renamed once whole, so a half-made one is never listed."""
    info = original.info()
    if info is None:
        raise PlaygroundError("This investigation has no record of itself")
    if info.playground_of:
        raise PlaygroundError(
            "This is a playground. Make a new playground from its original instead (D235)."
        )
    name = clean_name(name)
    parent = original.folder / PLAYGROUNDS_DIR
    target = parent / folder_name(name)
    if target.exists():
        raise PlaygroundError(f"A playground named “{target.name}” already exists here")
    uuid = info.uuid
    if not uuid:
        from chembook3d.models import InvestigationInfo

        uuid = new_id()
        with original.sessions.begin() as session:
            session.get(InvestigationInfo, 1).uuid = uuid
    parent.mkdir(exist_ok=True)
    work = parent / f"{MAKING}{new_id()}"
    work.mkdir()
    try:
        (work / BASE_DIR).mkdir()
        base = work / BASE_DIR / BASE_NAME
        with (
            closing(sqlite3.connect(original.folder / DB_NAME)) as live,
            closing(sqlite3.connect(base)) as copy,
        ):
            live.backup(copy)
        shutil.copyfile(base, work / DB_NAME)
        linked, copied = _link_tree(original.folder, work)
        (work / FILES_DIR).mkdir(exist_ok=True)
        with closing(sqlite3.connect(work / DB_NAME)) as db:
            fork = db.execute("SELECT MAX(id) FROM history").fetchone()[0]
            db.execute(
                "UPDATE investigation_info SET uuid = ?, playground_of = ?, "
                "playground_original = ?, playground_name = ?, playground_created_at = ?, "
                "playground_history_id = ?, playground_merged_at = NULL WHERE id = 1",
                (new_id(), uuid, BACK, name, _stored(utcnow()), fork),
            )
            db.commit()
        if target.exists():
            raise PlaygroundError(f"A playground named “{target.name}” already exists here")
        os.replace(work, target)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return Made(target, copied, linked)


def describe(investigation: Investigation) -> dict[str, Any] | None:
    """What the playground band shows (D235), or None for an investigation that is not one."""
    info = investigation.info()
    if info is None or not info.playground_of:
        return None
    original = original_folder(investigation.folder, info.playground_original)
    found = _read(original / DB_NAME, "SELECT name, uuid FROM investigation_info WHERE id = 1")
    return {
        "name": info.playground_name or investigation.folder.name,
        "original_folder": str(original),
        "original_name": found[0][0] if found else original.name,
        "original_found": bool(found) and found[0][1] == info.playground_of,
        "created_at": info.playground_created_at,
        "merged_at": info.playground_merged_at,
    }


def rows(original: Path) -> list[dict[str, Any]]:
    """The playgrounds in a folder's playgrounds/, oldest first, for the start page (D235), read
    without opening any database. `changed` counts the original's history entries since the
    playground was made (None when its database cannot be read)."""
    parent = Path(original) / PLAYGROUNDS_DIR
    if not parent.is_dir():
        return []
    own = _read(Path(original) / DB_NAME, "SELECT uuid FROM investigation_info WHERE id = 1")
    found = []
    for child in parent.iterdir():
        if not child.is_dir() or child.name.startswith("."):
            continue
        got = _read(
            child / DB_NAME,
            "SELECT playground_of, playground_name, playground_created_at, "
            "playground_history_id, playground_merged_at FROM investigation_info WHERE id = 1",
        )
        if not got or not got[0][0]:
            continue
        of, name, created, fork, merged = got[0]
        counted = _read(
            Path(original) / DB_NAME, "SELECT COUNT(*) FROM history WHERE id > ?", (fork or 0,)
        )
        found.append(
            {
                "folder": str(child),
                "name": name or child.name,
                "created_at": _time(created),
                "merged_at": _time(merged),
                "changed": counted[0][0] if counted else None,
                # made from another investigation (a folder copied in by hand)
                "foreign": bool(own) and own[0][0] != of,
            }
        )
    found.sort(key=lambda row: (row["created_at"] or datetime.min, row["name"]))
    return found


def _playground_info(folder: Path) -> tuple[str, str] | None:
    """(name, original's name) of the playground in `folder`, read without opening it; None when
    the folder is not a playground in its original's playgrounds/ folder."""
    folder = Path(folder)
    got = _read(
        folder / DB_NAME,
        "SELECT playground_of, playground_name, playground_original FROM investigation_info "
        "WHERE id = 1",
    )
    if not got or not got[0][0] or folder.parent.name != PLAYGROUNDS_DIR:
        return None
    original = original_folder(folder, got[0][2])
    if original != folder.resolve().parent.parent:
        return None
    named = _read(original / DB_NAME, "SELECT name FROM investigation_info WHERE id = 1")
    return got[0][1] or folder.name, named[0][0] if named else original.name


def check(folder: Path) -> tuple[str, str]:
    """(name, original's name) of a playground; refused for any other folder (D235g)."""
    found = _playground_info(folder)
    if found is None:
        raise PlaygroundError(f"{folder} is not a playground")
    return found


def _uuid(folder: Path) -> str | None:
    got = _read(Path(folder) / DB_NAME, "SELECT uuid FROM investigation_info WHERE id = 1")
    return got[0][0] if got and got[0][0] else None


def saga_running(folder: Path, name: str) -> tuple[list[dict[str, Any]], str | None]:
    """D311d (Q146): the playground's Saga jobs still submitted, queued or running (a merged
    one's left behind too), and why Discard is refused while there are any."""
    from chembook3d import saga_carry  # it reads the services' records

    uuid = _uuid(folder)
    jobs = saga_carry.unfinished(folder, uuid) if uuid else []
    merged = _read(Path(folder) / DB_NAME, "SELECT playground_merged_at FROM investigation_info")
    return jobs, saga_carry.unfinished_text(name, jobs, merged=bool(merged and merged[0][0]))


def refuse_saga_running(folder: Path) -> None:
    """Discard is refused while a Saga job of the playground is unfinished (D311d)."""
    _jobs, refused = saga_running(folder, check(folder)[0])
    if refused:
        raise PlaygroundError(refused)


def discard_preview(folder: Path) -> dict[str, Any]:
    """What the Discard confirmation names (D235g): the playground, its original, its folder's
    size, and how much discarding it frees (files hard-linked with the original's free nothing
    while the original keeps them). D311d: its unfinished Saga jobs, which refuse Discard."""
    found = check(folder)
    saga_jobs, refused = saga_running(folder, found[0])
    size = frees = files = 0
    for root, _dirs, names in os.walk(folder):
        for name in names:
            try:
                stat = (Path(root) / name).lstat()
            except OSError:
                continue
            files += 1
            size += stat.st_size
            if stat.st_nlink <= 1:
                frees += stat.st_size
    return {
        "folder": str(Path(folder).resolve()),
        "name": found[0],
        "original_name": found[1],
        "files": files,
        "size": size,
        "frees": frees,
        "saga_running": saga_jobs,
        "refused": refused,
    }


def discard(folder: Path) -> None:
    """Send a playground's folder to the recycle bin (D235g, Q68). Only a playground in its
    original's playgrounds/ folder, only while no app has it open and none of its Saga jobs is
    unfinished (D311d); the original is not touched. Where the recycle bin cannot take it,
    nothing is deleted (A168)."""
    folder = Path(folder)
    refuse_saga_running(folder)
    acquire_ownership(folder).release()  # refused while another app has it open
    try:
        stand_in = os.environ.get(TRASH_ENV)
        if stand_in:
            Path(stand_in).mkdir(parents=True, exist_ok=True)
            os.replace(folder, Path(stand_in) / f"{folder.name}-{new_id()}")
            return
        send2trash(str(folder.resolve()))
    except OSError as exc:
        raise PlaygroundError(
            f"The playground could not be moved to the recycle bin ({exc}); nothing was deleted"
        ) from exc


# ---------- making a playground its own investigation (D236, FR-INV-09) ----------


@dataclass
class Detached:
    folder: Path
    notice: str  # what the app says once the new investigation is open


def _plain_name(name: str) -> str:
    """A name a folder can take on Windows and Linux alike, for the dialog's default."""
    folder = _BAD.sub("-", " ".join(name.split())).rstrip(" .")
    return folder + "-" if _RESERVED.match(folder) else folder


def detach_preview(folder: Path) -> dict[str, Any]:
    """What Make its own investigation… starts from (A171): the name the app bar shows now,
    "Original (Playground)", and the folder the original is in. D311c: how many Saga jobs move
    with it."""
    from chembook3d import saga_carry  # it reads the services' records

    folder = Path(folder)
    name, original_name = check(folder)
    uuid = _uuid(folder)
    info = _read(folder / DB_NAME, "SELECT playground_merged_at FROM investigation_info")
    original = folder.resolve().parent.parent
    return {
        "folder": str(folder.resolve()),
        "name": name,
        "original_name": original_name,
        "new_name": _plain_name(f"{original_name} ({name})"),
        "place": str(original.parent),
        "merged": bool(info and info[0][0]),
        "saga_jobs": len(saga_carry.everything(folder, uuid)["attempts"]) if uuid else 0,
    }


def detach_target(folder: Path, target: Path) -> Path:
    """The new investigation's folder, refused (D236, A171) when it is there already, its parent
    is not, or it is inside the original (an investigation never sits inside another)."""
    target = Path(target).expanduser()
    if not target.is_absolute():
        raise PlaygroundError("Choose the new investigation's folder by its full path")
    target = target.resolve()
    if target.exists():
        raise PlaygroundError(f"{target} already exists. Choose a new folder name.")
    if not target.parent.is_dir():
        raise PlaygroundError(f"{target.parent} does not exist")
    original = Path(folder).resolve().parent.parent
    if target == original or original in target.parents:
        raise PlaygroundError(
            "Choose a place outside the original's folder: an investigation cannot sit inside "
            "another one"
        )
    return target


def _rename(source: Path, target: Path) -> None:
    os.rename(source, target)


def _other_disk(exc: OSError) -> bool:
    """A rename refused because the target is on another disk (EXDEV; Windows says
    ERROR_NOT_SAME_DEVICE)."""
    return exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17


def _size(folder: Path) -> int:
    size = 0
    for root, _dirs, names in os.walk(folder):
        for name in names:
            try:
                size += (Path(root) / name).lstat().st_size
            except OSError:
                continue
    return size


def _copy_across(folder: Path, work: Path) -> None:
    """The playground's folder copied to another disk, checked against its free space first;
    a failed copy is removed (A171). Hard-linked files become plain copies there."""
    needed = _size(folder)
    free = shutil.disk_usage(work.parent).free
    if needed > free:
        raise PlaygroundError(
            f"The playground needs {needed / 1e6:.0f} MB and the disk of {work.parent} has "
            f"{free / 1e6:.0f} MB free; nothing was moved"
        )
    try:
        shutil.copytree(folder, work, symlinks=True)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def _unlink(
    db_path: Path, name: str, playground_name: str, original_name: str, saga_jobs: dict | None
) -> None:
    """The investigation's own record no longer a playground's: its name saved, the playground
    fields cleared (so a merged one opens writable, Q73), and one history entry, which keeps
    the Saga records that move with it (D311c) for a move cut short. D306d: the playground's
    standing rules for Saga are not carried over."""
    from chembook3d import standing_rules

    with closing(sqlite3.connect(db_path)) as db:
        own = db.execute("SELECT uuid FROM investigation_info WHERE id = 1").fetchone()
        standing_rules.forget(own[0] if own else None)
        db.execute(
            "UPDATE investigation_info SET name = ?, playground_of = NULL, "
            "playground_original = NULL, playground_name = NULL, playground_created_at = NULL, "
            "playground_history_id = NULL, playground_merged_at = NULL WHERE id = 1",
            (name,),
        )
        db.execute(
            "INSERT INTO history (timestamp, record_type, record_id, action, new_value, source) "
            "VALUES (?, 'playground', ?, 'detach', ?, 'manual')",
            (
                _stored(utcnow()),
                (own[0] if own else None) or new_id(),
                json.dumps(
                    {"name": playground_name, "original_name": original_name}
                    | ({"saga_jobs": saga_jobs} if saga_jobs else {})
                ),
            ),
        )
        db.commit()


def _remove_old(folder: Path) -> str:
    """After a copy to another disk: the playground's old folder to the recycle bin. The
    investigation is whole in its new place, so where the bin cannot take it, it is deleted, as
    a move between disks does."""
    try:
        stand_in = os.environ.get(TRASH_ENV)
        if stand_in:
            Path(stand_in).mkdir(parents=True, exist_ok=True)
            os.replace(folder, Path(stand_in) / f"{folder.name}-{new_id()}")
        else:
            send2trash(str(folder))
        return " Its old folder in the original went to the recycle bin."
    except OSError:
        pass
    try:
        shutil.rmtree(folder)
        return " Its old folder in the original was deleted: the recycle bin could not take it."
    except OSError as exc:
        return f" Its old folder could not be removed ({exc}); delete {folder} yourself."


def detach(folder: Path, target: Path, name: str) -> Detached:
    """Make a playground its own investigation (D236, FR-INV-09): its folder moved out of the
    original to `target` (a rename on the same disk; on another, a copy and then the old folder to
    the recycle bin, Q72), its link and frozen base dropped, saved under `name`. Moved under a
    hidden name first and renamed once whole, so a half-moved one is never an investigation in
    the chosen place. The original is not opened or written; a merge done earlier stays there and
    can still be undone. Refused while another app has it open or a local job runs in it.
    D311c (Q145): its Saga jobs move with it, unfinished or not."""
    from chembook3d import local_jobs, saga_carry  # they import the services, which import this

    folder = Path(folder).resolve()
    playground_name, original_name = check(folder)
    name = " ".join(name.split())
    if not name:
        raise PlaygroundError("Give the new investigation a name")
    target = detach_target(folder, target)
    acquire_ownership(folder).release()  # refused while another app has it open
    if local_jobs.busy(folder):
        raise PlaygroundError(
            "A local job is still running in the playground; its results would be lost. Wait "
            "for it to finish or cancel it first."
        )
    uuid = _uuid(folder)
    saga_jobs = saga_carry.everything(folder, uuid) if uuid else None
    if saga_jobs and not (saga_jobs["attempts"] or saga_jobs["requests"]):
        saga_jobs = None
    work = target.parent / f"{DETACHING}{new_id()}"
    copied = False
    try:
        _rename(folder, work)
    except OSError as exc:
        if not _other_disk(exc):
            raise PlaygroundError(f"The playground could not be moved: {exc}") from exc
        _copy_across(folder, work)
        copied = True
    try:
        _unlink(work / DB_NAME, name, playground_name, original_name, saga_jobs)
    except BaseException as exc:
        if copied:
            shutil.rmtree(work, ignore_errors=True)
        else:
            _rename(work, folder)
        if isinstance(exc, sqlite3.Error):
            raise PlaygroundError(f"The playground could not be changed: {exc}") from exc
        raise
    # From here it is its own investigation, wherever it ends up.
    try:
        if target.exists():
            raise OSError(f"{target} appeared meanwhile")
        _rename(work, target)
    except OSError as exc:
        raise PlaygroundError(
            f"The investigation was made but could not be renamed ({exc}); it is in {work}"
        ) from exc
    if saga_jobs:
        # D311c: only now, so a record never names a folder that is not a whole investigation;
        # what fails here, its next open moves (`saga_carry.finish`)
        try:
            saga_carry.carry_detached(saga_jobs, target)
        except Exception:  # noqa: BLE001 - it is its own investigation already
            log.exception("could not move the Saga jobs of %s to %s yet", folder, target)
    try:
        shutil.rmtree(target / BASE_DIR)
    except OSError as exc:  # a leftover file only: nothing reads it outside a playground
        log.warning("could not remove %s: %s", target / BASE_DIR, exc)
    said = f"{playground_name} is now its own investigation, in {target}."
    if copied:
        said += _remove_old(folder)
    return Detached(target, said)
