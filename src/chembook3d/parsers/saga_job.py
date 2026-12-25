"""Read the Saga UiBKvant wrapper log for one Slurm attempt (D266)."""

import posixpath
import re
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

START = re.compile(r"^Starting job ([0-9]+) on (\S+) on Saga at (.+)$", re.MULTILINE)
CANCELLATION = re.compile(r"\*\*\* JOB ([0-9]+) ON \S+ CANCELLED AT ")
OUT_OF_MEMORY = re.compile(r"\boom[-_ ]kill", re.IGNORECASE)


@dataclass
class JobReport:
    job_id: str
    state: str
    evidence: str
    log_path: str | None = None
    job_name: str | None = None
    node: str | None = None
    started_at: str | None = None
    run_directory: str | None = None
    wrapper_termination: str | None = None
    copy_announced: bool = False
    output_path: str | None = None
    output_note: str | None = None
    steps: list[dict] | None = None

    def start_timestamp(self) -> float | None:
        """Saga's English start line includes the local CET/CEST offset."""
        if not self.started_at:
            return None
        parts = self.started_at.split()
        if len(parts) != 6 or parts[4] not in {"CET", "CEST"}:
            return None
        _, month, day, clock, zone, year = parts
        if not re.fullmatch(r"[0-9]{4}", year):
            return None
        offset = "+0100" if zone == "CET" else "+0200"
        try:
            return parsedate_to_datetime(f"{day} {month} {year} {clock} {offset}").timestamp()
        except (ValueError, OverflowError, OSError):
            return None


def last_start(text: str, job_id: str) -> re.Match[str] | None:
    """The log's last start line when every one names this job, else None: Slurm starts a job
    whose node failed again under its own ID, perhaps in the same log (D337)."""
    starts = list(START.finditer(text))
    return starts[-1] if starts and {m[1] for m in starts} == {job_id} else None


def _cancelled_as(line: str) -> str:
    """What Slurm's "CANCELLED AT" line says ended the job."""
    if "DUE TO TIME LIMIT" in line.upper():
        return "timed_out"
    return "node_failure" if "DUE TO NODE FAIL" in line.upper() else "cancelled"


def _state_after(line: str, job_id: str, state: str) -> str:
    """The job's state once this line of its log is read. An out-of-memory line stands only
    while the wrapper says nothing of the job's end; a cancellation of any kind stands."""
    marker = CANCELLATION.search(line)
    if state == "timed_out":
        return state
    if marker is not None and marker[1] == job_id:
        return _cancelled_as(line)
    if line == "Job was cancelled." and state != "node_failure":
        return "cancelled"
    if state == "started" and OUT_OF_MEMORY.search(line):
        return "out_of_memory"
    if state in {"started", "out_of_memory"}:
        if line == "Job exited normally.":
            return "completed"
        if line.startswith(f"Job {job_id} completed at "):
            return "ended"
    return state


def parse(text: str, job_id: str, log_path: str) -> JobReport:
    text = text.replace("\r\n", "\n")
    start = last_start(text, job_id)
    if start is None:
        return JobReport(job_id, "unknown", "Log does not uniquely identify this attempt.")

    report = JobReport(job_id, "started", start[0], log_path, node=start[2], started_at=start[3])
    lines = text[start.end() :].splitlines()
    stem = posixpath.basename(log_path).removesuffix(".log")
    name = next(
        (line.removeprefix("JobName: ") for line in lines if line.startswith("JobName: ")), ""
    )
    valid_name = name and name not in {".", ".."} and name == posixpath.basename(name)
    if valid_name:
        report.job_name = name
    output = f"{name}.out"
    for index, line in enumerate(lines):
        if line.startswith("Work space: ") and valid_name:
            path = line.removeprefix("Work space: ")
            if (
                path.startswith("/")
                and posixpath.normpath(path) == path
                and posixpath.basename(path) == f"{job_id}-{name}"
            ):
                report.run_directory = path
        if line == "Checking normal termination:":
            following = [s.strip() for s in lines[index + 1 : index + 3]]
            if following == [f"-> {output}", "normally terminated"]:
                report.wrapper_termination = "normal"
        if line.startswith(
            f"WARNING: File {output} does not end with the 'Normal Termination' line."
        ):
            report.wrapper_termination = "abnormal"
        if line == f"Copying './{output}' to submission folder..." and name == stem:
            report.copy_announced = True
        if line.strip() == f"File './{output}' could not be copied back home!":
            report.copy_announced = False
        state = _state_after(line, job_id, report.state)
        if state != report.state:
            report.state, report.evidence = state, line
    return report
