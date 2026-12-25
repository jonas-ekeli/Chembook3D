"""The simulated Saga of `tests/saga_cluster.py`: its commands, logs and outputs as the helper
and the app's own parsers read them, and a run of it by itself, as a person starts it."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest

from chembook3d import keep_going, saga_watch
from chembook3d.parsers import gaussian, saga_job
from chembook3d.remote import saga_prepare as helper
from tests import saga_cluster, saga_library
from tests.saga_agent import Agent
from tests.saga_cluster import HOUR, Cluster, Fault, Slurm
from tests.saga_rehearsal import Stage, xyz_text
from tests.test_remote import home, local, own_temp  # noqa: F401

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper is Linux only")
SACCT = ("-X", "-n", "-P", "-o", "State,Start,End")


class Site:
    """The cluster alone, with a submission folder as the helper makes it."""

    def __init__(self, folder: Path, *faults: Fault):
        self.slurm = Slurm(folder / "slurm")
        self.cluster = Cluster(self.slurm, folder / "scratch", faults)
        self.folder = folder / "submission"
        self.folder.mkdir()
        for name, data in (("build", saga_cluster.BUILDER), ("wrapper", self.slurm.wrapper)):
            (folder / name).write_bytes(data)
            (folder / name).chmod(0o755)
        self.tools = folder

    def run(self, *command) -> subprocess.CompletedProcess:
        return subprocess.run(command, cwd=self.folder, capture_output=True, text=True)

    def slurm_says(self, name: str, *words: str) -> str:
        done = self.run(str(self.slurm.commands / name), *words)
        return done.stdout.strip() or done.stderr.strip()

    def submit(self, key: str) -> str:
        """A minimum of a structure of the library, through the builder and the wrapper."""
        true = self.cluster.library[key]
        guess = saga_library.distorted(true.positions, 0.05, 1)
        (self.folder / f"{key}.xyz").write_text(xyz_text(true.elements, guess))
        (self.folder / "min.jd").write_text(saga_cluster.JOB_FILES["min-model.jd"])
        built = self.run(str(self.tools / "build"), "min.jd", f"{key}.xyz", "nosub")
        assert built.returncode == 0, built.stderr
        words = (f"{key}.inp", "-n", "1", "-c", "40", "-t", "24")
        receipt = self.run(str(self.tools / "wrapper"), *words).stdout
        job_id = receipt.removeprefix("Submitted batch job ").strip()
        assert job_id.isdigit(), receipt
        self.cluster.tick()
        return job_id

    def later(self, hours: float) -> None:
        self.cluster.clock.advance(hours * HOUR)
        self.cluster.tick()

    def log(self, key: str) -> str:
        return (self.folder / f"{key}.log").read_text()


def test_the_commands_answer_as_the_helper_asks(tmp_path):
    site = Site(tmp_path)
    job = site.submit("olefin-z")
    queue = ("-h", "-j", job, "-o", "%T")
    assert site.slurm_says("squeue", *queue) == "PENDING"
    assert site.slurm_says("sacct", "-j", job, *SACCT) == "PENDING|Unknown|Unknown"
    assert not (site.folder / "olefin-z.log").exists()  # it appears when the job starts
    site.later(1)
    assert site.slurm_says("squeue", *queue) == "RUNNING"
    state, start, end = site.slurm_says("sacct", "-j", job, *SACCT).split("|")
    assert (state, end) == ("RUNNING", "Unknown") and "T" in start
    assert f"Work space: {tmp_path}/scratch/{job}-olefin-z" in site.log("olefin-z")
    assert not (site.folder / "olefin-z.out").exists()  # it grows in the run folder
    site.later(3)
    assert "Invalid job id" in site.slurm_says("squeue", *queue)
    assert site.slurm_says("sacct", "-j", job, *SACCT[:-1], "State") == "COMPLETED"
    assert {"olefin-z.out", "olefin-z.fchk.gz"} <= {p.name for p in site.folder.iterdir()}


def test_scancel_an_unreachable_slurm_and_a_refused_submission(tmp_path):
    site = Site(tmp_path)
    job = site.submit("olefin-z")
    site.slurm.fails()
    assert "Unable to contact slurm controller" in site.slurm_says("sacct", "-j", job, *SACCT)
    site.slurm.fails(False)
    site.later(1)
    assert site.slurm_says("scancel", job) == ""
    site.cluster.tick()
    assert site.slurm_says("sacct", "-j", job, *SACCT).startswith("CANCELLED by 1000|")
    assert helper.log_ending(site.log("olefin-z"), job)[0] == "cancelled"
    site.slurm.refuses("Invalid account")
    refused = site.run(str(tmp_path / "wrapper"), "x.inp", "-n", "1", "-c", "40", "-t", "24")
    assert refused.stdout == "" and "Invalid account" in refused.stderr


@pytest.mark.parametrize("key", ["olefin-z", "metallacycle"])
def test_an_output_passes_the_apps_parser(tmp_path, key):
    site = Site(tmp_path)
    job = site.submit(key)
    site.later(4)
    assert saga_job.parse(site.log(key), job, f"{site.folder}/{key}.log").state == "completed"
    assert helper.log_ending(site.log(key), job)[0] == "ended"
    steps = gaussian.parse((site.folder / f"{key}.out").read_text()).steps
    assert len(steps) == 5 and all(step.termination == "normal" for step in steps)
    true = site.cluster.library[key]
    assert steps[-1].scf_energy == pytest.approx(true.energies["DZ"], abs=1e-6)
    assert len(steps[-1].frequencies) == 3 * len(true.elements) - 6
    assert min(steps[-1].frequencies) > 0


# fault: (sacct's state, the helper's reading of the log, whether an output is copied back)
ENDS = {
    "time_limit": ("TIMEOUT", "wall_time", False),
    "out_of_memory": ("OUT_OF_MEMORY", "crash", False),
    "node_failure": ("NODE_FAIL", "node_failure", False),
    "node_failure_silent": ("NODE_FAIL", "running", False),
    "requeued": ("COMPLETED", "ended", True),  # two starts in one log
    "requeued_new_log": ("COMPLETED", "ended", True),
    "crash": ("COMPLETED", "ended", True),
    "scf_failure": ("COMPLETED", "ended", True),
    "truncated": ("COMPLETED", "ended", True),
}


@pytest.mark.parametrize("kind", ENDS)
def test_how_a_faulty_job_ends(tmp_path, kind):
    site = Site(tmp_path, Fault(kind))
    job = site.submit("olefin-z")
    for _ in range(2):
        site.later(25)
    state, ending, copied = ENDS[kind]
    assert site.slurm_says("sacct", "-j", job, *SACCT).startswith(f"{state}|")
    assert helper.log_ending(site.log("olefin-z"), job)[0] == ending
    output = site.folder / "olefin-z.out"
    assert output.exists() is copied
    if copied:
        whole = output.read_text().rstrip().rpartition("\n")[2]
        assert whole.startswith(" Normal termination") is kind.startswith("requeued")
    else:  # what the time limit's copy is made from (A220)
        assert (tmp_path / "scratch" / f"{job}-olefin-z" / "olefin-z.out").stat().st_size


def test_a_fault_plan_names_known_faults_and_fits_its_jobs(tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps([{"kind": "crash", "node": "ts1", "job": "child", "attempt": 2}]))
    [fault] = saga_cluster.read_plan(plan)
    retried = SimpleNamespace(node="ts1", kind="child", attempt=2, order=7)
    assert fault.fits(retried)
    assert not fault.fits(SimpleNamespace(node="ts1", kind="child", attempt=1, order=3))
    assert saga_cluster.read_plan(None) == []
    plan.write_text('[{"kind": "earthquake"}]')
    with pytest.raises(ValueError, match="No such fault: earthquake"):
        saga_cluster.read_plan(plan)


# About 7 s, of real time: three jobs of 1 s each, in a process of its own.
def test_by_itself_it_serves_the_app(local, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(keep_going, "WAIT", 0.0)
    plan = tmp_path / "plan.json"
    plan.write_text('[{"kind": "unconverged", "job": "parent", "attempt": 1}]')
    options = ("--port", "0", "--seconds-per-job", "1", "--faults", str(plan))
    command = (sys.executable, "-m", "tests.saga_cluster", "--root", str(tmp_path / "saga"))
    with subprocess.Popen(
        [*command, *options], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    ) as process:
        try:
            first = process.stdout.readline()
            port = int(first.partition("127.0.0.1:")[2].partition(";")[0])
            stage = Stage(local, SimpleNamespace(port=port), tmp_path)
            stage.person_sets_up()
            anyio.run(_one_species, stage)
        finally:
            process.terminate()
            said = process.stdout.read()
    assert "(parent 1): submitted, planned: unconverged" in said, said
    assert said.count("ended COMPLETED") == 3, said


async def _one_species(stage: Stage) -> None:
    async with stage:
        tasks = await stage.build(("olefin-z",))
        stage.know_names()
        agent = Agent(stage.bridge.call, tasks)
        await agent.turn()
        with anyio.fail_after(60):
            while (answer := await stage.stop_check())["decision"] != "stop":
                if answer["decision"] == "block":
                    await agent.turn(answer["reason"])
                else:
                    await anyio.sleep(0.2)
                    await saga_watch.check(stage.local.app, force=True)
        assert tasks[0].done, tasks[0].stopped
