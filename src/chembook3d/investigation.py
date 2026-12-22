"""An investigation is one self-contained folder (D21, FR-INV-01):

    <folder>/investigation.sqlite   all records
    <folder>/files/                 copied source files (phase 2)
    <folder>/.chembook3d.lock       present while the investigation is open (P22)

Nothing inside refers to the folder's absolute location, so it can be zipped, moved or
synced between Windows and Linux (FR-INV-03, NFR-PORT-01).
"""

import asyncio
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from pathlib import Path
from threading import Condition, RLock
from typing import BinaryIO
from uuid import uuid4
from weakref import WeakValueDictionary, finalize

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, create_engine, event, func, select
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from chembook3d.models import Base, Branch, InvestigationInfo, Node, NodeKind, utcnow

log = logging.getLogger(__name__)
_MIGRATIONS = RLock()  # one Alembic upgrade at a time in this process

DB_NAME = "investigation.sqlite"
FILES_DIR = "files"
LOCK_NAME = ".chembook3d.lock"
OWNER_NAME = ".chembook3d.owner"
BACKUP_DIR = "backups"


class InvestigationError(Exception):
    pass


class InvestigationLocked(InvestigationError):
    """The lock file says another running app has this investigation open (P22)."""

    def __init__(self, lock: dict, *, can_force: bool = True):
        self.lock = {**lock, "can_force": can_force}
        message = f"investigation is open on {lock.get('host', '?')}"
        if lock.get("opened_at"):
            message += f" since {lock['opened_at']}"
        if not can_force:
            message += ". Close the other app instance before opening it here."
        super().__init__(message)


UPDATE_COMMANDS = "git pull, uv sync, then uv run python scripts/build_frontend.py"


class InvestigationTooNew(InvestigationError):
    """The database has a schema revision this app does not know (D71, FR-SYNC-01)."""

    def __init__(self, revision: str, head: str):
        self.revision = revision
        self.head = head
        super().__init__(
            "This investigation was saved by a newer version of Chembook3D (database version "
            f"{revision}; this app knows up to {head}). Update the app on this computer, then "
            f"open it again. In the Chembook3D folder: {UPDATE_COMMANDS}."
        )


class InvestigationDamaged(InvestigationError):
    """SQLite cannot read the database (D329): the newest backup and how to put it back."""

    def __init__(self, folder: Path):
        backups = sorted(
            (folder / BACKUP_DIR).glob(f"{DB_NAME}.*.bak"), key=lambda p: p.stat().st_mtime
        )
        message = (
            f"The investigation's database ({DB_NAME} in {folder}) is damaged and cannot be "
            "read. Nothing was changed. "
        )
        if backups:
            message += (
                f"The newest backup is {BACKUP_DIR}/{backups[-1].name}. To restore it, close "
                f"Chembook3D, keep the damaged {DB_NAME} under another name, and copy the "
                f"backup into its place under the name {DB_NAME}."
            )
        else:
            message += f"There is no backup of it in {BACKUP_DIR}/."
        super().__init__(message)


_UNREADABLE = (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT)


def damaged_database(folder: Path, exc: BaseException) -> InvestigationDamaged | None:
    """InvestigationDamaged when `exc` is SQLite, or SQLAlchemy around it, saying the file is
    no database or a malformed one; else None."""
    code = getattr(getattr(exc, "orig", exc), "sqlite_errorcode", None)
    if code is None or code & 0xFF not in _UNREADABLE:
        return None
    return InvestigationDamaged(folder)


class NeedsUpgrade(InvestigationError):
    """Opening would upgrade the schema, and the caller asked to confirm that first (D71c)."""

    def __init__(self, revision: str, head: str):
        self.revision = revision
        self.head = head
        super().__init__(f"opening upgrades the database from {revision} to {head}")


def _alembic_config(connection) -> Config:
    config = Config()
    config.set_main_option("script_location", "chembook3d:migrations")
    config.attributes["connection"] = connection
    return config


# How long a request waits for another one's changes to be written, such as those of a large
# import (D324), before it is refused with BUSY. A connection used on the server's event loop
# waits only shortly: the request it waits for may need the loop to finish.
BUSY_TIMEOUT = 60.0  # seconds
LOOP_BUSY_TIMEOUT = 5.0
BUSY = (
    "Chembook3D is still saving another change, such as a large import, so this one was not "
    "saved. Try again when that has finished."
)


def is_busy(exc: OperationalError) -> bool:
    """Whether the database refused a statement only because another connection was writing."""
    code = getattr(exc.orig, "sqlite_errorcode", None)
    return code is not None and code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _busy_timeout() -> float:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return BUSY_TIMEOUT
    return min(LOOP_BUSY_TIMEOUT, BUSY_TIMEOUT)


def _make_engine(db_path: Path) -> Engine:
    # No limit on connections (the server's worker threads are one): requests waiting for a long
    # import each hold one, and the next would otherwise fail for want of a connection.
    engine = create_engine(URL.create("sqlite", database=str(db_path)), max_overflow=-1)

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        # P20: rollback journal instead of WAL, so the folder is one consistent unit.
        cursor.execute("PRAGMA journal_mode=DELETE")
        # A transaction larger than the page cache would otherwise write to the file before it
        # commits, and nothing could be read until it did (D324).
        cursor.execute("PRAGMA cache_spill=OFF")
        cursor.close()

    @event.listens_for(engine, "checkout")
    def _wait_for_writers(dbapi_connection, _record, _proxy):
        dbapi_connection.execute(f"PRAGMA busy_timeout={round(_busy_timeout() * 1000)}").close()

    return engine


def _pid_alive_windows(pid: int) -> bool:
    # os.kill(pid, 0) would terminate the process on Windows, so ask the kernel instead.
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    process_query_limited_information, still_active, error_access_denied = 0x1000, 259, 5
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return ctypes.get_last_error() == error_access_denied  # exists, not ours to query
    try:
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return True
        return exit_code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


def _pid_alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    if pid <= 0:
        return False
    if os.name == "nt":
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # exists but belongs to someone else
    return True


def _read_lock(folder: Path) -> dict | None:
    try:
        value = json.loads((folder / LOCK_NAME).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _lock_is_stale(lock: dict) -> bool:
    """A lock left by a crashed app on this same machine can be taken over silently."""
    try:
        pid = int(lock.get("pid", -1))
    except (TypeError, ValueError):
        return False
    return lock.get("host") == socket.gethostname() and not _pid_alive(pid)


_owners: WeakValueDictionary[Path, "InvestigationOwnership"] = WeakValueDictionary()


def _release_ownership_resources(folder: Path, handle: BinaryIO, token: str) -> None:
    """Finalizer arguments own resources only; retaining the owner would prevent GC."""
    if handle.closed:
        return
    try:
        lock = _read_lock(folder)
        if lock and lock.get("owner") == token:
            (folder / LOCK_NAME).unlink(missing_ok=True)
    finally:
        handle.close()  # also releases the OS lock


@dataclass
class InvestigationOwnership:
    """P22: an OS-held lease, retained even while closing SQLite to replace its file.

    The sidecar is never removed: unlinking an advisory lock permits a second process
    to lock a different inode. The JSON marker remains the portable, human-readable
    warning for another computer. Force overrides that warning, never a held OS lock.
    """

    folder: Path
    handle: BinaryIO
    token: str
    database_open: bool = False
    _mutex: RLock = field(default_factory=RLock, repr=False)
    _session_condition: Condition = field(default_factory=Condition, repr=False)
    _sessions: int = field(default=0, repr=False)
    _accept_sessions: bool = field(default=True, repr=False)
    _finalizer: finalize = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._finalizer = finalize(
            self,
            _release_ownership_resources,
            self.folder,
            self.handle,
            self.token,
        )

    def require(self, folder: Path, *, closed: bool = False) -> None:
        if self.handle.closed or Path(folder).resolve() != self.folder:
            raise InvestigationError("investigation ownership is no longer held")
        if closed and self.database_open:
            raise InvestigationError("close the investigation before replacing its database")

    def release(self) -> None:
        with self._mutex:
            try:
                self._finalizer()  # exactly once, including when explicitly released
            finally:
                if _owners.get(self.folder) is self:
                    del _owners[self.folder]

    @contextmanager
    def operation(self, folder: Path, *, closed: bool = False) -> Iterator[None]:
        """Serialize same-process sync/close borrowers before checking the held lease."""
        with self._mutex:
            self.require(folder, closed=closed)
            yield

    def admit_session(self) -> None:
        with self._session_condition:
            if not self._accept_sessions or self.handle.closed:
                raise InvestigationError("the investigation is closing or closed; open it again")
            self._sessions += 1

    def finish_session(self) -> None:
        with self._session_condition:
            self._sessions -= 1
            self._session_condition.notify_all()

    def drain_sessions(self) -> None:
        # Session context setup and teardown may run on different FastAPI worker
        # threads. Count admissions rather than holding a thread-owned lock at yield.
        with self._session_condition:
            self._accept_sessions = False
            self._session_condition.wait_for(lambda: self._sessions == 0)

    def __enter__(self) -> "InvestigationOwnership":
        self.require(self.folder)
        return self

    def __exit__(self, *_args) -> None:
        self.release()


def active_ownership(folder: Path) -> InvestigationOwnership | None:
    """An open database's lease, for service callers syncing their own live database."""
    owner = _owners.get(Path(folder).resolve())
    return owner if owner is not None and owner.database_open else None


# What a non-blocking lock attempt raises when another process holds the lock: flock gives
# EWOULDBLOCK/EAGAIN, Windows' msvcrt.locking EACCES (EDEADLOCK after retrying). Anything else
# means the filesystem does not support locking.
_HELD_ERRNOS = {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES, getattr(errno, "EDEADLOCK", -1)}


def _lock_is_held(exc: OSError) -> bool:
    return exc.errno in _HELD_ERRNOS


def acquire_ownership(
    folder: Path, force: bool = False, *, existing: bool = True
) -> InvestigationOwnership:
    folder = Path(folder).resolve()
    if existing and not (folder / DB_NAME).is_file():
        raise InvestigationError(f"{folder} does not contain an investigation")
    handle = (folder / OWNER_NAME).open("a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if not _lock_is_held(exc):
                # The folder's filesystem cannot lock files (some network, FUSE or VM shared
                # folders). Fall back to the lock file alone (P22), which "Open anyway" can
                # override, rather than refusing the investigation for good.
                log.warning("cannot lock %s (%s); relying on the lock file only", folder, exc)
            else:
                raise InvestigationLocked(
                    _read_lock(folder) or {"host": "another Chembook3D app on this computer"},
                    can_force=False,
                ) from exc
        lock = _read_lock(folder)
        if lock and not force and not _lock_is_stale(lock):
            raise InvestigationLocked(lock)
        owner = InvestigationOwnership(folder, handle, uuid4().hex)
        _write_lock(folder, owner.token)
        _owners[folder] = owner
        return owner
    except BaseException:
        handle.close()
        raise


@dataclass
class Investigation:
    folder: Path
    engine: Engine
    sessions: sessionmaker[Session]
    ownership: InvestigationOwnership
    # D235h: a playground that was merged into its original opens read-only (Q64): the app
    # refuses changes (api/live.py) and the database connections are query-only.
    read_only: bool = False
    # D324: held by one request at a time that checks the records and then changes them
    # (api/routes.py `change_turn`), so two never both act on what they saw.
    changing: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def __post_init__(self) -> None:
        # An investigation dropped without close() still closes its pooled SQLite
        # connections; Python 3.13 warns (ResourceWarning) about one left to the collector.
        finalize(self, self.engine.dispose)

    @property
    def name(self) -> str:
        """The investigation's name; a playground's says so, "RuCAAC cycle (Playground 1)", so
        its exports and the app bar tell it from the original (D235)."""
        with self.sessions() as session:
            info = session.get(InvestigationInfo, 1)
            if info is None:
                return self.folder.name
            if info.playground_of and info.playground_name:
                return f"{info.name} ({info.playground_name})"
            return info.name

    def info(self) -> InvestigationInfo | None:
        """The investigation's own record, detached (expire_on_commit is off)."""
        with self.sessions() as session:
            return session.get(InvestigationInfo, 1)

    def counts(self) -> tuple[int, int]:
        """D182: the nodes on the canvas (free species left out) and the branches, which the
        start page shows beside the investigation's name."""
        with self.sessions() as session:
            nodes = session.scalar(
                select(func.count()).select_from(Node).where(Node.kind == NodeKind.NODE)
            )
            branches = session.scalar(select(func.count()).select_from(Branch))
            return nodes or 0, branches or 0

    def close(self, *, release_ownership: bool = True) -> None:
        with self.ownership._mutex:
            self.ownership.drain_sessions()
            self.engine.dispose()
            self.ownership.database_open = False
            if release_ownership:
                self.ownership.release()


class _OwnedSession(Session):
    """A checked-out session keeps its investigation admitted until it really closes."""

    def __init__(self, *args, ownership: InvestigationOwnership, **kwargs):
        self._ownership = ownership
        self._admitted = False
        ownership.admit_session()
        try:
            super().__init__(*args, **kwargs)
            self._admitted = True
        except BaseException:
            ownership.finish_session()
            raise

    def close(self) -> None:
        try:
            super().close()
        finally:
            if self._admitted:
                self._admitted = False
                self._ownership.finish_session()

    def __del__(self) -> None:
        # A discarded Session can be part of a transaction cycle. Close its actual
        # SQLAlchemy resources before releasing admission, even when GC breaks it.
        if getattr(self, "_admitted", False):
            try:
                self.close()
            except Exception:
                log.exception("could not close an abandoned investigation session")


def _session_factory(engine: Engine, ownership: InvestigationOwnership) -> sessionmaker[Session]:
    # SQLAlchemy normally permits reuse after close; that would bypass admission.
    return sessionmaker(
        engine,
        class_=_OwnedSession,
        ownership=ownership,
        expire_on_commit=False,
        close_resets_only=False,
    )


def _write_lock(folder: Path, token: str) -> None:
    lock = {
        "host": socket.gethostname(),
        "pid": os.getpid(),
        "opened_at": utcnow().isoformat(),
        "owner": token,
    }
    (folder / LOCK_NAME).write_text(json.dumps(lock), encoding="utf-8")


@cache
def _scripts() -> ScriptDirectory:
    """The migration scripts, read once per process: reading them executes every revision file."""
    config = Config()
    config.set_main_option("script_location", "chembook3d:migrations")
    return ScriptDirectory.from_config(config)


def _create_schema(engine: Engine, scripts: ScriptDirectory) -> None:
    """A new, empty database gets the latest schema straight from the models and is marked as
    being at the latest revision. Replaying every migration on it did the same in about forty
    commits, which on a slow disk took long enough for a create to time out. The migrations
    are kept for databases written by an earlier version; tests/test_migrations.py checks that
    both roads give the same schema."""
    with engine.connect() as connection:
        # Python's sqlite3 module runs CREATE statements outside any transaction, each its own
        # commit; an explicit BEGIN makes the whole schema one commit, and all or nothing.
        connection.exec_driver_sql("BEGIN")
        if connection.exec_driver_sql("SELECT name FROM sqlite_master").first() is not None:
            raise InvestigationError("the database has tables but no schema revision")
        Base.metadata.create_all(connection)
        MigrationContext.configure(connection).stamp(scripts, "head")
        connection.commit()


def _migrate(engine: Engine, db_path: Path, allow_upgrade: bool = True) -> str | None:
    """Bring the schema to the latest revision. Before changing an existing database, copy
    it to backups/ (NFR-DATA-03). Returns the backup path, or None when nothing changed.
    A revision this app does not know was written by a newer app: nothing is changed (D71)."""
    scripts = _scripts()
    head = scripts.get_current_head()
    with engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    if current == head:
        return None
    if current is None:
        _create_schema(engine, scripts)
        return None
    known = {script.revision for script in scripts.walk_revisions()}
    if current is not None and current not in known:
        raise InvestigationTooNew(current, head)
    if current is not None and not allow_upgrade:
        raise NeedsUpgrade(current, head)

    backup = None
    if current is not None:
        backup_dir = db_path.parent / BACKUP_DIR
        backup_dir.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = backup_dir / f"{DB_NAME}.{current}.{stamp}.bak"
        engine.dispose()
        shutil.copy2(db_path, backup)

    with engine.connect() as connection:
        # Some migrations rebuild a table (SQLite cannot alter columns in place). With foreign
        # keys on, dropping the old copy of `nodes` would cascade into its calculations, so
        # they are off while migrating and checked afterwards (sqlite.org/lang_altertable).
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.commit()
        try:
            # Alembic keeps its running context in module globals, so two migrations at once
            # (two investigations opened by different requests) break each other; one at a time.
            with _MIGRATIONS, connection.begin():
                # As in _create_schema: without an explicit BEGIN, Python's sqlite3 module runs
                # each CREATE, DROP and ALTER as its own commit, so a migration that failed
                # halfway would leave a half-migrated database. With it, every revision and the
                # foreign key check below are one transaction, rolled back as a whole on any
                # error (NFR-DATA-03). PRAGMA foreign_keys stays outside: SQLite ignores it
                # inside a transaction.
                connection.exec_driver_sql("BEGIN")
                command.upgrade(_alembic_config(connection), "head")
                broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise InvestigationError(
                        f"migration left {len(broken)} broken references; the database was "
                        f"backed up to {backup}"
                    )
        finally:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.commit()
        _give_back_space(connection)
    return str(backup) if backup else None


def _give_back_space(connection: Connection) -> None:
    """D247: a migration that moved or shrank much data (0035 compresses the normal modes)
    leaves the freed pages inside the file, and sync would still push its old size. When a
    quarter or more of the file is free, VACUUM writes it again without them. A failure here
    leaves a database that is correct, only larger."""
    pages = connection.exec_driver_sql("PRAGMA page_count").scalar() or 0
    free = connection.exec_driver_sql("PRAGMA freelist_count").scalar() or 0
    if pages and free * 4 >= pages:
        try:
            connection.exec_driver_sql("VACUUM")
        except Exception:  # noqa: BLE001 (a full disk or a busy file: keep the larger file)
            log.warning("could not compact %s after migrating", connection.engine.url)


def _remove_orphaned_copies(folder: Path, engine: Engine) -> None:
    """P26, NFR-DATA-04: an import interrupted after copying its file but before its records
    were committed leaves files/<source-file-id>/ with no record. Only such folders, named
    like record ids, are removed; nothing else in files/ is touched."""
    with engine.connect() as connection:
        known = {row[0] for row in connection.exec_driver_sql("SELECT id FROM source_files")}
    for child in (folder / FILES_DIR).iterdir():
        if child.is_dir() and re.fullmatch(r"[0-9a-f]{32}", child.name) and child.name not in known:
            shutil.rmtree(child, ignore_errors=True)


def create_investigation(folder: Path, name: str) -> Investigation:
    folder = Path(folder)
    if (folder / DB_NAME).exists():
        raise InvestigationError(f"{folder} already contains an investigation")
    if folder.exists() and any(folder.iterdir()):
        raise InvestigationError(f"{folder} is not empty")
    new = not folder.exists()
    folder.mkdir(parents=True, exist_ok=True)
    try:
        ownership = acquire_ownership(folder, existing=False)
    except BaseException:
        if new:  # D329: no empty folder of ours is left behind; rmdir takes no other
            with suppress(OSError):
                folder.rmdir()
        raise
    engine = None
    try:
        # Another creator may have finished after our initial empty-folder check.
        if any(child.name not in (OWNER_NAME, LOCK_NAME) for child in folder.iterdir()):
            raise InvestigationError(f"{folder} is not empty")
        (folder / FILES_DIR).mkdir()
        engine = _make_engine(folder / DB_NAME)
        _migrate(engine, folder / DB_NAME)
        sessions = _session_factory(engine, ownership)
        _keep_energies(engine, sessions)
        from chembook3d.services import repairs, thermo_settings  # services import this module

        # D159, D252: a new investigation starts with the app's thermochemistry settings and
        # geometry tolerance.
        defaults = thermo_settings.new_values()
        with sessions.begin() as session:
            session.add(
                InvestigationInfo(id=1, name=name, repairs=list(repairs.REPAIRS), **defaults)
            )
        ownership.database_open = True
        return Investigation(folder, engine, sessions, ownership)
    except BaseException:
        if engine is not None:
            engine.dispose()
        ownership.release()
        raise


def check_lock(folder: Path, force: bool = False) -> None:
    """Advisory availability check only; mutation requires retaining acquire_ownership."""
    if active_ownership(folder) is not None:
        return
    with acquire_ownership(folder, force):
        pass


def open_investigation(
    folder: Path,
    force: bool = False,
    allow_upgrade: bool = True,
    *,
    ownership: InvestigationOwnership | None = None,
) -> Investigation:
    """Open an existing investigation. Raises InvestigationLocked if another running app
    holds the lock (see check_lock), InvestigationTooNew if a newer app saved it, and
    NeedsUpgrade if it needs a migration and allow_upgrade is False."""
    folder = Path(folder)
    db_path = folder / DB_NAME
    ownership = ownership or acquire_ownership(folder, force)
    ownership.require(folder, closed=True)
    engine = None
    try:
        if not ownership._accept_sessions:
            # Reopening this token would also revive stale factories from its old
            # Investigation. Close→sync retains it; a later open acquires a new one.
            raise InvestigationError("a closed investigation must acquire new ownership to reopen")
        engine = _make_engine(db_path)
        migrated = _migrate(engine, db_path, allow_upgrade)
        (folder / FILES_DIR).mkdir(exist_ok=True)
        _remove_orphaned_copies(folder, engine)
        sessions = _session_factory(engine, ownership)
        _run_repairs(folder, sessions, backed_up=migrated is not None)
        _finish_saga_carries(folder, sessions)
        _keep_energies(engine, sessions)
        read_only = _merged(sessions)
        if read_only:
            _query_only(engine)
        ownership.database_open = True
        return Investigation(folder, engine, sessions, ownership, read_only)
    except BaseException as exc:
        if engine is not None:
            engine.dispose()  # Windows keeps a file open until its connections are closed
        ownership.release()
        damaged = damaged_database(folder, exc)
        if damaged is not None:
            raise damaged from exc
        raise


def _back_up_for_repairs(folder: Path, pending: list[str]) -> None:
    """D248: one backup per set of pending repairs, named for it (`repair-<set>-<time>`), so a
    repair that fails and is tried again at every open does not add a copy each time."""
    from chembook3d.autonomy import backup_database  # it imports this module

    tag = hashlib.sha256(" ".join(sorted(pending)).encode()).hexdigest()[:8]
    backups = folder / BACKUP_DIR
    if backups.is_dir() and any(backups.glob(f"{DB_NAME}.repair-{tag}-*.bak")):
        return
    backup_database(folder, label=f"repair-{tag}")


def _merged(sessions: sessionmaker[Session]) -> bool:
    """D235h: a playground merged into its original, which opens read-only."""
    with sessions() as session:
        info = session.get(InvestigationInfo, 1)
        return info is not None and info.playground_merged_at is not None


def _keep_energies(engine: Engine, sessions: sessionmaker[Session]) -> None:
    """D257: the nodes' computed energies are kept between requests until what they are made
    of changes (`services.energy_memo`)."""
    from chembook3d.services.energy_memo import Memo  # the services import this module

    memo = Memo()
    memo.install(engine, sessions)
    sessions.configure(info={"energy_memo": memo})


def _query_only(engine: Engine) -> None:
    """Every connection of a read-only investigation refuses writes: a backstop behind the
    app's own refusal (api/live.py). The connections made so far are closed, so each one
    from now on has it."""

    @event.listens_for(engine, "connect")
    def _no_writes(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA query_only = ON")
        cursor.close()

    engine.dispose()


def _finish_saga_carries(folder: Path, sessions: sessionmaker[Session]) -> None:
    """D311: Saga jobs a playground's merge (or its undo) did not finish moving, moved now. It
    never keeps the investigation from opening; what fails is tried again at the next open."""
    try:
        from chembook3d import saga_carry  # it reads the services' records

        saga_carry.finish(folder, sessions)
    except Exception:
        log.exception("could not finish moving the Saga jobs of %s; tried at next open", folder)


def _run_repairs(folder: Path, sessions: sessionmaker[Session], backed_up: bool = False) -> None:
    """Correct records an earlier version got wrong (D100). A repair that fails is logged and
    tried again at the next open; it never keeps the investigation from opening. D248: before
    any repair runs, the database is backed up unless the migration just did, since a repair
    can ship without a schema revision."""
    from chembook3d.services import repairs  # the services import this module

    try:
        with sessions() as session:
            pending = repairs.pending(session)
        if pending and not backed_up:
            _back_up_for_repairs(folder, pending)
    except Exception:
        log.exception(
            "could not back up %s before its repairs; they wait for the next open", folder
        )
        return
    try:
        with sessions.begin() as session:
            repairs.run(session, folder)
    except Exception:
        log.exception("a repair of %s failed; it is tried again when it is next opened", folder)
