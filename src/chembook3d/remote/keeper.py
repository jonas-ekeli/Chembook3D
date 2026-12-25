"""The keeper (D122): a small background process on 127.0.0.1 that holds the SSH connections
to servers such as Saga and one shell on each, so they outlive the app. The app starts it at
the first login (`client.py`) and finds it again after a restart through `remote/keeper.json`
in the config folder, which names its port and a random token and is readable by the user only.

The login answers the server's own prompts (keyboard-interactive or password authentication)
with what the user types in the app. The answers are passed on once and kept nowhere: not on
disk, not in the log. A refused login is reported and never tried again (Sigma2 blocks
addresses that keep failing); a prompt the server repeats after it was answered counts as
refused. SSH keys and agents are not tried (A69).

Protocol: one JSON object per line over TCP. A client's first line carries the token and the
operation; the keeper answers with one line and closes, except for `attach`, which streams a
shell's output and takes its input until either side closes.
"""

import argparse
import asyncio
import base64
import codecs
import contextlib
import hmac
import json
import logging
import os
import posixpath
import re
import secrets
import sys
import tempfile
import time
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

import asyncssh

from chembook3d import settings
from chembook3d.remote import saga_access
from chembook3d.remote.job_pilot import LOCAL_WORK, SUBSYSTEM


def _download_destination(folder: Path, name: str) -> Path:
    """Keep a remote POSIX basename safe when the local filesystem is Windows too."""
    reserved = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
        f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "123456789¹²³"
    }
    if (
        not name
        or name in (".", "..")
        or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in name)
        or name.endswith((".", " "))
        or name.split(".", 1)[0].rstrip(" .").upper() in reserved
    ):
        raise OSError("This remote file name cannot be copied safely on this computer.")
    destination = folder.resolve()
    local = destination / name
    if local.resolve().parent != destination:
        raise OSError("The local destination is outside the download folder.")
    return local


# 2: X11 forwarding (D123a); 3: the `inspect` command (D123c); 4: `read`, and `within` on `list`
# and `download`, for Claude reading files (D124); 5: `write` and `writes`, Claude writing new
# files once the user allows it (D126); 6: the files one `inspect` names go to the app as one
# list (D129); 7: the `scans` command opening the scan editor, and `upload` taking the next free
# name instead of replacing (D138); 8: named job helper subsystem on a loopback pilot server
# (D266); 9: `watch` requests that leave the idle time as it was (D272g); 10: the standing budget
# and Stop of unattended Saga node jobs (D272b); 11: relaxed scans of a Saga node request (D277);
# 12: node jobs with the operator's job settings, checked against bounds (D278); 13: node
# previews name the input builder (D279); 14: node previews checked by the layout rule (D279d);
# 15: node parents freeze one to four coordinates, `freeze` in place of `freeze_distance` (D302);
# 16: a running node job's output read (node_progress) and its signed snapshot, and a scan top
# from that snapshot (D303c-d); 17: a signed stop to salvage (salvage_node), and a scan's top or
# continuation from its salvage snapshot (D303e); 18: a TS child from a structure the agent
# chose, as the person approved it (prepare_node_ts_structure, D303b); 19: a failure report
# names the time-limit copy of a wall-time stop and a scan's top in it, and a scan top reads
# that copy (A220); 20: the person's signed Pause and Resume of every Saga submission
# (saga_node_pause, D312e); 21: the archive script's `ArchiveReport` report, `link` on listed
# links, and `place`, a file from this computer created as a new file with new folders (D315);
# 22: node preparations and jobs name the acting computer and investigation (`lease`), and the
# Saga lease's Take over, renewal, Hand over, status and attempt list (saga_node_lease, D320c-d);
# 23: a node job's status with Slurm's state when asked for, and the failure class node_failure
# (D337)
PROTOCOL = 23
KEEPER_FILE = "keeper.json"
KNOWN_HOSTS = "known_hosts"
LOG_FILE = "keeper.log"
LINE_LIMIT = 16 * 1024 * 1024  # longest line of the protocol (a shell's kept output)
TERM = "xterm-256color"

# A69 defaults.
KEEPALIVE_INTERVAL = 60  # seconds between keepalives
KEEPALIVE_MISSES = 3  # unanswered keepalives before the connection counts as lost
# Log out after the app's `idle_hours` (D278e, 1-72 h, by default 24 so a login lasts through a
# day-long Saga job the watcher follows, A69) with nothing typed and no file copied.
HOUR = 3600
PROMPT_WAIT = 300  # give up a login left at a prompt this long
OUTPUT_KEEP = 1_000_000  # characters of a shell's output kept to show again
CONNECT_TIMEOUT = 30
EVENT_WAIT = 60  # an operation waits this long for the login's next step, then says "waiting"
EMPTY_GRACE = 60  # the keeper ends this long after its last connection and login are gone
WATCH_EVERY = 5

# The shell (D122d): bash run as an SSH login runs it (the system's and the user's login
# files), plus a prompt hook reporting the current directory after each command with an OSC
# 1337 CurrentDir sequence, which terminals that do not know it ignore, and an `inspect FILE`
# command asking the app to open files in its Inspect window with an OSC 1337 Inspect sequence
# (D123c), and a `scans FILE` command opening them in the scan editor with a Scans sequence
# (D138). One line without "!", so a login shell other than bash (tcsh) passes it on unchanged.
RC = (
    "[ -r /etc/profile ] && . /etc/profile; "
    "if [ -r ~/.bash_profile ]; then . ~/.bash_profile; "
    "elif [ -r ~/.bash_login ]; then . ~/.bash_login; "
    "elif [ -r ~/.profile ]; then . ~/.profile; fi; "
    "__chembook3d_cwd() { printf '\\033]1337;CurrentDir=%s\\007' \"$PWD\"; }; "
    'PROMPT_COMMAND="__chembook3d_cwd${PROMPT_COMMAND:+;$PROMPT_COMMAND}"; '
    "inspect() { "
    '[ $# -gt 0 ] || { echo "usage: inspect FILE... (opens the files in Chembook3D, '
    'e.g. inspect *.log)" >&2; return 2; }; '
    'local f; for f in "$@"; do '
    "if [ -f \"$f\" ]; then printf '\\033]1337;Inspect=%s\\007' "
    '"$(cd "$(dirname -- "$f")" && pwd)/$(basename -- "$f")"; '
    'elif [ -d "$f" ]; then echo "inspect: $f: is a folder" >&2; '
    'else echo "inspect: $f: no such file" >&2; fi; done; }; '
    "scans() { "
    '[ $# -gt 0 ] || { echo "usage: scans FILE... (opens the scans in the Chembook3D scan '
    'editor, e.g. scans *scan*.log)" >&2; return 2; }; '
    'local f; for f in "$@"; do '
    "if [ -f \"$f\" ]; then printf '\\033]1337;Scans=%s\\007' "
    '"$(cd "$(dirname -- "$f")" && pwd)/$(basename -- "$f")"; '
    'elif [ -d "$f" ]; then echo "scans: $f: is a folder" >&2; '
    'else echo "scans: $f: no such file" >&2; fi; done; }'
)
# A report naming a file, and its message. D315b: the archive script (services/archive_script.py)
# ends by naming its report, as `inspect` names a file.
ASKED = {"Inspect": "inspect", "Scans": "scans", "ArchiveReport": "archive_report"}
REPORT_MARK = "\x1b]1337;"  # CurrentDir=<path>, Inspect=<path> or Scans=<path>, ended by BEL
# D129: the files one `inspect` (or `scans`, D138) command names go to the app together when the
# prompt comes back, or after this many seconds without a new one (a command run without a
# prompt after it)
INSPECT_WAIT = 1.0
FALLBACK_WINDOW = 5.0  # a tracked shell ending this soon with "not found" falls back (A69)
MAX_LISTED = 2000  # entries of a directory listed for "Import from here"
MAX_UPLOAD = 10 * 1024**2  # bytes of one file sent to a server; a structure is a few kB
SEND_NAME = re.compile(r"^[^/\x00-\x1f\x7f]{1,255}\Z")  # a file name the keeper writes
MAX_DOWNLOAD = 2 * 1024**3  # bytes copied down in one import (A69)
MAX_PLACED = 2 * 1024**3  # bytes of one file `place` sends (D315g: an output of this computer)
PLACE_DEPTH = 24  # folders below the root `place` may make (sub-investigations nest)
PLACE_CHUNK = 1024**2
COPY_WAIT = 3600  # seconds the app waits for a copy
MAX_READ = 1024**2  # bytes of a file one `read` returns (D124)
# A72: what Claude may write once the user allows it (D126)
MAX_WRITE = 1024**2  # bytes of one file
MAX_WRITTEN = 200  # files written in one login
MAX_DEPTH = 8  # folders below the current directory
# No hidden names. `\Z`, since `$` also matches before a line break that ends the name.
WRITE_PART = re.compile(r"^[^./\x00-\x1f\x7f][^/\x00-\x1f\x7f]{0,254}\Z")
BROKEN_TEXT = "The text or a name in it holds half of a character (a lone surrogate). Remove it."
SAGA_NOT_CONNECTED = "Connect to the enrolled Saga server in the HPC tab."
WRITE_MODE = 0o644  # never executable
PILOT_GEOMETRIES = LOCAL_WORK + "/geometries"  # all Claude may write on the local pilot
# X11 forwarding (D123a): a display as DISPLAY names one, [host]:number[.screen]; the X server
# listens on TCP port 6000 + number, or on a local socket when there is no host (Linux).
X11_DISPLAY = re.compile(
    r"^(?:[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|\[[0-9A-Fa-f:.]{2,45}\])?:\d{1,2}(?:\.\d{1,2})?$"
)
X11_BASE_PORT = 6000
X11_CHECK_WAIT = 1.0  # seconds to wait for the X server to answer

log = logging.getLogger("chembook3d.keeper")


def _quote(text: str) -> str:
    return "'" + text.replace("'", "'\"'\"'") + "'"


SHELL_COMMAND = (
    "exec bash -c "
    + _quote('exec bash --rcfile <(printf "%s\\n" "$1") -i')
    + " chembook3d "
    + _quote(RC)
)


def host_pattern(host: str, port: int) -> str:
    """How known_hosts names a host: the bare name on port 22, else [host]:port."""
    return host if port == 22 else f"[{host}]:{port}"


def clean_display(value: object) -> str | None:
    """An X11 display to forward to, or None (off or not a display)."""
    if isinstance(value, str) and X11_DISPLAY.match(value.strip()):
        return value.strip()
    return None


async def x11_answers(display: str) -> bool:
    """Something answers on the X server's port (Xming on localhost:0.0), checked by connecting
    and closing again. Windows opened through the forwarding connect on their own each time, so
    an X server started later still works."""
    host, _, number = display.rpartition(":")
    number = number.split(".")[0]
    host = host.strip("[]")
    try:
        if host in ("", "unix"):
            if sys.platform == "win32":
                return False
            opening = asyncio.open_unix_connection(f"/tmp/.X11-unix/X{number}")
        else:
            opening = asyncio.open_connection(host, X11_BASE_PORT + int(number))
        _, writer = await asyncio.wait_for(opening, X11_CHECK_WAIT)
    except (OSError, TimeoutError, ValueError):
        return False
    writer.close()
    with contextlib.suppress(OSError, ConnectionError):
        await writer.wait_closed()
    return True


def clean_server(data: object) -> dict | None:
    """The server a login is for, as the app sends it, or None."""
    if not isinstance(data, dict):
        return None
    server = {
        "id": data.get("id"),
        "name": data.get("name"),
        "host": data.get("host"),
        "port": data.get("port"),
        "username": data.get("username"),
    }
    if not all(
        isinstance(server[key], str) and server[key] for key in ("id", "name", "host", "username")
    ):
        return None
    port = server["port"]
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        return None
    return server


# ---------- a shell and what it printed ----------


class Shell:
    """One interactive shell on a server: its recent output, its current directory and the
    terminals attached to it."""

    def __init__(self, process: asyncssh.SSHClientProcess, tracked: bool, x11: str | None = None):
        self.process = process
        self.tracked = tracked  # the current directory is reported (D122d)
        self.x11 = x11  # the X11 display its windows are forwarded to (D123a)
        self.started = time.monotonic()
        self.chunks: deque[str] = deque()
        self.kept = 0
        self.cwd: str | None = None
        self.viewers: set[asyncio.Queue] = set()
        self.ended: str | None = None  # why it ended
        self._carry = ""
        # files the running command asked to inspect (D129) or open as scans (D138), in order
        self._asked: dict[str, list[str]] = {}
        self._inspect_timer: asyncio.TimerHandle | None = None
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def feed(self, data: bytes) -> None:
        text = self._decoder.decode(data)
        if not text:
            return
        reports = self._track(text)
        self.chunks.append(text)
        self.kept += len(text)
        while self.kept > OUTPUT_KEEP and len(self.chunks) > 1:
            self.kept -= len(self.chunks.popleft())
        self._send({"type": "output", "data": text})
        for key, value in reports:
            if key == "CurrentDir":
                # The prompt is back: the command that named files to inspect has ended.
                self._send_inspect()
                if value != self.cwd:
                    self.cwd = value
                    self._send({"type": "cwd", "path": value})
            elif key in ASKED and value.startswith("/"):
                self._asked.setdefault(ASKED[key], []).append(value)
        if self._asked:
            if self._inspect_timer is not None:
                self._inspect_timer.cancel()
            with contextlib.suppress(RuntimeError):  # no loop: the prompt sends them
                loop = asyncio.get_running_loop()
                self._inspect_timer = loop.call_later(INSPECT_WAIT, self._send_inspect)

    def _send_inspect(self) -> None:
        """Ask the app to inspect the files the last command named, as one list in order
        (D129), or to open them in the scan editor (D138)."""
        if self._inspect_timer is not None:
            self._inspect_timer.cancel()
            self._inspect_timer = None
        asked, self._asked = self._asked, {}
        for kind, paths in asked.items():
            self._send({"type": kind, "paths": paths})

    def _track(self, text: str) -> list[tuple[str, str]]:
        """The reports in `text` (current directory, files to inspect) in order, joined to
        what an earlier piece cut short."""
        scan = self._carry + text
        found: list[tuple[str, str]] = []
        position = 0
        while True:
            start = scan.find(REPORT_MARK, position)
            if start < 0:
                # The start of a report may be split off at the end.
                tail = scan[max(position, len(scan) - len(REPORT_MARK) + 1) :]
                escape = tail.find("\x1b")
                self._carry = tail[escape:] if escape >= 0 else ""
                return found
            end = scan.find("\x07", start + len(REPORT_MARK))
            if end < 0:
                self._carry = scan[start:] if len(scan) - start <= 8192 else ""
                return found
            key, _, value = scan[start + len(REPORT_MARK) : end].partition("=")
            found.append((key, value))
            position = end + 1

    def replay(self) -> str:
        return "".join(self.chunks)

    def write(self, text: str) -> None:
        if self.ended is None:
            with contextlib.suppress(OSError, asyncssh.Error, BrokenPipeError):
                self.process.stdin.write(text.encode("utf-8", errors="replace"))

    def resize(self, rows: int, cols: int) -> None:
        if self.ended is None:
            with contextlib.suppress(OSError, asyncssh.Error):
                self.process.change_terminal_size(max(10, min(cols, 1000)), max(2, min(rows, 500)))

    def end(self, message: str) -> None:
        if self.ended is not None:
            return
        self.ended = message
        self._send_inspect()
        self._send({"type": "exit", "message": message})

    def _send(self, message: dict) -> None:
        for queue in self.viewers:
            queue.put_nowait(message)


# D272g, D312d: set while the keeper handles a request marked `watch` (the app's Saga watcher,
# or anything the agent asked). Each connection is handled in its own task, so the mark covers
# only that request, and the person's use of the same login meanwhile still counts.
_QUIET: ContextVar[bool] = ContextVar("keeper_quiet", default=False)


def _use(session: "Session") -> None:
    """The login was used now (A69 idle time), unless the request is quiet."""
    if not _QUIET.get():
        session.used = time.monotonic()


@dataclass
class Session:
    server: dict
    conn: asyncssh.SSHClientConnection
    since: float  # time.time() of the login
    used: float  # time.monotonic() of the last input or file copy (A69 idle time)
    shell: Shell | None = None
    closing: str | None = None  # why the keeper is closing it
    sftp: asyncssh.SFTPClient | None = None
    x11: str | None = None  # the X11 display the next shell forwards to (D123a)
    writes: bool = False  # D126: the user let Claude write new files; off at every login
    pilot_scope: bool = False
    saga_work: str | None = None
    written: list[dict] = field(default_factory=list)  # what Claude wrote in this login
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def files(self) -> asyncssh.SFTPClient:
        """The SFTP client on this connection, opened the first time it is needed."""
        if self.sftp is None:
            self.sftp = await self.conn.start_sftp_client()
        return self.sftp


# ---------- a login ----------


@dataclass
class Login:
    keeper: "Keeper"
    server: dict
    rows: int
    cols: int
    x11: str | None = None
    id: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    events: asyncio.Queue = field(default_factory=asyncio.Queue)
    answers: asyncio.Queue = field(default_factory=asyncio.Queue)
    seen: set = field(default_factory=set)
    answered: int = 0
    refused: bool = False
    banner: str = ""
    host_key: asyncssh.SSHKey | None = None
    changed: bool = False
    task: asyncio.Task | None = None

    def start(self) -> None:
        self.host_key = None
        self.changed = False
        self.task = asyncio.create_task(self._run())

    async def next(self) -> dict:
        try:
            return await asyncio.wait_for(self.events.get(), EVENT_WAIT)
        except TimeoutError:
            return {"ok": True, "kind": "waiting", "login": self.id}

    async def ask(
        self, name: str, instructions: str, prompts: list[tuple[str, bool]]
    ) -> list[str] | None:
        """The user's answers to the server's prompts, or None to give up."""
        key = tuple(prompts)
        if key in self.seen:
            # The server asks again what was answered: it refused the answers. The app never
            # answers twice by itself (D122b).
            self.refused = True
            return None
        self.seen.add(key)
        self.events.put_nowait(
            {
                "ok": True,
                "kind": "prompts",
                "login": self.id,
                "name": name,
                "instructions": instructions,
                "banner": self.banner,
                "prompts": [{"text": text, "echo": bool(echo)} for text, echo in prompts],
            }
        )
        self.banner = ""
        try:
            answers = await asyncio.wait_for(self.answers.get(), PROMPT_WAIT)
        except TimeoutError:
            answers = None
        if not isinstance(answers, list) or len(answers) != len(prompts):
            return None
        self.answered += 1
        return answers

    def _event(self, kind: str, **fields) -> None:
        self.events.put_nowait({"ok": True, "kind": kind, "login": self.id, **fields})

    async def _run(self) -> None:
        keeper, server = self.keeper, self.server
        host, port = server["host"], server["port"]
        pending = False
        conn = None
        try:
            conn, client = await asyncssh.create_connection(
                lambda: _Client(keeper, self),
                host,
                port,
                username=server["username"],
                known_hosts=keeper.known_hosts,
                config=None,  # the user's ~/.ssh/config is not read; the app's settings rule
                client_keys=None,  # A69: no keys, so one login is one password-and-code try
                agent_path=None,
                preferred_auth="keyboard-interactive,password",
                keepalive_interval=KEEPALIVE_INTERVAL,
                keepalive_count_max=KEEPALIVE_MISSES,
                connect_timeout=CONNECT_TIMEOUT,
                login_timeout=PROMPT_WAIT * 3,
            )
            session = Session(
                server=server, conn=conn, since=time.time(), used=time.monotonic(), x11=self.x11
            )
            client.session = session
            await keeper.open_shell(session, self.rows, self.cols)
            keeper.add(session)
            conn = None
            log.info("logged in to %s as %s", host, server["username"])
            self._event("connected")
        except asyncssh.HostKeyNotVerifiable:
            if self.host_key is not None and not self.changed:
                pending = True
                self._event(
                    "host_key",
                    host=host,
                    port=port,
                    algorithm=self.host_key.get_algorithm(),
                    fingerprint=self.host_key.get_fingerprint("sha256"),
                )
            else:
                self._event(
                    "failed",
                    message=f"The host key of {host} is not the one trusted before. This can mean "
                    "the server was reinstalled, or that someone is in the middle of the "
                    "connection. Check the key with the server's administrators; the app will "
                    "not connect until the old key is removed from known_hosts.",
                )
        except asyncssh.PermissionDenied:
            log.info("login to %s refused", host)
            if self.answered or self.refused:
                message = (
                    f"{host} refused the login. Check the password and the code, then log in "
                    "again; the app does not try again by itself."
                )
            else:
                message = f"The login to {host} stopped before it was finished."
            self._event("failed", message=message)
        except asyncio.CancelledError:
            raise
        except (OSError, asyncssh.Error, TimeoutError, ValueError) as exc:
            log.info("could not connect to %s: %s", host, type(exc).__name__)
            self._event("failed", message=f"Could not connect to {host}: {_reason(exc)}")
        finally:
            if conn is not None:
                conn.close()
            if not pending:
                keeper.logins.pop(self.id, None)

    def trust(self) -> None:
        """Save the unknown host key the user accepted, and connect again."""
        if self.host_key is None or self.changed:
            raise ValueError("No new host key to trust.")
        self.keeper.trust(self.server["host"], self.server["port"], self.host_key)
        self.start()

    def cancel(self) -> None:
        if self.task is not None:
            self.task.cancel()
        self.keeper.logins.pop(self.id, None)


def _reason(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "no answer in time."
    if isinstance(exc, asyncssh.DisconnectError):
        return exc.reason or type(exc).__name__
    return str(exc) or type(exc).__name__


class Outside(ValueError):
    """D124: a path Claude may not read: outside the shell's current directory, or no directory
    reported yet."""


async def refresh_saga_scope(session: Session) -> None:
    try:
        root = await saga_access.enrolled_root(await session.files(), session.server["username"])
    except ValueError as exc:
        raise Outside(str(exc)) from exc
    if session.saga_work is not None and root != session.saga_work:
        raise Outside("The Saga file policy changed; reconnect before using agent file tools.")
    session.saga_work = root


def _bare_xyz(path: str) -> bool:
    """D290: a file name alone, ending in .xyz, which the agent means for the geometries
    folder of the enrolled Saga pilot."""
    return (
        "/" not in path and "\\" not in path and path.endswith(".xyz") and not path.startswith(".")
    )


def _saga_path(session: Session, path: object) -> str:
    """Translate terminal-relative names for the helper, which opens the path on Saga."""
    if session.shell is None or not session.shell.cwd or not session.shell.cwd.startswith("/"):
        raise Outside("The terminal has not reported its current directory.")
    if path is not None and not isinstance(path, str):
        raise Outside("The path must be text.")
    target = posixpath.join(session.shell.cwd, path or ".")
    if ".." in target.split("/"):
        raise Outside("Use a path inside the enrolled directory without '..'.")
    target = posixpath.normpath(target)
    root = session.saga_work
    if root is None:
        raise Outside("This path is outside the pilot's approved results directory.")
    if target != root and not target.startswith(root + "/"):
        raise Outside(
            f"{target} is outside the enrolled Saga pilot directory {root}. Use full paths "
            f"inside it; new XYZ files go in {root}/geometries."
        )
    return target


async def within(session: Session, sftp: asyncssh.SFTPClient, path: object) -> str:
    """D124: the full path `path` names (relative to the shell's current directory, symlinks
    followed by the server's realpath), refused unless it is that directory or below it."""
    shell = session.shell
    if shell is None or not shell.cwd:
        raise Outside(
            f"The {session.server['name']} terminal has not reported its current directory, so "
            "no file can be read there."
        )
    if path is not None and not isinstance(path, str):
        raise Outside("The path must be text.")
    if session.pilot_scope:
        approved = LOCAL_WORK
        base = await sftp.realpath(approved)
        target = await sftp.realpath(posixpath.join(shell.cwd, path or "."))
        if base != approved or (target != base and not target.startswith(base + "/")):
            raise Outside("This path is outside the pilot's approved results directory.")
        return target
    root = await sftp.realpath(shell.cwd)
    target = await sftp.realpath(posixpath.join(shell.cwd, path or "."))
    if target != root and not target.startswith(root.rstrip("/") + "/"):
        raise Outside(
            f"{target} is outside the terminal's current directory {root}; only that directory "
            "and the ones below it can be read. The user can cd there in the "
            f"{session.server['name']} tab."
        )
    return target


async def _taken(sftp: asyncssh.SFTPClient, path: str) -> bool:
    """Something is at `path`: a file, a directory or a link, even one leading nowhere."""
    try:
        await sftp.lstat(path)
    except asyncssh.SFTPNoSuchFile:
        return False
    return True


async def _free(sftp: asyncssh.SFTPClient, path: str) -> str | None:
    """D126: the first free name for a copy of `path`: name_v2.ext, name_v3.ext, ..."""
    folder, name = posixpath.split(path)
    stem, ext = posixpath.splitext(name)
    match = re.fullmatch(r"(.*)_v(\d+)", stem)
    start = 2
    if match:
        stem, start = match[1], int(match[2]) + 1
    for number in range(start, start + 100):
        candidate = posixpath.join(folder, f"{stem}_v{number}{ext}")
        if not await _taken(sftp, candidate):
            return candidate
    return None


# ---------- writing a file for Claude (D126), the steps of `Keeper._write` ----------


class WriteRefused(Exception):
    """Claude may not write this file; the message says why. A path that leads outside the
    directory Claude may write in is `Outside` instead."""


async def _check_in_pilot_geometries(sftp: asyncssh.SFTPClient, path: str) -> None:
    """Refuse a full path on the pilot server that is not below its geometries directory: Claude
    creates files only there, even if the user moves the terminal."""
    if await sftp.realpath(PILOT_GEOMETRIES) != PILOT_GEOMETRIES:
        raise Outside("Invalid pilot geometry directory.")
    if not path.startswith(PILOT_GEOMETRIES + "/"):
        raise Outside("Agent file creation on the pilot is limited to its geometries directory.")


def _relative_to(path: str, roots: list[str]) -> str | None:
    """The part of `path` below the first of `roots` it is in, or None when it is in none. A
    path that does not start with "/" is relative already."""
    if not path.startswith("/"):
        return path
    for root in roots:
        if path.startswith(root + "/"):
            return path[len(root) + 1 :]
    return None


def _utf8(text: str) -> bytes | None:
    """The text as a file holds it; None when it holds half of a character (a lone surrogate),
    which no file can."""
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        return None


def _names_to_write(relative: str) -> list[str]:
    """The folders on the way and the file name that `relative` consists of, each one a name
    Claude may write."""
    names = [name for name in relative.split("/") if name not in ("", ".")]
    if not names or len(names) > MAX_DEPTH + 1:
        raise WriteRefused("Name a file in the current directory or below it.")
    for name in names:
        if name == "..":
            raise Outside("Claude writes only in the terminal's current directory and below.")
        if not WRITE_PART.match(name) or len(name.encode("utf-8")) > 255:
            raise WriteRefused(
                f'"{name}" is not a name Claude may write: no names starting '
                "with a dot, no control characters."
            )
    return names


async def _make_folders(
    sftp: asyncssh.SFTPClient, root: str, names: list[str]
) -> tuple[str, list[str]]:
    """Go down from `root` through the folders `names`, making those that are missing. Returns
    the full path of the last one, links followed, and the folders made."""
    folder = root
    made: list[str] = []
    for name in names:
        step = posixpath.join(folder, name)
        try:
            attrs = await sftp.stat(step)
        except asyncssh.SFTPNoSuchFile:
            await sftp.mkdir(step)  # refused by the server if it appeared meanwhile
            made.append(step)
            folder = step
            continue
        if attrs.type != asyncssh.FILEXFER_TYPE_DIRECTORY:
            raise WriteRefused(f"{step} is a file, not a directory.")
        folder = await sftp.realpath(step)
        if folder != root and not folder.startswith(root.rstrip("/") + "/"):
            raise Outside(f"{step} leads outside the terminal's current directory {root}.")
    return folder, made


async def _create_file(sftp: asyncssh.SFTPClient, target: str, data: bytes) -> bool:
    """Create `target` with `data`, or return False when something is there already, also when it
    appeared after the check: the exclusive create ("x") then fails."""
    if await _taken(sftp, target):
        return False
    try:
        attrs = asyncssh.SFTPAttrs(permissions=WRITE_MODE)
        async with sftp.open(target, "xb", attrs) as handle:
            await handle.write(data)
    except asyncssh.SFTPFailure:
        if await _taken(sftp, target):
            return False
        raise
    return True


# ---------- the fields of a Saga node message ----------


def _wrong_node_fields(op: str, msg: dict) -> str | None:
    """What is wrong with the fields of a Saga node message, or None when it has exactly those
    its operation takes."""
    fields = {"op", "token", "server", "target"}
    if op == "saga_node_budget":  # D272b: of the whole pilot, so it carries no request
        return None if msg.keys() == fields else "Invalid fields for the Saga budget."
    fields.add("request")
    if op in {"saga_prepare_node", "saga_node_job"}:
        fields.add("lease")
        try:
            saga_access.check_by(msg.get("lease"))
        except ValueError as exc:
            return str(exc)
    if op == "saga_node_job":
        fields.update(("key_id", "directory"))
    if op == "saga_node_pause":  # D312e: of the whole account, so it names no attempt
        allowed = [{"operation": operation} for operation in saga_access.PAUSE_OPERATIONS]
        if msg.keys() != fields or msg["request"] not in allowed:
            return "Invalid fields for the Saga pause."
    if msg.keys() != fields or not isinstance(msg["request"], dict):
        return "Invalid fields for the Saga node request."
    return None


# ---------- the connection ----------


class _Client(asyncssh.SSHClient):
    def __init__(self, keeper: "Keeper", login: Login):
        self._keeper = keeper
        self._login = login
        self.session: Session | None = None

    def validate_host_public_key(
        self, host: str, addr: str, port: int, key: asyncssh.SSHKey
    ) -> bool:
        # Called only for a key known_hosts does not list for this host.
        self._login.host_key = key
        self._login.changed = self._keeper.knows(host, addr, port)
        return False

    def auth_banner_received(self, msg: str, lang: str) -> None:
        self._login.banner += msg

    def kbdint_auth_requested(self) -> str | None:
        return ""  # the server picks what to ask

    async def kbdint_challenge_received(self, name, instructions, lang, prompts):
        if not prompts:
            return []
        return await self._login.ask(name, instructions, list(prompts))

    async def password_auth_requested(self) -> str | None:
        if self._login.answered or self._login.refused:
            return None  # one try only: the answers were given once already
        answers = await self._login.ask("", "", [("Password:", False)])
        return answers[0] if answers else None

    def connection_lost(self, exc: Exception | None) -> None:
        if self.session is not None:
            self._keeper.dropped(self.session, exc)


# ---------- the keeper ----------


class Keeper:
    def __init__(self, folder: Path, grace: float = EMPTY_GRACE, idle: float | None = None):
        self.folder = folder
        self.grace = grace
        self.idle = idle  # seconds; None reads the app's setting at each check (D278e)
        self.token = secrets.token_urlsafe(32)
        self.sessions: dict[str, Session] = {}
        self.logins: dict[str, Login] = {}
        self.lost: dict[str, str] = {}  # server id → why its connection ended
        self.stopping = asyncio.Event()
        self.handlers: set[asyncio.Task] = set()  # open connections from the app

    # known hosts (D122b)

    def _host_lists(self) -> list[asyncssh.SSHKnownHosts]:
        lists = []
        for path in (Path.home() / ".ssh" / "known_hosts", self.folder / KNOWN_HOSTS):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            known = asyncssh.SSHKnownHosts()
            for line in text.splitlines():
                with contextlib.suppress(ValueError, asyncssh.KeyImportError):
                    known.load(line + "\n")
            lists.append(known)
        return lists

    def known_hosts(self, host: str, addr: str, port: int | None):
        keys: list = []
        cas: list = []
        revoked: list = []
        for known in self._host_lists():
            found = known.match(host, addr, port)
            keys.extend(found[0])
            cas.extend(found[1])
            revoked.extend(found[2])
        return keys, cas, revoked

    def knows(self, host: str, addr: str, port: int | None) -> bool:
        keys, cas, _ = self.known_hosts(host, addr, port)
        return bool(keys or cas)

    def trust(self, host: str, port: int, key: asyncssh.SSHKey) -> None:
        line = (
            host_pattern(host, port)
            + " "
            + " ".join(key.export_public_key("openssh").decode().split()[:2])
        )
        path = self.folder / KNOWN_HOSTS
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
        log.info("trusted the %s host key of %s", key.get_algorithm(), host_pattern(host, port))

    # sessions

    def add(self, session: Session) -> None:
        old = self.sessions.get(session.server["id"])
        if old is not None:
            self.close(old, "Logged in again.")
        self.sessions[session.server["id"]] = session
        self.lost.pop(session.server["id"], None)

    def close(self, session: Session, message: str) -> None:
        session.closing = message
        if self.sessions.get(session.server["id"]) is session:
            del self.sessions[session.server["id"]]
        if session.shell is not None:
            session.shell.end(message)
        session.conn.close()

    def dropped(self, session: Session, exc: Exception | None) -> None:
        if session.closing is not None:
            return
        name = session.server["name"]
        message = (
            f"The connection to {name} was lost"
            + (f" ({_reason(exc)})" if exc else "")
            + ". Log in again."
        )
        log.info("connection to %s lost", session.server["host"])
        session.closing = message
        if self.sessions.get(session.server["id"]) is session:
            del self.sessions[session.server["id"]]
        self.lost[session.server["id"]] = message
        if session.shell is not None:
            session.shell.end(message)

    async def open_shell(
        self, session: Session, rows: int, cols: int, tracked: bool = True
    ) -> None:
        previous = session.shell
        if previous is not None and previous.ended is None:
            # A new shell in place of one still running (D123a: X11 turned on or off). Its
            # channel is closed first, so the connection lets go of its X11 display.
            previous.end("A new shell was started.")
            previous.process.close()
            with contextlib.suppress(OSError, asyncssh.Error, TimeoutError):
                await asyncio.wait_for(previous.process.wait_closed(), 5)
        x11 = session.x11
        forwarding: dict = {}
        if x11 is not None:
            # A server refusing X11 still gives the shell, without windows (D123a).
            forwarding = {"x11_forwarding": "ignore_failure", "x11_display": x11}
        process = await session.conn.create_process(
            SHELL_COMMAND if tracked else None,
            term_type=TERM,
            term_size=(max(10, cols), max(2, rows)),
            encoding=None,
            stderr=asyncssh.STDOUT,
            **forwarding,
        )
        shell = Shell(process, tracked, x11)
        session.shell = shell
        asyncio.create_task(self._pump(session, shell, rows, cols))

    async def _pump(self, session: Session, shell: Shell, rows: int, cols: int) -> None:
        with contextlib.suppress(OSError, asyncssh.Error, asyncio.IncompleteReadError):
            while True:
                data = await shell.process.stdout.read(65536)
                if not data:
                    break
                shell.feed(data)
        if session.closing is not None:
            return
        with contextlib.suppress(OSError, asyncssh.Error, TimeoutError):
            await asyncio.wait_for(shell.process.wait_closed(), 5)
        status = shell.process.exit_status
        if (
            shell.tracked
            and shell.cwd is None
            and status in (126, 127)
            and time.monotonic() - shell.started < FALLBACK_WINDOW
        ):
            # No bash there: the login shell, without the current directory (A69).
            output = shell.replay()
            try:
                await self.open_shell(session, rows, cols, tracked=False)
            except (OSError, asyncssh.Error):
                shell.end("The shell on the server could not be started.")
                return
            if session.shell is not None and output:
                session.shell.feed(output.encode("utf-8"))
            return
        shell.end("The shell on the server has ended. Start a new one, or log out.")

    # what the app asks

    async def quietly(self, op: str, msg: dict) -> dict:
        """D272g, D312d: a request marked `watch` (the app's Saga watcher reading a job's
        status, or any request the agent made) does not count as use of the login, so the idle
        time (A69) is left as it was."""
        if msg.pop("watch", None) is not True:
            return await self.dispatch(op, msg)
        token = _QUIET.set(True)
        try:
            return await self.dispatch(op, msg)
        finally:
            _QUIET.reset(token)

    async def _answer(self, op: str, msg: dict) -> dict:
        """The reply to one request, also when a name in it cannot be sent to the server. A
        refusal says that the connection was not the problem, unless what refused said it was
        (`lost`, D342)."""
        try:
            reply = await self.quietly(op, msg)
        except UnicodeEncodeError:
            reply = {"ok": False, "error": BROKEN_TEXT}
        return reply if reply.get("ok") else {"lost": False, **reply}

    async def dispatch(self, op: str, msg: dict) -> dict:
        """Do what one message of the app asks and return the reply. `_OPERATIONS`, below the
        methods, names the one that answers each operation; each is given the operation too,
        since some answer several."""
        answer = self._OPERATIONS.get(op)
        if answer is None:
            return {"ok": False, "error": f"Unknown operation {op!r}."}
        return await answer(self, op, msg)

    def _session(self, msg: dict) -> Session | None:
        """The login on the server the message names, or None when there is none."""
        return self.sessions.get(str(msg.get("server")))

    async def _ping(self, op: str, msg: dict) -> dict:
        return {
            "ok": True,
            "protocol": PROTOCOL,
            "pid": os.getpid(),
            "saga_file_operations": True,
        }

    async def _report_status(self, op: str, msg: dict) -> dict:
        return {
            "ok": True,
            "protocol": PROTOCOL,
            "saga_file_operations": True,
            "sessions": await self._status(),
            "lost": dict(self.lost),
        }

    async def _quit(self, op: str, msg: dict) -> dict:
        self.stopping.set()
        return {"ok": True}

    async def _start_login(self, op: str, msg: dict) -> dict:
        """Start logging in to a server, in place of a login to it still at a prompt, and
        return the first thing the login says. A server already logged in to stays as it is."""
        server = clean_server(msg.get("server"))
        if server is None:
            return {"ok": False, "error": "The server is not described completely."}
        if server["id"] in self.sessions:
            return {"ok": True, "kind": "connected", "login": None}
        waiting = [login for login in self.logins.values() if login.server["id"] == server["id"]]
        for login in waiting:
            login.cancel()
        login = Login(
            self,
            server,
            _int(msg.get("rows"), 24),
            _int(msg.get("cols"), 80),
            x11=clean_display(msg.get("x11")),
        )
        self.logins[login.id] = login
        self.lost.pop(server["id"], None)
        login.start()
        return await login.next()

    async def _continue_login(self, op: str, msg: dict) -> dict:
        """The next step of a login under way: `answer` its prompts, `trust` the server's new
        host key, `cancel` it, or only wait for what it says `next`."""
        login = self.logins.get(str(msg.get("login")))
        if login is None:
            return {"ok": False, "error": "That login is no longer waiting. Log in again."}
        if op == "cancel":
            login.cancel()
            return {"ok": True}
        if op == "answer":
            answers = msg.get("answers")
            if not isinstance(answers, list) or not all(isinstance(a, str) for a in answers):
                return {"ok": False, "error": "The answers must be text."}
            login.answers.put_nowait(answers)
        elif op == "trust":
            try:
                login.trust()
            except (ValueError, OSError) as exc:
                return {"ok": False, "error": str(exc)}
        return await login.next()

    async def _logout(self, op: str, msg: dict) -> dict:
        session = self._session(msg)
        if session is not None:
            log.info("logged out of %s", session.server["host"])
            self.close(session, "Logged out.")
        self.lost.pop(str(msg.get("server")), None)
        return {"ok": True}

    async def _ensure_shell(self, op: str, msg: dict) -> dict:
        """Start a shell when none is running, or when the app asks to `restart` it. `x11`, when
        the message has it, is the display the next shell forwards its windows to (D123a)."""
        session = self._session(msg)
        if session is None:
            return {"ok": False, "error": "Not logged in."}
        if "x11" in msg:
            session.x11 = clean_display(msg.get("x11"))
        restart = msg.get("restart") is True
        if restart or session.shell is None or session.shell.ended is not None:
            try:
                await self.open_shell(session, _int(msg.get("rows"), 24), _int(msg.get("cols"), 80))
            except (OSError, asyncssh.Error) as exc:
                return {"ok": False, "error": f"Could not start a shell: {_reason(exc)}"}
        return {"ok": True}

    async def _allow_writes(self, op: str, msg: dict) -> dict:
        """D126: the user lets Claude write new files on the server, or no longer does."""
        session = self._session(msg)
        if session is None:
            return {"ok": False, "error": "Not logged in."}
        session.writes = msg.get("allow") is True
        allowed = "may" if session.writes else "may not"
        log.info("Claude %s write on %s", allowed, session.server["host"])
        return {"ok": True, "writes": session.writes}

    async def _probe_saga(self, op: str, msg: dict) -> dict:
        """What the connected Saga account can do, from a fixed check that takes no input."""
        from chembook3d.remote import probe

        if msg.keys() - {"op", "token", "server"}:
            return {"ok": False, "error": "The capability check accepts only a server ID."}
        session = self._session(msg)
        if session is None:
            return {"ok": False, "error": "Log in to Saga in Chembook's HPC tab first."}
        host = session.server["host"].lower()
        if not saga_access.is_saga(host):
            return {"ok": False, "error": "Select the connected Saga server."}
        reply = await probe.check(session.conn)
        if reply["ok"]:
            _use(session)
        return reply

    async def _run_pilot_job(self, op: str, msg: dict) -> dict:
        """D266: hand the message's `envelope` to the job helper of the pilot server on this
        computer, and return the helper's reply."""
        session = self._session(msg)
        if session is None:
            return {"ok": False, "error": "Not logged in.", "lost": True}
        target = [session.server[key] for key in ("host", "port", "username")]
        if target[0] not in {"127.0.0.1", "::1"} or target != msg.get("target"):
            return {"ok": False, "error": "The connected server is not the local pilot."}
        try:
            result = await session.conn.run(
                subsystem=SUBSYSTEM,
                input=json.dumps(msg["envelope"]) + "\n",
                encoding="utf-8",
                timeout=90,
                check=True,
            )
            reply = json.loads(result.stdout)
            if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool):
                raise ValueError("Malformed helper response.")
            _use(session)
            return reply
        except (OSError, ValueError, TimeoutError, asyncssh.Error) as exc:
            error = f"Local job helper unavailable: {_reason(exc)}"
            return {"ok": False, "error": error, "lost": True}

    async def _place_file(self, op: str, msg: dict) -> dict:
        session = self._session(msg)
        if session is None:
            return {"ok": False, "error": "Not logged in."}
        try:
            return await self._place(session, msg.get("root"), msg.get("path"), msg.get("local"))
        except (OSError, asyncssh.Error) as exc:
            session.sftp = None  # opened again next time
            return {"ok": False, "error": f"{session.server['name']}: {_reason(exc)}"}

    async def _use_files(self, op: str, msg: dict) -> dict:
        """List, download, upload, read or write files on a server. `within` (D124) keeps a list
        or a download to the shell's current directory and below; `read` and `write` are Claude's
        and always kept there. A path outside is refused with `outside` in the reply."""
        session = self._session(msg)
        if session is None:
            return {"ok": False, "error": "Not logged in."}
        inside = msg.get("within") is True
        try:
            if inside or op in {"read", "write"}:
                # Detect enrollment through the account's SFTP home, including when
                # the user has multiple saved names for the same host. Manual transfers
                # continue to use the user's own file scope.
                await refresh_saga_scope(session)
                self._refresh_pilot_scope(session)
            return await self._file_reply(op, session, msg, inside)
        except Outside as exc:
            return {"ok": False, "error": str(exc), "outside": True}
        except (OSError, asyncssh.Error) as exc:
            session.sftp = None  # opened again next time
            return {"ok": False, "error": f"{session.server['name']}: {_reason(exc)}"}

    def _refresh_pilot_scope(self, session: Session) -> None:
        """Keep Claude to the pilot's results directory when the login is on this computer and
        `local-job-pilot.json` in the keeper's folder names it as the job pilot (D266)."""
        if session.server["host"] not in {"127.0.0.1", "::1"} or session.pilot_scope:
            return
        try:
            profile = json.loads((self.folder / "local-job-pilot.json").read_text("utf-8"))
            session.pilot_scope = profile["target"] == [
                session.server[key] for key in ("host", "port", "username")
            ]
        except FileNotFoundError:
            pass
        except (ValueError, KeyError, TypeError) as exc:
            raise Outside("Invalid local pilot file policy.") from exc

    async def _file_reply(self, op: str, session: Session, msg: dict, inside: bool) -> dict:
        """Pass the fields each file operation takes to the method that does it."""
        if op == "list":
            return await self._list(session, msg.get("path"), inside)
        if op == "upload":
            return await self._upload(
                session,
                msg.get("name"),
                msg.get("text"),
                msg.get("replace") is True,
                msg.get("free") is True,
            )
        if op == "read":
            return await self._read(session, msg.get("path"), msg.get("offset"), msg.get("length"))
        if op == "write":
            async with session.write_lock:
                return await self._write(
                    session, msg.get("path"), msg.get("text"), msg.get("based_on")
                )
        return await self._download(session, msg.get("paths"), msg.get("folder"), inside)

    async def _saga_job(self, op: str, msg: dict) -> dict:
        fields = {"op", "token", "server"}
        ts = op in {"saga_prepare_ts", "saga_ts_job"}
        if op != "saga_prepare_minimum":
            fields.add("target")
        if op in {"saga_minimum_job", "saga_ts_job"}:
            fields.update(("key_id", "request"))
        if op == "saga_ts_job":
            fields.add("directory")
        if msg.keys() != fields:
            return {"ok": False, "error": "Invalid fields for the Saga job request."}
        session = self.sessions.get(str(msg.get("server")))
        if session is None or not saga_access.is_saga(session.server["host"]):
            return {"ok": False, "error": SAGA_NOT_CONNECTED, "lost": True}
        target = [session.server[k] for k in ("host", "port", "username")]
        if "target" in fields and msg["target"] != target:
            return {"ok": False, "error": "The connected Saga target has changed."}
        try:
            await refresh_saga_scope(session)
            root = session.saga_work
            if root is None:
                return {"ok": False, "error": "Enroll the Saga pilot directory first."}
            policy = await saga_access.submission_policy(await session.files(), ts=ts)
            if op == "saga_prepare_minimum":
                reply = await saga_access.prepare(session.conn, root)
                if reply["ok"] and policy is not None:
                    result = reply["result"]
                    directory = posixpath.join(root, "prepare-" + policy.attempt)
                    if result["directory"] == directory and result["sha256"] == policy.revision:
                        result.update(
                            submission_enabled=True,
                            **policy.pins(),
                            key_id=policy.key_id,
                            **saga_access.RESOURCES,
                        )
                        reply["target"] = target
            elif op == "saga_prepare_ts":
                if not isinstance(policy, saga_access.TSSubmissionPolicy):
                    return {"ok": False, "error": "Enroll the reviewed TS bundle on Saga first."}
                reply = await saga_access.prepare_ts(session.conn, root, policy)
                if reply["ok"]:
                    reply["result"].update(
                        submission_enabled=True, key_id=policy.key_id, **saga_access.RESOURCES
                    )
                    reply["target"] = target
            else:
                request = msg["request"]
                attempt = request.get("attempt") if isinstance(request, dict) else None
                if (
                    ts
                    and policy is not None
                    and attempt != policy.attempt
                    and request.get("operation") == "ts_status"
                ):
                    # D270: a TS attempt the operator replaced answers status only. Its
                    # record holds no key, so nothing here can sign a submission for it.
                    policy = await saga_access.retired_ts_policy(await session.files(), attempt)
                if policy is None or msg["key_id"] != policy.key_id:
                    return {"ok": False, "error": "The Saga submission enrollment has changed."}
                if ts and msg["directory"] != posixpath.join(
                    root, "ts-" + policy.attempt, "submission"
                ):
                    return {"ok": False, "error": "The Saga TS destination has changed."}
                reply = await saga_access.enrolled_job(session.conn, root, policy, request)
        except (ValueError, OSError, asyncssh.Error) as exc:
            lost = not isinstance(exc, ValueError)  # what the server holds is read, and wrong
            return {"ok": False, "error": _reason(exc), "lost": lost}
        if reply["ok"]:
            _use(session)
        return reply

    async def _saga_node(self, op: str, msg: dict) -> dict:
        """D271: a parent the agent prepares for one node request, and its signed submission;
        D303c-e: a read of a running job's output, its signed snapshot and its stop to salvage;
        D312e: the person's signed Pause and Resume of every submission; D320c-d: each
        preparation and job names the acting computer and investigation (`lease`), and the
        lease's own operations."""
        wrong = _wrong_node_fields(op, msg)
        if wrong is not None:
            return {"ok": False, "error": wrong}
        session = self._session(msg)
        if session is None or not saga_access.is_saga(session.server["host"]):
            return {"ok": False, "error": SAGA_NOT_CONNECTED, "lost": True}
        if msg["target"] != [session.server[key] for key in ("host", "port", "username")]:
            return {"ok": False, "error": "The connected Saga target has changed."}
        try:
            await refresh_saga_scope(session)
            root = session.saga_work
            if root is None:
                return {"ok": False, "error": "Enroll the Saga pilot directory first."}
            policy = await saga_access.node_policy(await session.files())
            if policy is None:
                return {
                    "ok": False,
                    "error": "Ask the operator to enroll the project job descriptions on Saga "
                    "(saga_prepare.py enroll-jobs).",
                }
            reply = await self._node_reply(op, session, root, policy, msg)
        except (ValueError, OSError, asyncssh.Error) as exc:
            lost = not isinstance(exc, ValueError)  # what the server holds is read, and wrong
            return {"ok": False, "error": _reason(exc), "lost": lost}
        if reply["ok"]:
            _use(session)
        return reply

    async def _node_reply(
        self, op: str, session: Session, root: str, policy: saga_access.NodePolicy, msg: dict
    ) -> dict:
        """Do one Saga node operation, its fields and the enrollment in `root` checked."""
        if op == "saga_node_budget":
            return await saga_access.node_budget(session.conn)
        if op == "saga_node_pause":
            return await saga_access.node_pause(session.conn, policy, msg["request"]["operation"])
        if op == "saga_node_lease":
            return await self._node_lease(session, root, policy, msg["request"])
        if op == "saga_prepare_node":
            return await self._prepare_node(session, root, policy, msg)
        return await self._node_job(session, root, policy, msg)

    async def _node_lease(
        self, session: Session, root: str, policy: saga_access.NodePolicy, request: dict
    ) -> dict:
        """D320c-d: an operation of the Saga lease, or the list of the investigation's attempts."""
        reply = await saga_access.node_lease(session.conn, root, policy, request)
        if reply["ok"] and request.get("operation") == "node_attempts":
            reply["result"]["key_id"] = policy.key_id  # for a record rebuilt from it
        return reply

    async def _prepare_node(
        self, session: Session, root: str, policy: saga_access.NodePolicy, msg: dict
    ) -> dict:
        """The preview of a node job prepared on Saga, with what its submission has to name."""
        request = msg["request"]
        if "operation" in request:
            return {"ok": False, "error": "Invalid fields for the Saga node request."}
        reply = await saga_access.prepare_node(session.conn, root, policy, request, msg["lease"])
        if reply["ok"]:  # the result carries the job settings it was prepared with (D278)
            reply["result"].update(submission_enabled=True, key_id=policy.key_id)
            reply["target"] = [session.server[key] for key in ("host", "port", "username")]
        return reply

    async def _node_job(
        self, session: Session, root: str, policy: saga_access.NodePolicy, msg: dict
    ) -> dict:
        """An operation on a prepared node job, such as its submission or its status, once the
        message names the enrolled key and the attempt's own directory."""
        request = msg["request"]
        attempt = request.get("attempt")
        if msg["key_id"] != policy.key_id:
            return {"ok": False, "error": "The Saga submission enrollment has changed."}
        if not isinstance(attempt, str) or msg["directory"] != posixpath.join(
            root, "node-" + attempt, "submission"
        ):
            return {"ok": False, "error": "The Saga node destination has changed."}
        return await saga_access.node_job(session.conn, root, policy, request, msg["lease"])

    # Which method answers each operation of the protocol (`attach` is `handle`'s own).
    _OPERATIONS = {
        "ping": _ping,
        "status": _report_status,
        "quit": _quit,
        # logging in and out
        "login": _start_login,
        "answer": _continue_login,
        "next": _continue_login,
        "trust": _continue_login,
        "cancel": _continue_login,
        "logout": _logout,
        # the shell, and what Claude may do
        "shell": _ensure_shell,
        "writes": _allow_writes,
        # files
        "list": _use_files,
        "download": _use_files,
        "upload": _use_files,
        "read": _use_files,
        "write": _use_files,
        "place": _place_file,
        # jobs
        "job_pilot": _run_pilot_job,
        "saga_probe": _probe_saga,
        "saga_prepare_minimum": _saga_job,
        "saga_prepare_ts": _saga_job,
        "saga_minimum_job": _saga_job,
        "saga_ts_job": _saga_job,
        "saga_prepare_node": _saga_node,
        "saga_node_job": _saga_node,
        "saga_node_budget": _saga_node,
        "saga_node_pause": _saga_node,
        "saga_node_lease": _saga_node,
    }

    async def _list(self, session: Session, path: object, inside: bool = False) -> dict:
        """The files in a directory, by default the shell's current one (D122e). `inside`
        (D124): only that directory or one below it, and a link out of it is listed without
        following it."""
        if inside and session.saga_work is not None:
            return await saga_access.file_request(
                session.conn,
                {"operation": "list_files", "path": _saga_path(session, path)},
                session.saga_work,
            )
        sftp = await session.files()
        if inside:
            path = await within(session, sftp, path)
        else:
            if not isinstance(path, str) or not path:
                path = session.shell.cwd if session.shell and session.shell.cwd else "."
            path = await sftp.realpath(path)
        entries = []
        for entry in await sftp.readdir(path):
            name = entry.filename
            if name in (".", "..") or len(entries) >= MAX_LISTED:
                continue
            attrs = entry.attrs
            kind = "file"
            link = attrs.type == asyncssh.FILEXFER_TYPE_SYMLINK
            if attrs.type == asyncssh.FILEXFER_TYPE_DIRECTORY:
                kind = "directory"
            elif attrs.type == asyncssh.FILEXFER_TYPE_SYMLINK:
                try:
                    if inside:
                        await within(session, sftp, posixpath.join(path, name))
                    attrs = await sftp.stat(posixpath.join(path, name))
                except Outside:
                    entries.append({"name": name, "kind": "outside"})
                    continue
                except (OSError, asyncssh.Error):
                    continue
                kind = "directory" if attrs.type == asyncssh.FILEXFER_TYPE_DIRECTORY else "file"
            elif attrs.type not in (asyncssh.FILEXFER_TYPE_REGULAR, asyncssh.FILEXFER_TYPE_UNKNOWN):
                continue
            item = {"name": name, "kind": kind, "size": attrs.size, "modified": attrs.mtime}
            if link:
                item["link"] = True  # D315: the archive plan never takes a link
            entries.append(item)
        result = {"ok": True, "path": path, "entries": entries}
        if inside and session.pilot_scope:
            result["agent_read_root"] = LOCAL_WORK
        return result

    async def _download(
        self, session: Session, paths: object, folder: object, inside: bool = False
    ) -> dict:
        """Copy files down into a local folder the app chose, each under its own name. `inside`
        (D124): only from the shell's directory or below, each file by the path it resolves to."""
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            return {"ok": False, "error": "Name the files to copy."}
        if not isinstance(folder, str) or not Path(folder).is_dir():
            return {"ok": False, "error": "The folder to copy into is not there."}
        enrolled = inside and session.saga_work is not None
        sftp = None if enrolled else await session.files()
        total = 0
        copied, failed = [], []
        for path in paths:
            name = posixpath.basename(path)
            if not path.startswith("/") or not name or name in (".", ".."):
                failed.append({"path": path, "reason": "not a full path to a file"})
                continue
            try:
                if enrolled:
                    meta = await self._read(session, path, 0, 0)
                    if not meta["ok"]:
                        raise OSError(meta["error"])
                    path = meta["path"]
                    size, modified = meta["size"], meta["modified"]
                else:
                    if inside:
                        path = await within(session, sftp, path)
                    attrs = await sftp.stat(path)
                    size, modified = attrs.size or 0, attrs.mtime
                total += size
                if total > MAX_DOWNLOAD:
                    failed.append({"path": path, "reason": "more than 2 GB in one import"})
                    continue
                # A POSIX basename may still be a Windows path, device or alternate
                # data stream. Keep ordinary names (including ORCA companions) intact.
                local = _download_destination(Path(folder), posixpath.basename(path))
                if enrolled:
                    await self._copy_saga_file(session, path, local, size, meta["version"])
                else:
                    await sftp.get(path, str(local))
            except Outside as exc:
                failed.append({"path": path, "reason": str(exc)})
                continue
            except (OSError, asyncssh.Error) as exc:
                failed.append({"path": path, "reason": _reason(exc)})
                continue
            _use(session)
            item = {"path": path, "local": str(local), "size": size, "modified": modified}
            if enrolled:
                item["version"] = meta["version"]
            copied.append(item)
        return {"ok": True, "files": copied, "failed": failed}

    async def _copy_saga_file(
        self, session: Session, path: str, local: Path, size: int, version: str
    ) -> None:
        """Publish a complete local file only after each bounded helper read succeeds."""
        temporary = tempfile.NamedTemporaryFile(dir=local.parent, delete=False)
        try:
            with temporary:
                for offset in range(0, size, MAX_READ):
                    length = min(MAX_READ, size - offset)
                    chunk = await self._read(session, path, offset, length)
                    if not chunk["ok"]:
                        raise OSError(chunk["error"])
                    if (chunk["path"], chunk["size"], chunk["version"], chunk["offset"]) != (
                        path,
                        size,
                        version,
                        offset,
                    ):
                        raise OSError("The remote file changed during the copy.")
                    data = base64.b64decode(chunk["data"], validate=True)
                    if len(data) != length:
                        raise OSError("The remote file could not be read completely.")
                    temporary.write(data)
            os.replace(temporary.name, local)
        except BaseException:
            Path(temporary.name).unlink(missing_ok=True)
            raise

    async def _read(self, session: Session, path: object, offset: object, length: object) -> dict:
        """D124: bytes of a file in the shell's current directory or below, for Claude: at most
        MAX_READ from `offset` (from the end when negative), with the file's size and time. A
        `length` of 0 reads only those."""
        if not isinstance(path, str) or not path:
            return {"ok": False, "error": "Name the file to read."}
        start = offset if isinstance(offset, int) and not isinstance(offset, bool) else 0
        count = length if isinstance(length, int) and not isinstance(length, bool) else MAX_READ
        count = max(0, min(count, MAX_READ))
        if session.saga_work is not None:
            reply = await saga_access.file_request(
                session.conn,
                {
                    "operation": "read_file",
                    "path": _saga_path(session, path),
                    "offset": start,
                    "length": count,
                },
                session.saga_work,
            )
            if reply["ok"] and reply["data"]:
                _use(session)
            return reply
        sftp = await session.files()
        path = await within(session, sftp, path)
        attrs = await sftp.stat(path)
        if attrs.type == asyncssh.FILEXFER_TYPE_DIRECTORY:
            return {"ok": False, "error": f"{path} is a directory."}
        size = attrs.size or 0
        start = max(size + start, 0) if start < 0 else min(start, size)
        count = min(count, size - start)
        data = b""
        if count:
            async with sftp.open(path, "rb") as handle:
                await handle.seek(start)
                data = await handle.read(count)
            _use(session)
        return {
            "ok": True,
            "path": path,
            "size": size,
            "modified": attrs.mtime,
            "offset": start,
            "data": base64.b64encode(data).decode("ascii"),
        }

    async def _upload(
        self, session: Session, name: object, text: object, replace: bool, free: bool = False
    ) -> dict:
        """Write a small text file into the shell's current directory (D122f). A file already
        there is replaced only when the app says so, after asking; with `free` the file takes
        the next free name instead (`_free`, D138); nothing is ever deleted."""
        if not isinstance(name, str) or not SEND_NAME.match(name) or name in (".", ".."):
            return {"ok": False, "error": "Not a file name the app can write."}
        if not isinstance(text, str) or len(text) > MAX_UPLOAD:
            return {"ok": False, "error": "Only a file of at most 10 MB can be sent."}
        data = _utf8(text)
        if data is None:
            return {"ok": False, "error": BROKEN_TEXT}
        if session.shell is None or not session.shell.cwd:
            return {"ok": False, "error": "The terminal has not reported its directory yet."}
        sftp = await session.files()
        path = posixpath.join(session.shell.cwd, name)
        try:
            there = await sftp.stat(path)
        except asyncssh.SFTPNoSuchFile:
            there = None
        if there is not None and there.type == asyncssh.FILEXFER_TYPE_DIRECTORY:
            return {"ok": False, "error": f"{path} is a directory."}
        if there is not None and free:
            return await self._upload_free(session, sftp, path, data)
        if there is not None and not replace:
            return {"ok": True, "path": path, "sent": False, "exists": True}
        try:
            # "x" refuses a file that appeared since the check, so only a confirmed one is replaced.
            async with sftp.open(path, "wb" if there is not None else "xb") as handle:
                await handle.write(data)
        except asyncssh.SFTPFailure:
            if there is None and await sftp.exists(path):
                return {"ok": True, "path": path, "sent": False, "exists": True}
            raise
        _use(session)
        return {"ok": True, "path": path, "sent": True, "exists": there is not None}

    async def _upload_free(
        self, session: Session, sftp: asyncssh.SFTPClient, path: str, data: bytes
    ) -> dict:
        """D138: `data` written under the first free copy name of `path` (name_v2.ext, ...),
        by exclusive create, so a file that appears meanwhile is never replaced."""
        for _ in range(5):
            target = await _free(sftp, path)
            if target is None:
                return {"ok": False, "error": f"No free name like {posixpath.basename(path)}."}
            try:
                async with sftp.open(target, "xb") as handle:
                    await handle.write(data)
            except (asyncssh.SFTPFailure, asyncssh.SFTPFileAlreadyExists):
                if await _taken(sftp, target):
                    continue  # taken since the check: try the next one
                raise
            _use(session)
            return {"ok": True, "path": target, "sent": True, "exists": True}
        return {"ok": False, "error": f"No free name like {posixpath.basename(path)}."}

    async def _write(self, session: Session, path: object, text: object, based_on: object) -> dict:
        """D126: a new text file for Claude in the shell's current directory or below, with any
        new folders on the way, only while the user allows it. A file that is there already
        (a link too) is never opened: SFTP's exclusive create refuses it, so nothing is
        replaced, and nothing is ever deleted, renamed or made executable."""
        name = session.server["name"]
        if not session.writes:
            return {
                "ok": False,
                "off": True,
                "error": f'Writing is off on {name}. The user turns on "Let Claude add new '
                f"files on this server\" in the app's {name} tab; Claude cannot turn it on.",
            }
        if len(session.written) >= MAX_WRITTEN:
            return {
                "ok": False,
                "error": f"Claude has written {MAX_WRITTEN} files in this login, the most it may; "
                "the user logs out and in again to allow more.",
            }
        if not isinstance(text, str) or "\x00" in text:
            return {"ok": False, "error": "Only text can be written."}
        data = _utf8(text.replace("\r\n", "\n"))
        if data is None:
            return {"ok": False, "error": BROKEN_TEXT}
        if len(data) > MAX_WRITE:
            return {"ok": False, "error": f"A file may be at most {MAX_WRITE // 1024**2} MB."}
        shell = session.shell
        if shell is None or not shell.cwd:
            raise Outside(f"The {name} terminal has not reported its current directory.")
        if not isinstance(path, str) or not path.strip():
            return {"ok": False, "error": "Name the file to write."}
        if session.saga_work is not None:
            return await self._write_on_saga(session, shell, path, text, based_on)
        try:
            return await self._write_over_sftp(session, shell, path, data, based_on)
        except WriteRefused as exc:
            return {"ok": False, "error": str(exc)}

    async def _write_on_saga(
        self, session: Session, shell: Shell, path: str, text: str, based_on: object
    ) -> dict:
        """`_write` for the enrolled Saga pilot, where the installed helper makes the file."""
        if session.saga_work and _bare_xyz(path):
            # D290: a bare XYZ name means the geometries folder, wherever the terminal is
            target = posixpath.join(session.saga_work, "geometries", path)
        else:
            target = _saga_path(session, path)
        reply = await saga_access.file_request(
            session.conn,
            {"operation": "create_xyz", "path": target, "text": text},
            session.saga_work,
        )
        if not reply["ok"] or not reply["written"]:
            return reply
        return self._record_write(session, shell, target, reply["size"], based_on, [])

    async def _write_over_sftp(
        self, session: Session, shell: Shell, path: str, data: bytes, based_on: object
    ) -> dict:
        """`_write` for every other server: find where `path` leads, make the missing folders
        and create the file. When the name is taken, the reply suggests a `free` one instead."""
        sftp = await session.files()
        root = await sftp.realpath(shell.cwd)
        roots = [shell.cwd.rstrip("/"), root.rstrip("/")]
        if session.pilot_scope:
            path = posixpath.join(root, path)
            await _check_in_pilot_geometries(sftp, path)
            root = PILOT_GEOMETRIES
            roots = [root]
        relative = _relative_to(path, roots)
        if relative is None:
            raise Outside(
                f"{path} is outside the terminal's current directory {root}; Claude writes "
                f"only there and below. The user can cd there in the {session.server['name']} tab."
            )
        *folders, filename = _names_to_write(relative)
        folder, made = await _make_folders(sftp, root, folders)
        target = posixpath.join(folder, filename)
        if not await _create_file(sftp, target, data):
            return {"ok": True, "path": target, "written": False, "free": await _free(sftp, target)}
        return self._record_write(session, shell, target, len(data), based_on, made)

    async def _place(self, session: Session, root: object, path: object, local: object) -> dict:
        """D315g: a file of this computer (`local`, the investigation's stored copy of an
        output) created on the server as `root`/`path`, making the missing folders of `path`
        on the way; for the person's own Send outputs in the Archive window, never Claude's
        (its files go through `write` and the user's go-ahead, D126). `root` must be a folder
        already there, and every folder on the way must resolve inside it (no link out). The
        file is made by SFTP's exclusive create, so nothing there is ever replaced; nothing is
        deleted, renamed or made executable."""
        if not isinstance(root, str) or not root.startswith("/") or "\x00" in root:
            return {"ok": False, "error": "The folder must be a full path."}
        if not isinstance(path, str) or not path:
            return {"ok": False, "error": "Name the file to create."}
        parts = path.split("/")
        if len(parts) > PLACE_DEPTH + 1 or any(
            not WRITE_PART.match(p) or len(p.encode("utf-8")) > 255 for p in parts
        ):
            return {"ok": False, "error": f"{path} is not a path the app creates."}
        if not isinstance(local, str) or not Path(local).is_file():
            return {"ok": False, "error": "The file to send is not on this computer."}
        if Path(local).stat().st_size > MAX_PLACED:
            return {"ok": False, "error": "Only a file of at most 2 GB can be sent."}
        sftp = await session.files()
        try:
            base = await sftp.realpath(root)
            attrs = await sftp.stat(base)
        except asyncssh.SFTPNoSuchFile:
            return {"ok": False, "error": f"{root} is not there."}
        if attrs.type != asyncssh.FILEXFER_TYPE_DIRECTORY:
            return {"ok": False, "error": f"{root} is not a folder."}
        folder = base
        made: list[str] = []
        for part in parts[:-1]:
            step = posixpath.join(folder, part)
            try:
                found = await sftp.lstat(step)
            except asyncssh.SFTPNoSuchFile:
                await sftp.mkdir(step)  # refused by the server if it appeared meanwhile
                made.append(step)
                folder = step
                continue
            if found.type != asyncssh.FILEXFER_TYPE_DIRECTORY:
                return {"ok": False, "error": f"{step} is not a folder (or is a link)."}
            folder = await sftp.realpath(step)
            if not folder.startswith(base.rstrip("/") + "/"):
                return {"ok": False, "error": f"{step} leads outside {root}."}
        target = posixpath.join(folder, parts[-1])
        if await _taken(sftp, target):
            return {"ok": True, "path": target, "sent": False, "exists": True, "folders": made}
        try:
            with open(local, "rb") as source:
                attrs = asyncssh.SFTPAttrs(permissions=WRITE_MODE)
                async with sftp.open(target, "xb", attrs) as handle:
                    while chunk := source.read(PLACE_CHUNK):
                        await handle.write(chunk)
        except (asyncssh.SFTPFailure, asyncssh.SFTPFileAlreadyExists):
            if await _taken(sftp, target):
                return {"ok": True, "path": target, "sent": False, "exists": True, "folders": made}
            raise
        _use(session)
        log.info("placed %s on %s", target, session.server["host"])
        return {"ok": True, "path": target, "sent": True, "exists": False, "folders": made}

    def _record_write(
        self,
        session: Session,
        shell: Shell,
        target: str,
        size: int,
        based_on: object,
        folders: list[str],
    ) -> dict:
        _use(session)
        record = {
            "path": target,
            "size": size,
            "time": time.time(),
            "based_on": based_on if isinstance(based_on, str) else None,
            "folders": folders,
        }
        session.written.append(record)
        shell._send({"type": "written", **record})
        log.info("Claude wrote %d bytes on %s", size, session.server["host"])
        return {"ok": True, "written": True, **record}

    async def _status(self) -> list[dict]:
        sessions = list(self.sessions.values())

        async def x11_ready(session: Session) -> bool | None:
            shell = session.shell
            if shell is None or shell.ended is not None or shell.x11 is None:
                return None
            return await x11_answers(shell.x11)

        ready = await asyncio.gather(*(x11_ready(session) for session in sessions))
        return [
            {
                "server": session.server,
                "since": session.since,
                "cwd": session.shell.cwd if session.shell else None,
                "tracked": bool(session.shell and session.shell.tracked),
                # D123c: the shell has the `inspect` command (it runs the prompt hook's RC)
                "inspect": bool(session.shell and session.shell.tracked),
                "shell": "ended" if session.shell is None or session.shell.ended else "running",
                "x11": session.shell.x11 if session.shell else None,
                "x11_ready": answers,
                "writes": session.writes,  # D126
                "written": session.written,
                # the enrolled Saga pilot directory, the fixed scope of Claude's file tools
                "pilot_directory": session.saga_work,
            }
            for session, answers in zip(sessions, ready, strict=True)
        ]

    async def attach(
        self, msg: dict, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Stream a shell to the app: first what it printed recently, then everything new."""
        session = self.sessions.get(str(msg.get("server")))
        shell = session.shell if session is not None else None
        if shell is None:
            message = self.lost.get(str(msg.get("server")), "Not logged in.")
            await _write(writer, {"type": "exit", "message": message})
            return
        queue: asyncio.Queue = asyncio.Queue()
        await _write(writer, {"type": "hello", "cwd": shell.cwd, "tracked": shell.tracked})
        replay = shell.replay()
        if replay:
            await _write(writer, {"type": "output", "data": replay})
        if shell.ended is not None:
            await _write(writer, {"type": "exit", "message": shell.ended})
            return
        shell.viewers.add(queue)
        shell.resize(_int(msg.get("rows"), 24), _int(msg.get("cols"), 80))

        async def send() -> None:
            while True:
                message = await queue.get()
                await _write(writer, message)
                if message["type"] == "exit":
                    return

        async def receive() -> None:
            while True:
                line = await reader.readline()
                if not line:
                    return
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get("type") == "input" and isinstance(message.get("data"), str):
                    _use(session)
                    shell.write(message["data"])
                elif message.get("type") == "resize":
                    rows, cols = message.get("rows"), message.get("cols")
                    if isinstance(rows, int) and isinstance(cols, int):
                        shell.resize(rows, cols)

        tasks = {asyncio.create_task(send()), asyncio.create_task(receive())}
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            shell.viewers.discard(queue)
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError, OSError, ConnectionError):
                    await task

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self.handlers.add(task)
            task.add_done_callback(self.handlers.discard)
        try:
            line = await asyncio.wait_for(reader.readline(), 10)
            msg = json.loads(line)
            if not isinstance(msg, dict):
                return
            token = str(msg.get("token", "")).encode("utf-8")
            if not hmac.compare_digest(token, self.token.encode("utf-8")):
                return
            op = str(msg.get("op", ""))
            if op == "attach":
                await self.attach(msg, reader, writer)
            else:
                await _write(writer, await self._answer(op, msg))
        except (ValueError, TimeoutError, OSError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(OSError, ConnectionError):
                await writer.wait_closed()

    def idle_limit(self) -> float:
        """The idle time in seconds (A69): `--idle` when given (tests), else the app's setting
        in the config folder, read each time so a change applies to live logins (D278e)."""
        if self.idle is not None:
            return self.idle
        return settings.idle_hours(self.folder.parent) * HOUR

    async def watch(self) -> None:
        """Log out what has not been used for the idle time (A69), and end the keeper once
        nothing is left."""
        empty_since = time.monotonic()
        while not self.stopping.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.stopping.wait(), WATCH_EVERY)
            now = time.monotonic()
            idle = self.idle_limit() if self.sessions else 0.0
            for session in list(self.sessions.values()):
                if now - session.used > idle:
                    log.info("logging out of %s after the idle time", session.server["host"])
                    hours = round(idle / HOUR, 2)
                    self.close(session, f"Logged out after {hours:g} hours without use.")
            if self.sessions or self.logins:
                empty_since = now
            elif now - empty_since > self.grace:
                self.stopping.set()

    def stop_all(self) -> None:
        for login in list(self.logins.values()):
            login.cancel()
        for session in list(self.sessions.values()):
            self.close(session, "The keeper has stopped.")


def _int(value: object, default: int) -> int:
    return (
        value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else default
    )


async def _write(writer: asyncio.StreamWriter, message: dict) -> None:
    writer.write(json.dumps(message).encode("utf-8") + b"\n")
    await writer.drain()


def write_private(path: Path, text: str) -> None:
    """Write `text` so only this user can read it (POSIX mode 600; on Windows the config folder
    is the user's own)."""
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, path)


async def serve(folder: Path, grace: float = EMPTY_GRACE, idle: float | None = None) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    keeper = Keeper(folder, grace=grace, idle=idle)
    server = await asyncio.start_server(keeper.handle, "127.0.0.1", 0, limit=LINE_LIMIT)
    port = server.sockets[0].getsockname()[1]
    info = {"protocol": PROTOCOL, "port": port, "token": keeper.token, "pid": os.getpid()}
    path = folder / KEEPER_FILE
    write_private(path, json.dumps(info) + "\n")
    log.info("keeper %d listening on 127.0.0.1:%d", os.getpid(), port)
    watcher = asyncio.create_task(keeper.watch())
    try:
        await keeper.stopping.wait()
    finally:
        keeper.stop_all()
        server.close()
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher
        # Let the connection that asked to quit get its answer, then end the rest, so none is
        # left pending when the loop closes.
        if keeper.handlers:
            await asyncio.wait(set(keeper.handlers), timeout=2)
        for task in list(keeper.handlers):
            task.cancel()
        await asyncio.gather(*keeper.handlers, return_exceptions=True)
        with contextlib.suppress(OSError, ValueError):
            if json.loads(path.read_text(encoding="utf-8")).get("token") == keeper.token:
                path.unlink()
        log.info("keeper %d stopped", os.getpid())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m chembook3d.remote.keeper")
    parser.add_argument("--config", required=True, help="the app's config folder")
    parser.add_argument("--grace", type=float, default=EMPTY_GRACE)
    # Seconds; without it the app's setting is read at each check (D278e)
    parser.add_argument("--idle", type=float, default=None)
    args = parser.parse_args(argv)
    folder = Path(args.config) / "remote"
    folder.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=folder / LOG_FILE,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    logging.getLogger("asyncssh").setLevel(logging.WARNING)
    try:
        asyncio.run(serve(folder, grace=args.grace, idle=args.idle))
    except KeyboardInterrupt:
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
