"""A simulated Saga: a small Slurm cluster behind the stand-in SSH server of
`tests/fake_ssh_server.py`, on which the real helper (`remote/saga_prepare.py`) submits jobs.

`squeue`, `sacct`, `scancel` and the submission wrapper are scripts in the folder of `Slurm`;
the first three are put on PATH, the wrapper is enrolled. They share a folder of small files
with `Cluster`, which starts and ends the jobs when its `tick` is called, writes each job's
wrapper log, and makes its output from the submitted input (`tests/saga_gaussian.py`) and the
structures of `tests/saga_library.py`. A test moves the clock by hand.

By itself, for the app started by hand (Linux only; no Gaussian, Slurm or network):

    python -m tests.saga_cluster --root /tmp/saga --port 2222 --seconds-per-job 60 \\
        --faults plan.json

`plan.json` is a list of faults, each with the fields of `Fault`, for example
`[{"kind": "time_limit", "node": "ts1", "job": "child", "attempt": 1}]`.

The log's lines are those of docs/05 §9, `parsers/saga_job.py` and the helper's own patterns.
Not known from the real wrapper, and made up here (`UNKNOWN_FORMS`): see that text.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import json
import os
import re
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tests import saga_gaussian, saga_library
from tests.saga_gaussian import Ending

UNKNOWN_FORMS = """\
- the wrapper's lines between "Work space:" and "Checking normal termination:"
- whether a job whose Gaussian failed still says "Job exited normally." and is COMPLETED
- the log and sacct of a job out of memory, and whether its output is copied back
- the log of a job whose node failed, and whether a requeue appends to it or replaces it
- whether anything follows Slurm's line in the log of a job stopped at its time limit
- sacct's Start of a job cancelled while it was pending
- what the wrapper prints before the receipt, and its exit code when sbatch refuses the job
- whether a copied output can be seen in part after the log's end (the fault slow_copy)
"""
HOUR = 3600.0
NODE = "c1-7"
WORK = "/cluster/projects/nn0000k/jonas/chembook3d-pilot"  # the form the app asks of a work folder
SCRATCH = "/cluster/work/users/jonas"
# Hours a job runs. Short enough for the cycle's 18 jobs to fit a budget of 4000 core-hours,
# of which each holds 960 (40 cores x 24 h) while it is in flight
RUN_HOURS = {"parent": 2.5, "child": 3.5, "sp": 0.8, "scan": 5.0}

# Faults that Gaussian sees: what the output says
ENDINGS = {
    "unconverged": Ending("unconverged"),
    "scf_failure": Ending("scf_failure"),
    "crash": Ending("crash"),
    "wrong_mode": Ending(mode="wrong"),
    "two_modes": Ending(mode="two"),
    "one_mode": Ending(mode="one"),  # a minimum with one imaginary frequency
    "slipped": Ending(slips=True),  # a minimum that ends as another structure
}
# Faults of the cluster and the wrapper
CLUSTER_FAULTS = (
    "time_limit",  # stopped at the wall time; nothing copied back (A220)
    "out_of_memory",
    "node_failure",  # with Slurm's line in the log
    "node_failure_silent",  # the log just stops
    "requeued",  # the node fails and Slurm starts the job again, appending to its log
    "requeued_new_log",  # the same with a new log
    "cancelled_pending",
    "long_queue",
    "slow_copy",  # the log has ended while the copied output is not whole yet
    "truncated",  # the output that comes back stops in the middle, and stays so
)


@dataclass(frozen=True)
class Fault:
    """One planned fault. Without `node`, `job` or `attempt` it fits any job; `order` picks
    the nth job submitted. `seconds`: how long, for a long queue or a slow copy."""

    kind: str
    node: str = ""  # the first job's input name, without what the later ones add
    job: str = ""  # parent, child, sp or scan
    attempt: int = 0  # 1: the node's first job of that kind, 2: its second
    order: int = 0
    seconds: float = 0.0

    def __post_init__(self) -> None:
        if self.kind not in ENDINGS and self.kind not in CLUSTER_FAULTS:
            raise ValueError(f"No such fault: {self.kind}")

    def fits(self, job: Job) -> bool:
        return (
            self.node in ("", job.node)
            and self.job in ("", job.kind)
            and self.attempt in (0, job.attempt)
            and self.order in (0, job.order)
        )


@dataclass
class Job:
    """One row of the job table."""

    id: str
    folder: Path  # its submission folder
    stem: str
    hours: int
    order: int  # 1 for the first job submitted
    given: saga_gaussian.Job | None  # its input; None when nothing here can run it
    attempt: int = 1
    fault: Fault | None = None
    state: str = "PENDING"
    submitted: float = 0.0
    started: float | None = None
    ended: float | None = None
    steps: list[tuple[float, Callable[[], None]]] = field(default_factory=list)
    output: bytes = b""
    checkpoint: bytes = b""

    @property
    def node(self) -> str:
        """What its name says it is for, without what a further job of the node adds."""
        return re.sub(r"(-(v\d+|ts|sp|retry))+$", "", self.stem)

    @property
    def kind(self) -> str:
        return self.given.kind if self.given else "unknown"

    @property
    def fault_kind(self) -> str:
        return self.fault.kind if self.fault else ""


class Clock:
    """The cluster's time: the computer's own, moved ahead by hand."""

    def __init__(self) -> None:
        self.ahead = 0.0

    def now(self) -> float:
        return time.time() + self.ahead

    def advance(self, seconds: float) -> None:
        self.ahead += seconds


# ---------- the commands ----------

SLURM_DOWN = """\
if [ -e "$state/down" ]; then
    echo "slurm_load_jobs error: Unable to contact slurm controller (connect failure)" >&2
    exit 1
fi
"""
# squeue -h -j ID -o %T
SQUEUE = """\
if [ ! -e "$state/squeue/$3" ]; then
    echo "slurm_load_jobs error: Invalid job id specified" >&2
    exit 1
fi
cat "$state/squeue/$3"
"""
# sacct -j ID -X -n -P -o State[,Start,End]
SACCT = """\
[ -e "$state/sacct/$2" ] || exit 0
if [ "$7" = State ]; then cut -d'|' -f1 "$state/sacct/$2"; else cat "$state/sacct/$2"; fi
"""
SCANCEL = """\
if [ ! -e "$state/spool/$1" ]; then
    echo "scancel: error: Kill job error on job id $1: Invalid job id specified" >&2
    exit 1
fi
: > "$state/cancelled/$1"
"""
# WRAPPER NAME.inp -n NODES -c CORES -t HOURS; on a refusal it exits 0, as the real one may
SUBMIT = """\
if [ -e "$state/reject" ]; then
    echo "sbatch: error: Batch job submission failed: $(cat "$state/reject")" >&2
    exit 0
fi
id=72401
while ! mkdir "$state/spool/$id" 2>/dev/null; do id=$((id + 1)); done
echo PENDING > "$state/squeue/$id"
echo "PENDING|Unknown|Unknown" > "$state/sacct/$id"
printf '%s\\n' "$(pwd -P)" "$1" "$3" "$5" "$7" > "$state/spool/$id/new"
mv "$state/spool/$id/new" "$state/spool/$id/job"
echo "Submitted batch job $id"
"""


class Slurm:
    """The scripts and the folder of files they share with the cluster."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.commands = folder / "bin"
        for name in ("bin", "spool", "squeue", "sacct", "cancelled"):
            (folder / name).mkdir(parents=True, exist_ok=True)
        for name, body in (("squeue", SQUEUE), ("sacct", SACCT), ("scancel", SCANCEL)):
            path = self.commands / name
            path.write_text(f"#!/bin/sh\nstate='{folder}'\n{SLURM_DOWN}{body}")
            path.chmod(0o755)

    @property
    def wrapper(self) -> bytes:
        return f"#!/bin/sh\nstate='{self.folder}'\n{SUBMIT}".encode()

    def fails(self, down: bool = True) -> None:
        """squeue, sacct and scancel cannot reach Slurm, or can again."""
        self._flag("down", "" if down else None)

    def refuses(self, reason: str | None) -> None:
        """Every submission is refused with this reason; None: accepted again."""
        self._flag("reject", reason)

    def _flag(self, name: str, text: str | None) -> None:
        if text is None:
            (self.folder / name).unlink(missing_ok=True)
        else:
            (self.folder / name).write_text(text)

    def arrived(self, known: dict[str, Job]) -> list[tuple[str, list[str]]]:
        """The submissions the cluster has not seen, by job ID."""
        names = sorted(p.parent.name for p in self.folder.glob("spool/*/job"))
        return [
            (name, (self.folder / "spool" / name / "job").read_text().splitlines())
            for name in names
            if name not in known
        ]

    def cancelled(self) -> set[str]:
        return {p.name for p in (self.folder / "cancelled").iterdir()}

    def show(self, job: Job) -> None:
        """The job's lines in squeue and sacct."""
        queue = self.folder / "squeue" / job.id
        if job.state in ("PENDING", "RUNNING"):
            queue.write_text(job.state + "\n")
        else:
            queue.unlink(missing_ok=True)
        state = "CANCELLED by 1000" if job.state == "CANCELLED" else job.state
        times = [
            time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t)) if t is not None else "Unknown"
            for t in (job.started, job.ended)
        ]
        (self.folder / "sacct" / job.id).write_text("|".join([state, *times]) + "\n")


# ---------- the wrapper's log ----------


def _date(when: float) -> str:
    """`date` on Saga, in Norwegian time."""
    return datetime.fromtimestamp(when, ZoneInfo("Europe/Oslo")).strftime("%a %b %e %H:%M:%S %Z %Y")


def _slurm_date(when: float) -> str:
    return datetime.fromtimestamp(when, ZoneInfo("Europe/Oslo")).strftime("%Y-%m-%dT%H:%M:%S")


def log_start(job: Job, run_folder: Path) -> str:
    return (
        f"Starting job {job.id} on {NODE} on Saga at {_date(job.started or 0)}\n\n"
        f"JobName: {job.stem}\nWork space: {run_folder}\n\nRunning Gaussian ...\n"
    )


def log_checked(job: Job) -> str:
    """What follows Gaussian's own end: the check of the output and the copy back."""
    name = f"{job.stem}.out"
    if job.output.rstrip().rsplit(b"\n", 1)[-1].startswith(b" Normal termination"):
        checked = f"Checking normal termination:\n -> {name}\n normally terminated\n"
    else:
        checked = f"WARNING: File {name} does not end with the 'Normal Termination' line.\n"
    copies = "".join(
        f"Copying './{job.stem}{suffix}' to submission folder...\n"
        for suffix in (".out", ".fchk.gz")
    )
    return checked + copies


def log_end(job: Job, when: float) -> str:
    return f"\nJob exited normally.\nJob {job.id} completed at {_date(when)}\n"


def log_cancelled(job: Job, when: float, why: str = "") -> str:
    return (
        f"slurmstepd: error: *** JOB {job.id} ON {NODE} CANCELLED AT {_slurm_date(when)}{why} ***\n"
    )


OUT_OF_MEMORY = (
    "slurmstepd: error: Detected 1 oom_kill event in StepId={}.batch. "
    "Some of the step tasks have been OOM Killed.\n"
)
NODE_FAILURE = " DUE TO NODE FAILURE, SEE SLURMCTLD LOG FOR DETAILS"


# ---------- the cluster ----------


class Cluster:
    """The job table. `tick` takes in new submissions and cancellations and lets every job do
    what is due by the clock, in the order of its times."""

    def __init__(
        self,
        slurm: Slurm,
        scratch: Path,
        faults: tuple[Fault, ...] | list[Fault] = (),
        *,
        clock: Clock | None = None,
        seconds_per_job: float | None = None,
        say: Callable[[str], None] = lambda text: None,
    ):
        self.slurm = slurm
        self.scratch = scratch
        self.faults = list(faults)
        self.clock = clock or Clock()
        self.seconds_per_job = seconds_per_job  # None: the hours of RUN_HOURS
        self.say = say
        self.library = saga_library.metathesis()
        self.jobs: dict[str, Job] = {}

    # ----- times -----

    def _run_seconds(self, job: Job) -> float:
        return self.seconds_per_job or RUN_HOURS.get(job.kind, 1.0) * HOUR

    def _limit_seconds(self, job: Job) -> float:
        return self.seconds_per_job or job.hours * HOUR

    def _queue_seconds(self, job: Job) -> float:
        usual = (self.seconds_per_job or HOUR) / 4
        if job.fault_kind == "long_queue":
            return job.fault.seconds or 24 * usual * 4 * 3  # three days
        return usual

    def next_time(self) -> float | None:
        """When the next thing happens to a job, or None when nothing is under way."""
        return min((when for job in self.jobs.values() for when, _ in job.steps), default=None)

    # ----- the loop -----

    def tick(self) -> None:
        now = self.clock.now()
        for job_id, words in self.slurm.arrived(self.jobs):
            self._take(job_id, words, now)
        for job_id in self.slurm.cancelled():
            job = self.jobs.get(job_id)
            if job is not None and job.state in ("PENDING", "RUNNING"):
                self._cancel(job, now)
        while (when := self.next_time()) is not None and when <= now:
            job = next(j for j in self.jobs.values() if any(t == when for t, _ in j.steps))
            _, step = job.steps.pop(0)
            step()
        for job in self.jobs.values():
            if job.state == "RUNNING":
                self._grow(job, now)

    def _event(self, job: Job, when: float, text: str) -> None:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when))
        self.say(f"{stamp}  job {job.id} {job.stem} ({job.kind} {job.attempt}): {text}")

    def _take(self, job_id: str, words: list[str], now: float) -> None:
        """A new submission: read its input, find its fault and plan its start."""
        folder, name, _, _, hours = words
        stem = name.removesuffix(".inp")
        job = Job(job_id, Path(folder), stem, int(hours), len(self.jobs) + 1, None)
        checkpoint = job.folder / f"{stem}.fchk.gz"
        staged = checkpoint.read_bytes() if checkpoint.is_file() else None
        with contextlib.suppress(ValueError):  # an input nothing here can run crashes
            job.given = saga_gaussian.read_input((job.folder / name).read_text(), staged)
        job.attempt += sum((j.kind, j.node) == (job.kind, job.node) for j in self.jobs.values())
        job.fault = next((f for f in self.faults if f.fits(job)), None)
        job.submitted = now
        self.jobs[job_id] = job
        ready = now + self._queue_seconds(job)
        planned = f", planned: {job.fault_kind}" if job.fault else ""
        self._event(job, now, f"submitted{planned}")
        if job.fault_kind == "cancelled_pending":
            job.steps = [(ready, lambda: self._cancel(job, ready))]
        else:
            job.steps = [(ready, lambda: self._start(job, ready))]

    # ----- one job -----

    def _run_folder(self, job: Job) -> Path:
        return self.scratch / f"{job.id}-{job.stem}"

    def _write(self, path: Path, data: bytes, when: float) -> None:
        path.write_bytes(data)
        os.utime(path, (when, when))

    def _log(self, job: Job, text: str, when: float, *, new: bool = False) -> None:
        path = job.folder / f"{job.stem}.log"
        before = path.read_bytes() if path.is_file() and not new else b""
        self._write(path, before + text.encode(), when)

    def _compute(self, job: Job) -> None:
        """The job's whole output and checkpoint, made when it starts."""
        ending = ENDINGS.get(job.fault_kind, Ending())
        try:
            if job.given is None:
                raise ValueError("The simulated cluster cannot read this input.")
            text, last = saga_gaussian.write_output(self.library, job.given, ending)
            job.checkpoint = saga_gaussian.write_checkpoint(job.id, job.given, last)
        except ValueError as exc:
            self._event(job, job.started or 0, str(exc))
            text = "\n".join([saga_gaussian.HEADER, f" {exc}", *saga_gaussian.CRASH]) + "\n"
        job.output = text.encode()
        if job.fault_kind == "truncated":
            job.output = job.output[: int(0.9 * len(job.output))]

    def _start(self, job: Job, when: float, *, again: bool = False) -> None:
        when = float(int(when))  # the log and Slurm give whole seconds
        job.started, job.state = when, "RUNNING"
        if not again:
            self._compute(job)
        folder = self._run_folder(job)
        folder.mkdir(parents=True, exist_ok=True)
        self._log(job, log_start(job, folder), when, new=job.fault_kind == "requeued_new_log")
        self.slurm.show(job)
        self._grow(job, when)
        self._event(job, when, "started again" if again else "started")
        end = when + self._run_seconds(job)
        limit = when + self._limit_seconds(job)
        fault = "" if again else job.fault_kind
        stops = {
            "time_limit": (limit, lambda: self._time_limit(job, limit)),
            "out_of_memory": (end, lambda: self._out_of_memory(job, end)),
            "node_failure": (end, lambda: self._node_failure(job, end)),
            "node_failure_silent": (end, lambda: self._node_failure(job, end)),
            "requeued": (end, lambda: self._node_failure(job, end)),
            "requeued_new_log": (end, lambda: self._node_failure(job, end)),
        }
        usual = (end, lambda: self._finish(job, end)) if end <= limit else stops["time_limit"]
        job.steps = [stops.get(fault, usual)]

    def _grow(self, job: Job, now: float) -> None:
        """The running job's output in its run folder, as far as it is by now."""
        started = job.started or now
        if job.fault_kind == "time_limit":  # stopped after its optimization's first structures
            done = 0.85 * (now - started) / self._limit_seconds(job)
        else:
            done = (now - started) / self._run_seconds(job)
        part = job.output[: int(len(job.output) * min(1.0, max(0.02, done)))]
        part = part[: part.rfind(b"\n") + 1]
        self._write(self._run_folder(job) / f"{job.stem}.out", part, now)

    def _end(self, job: Job, state: str, when: float) -> None:
        job.state, job.ended = state, float(int(when))
        job.steps = []
        self.slurm.show(job)
        self._event(job, when, f"ended {state}")

    def _finish(self, job: Job, when: float) -> None:
        """Gaussian ended, well or not: the wrapper copies the output and checkpoint back."""
        copied = when - min(60.0, self._run_seconds(job) / 10)
        slow = job.fault_kind == "slow_copy"
        out = job.output[: len(job.output) // 2] if slow else job.output
        self._write(job.folder / f"{job.stem}.out", out, copied)
        if job.checkpoint and not slow:
            self._write(job.folder / f"{job.stem}.fchk.gz", job.checkpoint, copied)
        shutil.rmtree(self._run_folder(job))
        self._log(job, log_checked(job) + log_end(job, when), when)
        self._end(job, "COMPLETED", when)
        if slow:
            whole = when + (job.fault.seconds or self._run_seconds(job) / 20)
            job.steps = [(whole, lambda: self._copied(job, copied, whole))]

    def _copied(self, job: Job, copied: float, when: float) -> None:
        self._write(job.folder / f"{job.stem}.out", job.output, copied)
        self._write(job.folder / f"{job.stem}.fchk.gz", job.checkpoint, copied)
        job.steps = []
        self._event(job, when, "its output is whole now")

    def _time_limit(self, job: Job, when: float) -> None:
        """Slurm stops the wrapper too, so nothing is copied back and the run folder stays."""
        self._grow(job, when)
        self._log(job, log_cancelled(job, when, " DUE TO TIME LIMIT"), when)
        self._end(job, "TIMEOUT", when)

    def _out_of_memory(self, job: Job, when: float) -> None:
        self._log(job, OUT_OF_MEMORY.format(job.id), when)
        self._end(job, "OUT_OF_MEMORY", when)

    def _node_failure(self, job: Job, when: float) -> None:
        if job.fault_kind != "node_failure_silent":
            self._log(job, log_cancelled(job, when, NODE_FAILURE), when)
        if not job.fault_kind.startswith("requeued"):
            self._end(job, "NODE_FAIL", when)
            return
        job.state, job.started = "PENDING", None
        self.slurm.show(job)
        self._event(job, when, "its node failed; Slurm queues it again")
        ready = when + self._queue_seconds(job)
        job.steps = [(ready, lambda: self._start(job, ready, again=True))]

    def _cancel(self, job: Job, when: float) -> None:
        """scancel, by anyone: a pending job never writes a log."""
        if job.state == "RUNNING":
            self._log(job, log_cancelled(job, when) + "Job was cancelled.\n", when)
        self._end(job, "CANCELLED", when)


# ---------- the operator's side: job descriptions, builder, enrollment ----------

FIRST = "#p HF/GenECP Pseudo=Read SCF=Tight\n\n{title}\n\n0 1\n@ATOMS@\n\n@BASIS 1.0@"
NEXT = f"#p {saga_gaussian.LINKED}\n# {{job}}\n\n{{title}}\n\n0 1"
SINGLE = (
    f"#p PBEPBE/GenECP Pseudo=Read Geom=Check Guess=Read\n# {saga_gaussian.DISPERSION} SP"
    "\n\nSingle point\n\n0 1\n\n@BASIS 1.7@"
)
TS_SEARCH = "Opt=(RecalcFC=30,MaxCycles=150,TS,NoLinear,NoEigenTest,Tight)"


def _linked(title: str, optimization: str) -> str:
    jobs = ("SP", "Stable=(Opt,RRHF)", optimization, "Freq")
    return "\n--Link1--\n".join(
        [FIRST.format(title=title), *(NEXT.format(job=job, title=title) for job in jobs)]
    )


JOB_FILES = {
    "min-model.jd": _linked("Minimum", "Opt=Tight"),
    "ts-model.jd": _linked("TS", TS_SEARCH),
    "sp-model.jd": "\n--Link1--\n".join(
        [SINGLE, NEXT.format(job="Stable=(Opt,RRHF)", title="Single point")]
    ),
}
# The input builder: JOB_FILE NAME.xyz nosub writes NAME.inp, as the group's generator does
BUILDER = b"""#!/usr/bin/env python3
import re
import sys
from pathlib import Path

NUMBERS = {"H": 1, "C": 6, "O": 8, "F": 9, "P": 15, "Cl": 17, "Ru": 44}


def basis(elements, scale):
    lines = []
    for element in elements:
        lines.append(element + " 0")
        for shell, exponents in (("S", (40.0, 6.0, 1.2)), ("P", (3.0, 0.6))):
            lines.append("%s %d 1.00" % (shell, len(exponents)))
            for k, exponent in enumerate(exponents):
                value = exponent * NUMBERS[element] * scale
                lines.append("  %.10E  %.10E" % (value, 0.3 + 0.1 * k))
        lines.append("****")
    text = "\\n".join(lines)
    if "Ru" in elements:
        text += "\\n\\nRu 0\\nRU-ECP 3 28\\nF-Komponente\\n1\\n2 1.0000000 0.0000000"
    return text


job_file, name, flag = sys.argv[1:]
assert flag == "nosub"
stem = name[:-4]
atoms = [line for line in Path(name).read_text().splitlines()[2:] if line.strip()]
elements = sorted({line.split()[0] for line in atoms}, key=NUMBERS.get)
steps = Path(job_file).read_text().rstrip().split("\\n--Link1--\\n")
text = "\\n\\n--Link1--\\n".join("%chk=" + stem + "\\n" + step for step in steps) + "\\n\\n"
text = text.replace("@ATOMS@", "\\n".join(atoms))
text = re.sub(r"@BASIS (\\S+)@", lambda m: basis(elements, float(m.group(1))), text)
Path(stem + ".inp").write_text(text)
"""


def install(fake, remote_work: str, monkeypatch, **options) -> Cluster:
    """Set the stand-in account up as the operator does on Saga: the helper's enrollment, the
    job descriptions, builder and wrapper, the scratch root and the standing budget (4 jobs,
    4000 core-hours). `options` go to `Cluster`."""
    from chembook3d.remote import saga_prepare
    from tests.fake_ssh_server import enable_saga_node

    slurm = Slurm(fake.root / "slurm")
    monkeypatch.setenv("PATH", f"{slurm.commands}{os.pathsep}{os.environ['PATH']}")
    enable_saga_node(
        fake,
        remote_work,
        monkeypatch,
        sp=True,
        jobs=JOB_FILES,
        generator=BUILDER,
        wrapper=slurm.wrapper,
    )
    scratch = fake.root / SCRATCH.lstrip("/")
    scratch.mkdir(parents=True, exist_ok=True)
    saga_prepare.enroll_scratch(str(scratch.resolve()))
    saga_prepare.set_budget(4, 4000)
    return Cluster(slurm, scratch.resolve(), **options)


# ---------- by itself ----------


def install_helper(fake, remote_work: str) -> None:
    """The enrolled work folder and the protected helper, of this app's version, in the SSH
    account's home and in the SFTP one (which is the stand-in's root)."""
    from chembook3d.remote import saga_prepare

    (fake.root / remote_work.lstrip("/") / "geometries").mkdir(parents=True, exist_ok=True)
    home = fake.root / "cluster/home/jonas"
    for login_home in (home, fake.root):
        control = login_home / ".local/lib/chembook3d"
        control.mkdir(parents=True, exist_ok=True)
        control.chmod(0o700)
        saga_prepare.atomic_write(
            control / saga_prepare.MARKER, json.dumps({"work_root": remote_work}).encode()
        )
    home.chmod(0o700)
    source = Path(saga_prepare.__file__).read_bytes()
    saga_prepare.atomic_write(fake.saga_control / "saga_prepare.py", source)


def read_plan(path: Path | None) -> list[Fault]:
    if path is None:
        return []
    return [Fault(**line) for line in json.loads(path.read_text(encoding="utf-8"))]


async def _serve(args: argparse.Namespace, monkeypatch) -> None:
    from tests.fake_ssh_server import CODE, PASSWORD, USER, FakeSaga

    def say(text: str) -> None:
        print(text, flush=True)

    faults = read_plan(args.faults)
    fake = FakeSaga(args.root, port=args.port)
    install_helper(fake, WORK)
    cluster = install(
        fake,
        WORK,
        monkeypatch,
        faults=faults,
        seconds_per_job=args.seconds_per_job,
        say=say,
    )
    await fake.start_async()
    say(f"simulated Saga on 127.0.0.1:{fake.port}; work folder {WORK}")
    say(f"log in as {USER} with password '{PASSWORD}' and code {CODE}")
    for fault in faults:
        shown = {k: v for k, v in dataclasses.asdict(fault).items() if v}
        say(f"planned fault: {json.dumps(shown)}")
    while True:
        cluster.tick()
        await asyncio.sleep(0.2)


def main() -> None:
    parser = argparse.ArgumentParser(description="A simulated Saga with a small job queue.")
    parser.add_argument("--root", type=Path, required=True, help="its empty folder")
    parser.add_argument("--port", type=int, default=2222)
    parser.add_argument("--seconds-per-job", type=float, default=60.0)
    parser.add_argument("--faults", type=Path, help="a JSON list of faults")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("the helper runs on Linux only")
    args.root = args.root.resolve()
    args.root.mkdir(parents=True, exist_ok=True)
    with pytest.MonkeyPatch.context() as monkeypatch, contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_serve(args, monkeypatch))


if __name__ == "__main__":
    main()
