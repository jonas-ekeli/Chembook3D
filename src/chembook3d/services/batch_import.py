"""Batch import of a results folder (D97, A44, FR-IMP-14).

`scan` reads a folder (and its subfolders) and stages every output file as a single import
does (`imports.Staging`). `run` then proposes a target for each file and imports them in the
caller's transaction, one after another, through `imports.plan` and `imports.commit`. The
preview is the same run as a dry run in a transaction the caller rolls back, so what it shows
is what Import writes: a file is matched against the investigation as it will be after the
files before it, including the nodes they create or finish.

Which node a file goes to, by the first rule that applies (D97):
1. its final geometry matches a node within the attach tolerance (D62), same charge and
   multiplicity;
2. the first geometry in the file matches the guess of a node with no calculations (ID-6);
3. its name matches a node label: exactly (case ignored) first, then one-for-one with `_`
   standing for a character a file name may have lost;
4. otherwise a new node, in a grid to the right of the canvas.
"""

import re
import shutil
import unicodedata
from collections import deque
from collections.abc import Callable, Collection
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePath
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from chembook3d import settings as app_settings
from chembook3d.api.downloads import file_name
from chembook3d.investigation import FILES_DIR
from chembook3d.models import (
    Calculation,
    GroupNode,
    Node,
    Role,
    SourceFile,
    new_id,
)
from chembook3d.parsers import cml, crest, gaussian, orca, xtb
from chembook3d.parsers.common import ParsedStep
from chembook3d.services import geometry, history, imports, irc_ends, thermo_settings
from chembook3d.services import nodes as node_service
from chembook3d.services.layout import COLUMN_WIDTH, ROW_HEIGHT
from chembook3d.services.records import RecordError

HEAD = 65536  # bytes read to tell an output from anything else
MAX_FILES = 5000  # files looked at in one scan
GRID_COLUMNS = 4  # new nodes are placed four to a row (A44)


class BatchNotFound(LookupError):
    pass


class BatchFailed(RecordError):
    pass


# ---------- scan ----------


@dataclass
class BatchFile:
    id: str
    relative: str  # path inside the scanned folder, with "/"
    staged: imports.StagedFile


@dataclass
class Batch:
    token: str
    folder: Path
    recursive: bool
    files: list[BatchFile]
    other_count: int  # files that are no output (inputs, .chk, logs, side files)
    unreadable: list[dict[str, str]]  # outputs that could not be read, with the reason
    shown: str | None = None  # where the files came from, when not `folder` (D122: saga:/…)
    device: str | None = None  # their origin device unless chosen (D122: the server's name)

    @property
    def place(self) -> str:
        return self.shown or str(self.folder)


def _looks_like_output(head: str) -> bool:
    return (
        gaussian.looks_like_gaussian(head)
        or cml.looks_like_cml(head)
        or orca.looks_like_orca(head)
        or xtb.looks_like_xtb(head)
        or crest.looks_like_ensemble(head)
    )


def _candidates(folder: Path, recursive: bool, skip: Path | None) -> list[Path]:
    found: list[Path] = []
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            children = sorted(current.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for child in children:
            if child.name.startswith("."):
                continue
            try:
                if child.is_dir():
                    if (
                        recursive
                        and not child.is_symlink()
                        and child != skip
                        and not app_settings.inside_config(child)  # D312b
                    ):
                        pending.append(child)
                elif child.is_file():
                    found.append(child)
            except OSError:
                continue
            if len(found) > MAX_FILES:
                raise BatchFailed(
                    f"{folder} holds more than {MAX_FILES} files; choose a smaller folder"
                )
    return found


def scan(
    staging: imports.Staging,
    folder: Path,
    recursive: bool,
    investigation: Path | None = None,
    origin: Callable[[str], str] | None = None,
    shown: str | None = None,
    device: str | None = None,
) -> Batch:
    """Stage every output in `folder`. Nothing is written to the investigation; the open
    investigation's own folder is never scanned (its copies would all be "imported before").
    Files copied from elsewhere (D122) give `origin`, their origin path from their path in the
    folder, and `shown`, where they came from."""
    try:
        folder = folder.expanduser().resolve()
    except OSError as exc:
        raise BatchFailed(f"Cannot read {folder}") from exc
    if app_settings.inside_config(folder):  # D312b: import_folder and survey_folder
        raise BatchFailed(app_settings.CONFIG_REFUSED)
    if not folder.is_dir():
        raise BatchFailed(f"{folder} is not a folder")
    skip = investigation.resolve() if investigation else None
    batch = Batch(
        token=new_id(),
        folder=folder,
        recursive=recursive,
        files=[],
        other_count=0,
        unreadable=[],
        shown=shown,
        device=device,
    )
    try:
        for path in _candidates(folder, recursive, skip):
            relative = path.relative_to(folder).as_posix()
            try:
                with open(path, "rb") as handle:
                    head = handle.read(HEAD)
                if b"\x00" in head or not _looks_like_output(head.decode("utf-8", "replace")):
                    batch.other_count += 1
                    continue
                data = path.read_bytes()
            except OSError:
                batch.unreadable.append({"path": relative, "reason": "cannot be read"})
                continue
            try:
                where = origin(relative) if origin else str(path)
                staged = staging.add(data, path.name, where, beside=path.parent, device=device)
            except imports.ImportFailed as exc:
                batch.unreadable.append({"path": relative, "reason": str(exc)})
                continue
            batch.files.append(BatchFile(id=staged.token, relative=relative, staged=staged))
    except BaseException:
        for item in batch.files:
            staging.discard(item.staged.token)
        raise
    staging.batches[batch.token] = batch
    return batch


def discard(staging: imports.Staging, token: str) -> None:
    batch = staging.batches.pop(token, None)
    if batch is not None:
        for item in batch.files:
            staging.discard(item.staged.token)


def get(staging: imports.Staging, token: str) -> Batch:
    try:
        return staging.batches[token]
    except KeyError as exc:
        raise BatchNotFound(token) from exc


# ---------- name matching (D97 rule 3) ----------

# Characters every file name the app ever wrote kept; any other one may have become "_".
_KEPT = re.compile(r"[A-Za-z0-9.\-]")


def saved_name(label: str) -> str:
    """A label as the app writes it into a file name (the download rule)."""
    return file_name(label, "")


def _key(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _suffix_pattern(suffix: str) -> re.Pattern[str]:
    pattern = "".join(
        ".*" if c == "*" else "." if c == "?" else re.escape(c) for c in suffix.strip()
    )
    return re.compile(pattern, re.IGNORECASE | re.DOTALL)


def name_bases(stem: str, suffixes: list[str]) -> list[str]:
    """The file name without its extension, then without each suffix it ends in (longest base
    first)."""
    bases = [stem]
    patterns = [_suffix_pattern(s) for s in suffixes if s.strip()]
    for i in range(len(stem) - 1, 0, -1):
        if any(p.fullmatch(stem[i:]) for p in patterns) and stem[:i] not in bases:
            bases.append(stem[:i])
    return bases


def close_match(name: str, label: str) -> bool:
    """One for one: each `_` in the name may stand for one character of the label that is no
    letter, digit, "-" or "." (a prime, a space, a Greek letter); everything else must agree,
    case ignored. So "TS1-2__" fits TS1-2'' and never TS1-2'."""
    name = unicodedata.normalize("NFC", name)
    label = unicodedata.normalize("NFC", label)
    if len(name) != len(label):
        return False
    return all(
        a.casefold() == b.casefold() or (a == "_" and not _KEPT.fullmatch(b))
        for a, b in zip(name, label, strict=True)
    )


def match_name(stem: str, suffixes: list[str], nodes: list[Node]) -> tuple[str | None, list[Node]]:
    """("exact" | "close" | None, the nodes the name fits). Exact matches win over close ones
    for every base; among exact ones a match with the same case wins."""
    labelled = [n for n in nodes if n.label.strip()]
    bases = name_bases(stem, suffixes)
    for base in bases:
        found = [n for n in labelled if _key(saved_name(n.label)) == _key(base)]
        if len(found) > 1:
            same_case = [n for n in found if saved_name(n.label) == base]
            found = same_case if len(same_case) == 1 else found
        if found:
            return "exact", found
    for base in bases:
        found = [n for n in labelled if close_match(base, n.label)]
        if found:
            return "close", found
    return None, []


# ---------- options and plan ----------

DEFAULT_SUFFIXES = app_settings.BATCH_SUFFIXES


@dataclass
class RowChoice:
    included: bool | None = None
    # "auto", "new", "node:<node id>" or "file:<file id>" (the node another file creates)
    target: str | None = None
    duplicate_action: str | None = None  # "attach" or "new" for a possible duplicate
    label: str | None = None  # a new node's label
    basis: str | None = None  # D104: this file's basis set, if it names none; overrides the batch's


@dataclass
class BatchOptions:
    rows: dict[str, RowChoice] = field(default_factory=dict)
    basis_names: dict[str, str] = field(default_factory=dict)
    dispersion_names: dict[str, str] = field(default_factory=dict)
    # D104: the basis set for every file that names none (ChkBasis from another job)
    missing_basis: str | None = None
    origin_device: str | None = None
    suffixes: list[str] | None = None
    canvas_id: str | None = None  # D193: the canvas new nodes go on, the one open in the app


@dataclass
class RowPlan:
    id: str
    path: str
    name: str
    program: str
    version: str | None
    size: int
    kind: str  # steps | ensemble | irc (D134)
    included: bool
    skipped: str | None  # imported_before | same_file
    skipped_detail: str | None
    order: int | None  # position in the import order
    # geometry | first_geometry | name | name_close | new | chosen | none | irc (D134: the TS
    # an IRC starts from)
    match: str
    target: dict[str, Any] | None  # {kind: node | file | new | group, node_id, file_id, label}
    mode: str | None  # new | planned | onto (imports.Plan.mode)
    derived: bool
    candidates: list[dict[str, Any]]  # nodes a name fits equally
    duplicates: list[dict[str, Any]]
    duplicate_action: str | None
    label: str | None  # a new node's label
    jobs: str  # e.g. "Optimization + Frequency"
    level_label: str | None
    termination: str  # normal | abnormal
    atom_count: int
    steps: list[dict[str, Any]]
    warnings: list[dict[str, Any]]
    blockers: list[str]
    basis_missing: bool = False  # D104: a step's method needs a basis set the file never names
    basis_given: str | None = None  # the basis set it gets at import instead


@dataclass
class BatchPlan:
    token: str
    folder: str
    recursive: bool
    suffixes: list[str]
    origin_device: str
    rows: list[RowPlan]
    other_count: int
    unreadable: list[dict[str, str]]
    names: list[dict[str, Any]]
    blockers: list[str]
    counts: dict[str, int]
    missing_basis: str = ""  # D104

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BatchResult:
    imported: int
    files: list[dict[str, Any]]
    history_id: str


def _jobs(staged: imports.StagedFile) -> str:
    if isinstance(staged.parsed, crest.Ensemble):
        return f"{len(staged.parsed.conformers)} conformers"
    return " + ".join(s.job_type.replace("_", " ").capitalize() for s in staged.parsed.steps)


def _termination(staged: imports.StagedFile) -> str:
    if isinstance(staged.parsed, crest.Ensemble):
        return "normal"
    normal = all(s.termination == "normal" for s in staged.parsed.steps)
    return "normal" if normal else "abnormal"


def _atom_count(staged: imports.StagedFile) -> int:
    if isinstance(staged.parsed, crest.Ensemble):
        return staged.parsed.atom_count
    final = _final(staged)
    return len(final.final_geometry) if final else 0


def _first_geometry(staged: imports.StagedFile) -> list[list[Any]] | None:
    for step in staged.parsed.steps:
        if step.geometries:
            return imports._rows(step.geometries[0])
    return None


def _final(staged: imports.StagedFile):
    with_geometry = [s for s in staged.parsed.steps if s.final_geometry]
    return with_geometry[-1] if with_geometry else None


def _basis_missing(staged: imports.StagedFile) -> bool:
    """D104: the file names no basis set for a step whose method needs one."""
    if isinstance(staged.parsed, crest.Ensemble):
        return False
    return any(imports.basis_not_named(staged.parsed.program, s) for s in staged.parsed.steps)


def _has_optimization(staged: imports.StagedFile) -> bool:
    """A file with a free optimization goes first; D157: a scan or constrained one is no
    node's geometry level, so it waits with the single points."""
    if isinstance(staged.parsed, crest.Ensemble):
        return False
    return any(
        s.job_type in imports.OPTIMIZATION_TYPES and not s.constrained for s in staged.parsed.steps
    )


def _compatible(node: Node, charge: int | None, multiplicity: int | None) -> bool:
    if node.charge is not None and charge is not None and node.charge != charge:
        return False
    return not (
        node.multiplicity is not None
        and multiplicity is not None
        and node.multiplicity != multiplicity
    )


def _closest(
    nodes: list[Node], rows: list[list[Any]] | None, step, tolerance: float
) -> Node | None:
    best: tuple[float, Node] | None = None
    if not rows:
        return None
    for node in nodes:
        if not node.geometry or not _compatible(node, step.charge, step.multiplicity):
            continue
        rmsd = geometry.aligned_rmsd(rows, node.geometry)
        if rmsd is not None and rmsd <= tolerance and (best is None or rmsd < best[0]):
            best = (rmsd, node)
    return best[1] if best else None


def _skipped(session: Session, batch: Batch) -> dict[str, tuple[str, str]]:
    """Files imported before (T-ID-06) or a second copy of a file in this folder."""
    found: dict[str, tuple[str, str]] = {}
    seen: dict[str, str] = {}
    for item in batch.files:
        checksum = item.staged.checksum
        if checksum in seen:
            found[item.id] = ("same_file", f"Same content as {seen[checksum]}")
            continue
        seen[checksum] = item.relative
        source = session.scalars(select(SourceFile).where(SourceFile.checksum == checksum)).first()
        if source is not None:
            found[item.id] = (
                "imported_before",
                f"Imported before as {source.original_name} on {source.imported_at:%Y-%m-%d %H:%M}",
            )
    return found


def _is_irc(staged: imports.StagedFile) -> bool:
    return not isinstance(staged.parsed, crest.Ensemble) and any(
        s.irc is not None for s in staged.parsed.steps
    )


def _row_kind(staged: imports.StagedFile) -> str:
    """`RowPlan.kind`: what the file is, whether it is imported or not."""
    if isinstance(staged.parsed, crest.Ensemble):
        return "ensemble"
    return "irc" if _is_irc(staged) else "steps"


def _order(batch: Batch, ends: Collection[str] = ()) -> list[BatchFile]:
    """Files with an optimization first, so the files that create or finish nodes come before
    the files that attach to them (D97), IRCs last, after the TSs they go to (D134), and the
    optimizations of an IRC's end after their IRC (`ends`, A192); then by path."""

    def sort_key(item: BatchFile) -> tuple:
        if item.id in ends:
            stage = 2
        elif _is_irc(item.staged):
            stage = 1
        else:
            stage = 0
        return (
            stage,
            not _has_optimization(item.staged),
            isinstance(item.staged.parsed, crest.Ensemble),
            item.relative.lower(),
        )

    return sorted(batch.files, key=sort_key)


# ---------- the run ----------

# How `imports.plan` asks for a custom name; the batch asks once for all its files instead.
NAME_BLOCKERS = ("Give the custom basis set a name", "Give the custom dispersion a name")


def run(
    session: Session,
    folder: Path,
    batch: Batch,
    options: BatchOptions,
    dry_run: bool,
) -> tuple[BatchPlan, BatchResult | None]:
    """Plan and import the batch in the caller's transaction. A dry run (the preview) writes
    the same records but copies no file; the caller rolls it back. A real run raises
    imports.ImportBlocked, having removed every copied file, when anything is still needed."""
    return _BatchRun(session, folder, batch, options, dry_run).run()


@dataclass
class _Target:
    """Where one file goes, how that was found, and what stands in the way of importing it."""

    node: Node | None = None  # None: a new node, unless a blocker says what is missing
    match: str = "new"  # as in RowPlan.match
    candidates: list[Node] = field(default_factory=list)  # nodes its name fits equally
    blockers: list[str] = field(default_factory=list)
    # A192: set for the job of an IRC's end point, which goes into the IRC of `node`, its TS
    irc_direction: str | None = None


class _BatchRun:
    """Imports the files of a batch one after another.

    Each file is matched against the investigation as the files before it left it, so what the
    run keeps track of, in `__init__`, is mostly what those files did. `_import_file` takes one
    file from its target to its row in the preview; the `_…_target` methods find the target."""

    def __init__(
        self, session: Session, folder: Path, batch: Batch, options: BatchOptions, dry_run: bool
    ):
        self.session = session
        self.folder = folder
        self.batch = batch
        self.options = options
        self.dry_run = dry_run

        self.settings = app_settings.load()
        self.suffixes = (
            options.suffixes if options.suffixes is not None else self.settings.batch_suffixes
        )
        device = options.origin_device
        if device is None:
            device = batch.device or self.settings.last_device
        self.device = device.strip()

        self.skipped = _skipped(session, batch)
        self.duplicate_tolerance = thermo_settings.settings(session).duplicate_tolerance
        # A192: the optimizations run from the end of an IRC of this batch, by file id. Each
        # goes into the IRC of that IRC's TS, so it is imported after the IRC.
        self.end_jobs = irc_ends.batch_ends(batch.files, self.duplicate_tolerance)
        self.ordered = _order(batch, self.end_jobs)
        self.files = {item.id: item for item in batch.files}
        self.tolerance = thermo_settings.tolerance(session, self.settings)  # D252

        # The new nodes' grid: its first place, and how many places are taken.
        self.grid_x, self.grid_y = imports.free_spot(session, options.canvas_id, 2)
        self.places_taken = 0

        # The files still to import, and those put back once to wait for another file.
        self.queue = deque(item for item in self.ordered if self._is_included(item))
        self.put_back: set[str] = set()
        self.position = 0  # of the file being imported, from 1

        self.rows: dict[str, RowPlan] = {}  # by file id
        self.created: dict[str, str] = {}  # file id → the node it created or finished
        self.made_by: dict[str, str] = {}  # node id → the file whose import created it

        # The custom basis sets and dispersions the files hold that have no recognised name, by
        # definition key; and the names to import with, which a dry run fills up with
        # placeholders.
        self.names_asked: dict[str, dict[str, Any]] = {}
        self.basis_names = dict(options.basis_names)
        self.dispersion_names = dict(options.dispersion_names)

        # The IRCs the TS nodes hold, read from their files at most once, when first needed.
        self.ts_ircs: list | None = None

        self.copied: list[str] = []  # the source file ids whose copies a failure removes
        self.written: list[dict[str, Any]] = []  # per imported file, for the history

    def run(self) -> tuple[BatchPlan, BatchResult | None]:
        try:
            while self.queue:
                item = self.queue.popleft()
                if not self._waits_for_another(item):
                    self.position += 1
                    self._import_file(item)
            for item in self.ordered:
                if item.id not in self.rows:
                    self.rows[item.id] = self._row_left_out(item)
            blockers = self._batch_blockers()
            result = None if self.dry_run else self._finish(blockers)
        except BaseException:
            if not self.dry_run:
                for source_id in self.copied:
                    shutil.rmtree(self.folder / FILES_DIR / source_id, ignore_errors=True)
            raise
        return self._batch_plan(blockers), result

    def _import_file(self, item: BatchFile) -> None:
        """Import one file, unless something is still needed for it, and add its row."""
        # Held until the file is in: the session forgets a node nothing refers to, and planning
        # and importing would read it from the database again.
        nodes = node_service.list_nodes(self.session)
        target = self._find_target(item, nodes)
        options = self._import_options(item, target)
        plan: imports.Plan | None = None
        if not target.blockers:
            plan = self._plan(item.staged, options, target.blockers)
        if plan is not None:
            target.blockers += _file_blockers(plan)
            if target.node is None and plan.mode != "new":
                target.match = "duplicate"  # attached to a possible duplicate, as chosen
            unnamed = any(blocker.startswith(NAME_BLOCKERS) for blocker in plan.blockers)
            if not target.blockers and not unnamed:
                self._commit(item, options, plan, target.blockers)
        self.rows[item.id] = self._row_planned(item, target, options, plan)

    # ---------- what was chosen for a file ----------

    def _choice(self, item: BatchFile) -> RowChoice:
        return self.options.rows.get(item.id) or RowChoice()

    def _wanted(self, item: BatchFile) -> str:
        """The target chosen for the file, as `RowChoice.target` writes it."""
        return self._choice(item).target or "auto"

    def _is_included(self, item: BatchFile) -> bool:
        chosen = self._choice(item).included
        return chosen if chosen is not None else item.id not in self.skipped

    def _basis_for(self, item: BatchFile) -> str | None:
        """D104: the basis set given for a file that names none: its own, else the batch's."""
        own = (self._choice(item).basis or "").strip()
        return own or (self.options.missing_basis or "").strip() or None

    def _waits_for_another(self, item: BatchFile) -> bool:
        """A file sent to the node another file makes waits until that file is imported: it is
        put back into the queue right behind it, once."""
        wanted = self._wanted(item)
        if not wanted.startswith("file:") or item.id in self.put_back:
            return False
        maker = wanted.removeprefix("file:")
        places = [i for i, queued in enumerate(self.queue) if queued.id == maker]
        if maker in self.created or not places:
            return False
        self.put_back.add(item.id)
        self.queue.insert(places[0] + 1, item)
        return True

    # ---------- the target of a file ----------

    def _find_target(self, item: BatchFile, nodes: list[Node]) -> _Target:
        """What was chosen for the file, else the node of `nodes`, all there are, that it fits."""
        wanted = self._wanted(item)
        if isinstance(item.staged.parsed, crest.Ensemble):
            return _Target()
        if _is_irc(item.staged):
            return self._irc_target(item.staged, wanted)
        if wanted == "new":
            return _Target(match="chosen")
        if wanted.startswith(("node:", "file:")):
            return self._chosen_target(wanted)
        irc_end = self._irc_end_target(item) if wanted == "auto" else None
        return irc_end or self._matched_target(item, nodes)

    def _chosen_target(self, wanted: str) -> _Target:
        """The node chosen in the preview: "node:<node id>" or "file:<file id>"."""
        kind, _, chosen_id = wanted.partition(":")
        if kind == "file":
            node, blockers = self._made_by_file(chosen_id)
        else:
            node, blockers = self.session.get(Node, chosen_id), []
            if node is None:
                blockers = ["The node chosen for it no longer exists"]
        return _Target(node, "chosen", blockers=blockers)

    def _made_by_file(self, file_id: str) -> tuple[Node | None, list[str]]:
        """The node another file of the batch created or finished, or why there is none."""
        if file_id in self.created:
            return self.session.get(Node, self.created[file_id]), []
        if file_id in self.files:
            maker = self.files[file_id].relative
            return None, [f"It goes to the node {maker} makes, which is not imported"]
        return None, ["The file chosen for it is not in this batch"]

    def _irc_target(self, staged: imports.StagedFile, wanted: str) -> _Target:
        """D134: an IRC goes into the IRC of the TS it starts from, or of the one chosen, which
        may be the TS another file of the batch makes (A187)."""
        if wanted.startswith(("node:", "file:")):
            target = self._chosen_target(wanted)
            if target.node is None and wanted.startswith("file:"):
                target.match = "none"
            return target
        if wanted != "auto":
            return _Target(
                match="none", blockers=["An IRC goes into the IRC of its TS: choose the TS"]
            )
        nearest_first = imports.irc_targets(
            self.session, staged.parsed, self.settings.duplicate_tolerance
        )
        node = self.session.get(Node, nearest_first[0]["node_id"]) if nearest_first else None
        if node is not None:
            return _Target(node, "irc")
        return _Target(
            match="none",
            blockers=[
                "It is an IRC, and no transition state starts where it does: "
                "choose its TS, or untick it"
            ],
        )

    def _irc_end_target(self, item: BatchFile) -> _Target | None:
        """A192: the TS whose IRC the file is plainly the end point's job of: an IRC of the
        batch it was run from (once that IRC has gone into its TS), else an IRC a TS node holds
        already (an IRC of the batch skipped as imported before)."""
        end = self.end_jobs.get(item.id)
        if end is not None and end.irc_file_id in self.created:
            node = self.session.get(Node, self.created[end.irc_file_id])
            if node is not None and node.role == Role.TRANSITION_STATE:
                return _Target(node, "irc_end", irc_direction=end.direction)
        name, steps = item.staged.original_name, item.staged.parsed.steps
        if not steps or irc_ends.stem(name) is None:
            return None
        if self.ts_ircs is None:
            self.ts_ircs = irc_ends.ts_ircs(self.session, self.folder)
        held = irc_ends.node_end(name, steps, self.ts_ircs, self.duplicate_tolerance)
        if held is None:
            return None
        node, direction = held
        return _Target(node, "irc_end", irc_direction=direction)

    def _matched_target(self, item: BatchFile, nodes: list[Node]) -> _Target:
        """The node the file fits, by the rules at the top of this module (D97)."""
        final = _final(item.staged)
        if final is not None:
            node = _closest(nodes, imports._rows(final.final_geometry), final, self.tolerance)
            if node is not None:
                return _Target(node, "geometry")
            node = self._node_started_from(item, final, nodes)
            if node is not None:
                return _Target(node, "first_geometry")

        stem = PurePath(item.staged.original_name).stem
        how, named = match_name(stem, self.suffixes, nodes)
        if len(named) == 1:
            return _Target(named[0], "name" if how == "exact" else "name_close")
        if named:
            labels = ", ".join(f"“{node.label}”" for node in named)
            return _Target(
                match="none",
                candidates=named,
                blockers=[f"Its name fits {labels}: choose one"],
            )
        if final is None:
            return _Target(
                match="none",
                blockers=["It prints no coordinates: choose the node it was run on, or untick it"],
            )
        return _Target()

    def _node_started_from(
        self, item: BatchFile, final: ParsedStep, nodes: list[Node]
    ) -> Node | None:
        """The node whose guess is the file's first geometry (ID-6), or whose pre-optimization
        the file continues (D100). `final`: the file's last step with a geometry."""
        calculated = set(
            self.session.scalars(
                select(Calculation.node_id).where(Calculation.irc_part.is_(None)).distinct()
            )
        )
        planned = [node for node in nodes if node.id not in calculated]
        guess = _closest(planned, _first_geometry(item.staged), final, self.tolerance)
        if guess is not None:
            return guess
        names_so_far = imports.ImportOptions(
            basis_names=self.basis_names,
            dispersion_names=self.dispersion_names,
            missing_basis=self._basis_for(item),
        )
        possible = [
            node
            for node in nodes
            if node.id in calculated and _compatible(node, final.charge, final.multiplicity)
        ]
        for node in imports.continuation_candidates(self.session, item.staged, possible):
            if imports.continues(self.session, item.staged, node, names_so_far, self.tolerance):
                return node
        return None

    # ---------- planning ----------

    def _import_options(self, item: BatchFile, target: _Target) -> imports.ImportOptions:
        """The options of a single import that put this file where the batch wants it."""
        chosen = self._choice(item)
        duplicate_action = chosen.duplicate_action
        if not duplicate_action and self._wanted(item) == "new":
            duplicate_action = "new"  # choosing "new node" answers the duplicate question too
        irc_part = None
        if _is_irc(item.staged):
            irc_part = "path"
        elif target.irc_direction is not None:
            irc_part = "end"
        grid_row, grid_column = divmod(self.places_taken, GRID_COLUMNS)
        return imports.ImportOptions(
            target_node_id=target.node.id if target.node else None,
            duplicate_action=duplicate_action or None,
            basis_names=self.basis_names,
            dispersion_names=self.dispersion_names,
            missing_basis=self._basis_for(item),
            label=chosen.label if (chosen.label or "").strip() else None,
            origin_device=self.device,
            pos_x=self.grid_x + grid_column * COLUMN_WIDTH,
            pos_y=self.grid_y + grid_row * ROW_HEIGHT,
            canvas_id=self.options.canvas_id,
            irc_part=irc_part,
            irc_direction=target.irc_direction,
        )

    def _plan(
        self, staged: imports.StagedFile, options: imports.ImportOptions, blockers: list[str]
    ) -> imports.Plan | None:
        """The plan of the file's import; why it cannot be planned is added to `blockers`."""
        plan: imports.Plan | None = None
        try:
            plan = imports.plan(self.session, staged, options)
            if self._ask_names(plan):
                plan = imports.plan(self.session, staged, options)
        except imports.ImportFailed as exc:
            blockers.append(str(exc))
        return plan

    def _ask_names(self, plan: imports.Plan) -> bool:
        """Note the custom names still missing. A dry run stands in a placeholder, so the files
        after it are planned as they will be once named; True when it added one, which changes
        this file's plan too."""
        added = False
        for request in plan.names:
            if request.recognised:
                continue
            self.names_asked.setdefault(request.key, asdict(request))
            names = self.basis_names if request.kind == "basis" else self.dispersion_names
            if self.dry_run and not (names.get(request.key) or "").strip():
                number = len(self.names_asked)
                names[request.key] = f"(unnamed {_what_to_name(request.kind)} {number})"
                added = True
        return added

    # ---------- importing ----------

    def _commit(
        self,
        item: BatchFile,
        options: imports.ImportOptions,
        plan: imports.Plan,
        blockers: list[str],
    ) -> None:
        """Import the file; why it could not be is added to `blockers`."""
        try:
            result = imports.commit(
                self.session, self.folder, item.staged, options, dry_run=self.dry_run
            )
        except imports.ImportBlocked as exc:
            blockers += [text for text in exc.blockers if not text.startswith(NAME_BLOCKERS)]
        except imports.ImportFailed as exc:
            blockers.append(str(exc))
        else:
            self._record_import(item, plan, result)

    def _record_import(
        self, item: BatchFile, plan: imports.Plan, result: imports.CommitResult
    ) -> None:
        """Keep what the import wrote, for the files after it and for the history."""
        # Calculations are added by node id, so a node loaded before still lists none;
        # the files after this one must see them (planned or not, ID-6).
        self.session.expire_all()
        self.copied.append(result.source_file_id)
        if plan.kind == "ensemble":
            self.places_taken += 1
        elif plan.mode == "new":
            self.places_taken += 1
            self.made_by[result.node_id] = item.id
        if result.derived_node_id:
            self.made_by[result.derived_node_id] = item.id
        node = group = None
        if result.node_id:
            self.created[item.id] = result.derived_node_id or result.node_id
            node = self.session.get(Node, self.created[item.id])
        if result.group_id:
            group = self.session.get(GroupNode, result.group_id)

        if group:
            how = "group"
        elif plan.kind == "irc":
            how = "irc"
        elif result.derived_node_id:
            how = "derived"
        else:
            how = plan.mode
        holder = group or node
        self.written.append(
            {
                "file": item.relative,
                "how": how,
                "node_id": node.id if node else None,
                "group_id": group.id if group else None,
                "label": (holder.label if holder else "") or "",
                "calculations": len(result.calculation_ids),
                # D102: so the batch can be undone file by file
                "source_file_id": result.source_file_id,
            }
        )

    # ---------- the rows of the preview ----------

    def _row_left_out(self, item: BatchFile) -> RowPlan:
        """The row of a file that is not imported: what the file is, and nothing planned."""
        staged = item.staged
        skipped, skipped_detail = self.skipped.get(item.id, (None, None))
        return RowPlan(
            id=item.id,
            path=item.relative,
            name=staged.original_name,
            program=staged.parsed.program,
            version=getattr(staged.parsed, "version", None),
            size=staged.size,
            kind=_row_kind(staged),
            included=False,
            skipped=skipped,
            skipped_detail=skipped_detail,
            order=None,
            match="none",
            target=None,
            mode=None,
            derived=False,
            candidates=[],
            duplicates=[],
            duplicate_action=None,
            label=None,
            jobs=_jobs(staged),
            level_label=None,
            termination=_termination(staged),
            atom_count=_atom_count(staged),
            steps=[],
            warnings=[],
            blockers=[],
            basis_missing=_basis_missing(staged),
        )

    def _row_planned(
        self,
        item: BatchFile,
        target: _Target,
        options: imports.ImportOptions,
        plan: imports.Plan | None,
    ) -> RowPlan:
        """The row of a file that is imported, or would be but for its blockers."""
        row = self._row_left_out(item)
        row.included = True
        row.order = self.position
        row.match = target.match
        row.target = self._shown_target(item, target, options, plan)
        if row.target and row.target["kind"] in ("new", "group"):
            row.label = row.target["label"]
        row.candidates = [{"node_id": node.id, "label": node.label} for node in target.candidates]
        row.duplicate_action = self._choice(item).duplicate_action
        row.blockers = target.blockers
        if row.basis_missing:
            row.basis_given = self._basis_for(item)
        if plan is not None:
            row.mode = plan.mode
            row.derived = bool(plan.derived_offered)
            row.duplicates = [
                {
                    **self._shown_node(duplicate["node_id"], duplicate["label"]),
                    "rmsd": duplicate["rmsd"],
                    "renumbered": duplicate["renumbered"],
                }
                for duplicate in plan.duplicates
            ]
            row.level_label = _shown_level(plan)
            row.steps = [_shown_step(step) for step in plan.steps]
            row.warnings = plan.warnings
        return row

    def _shown_target(
        self,
        item: BatchFile,
        target: _Target,
        options: imports.ImportOptions,
        plan: imports.Plan | None,
    ) -> dict[str, Any] | None:
        """`RowPlan.target`: where the plan puts the file, else the node found for it."""
        if plan is not None and plan.mode == "new":
            return {
                "kind": "group" if isinstance(item.staged.parsed, crest.Ensemble) else "new",
                "node_id": None,
                "file_id": None,
                "label": options.label or plan.suggested["label"],
            }
        if plan is not None and plan.target_node_id:
            return self._shown_node(plan.target_node_id, plan.target_label)
        if target.node is not None:
            return self._shown_node(target.node.id, target.node.label)
        return None

    def _shown_node(self, node_id: str, label: str | None) -> dict[str, Any]:
        """A node as a row names it: by the file that makes it, when that is in this batch."""
        if node_id not in self.made_by:
            return {"kind": "node", "node_id": node_id, "file_id": None, "label": label or ""}
        maker = self.files[self.made_by[node_id]]
        return {
            "kind": "file",
            "file_id": maker.id,
            "node_id": None,
            "label": label or "",
            "file": maker.relative,
        }

    # ---------- the batch as a whole ----------

    def _batch_blockers(self) -> list[str]:
        """Everything still needed before the batch can be imported. The names asked for get
        the name given for them, never a dry run's placeholder."""
        blockers: list[str] = []
        for key, request in self.names_asked.items():
            is_basis = request["kind"] == "basis"
            given = self.options.basis_names if is_basis else self.options.dispersion_names
            request["name"] = (given.get(key) or "").strip() or None
            if not request["name"]:
                blockers.append(f"Give the custom {_what_to_name(request['kind'])} a name")
        for row in self.rows.values():
            blockers += [f"{row.path}: {blocker}" for blocker in row.blockers]
        if not any(row.included for row in self.rows.values()):
            blockers.append("Tick at least one file to import")
        return blockers

    def _finish(self, blockers: list[str]) -> BatchResult:
        """End a real run: refuse it when anything is still needed, else write its history
        entry."""
        if blockers:
            raise imports.ImportBlocked(blockers)
        entry_id = new_id()
        history.record(
            self.session,
            "batch_import",
            entry_id,
            "create",
            new={"folder": self.batch.place, "count": len(self.written), "files": self.written},
            source="import",
        )
        self.session.flush()
        return BatchResult(imported=len(self.written), files=self.written, history_id=entry_id)

    def _batch_plan(self, blockers: list[str]) -> BatchPlan:
        """The rows in the order of import, the files left out after them by path."""
        rows = sorted(
            self.rows.values(), key=lambda row: (row.order is None, row.order or 0, row.path)
        )
        return BatchPlan(
            token=self.batch.token,
            folder=self.batch.place,
            recursive=self.batch.recursive,
            suffixes=list(self.suffixes),
            origin_device=self.device,
            rows=rows,
            other_count=self.batch.other_count,
            unreadable=self.batch.unreadable,
            names=list(self.names_asked.values()),
            blockers=blockers,
            counts=_counts(rows),
            missing_basis=(self.options.missing_basis or "").strip(),
        )


def _what_to_name(kind: str) -> str:
    """A `NameRequest.kind` in the words of the blockers."""
    return "basis set" if kind == "basis" else "dispersion"


def _file_blockers(plan: imports.Plan) -> list[str]:
    """What the plan still needs for this file alone, the possible duplicate worded for a row;
    a missing custom name is asked once for the whole batch instead."""
    blockers = []
    for blocker in plan.blockers:
        if blocker.startswith(NAME_BLOCKERS):
            continue
        if plan.duplicates and blocker.startswith("This geometry is a possible"):
            closest = plan.duplicates[0]
            renumbered = ", its atoms numbered otherwise" if closest["renumbered"] else ""
            blocker = (
                f"Possible duplicate of “{closest['label']}” (RMSD {closest['rmsd']:.3f} Å"
                f"{renumbered}): attach it there or make a new node"
            )
        blockers.append(blocker)
    return blockers


def _shown_level(plan: imports.Plan) -> str | None:
    """The level of theory a row shows: the chosen step's, else the last step's."""
    if plan.ensemble:
        return plan.ensemble["level_label"]
    if not plan.steps:
        return None
    chosen = [step for step in plan.steps if step.index == plan.chosen_step]
    return (chosen[0] if chosen else plan.steps[-1]).level_label


def _shown_step(step: imports.StepPlan) -> dict[str, Any]:
    return {
        "index": step.index,
        "type": step.type,
        "level_label": step.level_label,
        "geometry_level_label": step.geometry_level_label,
        "termination": step.termination,
        "optimization_converged": step.optimization_converged,
        "energy": step.energy,
        "assignment": step.assignment,
    }


def _counts(rows: list[RowPlan]) -> dict[str, int]:
    included = [row for row in rows if row.included]
    return {
        "files": len(rows),
        "included": len(included),
        "new": sum(row.mode == "new" for row in included),
        "attached": sum(row.mode == "onto" for row in included),
        "finished": sum(row.mode == "planned" for row in included),
        "skipped": sum(row.skipped is not None for row in rows),
        "basis_missing": sum(row.basis_missing for row in included),
    }
