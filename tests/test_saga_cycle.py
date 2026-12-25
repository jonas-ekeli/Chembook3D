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
            agent = Agent(rehearsal.bridge.call, await rehearsal.build())
            await rehearsal.run(agent)
            await check_finished(rehearsal, agent)
            jobs = rehearsal.cluster.jobs.values()
            assert len(jobs) == 18 and all(job.state == "COMPLETED" for job in jobs)

    anyio.run(exercise)
