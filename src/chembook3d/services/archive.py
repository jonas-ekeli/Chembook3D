"""Archive an investigation's calculations to long-term storage (D315, A229).

The steps, each changing nothing on a cluster but new files:
- `parse_location`: the archive folder, a full path the work cluster can write or
  `host:/path` on another host (D315h).
- `collect`: which imported outputs go: every SourceFile with no archive record, by origin: on
  the chosen server (the folders to list), on this computer or WSL (its stored copy, D315g), or
  elsewhere (a warning).
- `narrow` (D316): with ticked composite levels, keeps only the jobs that hold an output behind
  an energy at one of them (`level_outputs`), before the folders are listed.
- `plan`: from the folders' listings (the keeper's `list`, done by `api/archive.py`), the jobs:
  each output with its siblings `stem.*` and `stem_*`, the `%chk` file it names in its folder,
  or for a Saga helper job its whole `node-<attempt>/` folder (D315e), and the other files of
  the folder as choices; where each job goes (`<archive>/<investigation>/<sub-investigation>/...
  /<group>/<node>/<job>/`, D315f) and what to warn about.
- `spec`: the plan as the archive script's input (`services/archive_script.py`).
- `check` and `apply`: the script's report read back (D315c): a job is taken only when every
  file of it is copied with equal SHA-256 sums; each output's origin becomes the archive's, an
  `ArchiveRecord` keeps the old one, and the whole apply is one history entry that `undo` takes
  back.

Paths listed come only from the investigation's own records (the folders of its outputs), and
`plan` takes ticks only for files it listed itself, so a caller cannot name another path.
"""

import posixpath
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from chembook3d.api.downloads import file_name
from chembook3d.models import (
    ArchiveFile,
    ArchiveLocation,
    ArchiveRecord,
    ArchiveRun,
    Calculation,
    GroupNode,
    HistoryEntry,
    InvestigationInfo,
    Node,
    NodeKind,
    SourceFile,
    SubInvestigation,
)
from chembook3d.services import archive_script, energies, history, levels
from chembook3d.services import files as file_service
from chembook3d.services.records import RecordError

ACTION = "archive"  # the history entry of an apply (record_type "archive", the run's id)
UNDO_ACTION = "undo_archive"
UNDO_KIND = "archive"  # HistoryOut.undo
FREE_SPECIES = "Free species"
UNASSIGNED = "Unassigned"
# A Saga helper job's attempt folder (remote/saga_prepare.py: root / ("node-" + attempt), the
# attempt as remote/job_pilot.ATTEMPT).
ATTEMPT_FOLDER = re.compile(r"^node-[a-f0-9]{32}$")
SERVER_ORIGIN = re.compile(r"^([^\s:/\\]+):(/.*)$")
CHECKPOINT = re.compile(r"^\s*%chk\s*=\s*(\S+)\s*$", re.IGNORECASE | re.MULTILINE)
CHECKPOINT_HEAD = 256 * 1024  # bytes of a stored output read for its %chk line
PART_LIMIT = 100  # characters of a folder name made from a label
TREE_LIMIT = 5000  # files of one helper attempt folder
TREE_DEPTH = 6
REPORT_LIMIT = 50 * 1024**2  # bytes of a report read back
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_GLOB = re.compile(r"[][*?]")


class ArchiveError(RecordError):
    """Something the person or the agent asked cannot be done; the message says why."""


# ---------- the archive location (D315h) ----------


@dataclass(frozen=True)
class Location:
    text: str  # as given, cleaned
    path: str  # the folder, a full path on the cluster or on `host`
    host: str | None = None  # user@host or host, for an archive on another host

    @property
    def mounted(self) -> bool:
        return self.host is None


def parse_location(text: str) -> Location:
    text = (text or "").strip()
    if not text or _CONTROL.search(text):
        raise ArchiveError("Give the archive folder as a full path, or as host:/path.")
    host = None
    path = text
    if not text.startswith("/"):
        found = re.fullmatch(r"([^:/\s]+):(/.*)", text)
        if found is None or not archive_script.HOST.match(found[1]):
            raise ArchiveError(
                f"“{text}” is neither a full path on the cluster (/nird/datapeak/NS1234K) nor "
                "host:/path on another host."
            )
        host, path = found[1], found[2]
    if ".." in path.split("/"):
        raise ArchiveError("The archive folder may not hold '..'.")
    path = posixpath.normpath(path)
    if path == "/" or path.startswith("//"):
        raise ArchiveError("Give a folder below /, not / itself.")
    return Location(f"{host}:{path}" if host else path, path, host)


def remembered(session: Session) -> dict[str, str]:
    return {r.server_id: r.location for r in session.scalars(select(ArchiveLocation))}


def remember(session: Session, server_id: str, location: Location) -> None:
    found = session.get(ArchiveLocation, server_id)
    if found is None:
        session.add(ArchiveLocation(server_id=server_id, location=location.text))
    elif found.location != location.text:
        found.location = location.text


# ---------- names ----------


def part(text: str, default: str) -> str:
    """A folder name in the archive from a label: the download name rule (api/downloads.py), no
    glob characters, not hidden, not starting with '-', at most PART_LIMIT characters."""
    name = _GLOB.sub("_", file_name(text or "", default))
    if name[0] in ".-":
        name = "_" + name[1:]
    name = name[:PART_LIMIT].rstrip(". ") or default
    return name


def _destination_name(name: str, location: Location) -> str:
    """A file's name in its job folder: kept as it is, except that rsync to another host must
    not see glob characters."""
    return name if location.mounted else _GLOB.sub("_", name)


def stem(name: str) -> str:
    base, dot, _ = name.rpartition(".")
    return base if dot and base else name


def import_origin(session: Session, source: SourceFile) -> tuple[str, str]:
    """The device and path a file was imported from (D315c): its archive record's old ones
    when the archive took it, else its own."""
    record = session.scalars(
        select(ArchiveRecord)
        .where(ArchiveRecord.source_file_id == source.id)
        .order_by(ArchiveRecord.created_at)
    ).first()
    if record is not None:
        return record.old_device, record.old_path
    return source.origin_device, source.origin_path


def archived_from(session: Session, source: SourceFile) -> dict[str, Any] | None:
    """For the calculation list's "Was: ..." line (D315c)."""
    record = session.scalars(
        select(ArchiveRecord).where(ArchiveRecord.source_file_id == source.id)
    ).first()
    if record is None:
        return None
    return {
        "device": record.old_device,
        "path": record.old_path,
        "folder": record.job_folder,
        "run_id": record.run_id,
        "at": record.created_at.replace(tzinfo=UTC).isoformat(),
        "differs_from_import": record.differs_from_import,
    }


def _in_playground(session: Session) -> bool:
    info = session.get(InvestigationInfo, 1)
    return info is not None and info.playground_of is not None


def refuse_playground(session: Session) -> None:
    if _in_playground(session):
        raise ArchiveError(
            "Archive from the original investigation: a playground is a working copy, and its "
            "changes reach the original only when merged."
        )


def top_folder(session: Session, fallback: str) -> str:
    info = session.get(InvestigationInfo, 1)
    return part(info.name if info is not None else fallback, part(fallback, "investigation"))


# ---------- which outputs go ----------


@dataclass
class Output:
    id: str
    name: str  # the file's name where it is (the stored copy's original name for local files)
    device: str
    origin: str  # the origin path as stored
    checksum: str
    size: int
    stored: Path  # the stored copy
    remote: str | None = None  # full path on the chosen server
    node_id: str | None = None

    @property
    def folder(self) -> str:
        return posixpath.dirname(self.remote or "")

    @property
    def attempt(self) -> str | None:
        """The Saga helper attempt folder it is in (D315e), or None."""
        parts = (self.remote or "").split("/")
        for index in range(len(parts) - 2, 0, -1):
            if ATTEMPT_FOLDER.match(parts[index]):
                return "/".join(parts[: index + 1])
        return None


@dataclass
class Collected:
    server: Any  # remote.servers.Server
    location: Location
    top: str
    remote: list[Output] = field(default_factory=list)
    local: list[Output] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    # D316: the ticked levels as {key, label}, every level with its job count, the outputs left
    # out of the plan because no ticked level uses them, and notes for the plan's warnings.
    levels: list[dict[str, str]] = field(default_factory=list)
    level_options: list[dict[str, Any]] = field(default_factory=list)
    outside_levels: int = 0
    notes: list[str] = field(default_factory=list)

    def folders(self) -> tuple[set[str], set[str]]:
        """Folders to list (one level) and helper attempt folders to list whole."""
        flat, whole = set(), set()
        for output in self.remote:
            attempt = output.attempt
            if attempt is not None:
                whole.add(attempt)
            else:
                flat.add(output.folder)
        return flat, whole


def server_key(server: Any) -> str:
    """The prefix of a server's origin paths (`servers.origin_path`), without the colon."""
    return re.sub(r"\s+", "-", server.name.strip().lower())


def collect(
    session: Session, folder: Path, server: Any, saved: Iterable[Any], location: Location
) -> Collected:
    keys = {server_key(s): s for s in saved}
    found = Collected(server, location, top_folder(session, folder.name))
    archived = {
        r.source_file_id: r for r in session.scalars(select(ArchiveRecord))
    }  # one per file while it stands
    in_archive = {(r.new_device, r.new_path) for r in archived.values()}
    nodes = {}
    for source_id, node_id in session.execute(
        select(Calculation.source_file_id, Calculation.node_id)
        .where(Calculation.source_file_id.is_not(None))
        .order_by(Calculation.created_at, Calculation.id)
    ):
        nodes.setdefault(source_id, node_id)
    sources = session.scalars(select(SourceFile).order_by(SourceFile.imported_at, SourceFile.id))
    for source in sources:
        if source.id in archived:
            continue
        name = source.original_name or posixpath.basename(source.stored_path)
        output = Output(
            id=source.id,
            name=name,
            device=source.origin_device,
            origin=source.origin_path,
            checksum=source.checksum,
            size=source.size,
            stored=file_service.absolute_path(folder, source),
            node_id=nodes.get(source.id),
        )
        shown = source.origin_path or name

        def skip(reason: str, shown: str = shown, output: Output = output) -> None:
            found.skipped.append({"source_file_id": output.id, "origin": shown, "reason": reason})

        if (source.origin_device, source.origin_path) in in_archive:
            skip("already in the archive (the same file as an archived output)")
            continue
        match = SERVER_ORIGIN.match(source.origin_path or "")
        key = match[1] if match else None
        if key is not None and key in keys:
            if keys[key].id != server.id:
                skip(f"on {keys[key].name}: make a plan with that server")
                continue
            path = posixpath.normpath(match[2])
            if location.mounted and (
                path == location.path or path.startswith(location.path.rstrip("/") + "/")
            ):
                skip("already in the archive folder")
                continue
            if _CONTROL.search(path):
                skip("its name holds a tab, a new line or another control character")
                continue
            output.remote = path
            output.name = posixpath.basename(path)
            found.remote.append(output)
        elif key is not None and len(key) > 1:
            skip(f"on {key}, a server not in the app's list")
        elif not output.stored.is_file():
            skip("its stored copy is missing from the investigation folder")
        else:
            found.local.append(output)  # D315g: this computer or WSL
    return found


# ---------- the calculations behind levels of theory (D316) ----------


def _geometry_optimization(node: energies.NodeEnergies, key: energies.LevelKey):
    """The optimization the node's geometry at this level comes from (D316a): the one its
    geometry came from (`levels.node_geometry_optimization`, D100) when that is at the level's
    geometry half; otherwise the one the energies code gives the level (`optimization_at`: the
    latest free optimization there, the one the frequency job at that level sits on)."""
    found = levels.node_geometry_optimization(node.node, node._tolerance)
    if found is not None and found.level_id == key.geometry_level_id:
        return found
    return node.optimization_at(key)


def level_outputs(session: Session) -> tuple[dict[str, set[str]], dict[str, str]]:
    """D316: for each composite level key the energies show (`Energies.options`), the ids of
    the SourceFiles holding the calculations behind its energies, and its label. For every
    node and free species with an energy at the level (conformers and nodes on no profile
    too): the calculation giving E (`energy_calculation_id`; at a level without a single point
    the optimization itself), the frequency job giving the thermal correction
    (`thermo_calculation_id` of H, G and G_qh) and the optimization its geometry comes from.
    Nothing is re-derived: the values are the ones the energy view shows."""
    found = energies.Energies(session)
    taken: dict[str, set[str]] = {}
    labels: dict[str, str] = {}
    for option in found.options():
        labels[option["key"]] = option["label"]
        key = energies.LevelKey.decode(option["key"])
        ids: set[str] = set()
        for node in found.nodes.values():
            types = node.available().get(key)
            if not types:
                continue
            calculations = []
            for kind in energies.ENERGY_TYPES:
                if kind in types:
                    value = node.value(key, kind)
                    calculations += [value.energy_calculation_id, value.thermo_calculation_id]
            by_id = {c.id: c for c in node.node.calculations}
            chosen = [by_id.get(i) for i in calculations if i]
            chosen.append(_geometry_optimization(node, key))
            ids |= {c.source_file_id for c in chosen if c is not None and c.source_file_id}
        taken[option["key"]] = ids
    return taken, labels


def narrow(session: Session, collected: Collected, keys: Iterable[str]) -> None:
    """D316c, d: list every level with how many planned jobs it would keep; with ticked
    levels keep only the jobs holding at least one output behind them (a job goes whole, a
    Saga helper folder too), counting the outputs left out. Left-out outputs get no archive
    record, so a later run takes them."""
    keys = list(dict.fromkeys(keys))
    for key in keys:
        try:
            energies.LevelKey.decode(key)
        except RecordError as exc:
            raise ArchiveError(str(exc)) from exc
    taken, labels = level_outputs(session)
    jobs = _jobs(collected)
    collected.level_options = [
        {
            "key": key,
            "label": labels[key],
            "jobs": sum(1 for j in jobs if any(o.id in ids for o in j.outputs)),
        }
        for key, ids in taken.items()
    ]
    if not keys:
        return
    chosen: set[str] = set()
    for key in keys:
        if key not in taken:
            collected.notes.append(
                f"No node has an energy at the level {key}; nothing is taken for it."
            )
        chosen |= taken.get(key, set())
    kept = {o.id for j in jobs if any(o.id in chosen for o in j.outputs) for o in j.outputs}
    collected.outside_levels = sum(
        1 for o in [*collected.remote, *collected.local] if o.id not in kept
    )
    collected.remote = [o for o in collected.remote if o.id in kept]
    collected.local = [o for o in collected.local if o.id in kept]
    collected.levels = [{"key": k, "label": labels.get(k, k)} for k in keys]


# ---------- the plan ----------


@dataclass
class Listed:
    """One file the plan saw on the server: its full path, size and whether it is a link."""

    path: str
    size: int | None
    link: bool = False


@dataclass
class File:
    source: str  # full path on the server, or archive_script.PC
    name: str  # its path below the job folder
    size: int | None
    why: str  # output, sibling, checkpoint, attempt, ticked or this computer
    # The SourceFiles it is: one, or more when the same file was imported more than once (an
    # IRC end point imported again names the same origin); none for a sibling.
    outputs: list[str] = field(default_factory=list)
    expected: str = "-"


@dataclass
class Job:
    key: str  # the folder and stem, the attempt folder, or the local output's id
    outputs: list[Output]
    node_id: str | None
    kind: str  # server, helper or local
    folder: str = ""  # below the archive location
    files: list[File] = field(default_factory=list)
    choices: list[Listed] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    skipped: str | None = None  # why the job is not in the script

    @property
    def stem(self) -> str:
        if self.kind == "helper":
            return posixpath.basename(self.key)
        return stem(self.outputs[0].name)

    def skip(self, reason: str) -> None:
        """Leaves the job out of the script; the first reason given stays."""
        if self.skipped is None:
            self.skipped = reason


@dataclass
class Plan:
    server_id: str
    server_name: str
    location: Location
    top: str
    jobs: list[Job]
    skipped: list[dict[str, str]]
    warnings: list[str]
    levels: list[dict[str, str]] = field(default_factory=list)  # D316: the ticked levels
    level_options: list[dict[str, Any]] = field(default_factory=list)
    outside_levels: int = 0

    @property
    def planned(self) -> list[Job]:
        return [j for j in self.jobs if j.skipped is None]

    def as_dict(self) -> dict[str, Any]:
        planned = self.planned
        files = [f for j in planned for f in j.files]
        return {
            "server_id": self.server_id,
            "location": self.location.text,
            "mounted": self.location.mounted,
            "top": self.top,
            "counts": {
                "jobs": len(planned),
                "files": len(files),
                "bytes": sum(f.size or 0 for f in files),
                "from_this_computer": sum(1 for f in files if f.source == archive_script.PC),
                "jobs_skipped": len(self.jobs) - len(planned),
                "outputs_skipped": len(self.skipped),
                "outside_levels": self.outside_levels,
            },
            "levels": self.level_options,
            "chosen_levels": self.levels,
            "jobs": [
                {
                    "key": j.key,
                    "kind": j.kind,
                    "folder": j.folder,
                    "node_id": j.node_id,
                    "outputs": [
                        {"source_file_id": o.id, "name": o.name, "origin": o.origin, "size": o.size}
                        for o in j.outputs
                    ],
                    "files": [
                        {
                            "name": f.name,
                            "source": f.source,
                            "size": f.size,
                            "why": f.why,
                        }
                        for f in j.files
                    ],
                    "choices": [
                        {"source": c.path, "name": posixpath.basename(c.path), "size": c.size}
                        for c in j.choices
                    ],
                    "warnings": j.warnings,
                    "skipped": j.skipped,
                }
                for j in self.jobs
            ],
            "skipped": self.skipped,
            "warnings": self.warnings,
        }

    def stored(self) -> dict[str, Any]:
        """What the run keeps: everything the script copies and apply checks."""
        return {
            "version": 1,
            "server_id": self.server_id,
            "server_name": self.server_name,
            "location": self.location.text,
            "archive": self.location.path,
            "host": self.location.host,
            "top": self.top,
            "levels": self.levels,
            "jobs": [
                {
                    "folder": j.folder,
                    "node_id": j.node_id,
                    "outputs": [
                        {
                            "id": o.id,
                            "name": o.name,
                            "device": o.device,
                            "path": o.origin,
                            "checksum": o.checksum,
                        }
                        for o in j.outputs
                    ],
                    "files": [
                        {
                            "src": f.source,
                            "dst": f"{j.folder}/{f.name}",
                            "exp": f.expected,
                            "outputs": f.outputs,
                        }
                        for f in j.files
                    ],
                }
                for j in self.planned
            ],
        }


Listings = dict[str, list[Listed] | str]  # folder → its files, or why it could not be listed


def _checkpoint(output: Output) -> str | None:
    """The %chk file a Gaussian output names (D315e), read from the stored copy."""
    try:
        with output.stored.open("rb") as handle:
            head = handle.read(CHECKPOINT_HEAD).decode("utf-8", errors="replace")
    except OSError:
        return None
    found = CHECKPOINT.search(head)
    return found[1].strip("'\"") if found else None


def _jobs(collected: Collected) -> list[Job]:
    jobs: dict[str, Job] = {}
    for output in collected.remote:
        attempt = output.attempt
        if attempt is not None:
            key, kind = attempt, "helper"
        else:
            key, kind = f"{output.folder}/{stem(output.name)}", "server"
        job = jobs.get(key)
        if job is None:
            jobs[key] = Job(key, [output], output.node_id, kind)
        else:
            job.outputs.append(output)
    for output in collected.local:
        jobs[output.id] = Job(output.id, [output], output.node_id, "local")
    return list(jobs.values())


class _ServerFolder:
    """Shares out the listed files of one folder on the server among the jobs whose outputs
    are in it: first each job's outputs, then their siblings, then the checkpoints they name.

    A skipped job keeps its own outputs and siblings, which are left out with it, but it takes
    no checkpoint and never holds the folder's choices: a file ticked there would be lost."""

    def __init__(self, folder: str, listed: list[Listed], jobs: list[Job]):
        self.folder = folder  # its full path on the server
        self.jobs = jobs  # the jobs with outputs in this folder; never empty
        self.files = {posixpath.basename(f.path): f for f in listed}  # name → as listed
        # The names of every job's outputs: no job takes another's output as a sibling.
        self.outputs = {o.name for job in jobs for o in job.outputs}
        self.claimed: dict[str, Job] = {}  # name → the job that has taken it

    def fill(self) -> None:
        """Fills each job's files, or says why it is skipped; the first job not skipped also
        gets what is to be said about the folder, and the files no job took, as choices."""
        for job in self.jobs:
            self._take_outputs(job)
        self._take_siblings()
        planned = [job for job in self.jobs if job.skipped is None]
        for job in planned:
            self._take_checkpoint(job)
        if planned:
            self._report_rest(planned[0])

    def _take(self, job: Job, name: str, why: str) -> File:
        seen = self.files[name]
        file = File(seen.path, name, seen.size, why)
        job.files.append(file)
        self.claimed[name] = job
        return file

    def _take_outputs(self, job: Job) -> None:
        taken: dict[str, File] = {}
        for output in job.outputs:
            seen = self.files.get(output.name)
            if seen is None:
                job.skip(f"{output.remote} is not on the server any more")
            elif seen.link:
                job.skip(f"{output.remote} is a link; the archive takes no links")
            else:
                if seen.size is not None and seen.size != output.size:
                    job.warnings.append(
                        f"{output.name} is {seen.size:,} bytes on the server and was "
                        f"{output.size:,} at import; it is archived, and flagged if it differs "
                        "(A229-4)."
                    )
                if output.name not in taken:  # else: the same file imported again
                    taken[output.name] = self._take(job, output.name, "output")
                taken[output.name].outputs.append(output.id)

    def _take_siblings(self) -> None:
        """Siblings: name.* and name_*, to the job with the longest matching stem."""
        longest_stem_first = sorted(self.jobs, key=lambda j: -len(j.stem))
        for name, seen in sorted(self.files.items()):
            if name in self.outputs or seen.link or _CONTROL.search(name):
                continue
            for job in longest_stem_first:
                if name.startswith(job.stem + ".") or name.startswith(job.stem + "_"):
                    self._take(job, name, "sibling")
                    break

    def _take_checkpoint(self, job: Job) -> None:
        """The %chk file the job's first output names, if it is in this folder and free: no
        output, and taken by no job but a skipped one."""
        wanted = _checkpoint(job.outputs[0])
        if not wanted:
            return
        target = posixpath.normpath(posixpath.join(self.folder, wanted))
        if posixpath.dirname(target) != self.folder:
            job.warnings.append(f"Its checkpoint {wanted} is in another folder; not taken.")
            return
        names = [posixpath.basename(target)]
        if "." not in names[0]:
            names.append(names[0] + ".chk")  # Gaussian adds .chk to a bare name
        for name in names:
            seen = self.files.get(name)
            if seen is None or seen.link or name in self.outputs:
                continue
            holder = self.claimed.get(name)
            if holder is None or holder.skipped is not None:
                self._take(job, name, "checkpoint")
                break

    def _report_rest(self, job: Job) -> None:
        """Warns of the links and unusable names in the folder, and offers the files no job
        took as choices; all on one job, so that each is said once."""
        links = sorted(n for n, f in self.files.items() if f.link and n not in self.outputs)
        odd = sorted(n for n in self.files if _CONTROL.search(n))
        for name in links:
            job.warnings.append(f"{name} in {self.folder} is a link and is never taken.")
        if odd:
            job.warnings.append(
                f"{len(odd)} file(s) in {self.folder} have a tab or new line in the name; skipped."
            )
        job.choices = [
            f
            for n, f in sorted(self.files.items())
            if n not in self.claimed and not f.link and not _CONTROL.search(n)
        ]


def _fill_server_jobs(jobs: list[Job], listings: Listings, location: Location) -> None:
    """Gives each job of outputs on the server its files from the folder listings, under
    the names they get in the archive."""
    by_folder: dict[str, list[Job]] = {}
    for job in jobs:
        if job.kind == "server":
            by_folder.setdefault(job.outputs[0].folder, []).append(job)
    for folder, here in by_folder.items():
        listed = listings.get(folder)
        if isinstance(listed, list):
            _ServerFolder(folder, listed, here).fill()
        else:
            for job in here:
                job.skip(f"{folder} could not be listed: {listed or 'not listed'}")
    for job in jobs:
        for f in job.files:
            f.name = _destination_name(f.name, location)


def _fill_helper_jobs(jobs: list[Job], listings: Listings, location: Location) -> None:
    for job in jobs:
        if job.kind != "helper":
            continue
        listed = listings.get(job.key)
        if not isinstance(listed, list):
            job.skip(f"{job.key} could not be listed: {listed or 'not listed'}")
            continue
        paths = {f.path: f for f in listed}
        for output in job.outputs:
            seen = paths.get(output.remote or "")
            if seen is None:
                job.skip(f"{output.remote} is not on the server any more")
            elif seen.link:
                job.skip(f"{output.remote} is a link; the archive takes no links")
            elif seen.size is not None and seen.size != output.size:
                job.warnings.append(
                    f"{output.name} is {seen.size:,} bytes on the server and was {output.size:,} "
                    "at import; it is archived, and flagged if it differs (A229-4)."
                )
        ids: dict[str, list[str]] = {}
        for output in job.outputs:
            ids.setdefault(output.remote or "", []).append(output.id)
        for path, seen in sorted(paths.items()):
            relative = path[len(job.key) + 1 :]
            if seen.link:
                job.warnings.append(f"{relative} is a link and is never taken.")
            elif _CONTROL.search(relative):
                job.warnings.append("A file has a tab or new line in its name; skipped.")
            else:
                why = "output" if path in ids else "attempt"
                name = _destination_name(relative, location)
                job.files.append(File(path, name, seen.size, why, ids.get(path, [])))


def _fill_local_jobs(jobs: list[Job]) -> None:
    for job in jobs:
        if job.kind != "local":
            continue
        output = job.outputs[0]
        name = part(output.name, "output")
        job.files.append(
            File(
                archive_script.PC, name, output.size, "this computer", [output.id], output.checksum
            )
        )


def _untick_outputs(jobs: list[Job], exclude: Iterable[str]) -> list[str]:
    """Skips the whole job of each output unticked, before any job takes files. Returns the
    other unticked paths, which are files of a job."""
    outputs = {o.remote: j for j in jobs for o in j.outputs if o.remote}
    others = []
    for path in exclude:
        if path in outputs:
            outputs[path].skip("unticked")
        else:
            others.append(path)
    return others


def _untick_file(jobs: list[Job], path: str) -> bool:
    """Takes a file that is no output out of its job, back to the job's choices; False when no
    job has it."""
    for job in jobs:
        kept = [f for f in job.files if not (f.source == path and not f.outputs)]
        if len(kept) != len(job.files):
            job.files = kept
            job.choices.append(Listed(path, None))
            return True
    return False


def _tick_choice(jobs: list[Job], path: str, location: Location) -> bool:
    """Adds a choice to the job it was listed on; False when no job has it."""
    for job in jobs:
        choice = next((c for c in job.choices if c.path == path), None)
        if choice is not None and choice.size is not None:
            job.choices.remove(choice)
            name = _destination_name(posixpath.basename(path), location)
            job.files.append(File(path, name, choice.size, "ticked"))
            return True
    return False


def _apply_ticks(
    jobs: list[Job], include: Iterable[str], exclude: Iterable[str], location: Location
) -> list[str]:
    """Ticks name files by their full path on the server, as the plan listed them; any other
    path is refused (the caller cannot add a path the plan did not list)."""
    planned = [job for job in jobs if job.skipped is None]
    problems = [
        f"{path} is not a file of this plan; nothing unticked."
        for path in exclude
        if not _untick_file(jobs, path)
    ]
    problems += [
        f"{path} is not one of the plan's choices; not added."
        for path in include
        if not _tick_choice(planned, path, location)
    ]
    return problems


def _skip_unusable(jobs: list[Job]) -> list[str]:
    """Skips the jobs whose files cannot go in one folder, or that have no output left. Returns
    a warning for each file ticked by hand that is left out with its job."""
    lost = []
    for job in jobs:
        if job.skipped is not None:
            continue
        names = [f.name for f in job.files]
        if len(set(names)) != len(names):
            job.skip("two of its files would get the same name")
        elif not any(f.outputs for f in job.files):
            job.skip("none of its outputs is left in it")
        if job.skipped is not None:
            lost += [
                f"{f.source} was ticked but is not archived: its job is left out ({job.skipped})."
                for f in job.files
                if f.why == "ticked"
            ]
    return lost


def _node_folders(session: Session, top: str) -> tuple[dict[str, str], dict[str, str], set[str]]:
    """The folder of each node archived before (D315f: never re-sorted), which node each
    folder belongs to, and every job folder taken, in lower case."""
    kept: dict[str, str] = {}
    owners: dict[str, str] = {}
    taken: set[str] = set()
    for record in session.scalars(select(ArchiveRecord).order_by(ArchiveRecord.created_at)):
        node_folder = posixpath.dirname(record.job_folder)
        taken.add(record.job_folder.lower())
        if record.node_id:
            kept.setdefault(record.node_id, node_folder)
            owners.setdefault(node_folder.lower(), record.node_id)
    return kept, owners, taken


def _layout(session: Session, jobs: list[Job], top: str) -> None:
    nodes = {n.id: n for n in session.scalars(select(Node))}
    groups = {g.id: g for g in session.scalars(select(GroupNode))}
    subs = {s.id: s for s in session.scalars(select(SubInvestigation))}
    kept, owners, taken = _node_folders(session, top)

    def computed(node: Node) -> str:
        label = part(node.label, f"node-{node.seq}")
        if node.kind == NodeKind.SPECIES:
            return "/".join([top, FREE_SPECIES, label])
        chain: list[str] = []
        canvas, seen = node.canvas_id, set()
        while canvas and canvas in subs and canvas not in seen:
            seen.add(canvas)
            sub = subs[canvas]
            chain.insert(0, part(sub.label, f"sub-investigation-{sub.seq}"))
            canvas = sub.parent_id
        group = groups.get(node.group_id or "")
        if group is not None:
            chain.append(part(group.label, f"group-{group.seq}"))
        return "/".join([top, *chain, label])

    folders: dict[str | None, str] = {None: f"{top}/{UNASSIGNED}"}
    for job in jobs:
        if job.skipped is not None:
            continue
        node = nodes.get(job.node_id or "")
        key = node.id if node is not None else None
        if key not in folders:
            if key in kept:
                folders[key] = kept[key]
            else:
                wanted = base = computed(node)
                number = 1
                while owners.get(wanted.lower(), key) != key:
                    number += 1
                    wanted = f"{base}-{number}"
                folders[key] = wanted
                owners[wanted.lower()] = key
        name = part(job.stem, "job")
        wanted, number = f"{folders[key]}/{name}", 1
        while wanted.lower() in taken:
            number += 1
            wanted = f"{folders[key]}/{name}-{number}"
        taken.add(wanted.lower())
        job.folder = wanted


def plan(
    session: Session,
    collected: Collected,
    listings: Listings,
    include: Iterable[str] = (),
    exclude: Iterable[str] = (),
) -> Plan:
    jobs = _jobs(collected)
    unticked_files = _untick_outputs(jobs, exclude)
    _fill_server_jobs(jobs, listings, collected.location)
    _fill_helper_jobs(jobs, listings, collected.location)
    _fill_local_jobs(jobs)
    warnings = _apply_ticks(jobs, include, unticked_files, collected.location)
    warnings += _skip_unusable(jobs)
    _layout(session, jobs, collected.top)
    return Plan(
        collected.server.id,
        collected.server.name,
        collected.location,
        collected.top,
        jobs,
        collected.skipped,
        [*collected.notes, *warnings],
        collected.levels,
        collected.level_options,
        collected.outside_levels,
    )


def index_rows(session: Session, stored: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    """D315f: the run's index: each calculation, its node, its job folder and where it was."""
    rows = []
    for job in stored["jobs"]:
        for output in job["outputs"]:
            calculations = session.scalars(
                select(Calculation)
                .where(Calculation.source_file_id == output["id"])
                .order_by(Calculation.step_index, Calculation.created_at)
            ).all()
            if not calculations:
                rows.append(("", "", job["folder"], output["path"] or output["name"]))
            for calculation in calculations:
                step = f" step {calculation.step_index}" if calculation.step_index else ""
                rows.append(
                    (
                        calculation.node.label if calculation.node else "",
                        f"{calculation.type}{step} {calculation.id}",
                        job["folder"],
                        output["path"] or output["name"],
                    )
                )
    return rows


def script_name(top: str, run_id: int, when: datetime) -> str:
    """`archive-<investigation>-<date>-<run>.sh`, only letters, digits, `.`, `_` and `-`, so
    the command to run it is easy to type and needs no quoting."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", top)[:60].strip("-.") or "investigation"
    return f"archive-{name}-{when:%Y%m%d}-{run_id}.sh"


def spec(session: Session, run: ArchiveRun, investigation: str) -> archive_script.Spec:
    stored = run.plan
    entries = [
        archive_script.Entry(job["folder"], f["src"], f["dst"], f["exp"])
        for job in stored["jobs"]
        for f in job["files"]
    ]
    return archive_script.Spec(
        token=run.token,
        run=run.id,
        investigation=investigation,
        archive=stored["archive"],
        top=stored["top"],
        date=f"{run.created_at:%Y%m%d}",
        entries=entries,
        index=index_rows(session, stored),
        host=stored["host"],
    )


# ---------- the report (D315b, c) ----------


def report_number(stem_: str, name: str) -> int | None:
    """Which execution of the script wrote report `name`: 1 for <stem>.report.tsv, n for
    <stem>.report-n.tsv; None for another file."""
    if name == f"{stem_}.report.tsv":
        return 1
    found = re.fullmatch(re.escape(stem_) + r"\.report-(\d+)\.tsv", name)
    return int(found[1]) if found else None


@dataclass
class Line:
    job: str
    status: str
    source: str
    destination: str
    source_sum: str
    copy_sum: str
    size: str


def parse_report(text: str, run: ArchiveRun) -> list[Line]:
    lines = text.splitlines()
    if not lines or not lines[0].startswith(archive_script.REPORT_HEADER + " "):
        raise ArchiveError("This is not a Chembook3D archive report.")
    fields = dict(
        item.partition("=")[::2]
        for item in lines[0][len(archive_script.REPORT_HEADER) + 1 :].split()
    )
    if fields.get("token") != run.token or fields.get("run") != str(run.id):
        raise ArchiveError(f"This report is not the one of archive run {run.id}.")
    found = []
    for line in lines[1:]:
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != len(archive_script.COLUMNS):
            raise ArchiveError("A line of the report is cut or changed.")
        found.append(Line(*parts))
    return found


@dataclass
class Checked:
    folder: str
    state: str  # ready, skipped or applied
    why: str = ""
    flagged: list[str] = field(default_factory=list)  # outputs that differ from the import
    sums: dict[str, str] = field(default_factory=dict)  # output id → the copy's SHA-256
    destinations: dict[str, str] = field(default_factory=dict)  # output id → path in archive
    # D315d: every file of the job that checked equal, its path in the archive → its SHA-256
    files: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "folder": self.folder,
            "state": self.state,
            "why": self.why,
            "flagged": self.flagged,
        }


def check(session: Session, run: ArchiveRun, lines: list[Line]) -> list[Checked]:
    """D315c: which jobs of the run the report lets apply: every file copied, present or ok with
    equal SHA-256 sums (a file sent from this computer equal to its stored copy's), each output
    still there, not archived meanwhile and with the origin it had when planned."""
    by_destination = {line.destination: line for line in lines}
    archived = {r.source_file_id: r for r in session.scalars(select(ArchiveRecord))}
    out = []
    for job in run.plan["jobs"]:
        checked = Checked(job["folder"], "ready")
        out.append(checked)
        if all(o["id"] in archived and archived[o["id"]].run_id == run.id for o in job["outputs"]):
            checked.state = "applied"
            continue
        problems = []
        for f in job["files"]:
            line = by_destination.get(f["dst"])
            if line is None:
                problems.append(f"{f['dst']} is not in the report")
                continue
            if line.source != f["src"] or line.job != job["folder"]:
                problems.append(f"{f['dst']}: the report names another source")
                continue
            if line.status not in archive_script.GOOD:
                problems.append(f"{f['dst']}: {line.status}")
                continue
            sums = {line.source_sum, line.copy_sum}
            if f["exp"] != "-":
                sums.add(f["exp"])
            if len(sums) != 1 or not archive_script.SHA256.match(line.copy_sum):
                problems.append(f"{f['dst']}: the SHA-256 sums differ")
                continue
            checked.files[f["dst"]] = line.copy_sum
            for output_id in f["outputs"]:
                checked.sums[output_id] = line.copy_sum
                checked.destinations[output_id] = f["dst"]
        for output in job["outputs"]:
            source = session.get(SourceFile, output["id"])
            if source is None:
                problems.append(f"{output['name']} was taken out of the investigation")
            elif output["id"] in archived:
                other = archived[output["id"]].run_id
                problems.append(f"{output['name']} was archived by run {other}")
            elif (source.origin_device, source.origin_path) != (output["device"], output["path"]):
                problems.append(f"{output['name']}'s origin changed since the plan")
            elif output["id"] not in checked.sums:
                problems.append(f"{output['name']} has no checked copy")
            elif checked.sums[output["id"]] != source.checksum:
                checked.flagged.append(output["name"])
        if problems:
            checked.state = "skipped"
            checked.why = "; ".join(problems)
    return out


def new_origin(run: ArchiveRun, server: Any, destination: str) -> tuple[str, str]:
    """Where an archived output now is, as an import records an origin (D122e)."""
    stored = run.plan
    path = posixpath.join(stored["archive"], destination)
    if stored["host"] is None:
        return server.name, f"{server_key(server)}:{path}"
    host = stored["host"].rpartition("@")[2]
    return host, f"{host}:{path}"


def apply(
    session: Session, run: ArchiveRun, server: Any, checked: list[Checked]
) -> HistoryEntry | None:
    """The ready jobs' outputs take the archive as origin, each with a record of the old one;
    one history entry for all (None when no job was ready)."""
    ready = [c for c in checked if c.state == "ready"]
    if not ready:
        return None
    jobs = {j["folder"]: j for j in run.plan["jobs"]}
    before, after, records = [], [], []
    for item in ready:
        job = jobs[item.folder]
        for output in job["outputs"]:
            source = session.get(SourceFile, output["id"])
            device, path = new_origin(run, server, item.destinations[output["id"]])
            before.append(
                {"id": source.id, "device": source.origin_device, "path": source.origin_path}
            )
            differs = item.sums[output["id"]] != source.checksum
            after.append(
                {
                    "id": source.id,
                    "device": device,
                    "path": path,
                    "folder": item.folder,
                    "differs_from_import": differs,
                }
            )
            records.append(
                ArchiveRecord(
                    source_file_id=source.id,
                    run_id=run.id,
                    node_id=job["node_id"],
                    old_device=source.origin_device,
                    old_path=source.origin_path,
                    new_device=device,
                    new_path=path,
                    job_folder=item.folder,
                    sha256=item.sums[output["id"]],
                    differs_from_import=differs,
                )
            )
            source.origin_device, source.origin_path = device, path
    entry = history.record(
        session,
        "archive",
        str(run.id),
        ACTION,
        old={"files": before},
        new={"run": run.id, "jobs": [c.folder for c in ready], "files": after},
    )
    session.flush()
    for record in records:
        record.entry_id = entry.id
        session.add(record)
    # D315d, A231: the sum of every file of the jobs taken, for the delete script.
    for item in ready:
        for f in jobs[item.folder]["files"]:
            session.add(
                ArchiveFile(
                    entry_id=entry.id,
                    run_id=run.id,
                    job_folder=item.folder,
                    source=f["src"],
                    destination=f["dst"],
                    sha256=item.files[f["dst"]],
                )
            )
    run.state = "applied"
    session.flush()
    return entry


# ---------- discarding a run (D317) ----------


def refuse_discarded(run: ArchiveRun) -> None:
    if run.state == "discarded":
        raise ArchiveError(f"Run {run.id} was discarded.")


def discard(session: Session, run: ArchiveRun) -> None:
    """D317a: the run's report can no longer be checked or applied, so a new plan takes its
    outputs again. Only while no archive record of the run stands (never applied, or every apply
    undone: `run.state` stays "applied" after an undo, so the records decide). Nothing on a
    server is touched."""
    refuse_discarded(run)
    standing = session.scalar(
        select(func.count()).select_from(ArchiveRecord).where(ArchiveRecord.run_id == run.id)
    )
    if standing:
        raise ArchiveError(
            f"Run {run.id} was applied and {standing} output(s) still have its archive record. "
            "Undo the apply in the history first."
        )
    run.state = "discarded"
    session.flush()


# ---------- undo (one apply, from its history entry) ----------


def _is_apply(entry: HistoryEntry) -> bool:
    return (
        entry.record_type == "archive"
        and entry.action == ACTION
        and isinstance(entry.new_value, dict)
        and isinstance(entry.old_value, dict)
    )


def undone(session: Session) -> set[int]:
    values = session.scalars(
        select(HistoryEntry.new_value).where(
            HistoryEntry.record_type == "archive", HistoryEntry.action == UNDO_ACTION
        )
    )
    return {v.get("entry_id") for v in values if isinstance(v, dict)}


def undo_kinds(session: Session, entries: list[HistoryEntry]) -> dict[int, str]:
    applies = [e.id for e in entries if _is_apply(e)]
    if not applies:
        return {}
    done = undone(session)
    return {i: UNDO_KIND for i in applies if i not in done}


@dataclass
class UndoPlan:
    entry_id: int
    files: list[dict[str, str]]  # each output: id, name, now and back to
    blockers: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {"entry_id": self.entry_id, "files": self.files, "blockers": self.blockers}


def undo_plan(session: Session, entry_id: int) -> UndoPlan:
    entry = session.get(HistoryEntry, entry_id)
    if entry is None or not _is_apply(entry):
        raise ArchiveError("This history entry is not an archive apply.")
    if entry_id in undone(session):
        raise ArchiveError("This archive apply was undone already.")
    old = {f["id"]: f for f in entry.old_value.get("files", [])}
    files, blockers = [], []
    for record in session.scalars(select(ArchiveRecord).where(ArchiveRecord.entry_id == entry_id)):
        source = session.get(SourceFile, record.source_file_id)
        back = old.get(
            record.source_file_id, {"device": record.old_device, "path": record.old_path}
        )
        files.append(
            {
                "id": record.source_file_id,
                "name": source.original_name if source else "",
                "now": record.new_path,
                "back_to": back["path"],
            }
        )
        if source is not None and (source.origin_device, source.origin_path) != (
            record.new_device,
            record.new_path,
        ):
            blockers.append(f"{source.original_name}'s origin was changed after the archive.")
    return UndoPlan(entry_id, files, blockers)


def undo(session: Session, entry_id: int) -> HistoryEntry:
    found = undo_plan(session, entry_id)
    if found.blockers:
        raise ArchiveError(" ".join(found.blockers))
    entry = session.get(HistoryEntry, entry_id)
    old = {f["id"]: f for f in entry.old_value.get("files", [])}
    for record in session.scalars(select(ArchiveRecord).where(ArchiveRecord.entry_id == entry_id)):
        source = session.get(SourceFile, record.source_file_id)
        if source is not None:
            back = old.get(source.id, {"device": record.old_device, "path": record.old_path})
            source.origin_device, source.origin_path = back["device"], back["path"]
        session.delete(record)
    for kept in session.scalars(select(ArchiveFile).where(ArchiveFile.entry_id == entry_id)):
        session.delete(kept)
    return history.record(
        session,
        "archive",
        entry.record_id,
        UNDO_ACTION,
        old={"files": entry.new_value.get("files", [])},
        new={"entry_id": entry_id, "files": entry.old_value.get("files", [])},
    )
