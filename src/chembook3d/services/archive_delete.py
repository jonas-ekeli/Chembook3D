"""The delete script (D315d, A229-1, A229-2, A231): a plain bash script that deletes, on the work
cluster, the originals of calculations the archive took, and nothing else. Pure: it reads the
investigation's records through the session it is given and returns text. It imports nothing
from `chembook3d.remote` or `chembook3d.api` (tests/test_archive.py walks its imports), so no
code path here can reach a server: the script is only ever saved on this computer (a download,
or a new file in the investigation's `archive/` folder), and the person copies it to the
cluster by hand, so that a deletion is always a deliberate act (Jonas, Q157).

What it lists (`collect`): for each archive record that still stands (an Undo removes it), the
files of its job that the apply took, each with the SHA-256 that the report showed for the
original and its copy alike (`ArchiveFile`, kept since migration 0041; an apply made before
keeps only its outputs' sums, so its sibling files are left out). A file of this computer is
listed only for an archive on another host, where it waited in the `<script stem>-pc/` folder
beside the archive script (A229-2). A job is left out whole when one of its outputs' origin
changed after the apply.

What the script does (`script`): run plainly it only checks and says what it would delete and
why it would keep any other file. With `--delete`, from a terminal, it checks the same, asks for
the word `delete` typed at the keyboard, and then for each file, right before `rm -- "$file"`,
checks again that the copy is a regular file (not a link) with the kept SHA-256 and that the
original is a regular file (not a link) at the very path listed, not write-protected, not
inside the archive folder and with the same SHA-256. Every outcome goes to a new log beside
the script."""

import posixpath
import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from chembook3d.models import ArchiveFile, ArchiveRecord, ArchiveRun, InvestigationInfo, SourceFile
from chembook3d.services.archive_script import HOST, PC, SHA256, _plain, _quoted, _relative
from chembook3d.services.records import RecordError

SERVER_ORIGIN = re.compile(r"^([^\s:/\\]+):(/.*)$")  # as services/archive.py reads origins
CONFIRM_WORD = "delete"


class DeleteError(RecordError):
    """No delete script can be made; the message says why."""


@dataclass(frozen=True)
class Target:
    """One file the script may delete: the original on the work cluster, its copy (below the
    archive folder, on `host` when the archive is on another host) and the SHA-256 both had."""

    original: str
    archive: str
    copy: str
    sha256: str
    host: str | None
    run: int
    job: str


@dataclass
class Listing:
    server_id: str
    server_name: str
    investigation: str
    runs: list[int]
    targets: list[Target] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)  # jobs or files not listed, and why

    def as_dict(self) -> dict:
        return {
            "server_id": self.server_id,
            "runs": self.runs,
            "files": len(self.targets),
            "jobs": len({(t.run, t.job) for t in self.targets}),
            "left_out": self.left_out,
        }


def _absolute(path: str) -> bool:
    return (
        path.startswith("/")
        and posixpath.normpath(path) == path
        and posixpath.dirname(path) != "/"
        and not re.search(r"[\x00-\x1f\x7f]", path)
    )


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


class _RunFiles:
    """Sorts the files one archive run took into `listing.targets`, which the script may offer
    to delete, and `listing.left_out`, which says why the others are kept."""

    def __init__(
        self, session: Session, run: ArchiveRun, listing: Listing, listed_originals: set[str]
    ):
        self.session = session
        self.run = run
        self.listing = listing  # shared by all runs, as is `listed_originals`
        self.listed_originals = listed_originals  # the originals already among the targets
        # From the plan the run's archive script was written from:
        self.jobs = {j["folder"]: j for j in run.plan.get("jobs", [])}  # job folder → job
        self.host = run.plan.get("host")  # where the archive is, when on another host
        self.archive = run.plan.get("archive", "")  # the archive folder's full path
        # Where the outputs of this computer waited: the `<script stem>-pc/` folder (A229-2).
        self.script_folder = posixpath.dirname(run.script_path)
        self.staging = posixpath.basename(run.script_path).removesuffix(".sh") + "-pc"

    def add(self, records: list[ArchiveRecord]) -> None:
        """Sorts the files of the run's standing `records`, job by job."""
        if not _absolute(self.archive) or (self.host is not None and not HOST.match(self.host)):
            self.listing.left_out.append(
                f"run {self.run.id}: its archive folder cannot be written safely"
            )
            return
        groups: dict[tuple[int | None, str], list[ArchiveRecord]] = {}
        for record in records:
            groups.setdefault((record.entry_id, record.job_folder), []).append(record)
        for (entry_id, folder), standing in groups.items():
            self._add_job(entry_id, folder, standing)

    def _add_job(self, entry_id: int | None, folder: str, standing: list[ArchiveRecord]) -> None:
        """Sorts the files of one job of one apply (`entry_id`, its history entry); the job
        is left out whole when it cannot be trusted."""
        job = self.jobs.get(folder)
        where = f"run {self.run.id}, {folder}"
        if job is None or entry_id is None:
            self.listing.left_out.append(f"{where}: not in the run's plan")
            return
        changed = self._changed_origins(standing)
        if changed:
            self.listing.left_out.append(
                f"{where}: the origin of {', '.join(changed)} changed after the archive"
            )
            return
        kept = self._kept_files(entry_id, folder)
        by_output = {r.source_file_id: r for r in standing}
        siblings_unknown = 0
        for planned in job["files"]:
            ours = [by_output[i] for i in planned.get("outputs", []) if i in by_output]
            if kept or ours:
                self._add_file(folder, planned, kept, ours)
            else:
                siblings_unknown += 1
        if siblings_unknown:
            self.listing.left_out.append(
                f"{where}: {siblings_unknown} file(s) besides the outputs, applied before "
                "Chembook3D kept their SHA-256"
            )

    def _changed_origins(self, standing: list[ArchiveRecord]) -> list[str]:
        """The outputs whose origin is no longer the one the apply gave them, by name (by id
        when the file is gone)."""
        changed = []
        for record in standing:
            source = self.session.get(SourceFile, record.source_file_id)
            if source is None or (source.origin_device, source.origin_path) != (
                record.new_device,
                record.new_path,
            ):
                changed.append(source.original_name if source else record.source_file_id)
        return changed

    def _kept_files(self, entry_id: int, folder: str) -> dict[str, ArchiveFile]:
        """The files of the job whose SHA-256 the apply kept, by destination; empty for an
        apply made before these were kept."""
        rows = self.session.scalars(
            select(ArchiveFile).where(
                ArchiveFile.entry_id == entry_id, ArchiveFile.job_folder == folder
            )
        )
        return {row.destination: row for row in rows}

    def _add_file(
        self,
        folder: str,
        planned: dict,
        kept: dict[str, ArchiveFile],
        ours: list[ArchiveRecord],
    ) -> None:
        """Checks that one planned file has a single SHA-256 and a known original. `ours` are
        the records of the outputs it is; without `kept` sums there is at least one."""
        where = f"run {self.run.id}, {folder}"
        if kept:
            row = kept.get(planned["dst"])
            if row is None or row.source != planned["src"]:
                self.listing.left_out.append(f"{where}: {planned['dst']} has no kept SHA-256")
                return
            sha256 = row.sha256
        else:
            sha256 = ours[0].sha256
        if any(r.sha256 != sha256 for r in ours):
            self.listing.left_out.append(f"{where}: {planned['dst']}'s sums disagree")
            return
        if planned["src"] == PC:
            if self.host is None:
                return  # sent straight into the archive: no original on the cluster
            original = posixpath.join(self.script_folder, self.staging, planned["dst"])
        else:
            original = planned["src"]
            origins = {SERVER_ORIGIN.match(r.old_path or "") for r in ours}
            if any(m is None or posixpath.normpath(m[2]) != original for m in origins):
                self.listing.left_out.append(f"{where}: {planned['dst']}'s original path disagrees")
                return
        self._offer(folder, original, planned["dst"], sha256)

    def _offer(self, folder: str, original: str, copy: str, sha256: str) -> None:
        """Makes `original` a target, if the script can name it and its copy safely."""
        where = f"run {self.run.id}, {folder}"
        if not SHA256.match(sha256) or not _absolute(original):
            self.listing.left_out.append(f"{where}: {original} cannot be listed safely")
            return
        if _inside(original, self.archive):
            self.listing.left_out.append(f"{where}: {original} is inside the archive folder")
            return
        try:
            _relative(copy)
        except ValueError:
            self.listing.left_out.append(f"{where}: {copy} is not a path below the archive")
            return
        if original in self.listed_originals:
            return  # the same original in two jobs: listed once, with the first copy
        self.listed_originals.add(original)
        self.listing.targets.append(
            Target(original, self.archive, copy, sha256, self.host, self.run.id, folder)
        )


def collect(session: Session, server_id: str, run_id: int | None = None) -> Listing:
    """The files a delete script for `server_id` (one run, or every run on it) lists."""
    query = select(ArchiveRun).where(
        ArchiveRun.server_id == server_id, ArchiveRun.script_path != ""
    )
    if run_id is not None:
        query = query.where(ArchiveRun.id == run_id)
    runs = session.scalars(query.order_by(ArchiveRun.id)).all()
    if run_id is not None and not runs:
        raise DeleteError(f"No archive run {run_id} on this server.")
    info = session.get(InvestigationInfo, 1)
    found = Listing(
        server_id,
        next((r.plan.get("server_name") for r in runs if r.plan.get("server_name")), server_id),
        info.name if info is not None else "",
        [],
    )
    listed_originals: set[str] = set()
    for run in runs:
        records = session.scalars(
            select(ArchiveRecord)
            .where(ArchiveRecord.run_id == run.id)
            .order_by(ArchiveRecord.entry_id, ArchiveRecord.job_folder)
        ).all()
        if not records:
            continue
        found.runs.append(run.id)
        _RunFiles(session, run, found, listed_originals).add(records)
    return found


HEAD = """#!/usr/bin/env bash
# Chembook3D DELETE script: deletes on @SERVER@ the original files of calculations of the
# investigation "@NAME@" that archive run(s) @RUNS@ copied to the archive. Made @DATE@ on
# Chembook3D's computer. Chembook3D never puts this script on a cluster: you copied it here.
#
# It lists @FILES@ files of @JOBS@ jobs (below), each with the SHA-256 sum that it and its copy in
# the archive both had when the archive report was checked and applied in Chembook3D.
#
#   bash @SCRIPT@            only CHECKS: prints which files it would delete and why it would
#                            keep any other. Nothing is deleted. Run this first.
#   bash @SCRIPT@ --delete   checks the same, asks you to type the word delete, and only then
#                            deletes the files one by one, each right after checking again.
#
# Right before deleting a file it checks that its copy in the archive is there, is a regular
# file and not a link, and has the SHA-256 above; and that the original is a regular file and
# not a link, is at exactly the path listed (no link on the way), is not inside the archive
# folder, is not write-protected and still has that same SHA-256. A file failing any check is
# kept and the reason said. It deletes single files only, with rm and nothing else, never a
# folder, and nothing that is not in the list below. Everything it does goes to a new log file
# beside this script.
"""

BODY = r"""
set -euo pipefail
set -o noclobber
umask 022
export LC_ALL=C

HERE=$(cd -P -- "$(dirname -- "$0")" && pwd -P)
NAME=$(basename -- "$0")
STEM=${NAME%.sh}
SELF=$HERE/$NAME
# On another host: for each pair of NUL-ended archive folder and copy path read, the copy's
# SHA-256, or a word saying why there is none. Reads and prints only.
REMOTE_CHECK='while IFS= read -r -d "" a && IFS= read -r -d "" r; do '
REMOTE_CHECK+='R=$(cd -P -- "$a" 2> /dev/null && pwd -P) || R=; f=$R/$r; '
REMOTE_CHECK+='d=$(cd -P -- "${f%/*}" 2> /dev/null && pwd -P) || d=; '
REMOTE_CHECK+='if [ -z "$R" ]; then echo no-archive; elif [ -z "$d" ]; then echo missing; '
REMOTE_CHECK+='elif [ "$d" != "${f%/*}" ]; then echo through-link; '
REMOTE_CHECK+='elif [ -L "$f" ]; then echo link; elif [ ! -e "$f" ]; then echo missing; '
REMOTE_CHECK+='elif [ ! -f "$f" ]; then echo not-file; '
REMOTE_CHECK+='elif s=$(sha256sum < "$f" 2> /dev/null); then echo "${s:0:64}"; '
REMOTE_CHECK+='else echo unreadable; fi; done'

MODE=check
if [ $# -eq 1 ] && [ "$1" = --delete ]; then
  MODE=delete
elif [ $# -ne 0 ]; then
  printf '%s\n' "Run it as: bash $NAME   (only checks), or: bash $NAME --delete"
  exit 2
fi
if [ "$MODE" = delete ]; then
  if [ ! -t 0 ] || ! { : < /dev/tty; } 2> /dev/null; then
    printf '%s\n' "--delete runs only in a terminal, where you type the word delete; this is not"
    printf '%s\n' "one (its input is not a terminal). Nothing was deleted."
    exit 1
  fi
fi
if ! command -v sha256sum > /dev/null; then
  printf '%s\n' "sha256sum is not installed here. Nothing was deleted."
  exit 1
fi

# The first name not taken: $1$2, then $1-2$2, $1-3$2, ...
free_name() {
  local n=1 f=$1$2
  while [ -e "$f" ] || [ -L "$f" ]; do
    n=$((n + 1))
    f=$1-$n$2
  done
  printf '%s' "$f"
}
LOG=$(free_name "$HERE/$STEM.log" .txt)
: > "$LOG"

say() {
  printf '%s\n' "$*"
  printf '%s\n' "$*" >> "$LOG"
}
sum_of() { sha256sum < "$1" | cut -c1-64; }

say "Chembook3D delete script $NAME, $(date '+%Y-%m-%d %H:%M:%S'), mode: $MODE"
say "Log: $LOG"

# Copies on another host: their sums, one ssh per host (copy_problem reads HOST_SUM).
declare -A HOST_SUM=()
WHY=
COPY=
check_hosts() {
  local h i k
  local -a asked got
  HOST_SUM=()
  for h in "${HOSTLIST[@]}"; do
    asked=()
    for i in "${!ORIG[@]}"; do
      if [ "${HOSTS[$i]}" = "$h" ]; then
        asked+=("$i")
      fi
    done
    got=()
    if [ ${#asked[@]} -gt 0 ]; then
      mapfile -t got < <(for i in "${asked[@]}"; do
        printf '%s\0%s\0' "${ARCH[$i]}" "${REL[$i]}"
      done | ssh -- "$h" "bash -c '$REMOTE_CHECK'" || true)
    fi
    for k in "${!asked[@]}"; do
      HOST_SUM[${asked[$k]}]=${got[$k]:-unreachable}
    done
  done
}

# Entry $1's copy: COPY is its full path, WHY says why it is no good copy (empty: it is).
copy_problem() {
  local i=$1 root dir s
  WHY=
  if [ -n "${HOSTS[$i]}" ]; then
    COPY="${HOSTS[$i]}:${ARCH[$i]}/${REL[$i]}"
    s=${HOST_SUM[$i]:-unreachable}
    case $s in
      "${SUM[$i]}") ;;
      no-archive) WHY="the archive folder ${ARCH[$i]} is not there" ;;
      missing) WHY="its copy $COPY is not there" ;;
      through-link) WHY="the way to its copy $COPY goes through a link" ;;
      link) WHY="its copy $COPY is a link" ;;
      not-file) WHY="its copy $COPY is not a regular file" ;;
      unreachable) WHY="its copy $COPY could not be checked over ssh" ;;
      unreadable) WHY="its copy $COPY could not be read" ;;
      *) WHY="its copy $COPY has another SHA-256 than when it was archived" ;;
    esac
    return 0
  fi
  COPY=${ARCH[$i]}/${REL[$i]}
  if ! root=$(cd -P -- "${ARCH[$i]}" 2> /dev/null && pwd -P); then
    WHY="the archive folder ${ARCH[$i]} is not there"
    return 0
  fi
  COPY=$root/${REL[$i]}
  if ! dir=$(cd -P -- "${COPY%/*}" 2> /dev/null && pwd -P); then
    WHY="its copy $COPY is not there"
  elif [ "$dir" != "${COPY%/*}" ]; then
    WHY="the way to its copy $COPY goes through a link"
  elif [ -L "$COPY" ]; then
    WHY="its copy $COPY is a link"
  elif [ ! -e "$COPY" ]; then
    WHY="its copy $COPY is not there"
  elif [ ! -f "$COPY" ]; then
    WHY="its copy $COPY is not a regular file"
  elif ! s=$(sum_of "$COPY"); then
    WHY="its copy $COPY could not be read"
  elif [ "$s" != "${SUM[$i]}" ]; then
    WHY="its copy $COPY has another SHA-256 than when it was archived"
  fi
  return 0
}

# Entry $1's original: WHY says why it may not be deleted (empty: it may). Its SHA-256 last.
original_problem() {
  local i=$1 f=${ORIG[$i]} dir root s
  WHY=
  if [ -L "$f" ]; then
    WHY="it is a link"
  elif [ ! -e "$f" ]; then
    WHY="it is not there (deleted already?)"
  elif [ ! -f "$f" ]; then
    WHY="it is not a regular file"
  elif ! dir=$(cd -P -- "${f%/*}" 2> /dev/null && pwd -P) || [ "$dir/${f##*/}" != "$f" ]; then
    WHY="the way to it goes through a link, so it is not exactly the path listed"
  elif [ "$f" -ef "$SELF" ] || [ "$f" -ef "$LOG" ]; then
    WHY="it is this script or its log"
  fi
  if [ -n "$WHY" ]; then
    return 0
  fi
  case "$f" in
    "${ARCH[$i]}/"*) WHY="it is inside the archive folder" ;;
  esac
  if [ -z "$WHY" ] && [ -z "${HOSTS[$i]}" ]; then
    if root=$(cd -P -- "${ARCH[$i]}" 2> /dev/null && pwd -P); then
      case "$f" in
        "$root/"*) WHY="it is inside the archive folder" ;;
      esac
    fi
    if [ -z "$WHY" ] && [ "$f" -ef "$COPY" ]; then
      WHY="it is the same file as its copy"
    fi
  fi
  if [ -n "$WHY" ]; then
    return 0
  fi
  if [ ! -w "$f" ]; then
    WHY="it is write-protected"
  elif ! s=$(sum_of "$f"); then
    WHY="it could not be read"
  elif [ "$s" != "${SUM[$i]}" ]; then
    WHY="it changed since it was archived (another SHA-256)"
  fi
  return 0
}

# Both checks for entry $1, the copy first and the original last; WHY says what keeps it.
check_one() {
  copy_problem "$1"
  if [ -z "$WHY" ]; then
    original_problem "$1"
  fi
}

say ""
say "Checking the ${#ORIG[@]} listed files here and their copies in the archive."
check_hosts
WOULD=()
KEPT=0
for i in "${!ORIG[@]}"; do
  check_one "$i"
  if [ -z "$WHY" ]; then
    WOULD+=("$i")
    say "  would delete: ${ORIG[$i]}"
  else
    KEPT=$((KEPT + 1))
    say "  keep: ${ORIG[$i]}: $WHY"
  fi
done
say ""
say "${#WOULD[@]} of ${#ORIG[@]} files could be deleted; $KEPT would be kept."

if [ "$MODE" = check ]; then
  say "This was only a check: nothing was deleted."
  if [ ${#WOULD[@]} -gt 0 ]; then
    say "To delete the files above marked 'would delete', run:  bash $NAME --delete"
  fi
  exit 0
fi
if [ ${#WOULD[@]} -eq 0 ]; then
  say "Nothing to delete. Nothing was deleted."
  exit 0
fi

say "To delete these ${#WOULD[@]} files, type the word delete and press Enter."
printf '%s' "Type it here (anything else stops): "
ANSWER=
IFS= read -r ANSWER < /dev/tty || ANSWER=
if [ "$ANSWER" != delete ]; then
  say "Not confirmed: nothing was deleted."
  exit 1
fi
say "Confirmed: deleting, each file right after checking it again."

check_hosts
DELETED=0
KEPT=0
FAILED=0
for i in "${WOULD[@]}"; do
  f=${ORIG[$i]}
  check_one "$i"
  if [ -n "$WHY" ]; then
    KEPT=$((KEPT + 1))
    say "  kept: $f: $WHY"
  elif rm -- "$f" < /dev/null; then
    DELETED=$((DELETED + 1))
    say "  deleted: $f (its copy: $COPY)"
  else
    FAILED=$((FAILED + 1))
    say "  could not delete: $f"
  fi
done
say ""
say "Deleted $DELETED file(s); kept $KEPT; could not delete $FAILED. Folders were left as they are."
say "Log: $LOG"
"""


def script(listing: Listing, date: str, name: str) -> str:
    """The whole delete script for `listing`, to be saved as `name`; DeleteError when there is
    nothing to list, ValueError when a path could not be written safely."""
    if not listing.targets:
        raise DeleteError(
            "Nothing to delete: no file of an applied archive run on this server has a "
            "checked copy. " + " ".join(listing.left_out[:5])
        )
    if not re.fullmatch(r"\d{8}", date):
        raise ValueError("The date must be YYYYMMDD")
    if not (name.endswith(".sh") and re.fullmatch(r"[A-Za-z0-9._-]+", name)):
        raise ValueError("The script's name must be letters, digits, '.', '_' and '-'")
    targets = listing.targets
    for t in targets:
        if not (_absolute(t.original) and _absolute(t.archive) and SHA256.match(t.sha256)):
            raise ValueError(f"{t.original!r} cannot be listed safely")
        if _inside(t.original, t.archive) or (t.host is not None and not HOST.match(t.host)):
            raise ValueError(f"{t.original!r} cannot be listed safely")
        _relative(t.copy)
    hosts = sorted({t.host for t in targets if t.host})
    head = (
        HEAD.replace("@SERVER@", _plain(listing.server_name))
        .replace("@NAME@", _plain(listing.investigation))
        .replace("@RUNS@", ", ".join(str(r) for r in sorted({t.run for t in targets})))
        .replace("@DATE@", f"{date[:4]}-{date[4:6]}-{date[6:]}")
        .replace("@FILES@", str(len(targets)))
        .replace("@JOBS@", str(len({(t.run, t.job) for t in targets})))
        .replace("@SCRIPT@", name)
    )

    def array(label: str, values: list[str]) -> str:
        return f"{label}=(\n" + "".join(f"  {_quoted(v)}\n" for v in values) + ")\n"

    values = (
        "# The files: each original's full path here, the archive folder and its copy below it,\n"
        "# the host the archive is on ('' for a folder this cluster has), the SHA-256 both had,\n"
        "# and the job. Nothing else is ever deleted.\n"
        + array("ORIG", [t.original for t in targets])
        + array("ARCH", [t.archive for t in targets])
        + array("REL", [t.copy for t in targets])
        + array("HOSTS", [t.host or "" for t in targets])
        + array("SUM", [t.sha256 for t in targets])
        + array("JOB", [f"run {t.run}: {t.job}" for t in targets])
        + array("HOSTLIST", hosts)
    )
    return head + "\n" + values + BODY
