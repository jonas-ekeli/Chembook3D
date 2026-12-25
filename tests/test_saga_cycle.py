"""A whole catalytic cycle on the simulated Saga, driven as Claude drives it: from guess
structures to verified nodes, their single points and an energy profile, by the MCP tools and
the app's own watcher and stop check, with no person in between.

The agent is `tests/saga_agent.py`, the stage `tests/saga_rehearsal.py`, the cluster
`tests/saga_cluster.py`. No time passes while a job runs: the cluster's clock is moved."""

from __future__ import annotations

import sys

import anyio
import pytest

from tests.saga_agent import Agent
from tests.saga_cluster import Fault
from tests.saga_rehearsal import PATHWAY, Rehearsal

# fixtures of the server tests: a home and temp folder of its own, the app, the stand-in Saga
from tests.test_remote import home, local, own_temp, saga  # noqa: F401

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the Saga helper is Linux only")


@pytest.fixture
def stage(local, saga, monkeypatch, tmp_path):  # noqa: F811
    """A rehearsal set up by the person, for the faults and other options it is given."""

    def make(faults=(), **options) -> Rehearsal:
        made = Rehearsal(local, saga, monkeypatch, tmp_path, faults=faults, **options)
        made.person_sets_up()
        return made

    return make


async def check_finished(stage: Rehearsal, agent: Agent) -> None:
    """Every node is verified with its single point, and the cycle's profile at QZ//DZ has
    every value, equal to the library's."""
    assert {t.name: t.stopped for t in agent.tasks if not t.done} == {}, stage.events
    pathway = await stage.tool("get_branch_pathway", branch_id=stage.branch)
    order = [*PATHWAY, "carbene"]
    assert pathway["closed"] and pathway["path"] == [stage.ids[key] for key in order]
    levels = (await stage.tool("get_energy_options"))["levels"]
    [level] = [found["key"] for found in levels if "model-QZ // " in found["label"]]
    true = {key: stage.energies(key) for key in stage.ids}
    for kind in ("E", "G"):
        found = await stage.tool(
            "get_energy_profile", paths=[pathway["path"]], level=level, type=kind
        )
        [profile] = found["profiles"]
        points = profile["points"]
        assert [p["label"] for p in points] == order
        for n, point in enumerate(points):
            assert point["message"] is None and point["mismatch"] is None, point
            used = true["olefin-z"][kind] * (n > 0) - true["olefin-e"][kind] * (n == 6)
            expected = true[point["label"]][kind] - used - true["carbene"][kind]
            # the outputs print the corrections with six decimals
            assert point["relative"] == pytest.approx(expected, abs=3e-6), point["label"]


# About 10 s: 18 jobs, each prepared, submitted, watched and imported over SSH.
def test_clean_cycle_from_guesses_to_the_energy_profile(stage):
    rehearsal = stage()

    async def exercise():
        async with rehearsal:
            tasks = await rehearsal.build()
            agent = Agent(rehearsal.bridge.call, tasks, workarounds=False)
            assert await rehearsal.run(agent)
            await check_finished(rehearsal, agent)
            jobs = rehearsal.cluster.jobs.values()
            assert len(jobs) == 18 and all(job.state == "COMPLETED" for job in jobs)

    anyio.run(exercise)


RECOVERABLE = (
    Fault("time_limit", "carbene", "parent", 1),  # retried once
    Fault("slipped", "pi", "parent", 1),  # the request's second parent, from the first guess
    Fault("slow_copy", "pi", "sp", 1),  # whole a few minutes later
    Fault("wrong_mode", "ts1", "parent", 1),  # a relaxed scan and the TS child from its top
    Fault("requeued_new_log", "metallacycle", "parent", 1),
    Fault("unconverged", "ts2", "child", 1),  # retried once
    Fault("long_queue", "pi2", "parent", 1),
)


# About 18 s: 22 jobs. One time limit is all the budget allows (960 of its 4000 core-hours).
def test_a_cycle_with_recoverable_faults_still_finishes(stage):
    rehearsal = stage(RECOVERABLE)

    async def exercise():
        async with rehearsal:
            agent = Agent(rehearsal.bridge.call, await rehearsal.build())
            rehearsal.saga.drop_submit_reply = True
            slurm = rehearsal.cluster.slurm
            rehearsal.interruptions = {3: slurm.fails, 5: lambda: slurm.fails(False)}
            assert await rehearsal.run(agent)
            await check_finished(rehearsal, agent)
            jobs = rehearsal.cluster.jobs.values()
            assert {job.fault for job in jobs if job.fault} == set(RECOVERABLE)
            # what it had to find out by itself (saga_agent.py marks each place)
            assert set(agent.went_around) == {2, 3, 4}

    anyio.run(exercise)


# ---------- one fault at a time ----------
# What the agent is told, and whether that leads on. The agent takes no way around a finding
# here, so a case that a fix makes finish will fail, and moves to RECOVERS.

RECOVERS = {  # (fault, node, job): a part of what the agent hears
    ("time_limit", "olefin-z", "sp"): "class wall time",
    ("unconverged", "olefin-z", "parent"): "Retry once: retry_saga_node_job on this attempt",
    ("one_mode", "olefin-z", "parent"): "run one more minimum with prepare_saga_node_parent",
    ("long_queue", "olefin-z", "parent"): "verified minimum",
    ("wrong_mode", "ts1", "parent"): "next prepare_saga_scan_top or prepare_saga_scan_next",
    ("wrong_mode", "ts1", "child"): "moves no frozen bond enough",
    ("two_modes", "ts1", "child"): "2 imaginary frequencies",
    # FINDING 11 stands (the TS is refused after a scan); the second parent then leads on
    ("wrong_mode", "ts2", "parent"): "does not move atoms 1 and 8 enough",
    # D337: followed through the node failure to the end of the second start
    ("requeued", "olefin-z", "parent"): "verified minimum",
    ("requeued_new_log", "olefin-z", "parent"): "verified minimum",
}
STOPS = {  # (fault, node, job): (days until it hears of it, a part of why it stopped)
    # By design (D272c, D272d): never resubmitted
    ("scf_failure", "olefin-z", "parent"): (0, "scf_failure: Error termination"),
    ("truncated", "olefin-z", "parent"): (0, "crash: The output stops in step 5 of 5"),
    ("time_limit", "ts1", "child"): (1, "Its retry needs its own checkpoint, which did not"),
    # FINDING 2: the retry that the app proposed cannot be imported
    ("unconverged", "ts1", "child"): (0, "The geometry of step 2 differs from the node 'ts1'"),
    # FINDING 3: neither can the second parent of a minimum that slipped
    ("slipped", "pi", "parent"): (0, "The geometry of step 5 differs from the node 'pi'"),
    # FINDING 4: a part of an output is imported for good
    ("slow_copy", "olefin-z", "sp"): (0, "not all 2 steps terminated normally"),
    # D337: Slurm said it was over at one look, and the log nothing more at the next one, which
    # is a day later here (`saga_rehearsal.IDLE`) and half an hour in the app
    ("node_failure", "olefin-z", "parent"): (1, "node_failure: Slurm says NODE_FAIL. slurmstepd"),
    ("node_failure_silent", "olefin-z", "parent"): (1, "node_failure: Slurm says NODE_FAIL. The"),
    ("cancelled_pending", "olefin-z", "parent"): (1, "cancelled: Slurm says CANCELLED. It has no"),
    ("out_of_memory", "olefin-z", "parent"): (1, "crash: Slurm says OUT_OF_MEMORY. slurmstepd"),
}


async def one_node(stage: Rehearsal, name: str) -> Agent:
    """An agent with one node of the cycle, in an investigation that knows the basis sets."""
    tasks = await stage.build((name,))
    stage.know_names()
    # through the stage, whose bridge is another one after a restart of the app
    return Agent(lambda *call: stage.bridge.call(*call), tasks, workarounds=False)


# 1 to 3 s each, about 35 s together: every case is an app, a login and one to four jobs.
@pytest.mark.parametrize("case", [*RECOVERS, *STOPS], ids="-".join)
def test_one_fault(stage, case):
    rehearsal = stage([Fault(*case, attempt=1)])

    async def exercise():
        async with rehearsal:
            agent = await one_node(rehearsal, case[1])
            start = rehearsal.cluster.clock.now()
            assert await rehearsal.run(agent, looks=30)
            [task] = agent.tasks
            if case in RECOVERS:
                assert task.done, task.stopped
                assert any(RECOVERS[case] in heard for heard in agent.heard), agent.heard
                return
            days, why = STOPS[case]
            assert why in task.stopped
            assert int((rehearsal.cluster.clock.now() - start) / 86400) == days

    anyio.run(exercise)


# ---------- interruptions ----------


# About 2 s each: an app, a login and two jobs.
@pytest.mark.parametrize("interruption", ["login_ends", "keeper_ends", "app_restarts"])
def test_the_work_goes_on_after_the_person_puts_an_interruption_right(stage, interruption):
    rehearsal = stage()

    async def exercise():
        async with rehearsal:
            agent = await one_node(rehearsal, "olefin-z")
            rehearsal.interruptions = {1: getattr(rehearsal, interruption)}
            ended = await rehearsal.run(agent, looks=3)
            # held for the login that is gone; let go when "Work on its own" is off again
            assert ended is (interruption == "app_restarts")
            assert not agent.tasks[0].done and not agent.tasks[0].stopped
            if ended:
                await rehearsal.turn_on()
            else:
                rehearsal.log_in()
            assert await rehearsal.run(agent)
            assert agent.tasks[0].done and len(rehearsal.cluster.jobs) == 2

    anyio.run(exercise)


def test_a_lost_reply_or_an_unreachable_slurm_costs_no_job(stage):
    rehearsal = stage()

    async def exercise():
        async with rehearsal:
            agent = await one_node(rehearsal, "olefin-z")
            rehearsal.saga.drop_submit_reply = True
            rehearsal.cluster.slurm.fails()
            rehearsal.interruptions = {3: lambda: rehearsal.cluster.slurm.fails(False)}
            assert await rehearsal.run(agent)
            assert agent.tasks[0].done and len(rehearsal.cluster.jobs) == 2

    anyio.run(exercise)


def test_a_submission_that_slurm_refuses_stops_the_node(stage):
    """The wrapper prints no receipt: the attempt is uncertain and never submitted again."""
    rehearsal = stage()

    async def exercise():
        async with rehearsal:
            agent = await one_node(rehearsal, "olefin-z")
            rehearsal.cluster.slurm.refuses("Socket timed out on send/recv operation")
            assert await rehearsal.run(agent)
            [task] = agent.tasks
            assert task.stopped.startswith("uncertain: The wrapper did not return")
            # D338: listed as uncertain, with the wrapper's words, never "submit it"
            listed = await rehearsal.tool(
                "list_saga_node_attempts", server_id="saga", node_id=task.node_id
            )
            [attempt] = listed["attempts"]
            assert attempt["state"] == "uncertain"
            assert "It printed: " in attempt["detail"] and "Socket timed out" in attempt["detail"]
            assert "never submit it again or prepare another" in listed["next"]
            assert "submit them with" not in listed["next"]
            again = await rehearsal.tool(
                "submit_prepared_job", server_id="saga", attempt=attempt["attempt"]
            )
            assert "never submit it again" in str(again)
            note = await rehearsal.tool("read_node_handover", node_id=task.node_id)
            assert "uncertain, no Slurm job (The wrapper" in note["note"]
            assert "Socket timed out" in note["note"]
            # and it holds a job's place and core-hours
            budget = (await rehearsal.tool("get_saga_budget", server_id="saga"))["budget"]
            assert (budget["in_flight"], budget["spent"]) == (1, 960)

    anyio.run(exercise)
