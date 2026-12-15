"""The archive script (D315a, b, g, h): a plain bash script the person runs in the work cluster's
terminal, written from an archive plan (`services/archive.py`). Pure text, no I/O, and nothing
here imports `chembook3d.remote`.

What the script may do is fixed here and checked by `tests/test_archive_script.py`: it copies
with `rsync -a --ignore-existing`, refuses links and anything but regular files, compares the
SHA-256 of every source with its copy, and writes only in the archive folder and, for its
report, beside itself. It holds no command that deletes, moves, renames, links, truncates or
changes the mode or owner of a file, and `set -o noclobber` refuses `>` onto an existing file.
Every name is a fixed single-quoted array element; nothing is taken from the environment but
the folder the script is in.

Its report (`REPORT_HEADER`, one tab-separated line per file with the `COLUMNS`) goes beside
the script as `<script stem>.report.tsv` (`-2`, `-3`, ... when that is taken, so running it
again leaves the earlier report as it was) and is copied next to the run's index into
`<archive>/<investigation>/`. The script ends by naming the report in an OSC 1337
`ArchiveReport` sequence, which the keeper passes on as `inspect` does (D123c)."""

import re
from dataclasses import dataclass, field

REPORT_HEADER = "# chembook3d-archive-report 1"
COLUMNS = ("job", "status", "source", "destination", "source sha256", "copy sha256", "size")
# What a file's line can say. Only the first three let a job's paths change (D315c).
GOOD = ("copied", "present", "ok")
STATUSES = (*GOOD, "conflict", "mismatch", "missing", "link", "not-file", "blocked", "failed")
INDEX_COLUMNS = ("node", "calculation", "folder", "original path")
PC = "-"  # the source of a file this computer sent (D315g)

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
HOST = re.compile(
    r"^(?:[A-Za-z0-9._][A-Za-z0-9._-]{0,63}@)?[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$"
)


@dataclass(frozen=True)
class Entry:
    """One file: its job's folder (below the archive), its full path on the cluster (`PC` for
    one this computer sent), where it goes (below the archive) and the SHA-256 it must have
    (`PC` entries only; "-" for any)."""

    job: str
    source: str
    destination: str
    expected: str = "-"


@dataclass(frozen=True)
class Spec:
    token: str
    run: int
    investigation: str  # its name, for the header comment
    archive: str  # the archive folder: a full path on the cluster, or on `host`
    top: str  # the investigation's folder in the archive
    date: str  # YYYYMMDD, in the index and report names
    entries: list[Entry]
    index: list[tuple[str, str, str, str]] = field(default_factory=list)
    host: str | None = None  # D315h: the archive is on another host, reached by ssh


def _plain(text: str) -> str:
    """Text for a comment line: control characters (a newline would end the comment) become
    spaces."""
    return _CONTROL.sub(" ", text)


def _quoted(text: str, tabs: bool = False) -> str:
    """`text` as one bash word in single quotes. Control characters are refused (a tab only
    where `tabs` allows it, between the index's fields)."""
    if _CONTROL.search(text.replace("\t", "") if tabs else text):
        raise ValueError(f"{text!r} holds a control character")
    return "'" + text.replace("'", "'\\''") + "'"


def _relative(path: str) -> str:
    parts = path.split("/")
    if not path or any(p in ("", ".", "..") for p in parts) or path.startswith("-"):
        raise ValueError(f"{path!r} is not a path below the archive")
    return path


def _check(spec: Spec) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", spec.token):
        raise ValueError("The token must be letters and digits")
    if not re.fullmatch(r"\d{8}", spec.date):
        raise ValueError("The date must be YYYYMMDD")
    if not spec.archive.startswith("/") or ".." in spec.archive.split("/"):
        raise ValueError("The archive must be a full path")
    if spec.host is not None and not HOST.match(spec.host):
        raise ValueError(f"{spec.host!r} is not a host")
    _relative(spec.top)
    for entry in spec.entries:
        _relative(entry.job)
        _relative(entry.destination)
        if not entry.destination.startswith(entry.job + "/"):
            raise ValueError(f"{entry.destination!r} is not in its job's folder")
        if entry.source != PC and not entry.source.startswith("/"):
            raise ValueError(f"{entry.source!r} is not a full path")
        if entry.expected != "-" and not SHA256.match(entry.expected):
            raise ValueError("An expected sum must be a SHA-256")
        if spec.host is not None and re.search(r"[][*?]", entry.destination):
            raise ValueError("A name sent to another host may not hold * ? [ or ]")


def _array(name: str, values: list[str], tabs: bool = False) -> str:
    lines = "".join(f"  {_quoted(v, tabs)}\n" for v in values)
    return f"{name}=(\n{lines})\n"


HEAD = """#!/usr/bin/env bash
# Chembook3D archive script: run @RUN@ of the investigation "@NAME@", made @DATE@.
#
# It copies @FILES@ files of @JOBS@ calculation jobs into the archive folder
#   @TARGET@
# in folders sorted as the investigation is, with rsync --ignore-existing, and then compares
# the SHA-256 sum of every source with that of its copy. It never deletes, moves or overwrites
# a file and changes no permissions; it refuses links, and it writes only in the archive
# folder, apart from its report, which goes beside this script and into the archive folder.
# A file already in the archive is left as it is: the same file counts as present, a
# different one as a conflict.
#
# Run it with:  bash <this file>
# When it ends, give its report to Chembook3D (Apply report in the Archive window, or ask the
# panel agent). Deleting the originals is a separate step that only you take.
"""

BODY = r"""
set -euo pipefail
set -o noclobber
umask 022
export LC_ALL=C

HERE=$(cd -P -- "$(dirname -- "$0")" && pwd -P)
NAME=$(basename -- "$0")
STEM=${NAME%.sh}
PC=$HERE/$STEM-pc
COPY=
REMOTE_SUMS='while IFS= read -r -d "" f; do '
REMOTE_SUMS+='if [ -f "$f" ] && [ ! -L "$f" ] && s=$(sha256sum < "$f" 2> /dev/null); then '
REMOTE_SUMS+='echo "${s:0:64}"; else echo -; fi; done'

say() { printf '%s\n' "$*"; }
sum_of() { sha256sum < "$1" | cut -c1-64; }
size_of() { wc -c < "$1" | tr -d ' '; }

# The first name not taken: $1$2, then $1-2$2, $1-3$2, ...
free_name() {
  local n=1 f=$1$2
  while [ -e "$f" ] || [ -L "$f" ]; do
    n=$((n + 1))
    f=$1-$n$2
  done
  printf '%s' "$f"
}

# Make the folders of $1 below the archive one by one; refuse a link or a file on the way.
make_dir() {
  local path=$ROOT rest=$1/ part
  while [ -n "$rest" ]; do
    part=${rest%%/*}
    rest=${rest#*/}
    path=$path/$part
    if [ -L "$path" ]; then
      return 1
    elif [ -d "$path" ]; then
      continue
    elif [ -e "$path" ]; then
      return 1
    else
      mkdir -- "$path" || return 1
    fi
  done
}

# STATUS (empty when it can be copied), SSUM and SIZE of the source $1 that must have sum $2.
check_source() {
  STATUS=
  SSUM=-
  SIZE=-
  if [ -L "$1" ]; then
    STATUS=link
  elif [ ! -e "$1" ]; then
    STATUS=missing
  elif [ ! -f "$1" ]; then
    STATUS=not-file
  elif ! SSUM=$(sum_of "$1") || ! SIZE=$(size_of "$1"); then
    STATUS=failed
    SSUM=-
  elif [ "$2" != - ] && [ "$SSUM" != "$2" ]; then
    STATUS=mismatch
  fi
}

declare -A COUNT=()
PROBLEMS=()
# One line of the report: job, status, source, destination, source sum, copy sum, size.
note() {
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$@" >> "$REPORT"
  COUNT[$2]=$((${COUNT[$2]:-0} + 1))
  case $2 in
    copied | present | ok) ;;
    *) PROBLEMS+=("$2: $4 (from $3)") ;;
  esac
}

for tool in rsync sha256sum; do
  if ! command -v "$tool" > /dev/null; then
    say "$tool is not installed here, so nothing was copied."
    exit 1
  fi
done
if [ -z "$HOST" ]; then
  if ! ROOT=$(cd -P -- "$ARCHIVE" 2> /dev/null && pwd -P); then
    say "The archive folder $ARCHIVE is not there, so nothing was copied."
    exit 1
  fi
fi

REPORT=$(free_name "$HERE/$STEM.report" .tsv)
: > "$REPORT"
printf '# chembook3d-archive-report 1 token=%s run=%s\n' "$TOKEN" "$RUN" >> "$REPORT"
printf '# job\tstatus\tsource\tdestination\tsource sha256\tcopy sha256\tsize\n' >> "$REPORT"
SUFFIX=${REPORT#"$HERE/$STEM.report"}
SUFFIX=${SUFFIX%.tsv}

if [ -z "$HOST" ]; then
  # The archive is a folder this cluster can write.
  for i in "${!DST[@]}"; do
    src=${SRC[$i]}
    rel=${DST[$i]}
    dst=$ROOT/$rel
    CSUM=-
    if [ "$src" = - ]; then
      # Sent from Chembook3D's computer into its place (D315g): only checked here.
      STATUS=
      SSUM=${EXP[$i]}
      SIZE=-
      if [ -L "$dst" ] || { [ -e "$dst" ] && [ ! -f "$dst" ]; }; then
        STATUS=conflict
      elif [ ! -e "$dst" ]; then
        STATUS=missing
      elif ! CSUM=$(sum_of "$dst") || ! SIZE=$(size_of "$dst"); then
        STATUS=failed
        CSUM=-
      elif [ "$CSUM" = "$SSUM" ]; then
        STATUS=present
      else
        STATUS=mismatch
      fi
    else
      check_source "$src" "${EXP[$i]}"
      if [ -z "$STATUS" ]; then
        if ! make_dir "${rel%/*}"; then
          STATUS=blocked
        elif [ -L "$dst" ] || { [ -e "$dst" ] && [ ! -f "$dst" ]; }; then
          STATUS=conflict
        elif [ -e "$dst" ]; then
          if ! CSUM=$(sum_of "$dst"); then
            STATUS=failed
            CSUM=-
          elif [ "$CSUM" = "$SSUM" ]; then
            STATUS=present
          else
            STATUS=conflict
          fi
        elif ! rsync -a --ignore-existing -- "$src" "$dst"; then
          STATUS=failed
        elif [ -L "$dst" ] || [ ! -f "$dst" ] || ! CSUM=$(sum_of "$dst"); then
          STATUS=failed
          CSUM=-
        elif [ "$CSUM" = "$SSUM" ]; then
          STATUS=copied
        else
          STATUS=mismatch
        fi
      fi
    fi
    note "${JOB[$i]}" "$STATUS" "$src" "$rel" "$SSUM" "$CSUM" "$SIZE"
  done
  if make_dir "$TOP"; then
    INDEX_FILE=$(free_name "$ROOT/$TOP/index-$DATE-$RUN" .tsv)
    printf '%s\n' "${INDEX[@]}" > "$INDEX_FILE"
    COPY=$(free_name "$ROOT/$TOP/report-$DATE-$RUN" .tsv)
    cat -- "$REPORT" > "$COPY"
  else
    say "A link or a file is in the way of $ARCHIVE/$TOP: no index or report copy there."
  fi
else
  # The archive is on another host (D315h): its folders are made in one ssh, each file is
  # copied by rsync over ssh, and the copies' sums are read in one ssh at the end.
  declare -A STATE=() SUMS=() SIZES=()
  DIRS=("$ARCHIVE/$TOP")
  for i in "${!DST[@]}"; do
    src=${SRC[$i]}
    if [ "$src" = - ]; then
      src=$PC/${DST[$i]}
    fi
    check_source "$src" "${EXP[$i]}"
    STATE[$i]=$STATUS
    SUMS[$i]=$SSUM
    SIZES[$i]=$SIZE
    if [ -z "$STATUS" ]; then
      DIRS+=("$ARCHIVE/${DST[$i]%/*}")
    fi
  done
  if ! printf '%s\0' "${DIRS[@]}" | ssh -- "$HOST" 'xargs -0 mkdir -p --'; then
    say "The folders could not be made on $HOST, so nothing was copied."
    exit 1
  fi
  ASKED=()
  for i in "${!DST[@]}"; do
    src=${SRC[$i]}
    if [ "$src" = - ]; then
      src=$PC/${DST[$i]}
    fi
    if [ -n "${STATE[$i]}" ]; then
      continue
    elif rsync -a --ignore-existing --protect-args -e ssh -- \
      "$src" "$HOST:$ARCHIVE/${DST[$i]}"; then
      ASKED+=("$i")
    else
      STATE[$i]=failed
    fi
  done
  COPIES=()
  if [ ${#ASKED[@]} -gt 0 ]; then
    mapfile -t COPIES < <(for i in "${ASKED[@]}"; do printf '%s\0' "$ARCHIVE/${DST[$i]}"; done |
      ssh -- "$HOST" "bash -c '$REMOTE_SUMS'" || true)
  fi
  declare -A COPY_SUM=()
  for k in "${!ASKED[@]}"; do
    COPY_SUM[${ASKED[$k]}]=${COPIES[$k]:--}
  done
  for i in "${!DST[@]}"; do
    STATUS=${STATE[$i]}
    CSUM=${COPY_SUM[$i]:--}
    if [ -n "$STATUS" ]; then
      :
    elif [ "$CSUM" = - ]; then
      STATUS=failed
    elif [ "$CSUM" = "${SUMS[$i]}" ]; then
      STATUS=ok
    else
      STATUS=conflict
    fi
    note "${JOB[$i]}" "$STATUS" "${SRC[$i]}" "${DST[$i]}" "${SUMS[$i]}" "$CSUM" "${SIZES[$i]}"
  done
  INDEX_FILE=$(free_name "$HERE/$STEM.index" .tsv)
  printf '%s\n' "${INDEX[@]}" > "$INDEX_FILE"
  if rsync -a --ignore-existing --protect-args -e ssh -- "$INDEX_FILE" \
    "$HOST:$ARCHIVE/$TOP/index-$DATE-$RUN$SUFFIX.tsv"; then
    :
  else
    say "The index could not be copied to $HOST; it is in $INDEX_FILE."
  fi
  if rsync -a --ignore-existing --protect-args -e ssh -- "$REPORT" \
    "$HOST:$ARCHIVE/$TOP/report-$DATE-$RUN$SUFFIX.tsv"; then
    COPY="$HOST:$ARCHIVE/$TOP/report-$DATE-$RUN$SUFFIX.tsv"
  fi
fi

say ""
say "Chembook3D archive, run $RUN: ${#DST[@]} files."
for s in copied present ok conflict mismatch missing link not-file blocked failed; do
  if [ -n "${COUNT[$s]:-}" ]; then
    say "  $s: ${COUNT[$s]}"
  fi
done
if [ ${#PROBLEMS[@]} -gt 0 ]; then
  say ""
  say "Needs a look:"
  for p in "${PROBLEMS[@]}"; do
    say "  $p"
  done
fi
say ""
say "Report: $REPORT"
if [ -n "$COPY" ]; then
  say "Its copy in the archive: $COPY"
fi
if [ -n "$HOST" ] && [ -d "$PC" ]; then
  say "The outputs Chembook3D sent from its computer are in $PC;"
  say "take that folder away yourself once the report is applied."
fi
say "Nothing was deleted, moved or overwritten."
printf '\033]1337;ArchiveReport=%s\007' "$REPORT"
"""


def script(spec: Spec) -> str:
    """The whole script for `spec`; ValueError when a name could not be written safely."""
    _check(spec)
    jobs = {e.job for e in spec.entries}
    target = f"{spec.host}:{spec.archive}" if spec.host else spec.archive
    head = (
        HEAD.replace("@RUN@", str(spec.run))
        .replace("@NAME@", _plain(spec.investigation))
        .replace("@DATE@", f"{spec.date[:4]}-{spec.date[4:6]}-{spec.date[6:]}")
        .replace("@FILES@", str(len(spec.entries)))
        .replace("@JOBS@", str(len(jobs)))
        .replace("@TARGET@", _plain(target))
    )
    index = ["\t".join(INDEX_COLUMNS)] + [
        "\t".join(_CONTROL.sub(" ", value) for value in row) for row in spec.index
    ]
    values = (
        f"TOKEN={_quoted(spec.token)}\n"
        f"RUN={_quoted(str(spec.run))}\n"
        f"DATE={_quoted(spec.date)}\n"
        f"ARCHIVE={_quoted(spec.archive)}\n"
        f"HOST={_quoted(spec.host or '')}\n"
        f"TOP={_quoted(spec.top)}\n"
        "\n"
        "# Each file: its source on this cluster ('-': sent from Chembook3D's computer), where it\n"
        "# goes below the archive folder, the SHA-256 it must have ('-': any) and its job.\n"
        + _array("SRC", [e.source for e in spec.entries])
        + _array("DST", [e.destination for e in spec.entries])
        + _array("EXP", [e.expected for e in spec.entries])
        + _array("JOB", [e.job for e in spec.entries])
        + "# The index of this run: each calculation, its folder and where it was.\n"
        + _array("INDEX", index, tabs=True)
    )
    return head + "\n" + values + BODY
