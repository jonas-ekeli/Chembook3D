"""Cloud jobs made before D318 (FR-CLOUD-16), written on disk as the app wrote them then: no
code path makes one now, but they stay listed and their results still import."""

from pathlib import Path
from typing import Any

from chembook3d import cloud_jobs


def write_old_job(
    folder: Path, name: str, kind: str | None = None, state: str = "draft", **fields: Any
) -> dict[str, Any]:
    """A job folder with job.md and job.json; `kind` "scan_path" with `scan_path` holding the
    ends (`start_id`, `end_id`, `start_label`, `end_label`, `edge_id`), else a free-form xTB job."""
    job_id = cloud_jobs._new_id(folder, name)
    path = cloud_jobs.jobs_dir(folder) / job_id
    cloud_jobs._write(path / cloud_jobs.JOB_MD, f"# Job {job_id}: {name}\n\nxtb --opt\n")
    record: dict[str, Any] = {
        "id": job_id,
        "name": name,
        "created": cloud_jobs._now(),
        "inputs": [],
        "state": state,
        "started": None,
        "branch": None,
        "commit": None,
        "session_id": None,
        "session_url": None,
        "launch_error": None,
        "fetched": None,
        **({"kind": kind} if kind else {}),
        **fields,
    }
    cloud_jobs._save_job(folder, record)
    return record
