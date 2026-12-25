"""A whole catalytic cycle on the simulated Saga, driven as Claude drives it: from guess
structures to verified nodes, their single points and an energy profile, by the MCP tools and
the app's own watcher and stop check, with no person in between.

The agent is `tests/saga_agent.py`, the stage `tests/saga_rehearsal.py`, the cluster
`tests/saga_cluster.py`. No time passes while a job runs: the cluster's clock is moved."""

from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from datetime import UTC, datetime

import anyio
import pytest

from chembook3d import saga_records, saga_slip, saga_watch
from chembook3d.api import hpc_jobs
from chembook3d.models import Calculation
from tests.saga_agent import Agent
from tests.saga_cluster import Fault
from tests.saga_rehearsal import LOOK, PATHWAY, Rehearsal

# fixtures of the server tests: a home and temp folder of its own, the app, the stand-in Saga
from tests.test_remote import (  # noqa: F401
    ORIGIN,
    _import_onto,
    _local_optimization,
    home,
    local,
    own_temp,
    saga,
)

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
            agent = Agent(rehearsal.bridge.call, tasks)
            assert await rehearsal.run(agent)
            await check_finished(rehearsal, agent)
            jobs = rehearsal.cluster.jobs.values()
            assert len(jobs) == 18 and all(job.state == "COMPLETED" for job in jobs)
            # D342: no node warns of another geometry, nor of its constrained parent's end
            for node_id in rehearsal.ids.values():
                found = await rehearsal.tool("get_node", node_id=node_id)
                assert "W-GEOM" not in str(found["warnings"]), found["label"]
            assert not any("bonds changed" in heard for heard in agent.heard)
            # T-SSH-78: a refusal for the budget is no lost connection
            refused = [
                answer.text
                for name, _, answer in agent.log
                if name == "submit_prepared_job" and not answer.ok
            ]
            assert refused and not any("reconnecting" in text for text in refused)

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

    anyio.run(exercise)


# ---------- one fault at a time ----------
# What the agent is told, and whether that leads on. A case that a fix makes finish will fail
# under STOPS, and moves to RECOVERS.

RECOVERS = {  # (fault, node, job): a part of what the agent hears
    ("time_limit", "olefin-z", "sp"): "class wall time",
    ("unconverged", "olefin-z", "parent"): "Retry once: retry_saga_node_job on this attempt",
    # D342: the second minimum starts from the first one's displaced end, and is compared with
    # the guess that one started from
    ("one_mode", "olefin-z", "parent"): "no imaginary frequency; the bonds are the same as at",
    ("long_queue", "olefin-z", "parent"): "verified minimum",
    ("wrong_mode", "ts1", "parent"): "next prepare_saga_scan_top or prepare_saga_scan_next",
    ("wrong_mode", "ts1", "child"): "moves no frozen bond enough",
    ("two_modes", "ts1", "child"): "2 imaginary frequencies",
    # FINDING 11 stands (the TS is refused after a scan); the second parent then leads on
    ("wrong_mode", "ts2", "parent"): "does not move atoms 1 and 8 enough",
    # D337: followed through the node failure to the end of the second start
    ("requeued", "olefin-z", "parent"): "verified minimum",
    ("requeued_new_log", "olefin-z", "parent"): "verified minimum",
    ("unconverged", "ts1", "child"): "Saga TS child retry of node ts1",
    ("slipped", "pi", "parent"): "its end replaced the node's earlier geometry",
    ("slow_copy", "olefin-z", "sp"): "Nothing more to prepare for this node",
}
STOPS = {  # (fault, node, job): (days until it hears of it, a part of why it stopped)
    # By design (D272c, D272d): never resubmitted
    ("scf_failure", "olefin-z", "parent"): (0, "scf_failure: Error termination"),
    ("truncated", "olefin-z", "parent"): (0, "crash: The output stops in step 5 of 5"),
    ("time_limit", "ts1", "child"): (1, "Its retry needs its own checkpoint, which did not"),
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
    return Agent(lambda *call: stage.bridge.call(*call), tasks)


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


# ---------- what a result continues or replaces on its node ----------


async def geometry_of(stage: Rehearsal, name: str) -> str:
    return (await stage.tool("get_node", node_id=stage.ids[name]))["xyz"]


async def calculations_of(stage: Rehearsal, name: str) -> list[dict]:
    return (await stage.http.get(f"/api/nodes/{stage.ids[name]}/calculations")).json()


async def undo_import(stage: Rehearsal, name: str, file: str) -> None:
    """The person undoes the import of a file, in the node's history."""
    found = await stage.http.get("/api/history", params={"record_id": stage.ids[name]})
    entry = next(
        e for e in found.json() if e["undo"] == "import" and e["new_value"]["file"] == file
    )
    undone = await stage.http.post(f"/api/history/{entry['id']}/undo", headers=ORIGIN)
    assert undone.is_success, undone.text


def local_optimization(start: str, end: str) -> str:
    """A MACE optimization's result.json between two XYZ texts."""
    rows = [[line.split() for line in xyz.splitlines()[2:]] for xyz in (start, end)]
    first, last = ([("", 0, *map(float, r[1:4])) for r in part] for part in rows)
    data = json.loads(_local_optimization(first, last, "MACE", "MACE-OMOL-0"))
    return json.dumps({**data, "elements": [r[0] for r in rows[0]]})


# About 2 s each.
@contextmanager
def hidden_receipts(stage: Rehearsal):
    """Each tool sees Saga's control folder as while the submission wrapper still works: the
    claims without their receipts."""
    call = stage.bridge.call

    async def without(name, arguments):
        receipts = list(stage.saga.saga_control.glob("node-*.submit.done"))
        for receipt in receipts:
            receipt.rename(receipt.with_suffix(".late"))
        try:
            return await call(name, arguments)
        finally:
            for receipt in receipts:
                receipt.with_suffix(".late").rename(receipt)

    stage.bridge.call = without
    try:
        yield
    finally:
        stage.bridge.call = call


@pytest.mark.parametrize("case", ["scan_top", "from_a_local_minimum"])
def test_a_retry_continues_what_the_stopped_job_would_have(stage, case):
    """T-SSH-75: the retry of a TS child from a scan's top, and that of a minimum that started
    at the node's MACE geometry and hit its time limit (read from its time-limit copy, A220)."""
    faults, name = {
        "scan_top": (
            [
                ("two_modes", "ts1", "child", 1),
                ("wrong_mode", "ts1", "parent", 2),
                ("unconverged", "ts1-scan-top", "child", 1),
            ],
            "ts1",
        ),
        "from_a_local_minimum": ([("time_limit", "olefin-z", "parent", 1)], "olefin-z"),
    }[case]
    rehearsal = stage([Fault(*fault) for fault in faults])

    async def exercise():
        async with rehearsal:
            agent = await one_node(rehearsal, name)
            if case == "from_a_local_minimum":
                guess = await geometry_of(rehearsal, name)
                text = local_optimization(guess, rehearsal.guess(name, 0.3))  # far from the end
                await _import_onto(rehearsal.http, rehearsal.ids[name], "mace.json", text)
            assert await rehearsal.run(agent)
            assert agent.tasks[0].done, agent.tasks[0].stopped
            found = await calculations_of(rehearsal, name)
            [retry] = [c for c in found if c["node_geometry"]]
            assert "Retry (D272c)" in retry["notes"] and not retry["warnings"]
            if case == "from_a_local_minimum":
                assert "read from its time-limit copy" in retry["notes"]
                [before] = [c for c in found if c["pre_optimization"]]
                assert before["level"]["method"] == "MACE-OMOL-0"

    anyio.run(exercise)


# About 4 s: three jobs, and the second parent's import tried in each state of the node.
def test_a_second_parent_replaces_only_a_geometry_nothing_rests_on(stage):
    """T-SSH-75, D336: the end of a slipped minimum gives way to the request's second parent,
    undoing that brings it back, and it stays when anything else rests on it."""
    rehearsal = stage([Fault("slipped", "pi", "parent", 1)])

    async def exercise():
        async with rehearsal:
            agent = await one_node(rehearsal, "pi")
            node_id = rehearsal.ids["pi"]
            guess = await geometry_of(rehearsal, "pi")
            assert await rehearsal.run(agent)
            assert agent.tasks[0].done, agent.tasks[0].stopped
            listed = await rehearsal.tool(
                "list_saga_node_attempts", server_id="saga", node_id=node_id
            )
            parents = {a["input_name"]: a["attempt"] for a in listed["attempts"]}
            first, second = parents["pi.inp"], parents["pi-v2.inp"]
            right = await geometry_of(rehearsal, "pi")

            # T-SSH-78, D342: what Claude heard of the first one: the bonds, and not its single
            # point first; the verdict, the notes and the list keep it, `verified` is as it was
            told = agent.heard[0]
            bonds = "C8–C11 formed (2.76 → 1.58 Å), "
            assert "check: verified minimum: " in told and bonds in told
            assert "Next: It may be another structure than the node: compare it with" in told
            assert ": the request's second parent, from the original guess" in told
            assert "if that slips too, one relaxed scan of the changed bond" in told
            assert "Prepare its single point" in told.split("Only if this change is what the")[1]
            checked = (await agent.saga("verify_saga_node_result", attempt=first)).data
            assert checked["verified"] and [8, 11] in [b["atoms"] for b in checked["changed_bonds"]]
            [listed] = [a for a in listed["attempts"] if a["attempt"] == first]
            assert listed["verified"] and bonds in listed["verdict"]
            assert "the bonds are the same as at the start; its end replaced" in agent.heard[1]

            async def importing(attempt: str) -> str:
                """The refusal of an attempt's import; "" when it was imported."""
                return await answer("import_saga_node_result", attempt)

            async def answer(tool: str, attempt: str) -> str:
                found = await agent.saga(tool, attempt=attempt)
                return "" if found.ok else found.text

            # The first parent's calculations are beside the node's geometry; energies are the
            # second's; the notes and the history say what was replaced.
            found = await calculations_of(rehearsal, "pi")
            old, new = [c for c in found if c["type"] == "optimization"]
            assert new["node_geometry"] and not old["node_geometry"]
            assert not old["pre_optimization"] and not old["warnings"]
            assert bonds in old["notes"] and bonds not in new["notes"]
            assert f"the end of parent attempt {first}" in new["notes"]
            history = await rehearsal.http.get("/api/history", params={"record_id": node_id})
            [said] = [
                e["new_value"] for e in history.json() if e["action"] == "saga_geometry_replaced"
            ]
            assert (said["attempt"], said["by"]) == (first, second)
            assert f"is the end of attempt {second}" in await answer("prepare_saga_node_sp", first)
            checked = await agent.saga("verify_saga_node_result", attempt=second)
            assert checked.data["verified"] and checked.data["replaced"] == first

            # Undone, the first one's end is the node's geometry again; and it stays.
            await undo_import(rehearsal, "pi", "pi-v2-sp.out")
            await undo_import(rehearsal, "pi", "pi-v2.out")
            slipped = await geometry_of(rehearsal, "pi")
            assert slipped not in (guess, right)
            assert "coordinates were changed since its import" in await importing(second)
            assert await saga_watch.check(rehearsal.local.app) == []  # nor by the watcher
            assert await geometry_of(rehearsal, "pi") == slipped

            # A calculation at it keeps it too: here a local optimization that started there.
            await undo_import(rehearsal, "pi", "pi.out")
            assert await geometry_of(rehearsal, "pi") == guess
            assert not await importing(first)
            text = local_optimization(slipped, rehearsal.guess("pi", 0.03))
            await _import_onto(rehearsal.http, node_id, "mace.json", text)
            refused = await importing(second)
            assert "the optimization" in refused and "rests on it" in refused
            assert "undo that attempt's import (undo_import)" in refused
            await undo_import(rehearsal, "pi", "mace.json")

            # So does a job prepared from it; without one, the second parent replaces it again.
            single = await agent.saga("prepare_saga_node_sp", attempt=first)
            assert f"Saga attempt {single.data['attempt']} was" in await importing(second)
            folder = rehearsal.local.app.state.investigation.folder
            saga_records.remove(folder, single.data["attempt"])
            assert not await importing(second)
            assert await geometry_of(rehearsal, "pi") == right

            # The earlier parent never replaces the later one, and here it is the slipped one.
            await undo_import(rehearsal, "pi", "pi-v2.out")
            await undo_import(rehearsal, "pi", "pi.out")
            assert not await importing(second)
            refused = await importing(first)
            assert "(D345). Go on from attempt " + second in refused

    anyio.run(exercise)


# About 3 s: two jobs, and the second one's import tried with what is known of the bonds.
def test_a_slipped_second_parent_never_replaces_one_with_the_right_bonds(stage, monkeypatch):
    """T-SSH-79, D345: a first parent with an imaginary mode and the bonds of its guess stays the
    node's geometry when the second one slipped, or when that is not known; the agent hears why
    and stops, and the watcher does not try again."""
    rehearsal = stage([Fault("one_mode", "pi", "parent", 1), Fault("slipped", "pi", "parent", 2)])
    unreadable = set()  # the inputs whose start cannot be read
    start_of = saga_slip.work_start
    monkeypatch.setattr(
        saga_slip,
        "work_start",
        lambda folder, record: (
            None if record["input_name"] in unreadable else start_of(folder, record)
        ),
    )

    async def exercise():
        async with rehearsal:
            agent = await one_node(rehearsal, "pi")
            assert await rehearsal.run(agent)
            [task] = agent.tasks
            assert "C8–C11 formed (2.76 → 1.58 Å), so it may be another" in task.stopped
            assert "Report both to the person and stop this node" in task.stopped
            assert "completed, not imported: " in agent.heard[1]
            assert "with the choices it asks for" not in agent.heard[1]
            assert len(rehearsal.cluster.jobs) == 2
            right = await geometry_of(rehearsal, "pi")
            folder = rehearsal.local.app.state.investigation.folder
            names = {d["prepared"]["input_name"]: a for a, d in saga_records.attempts(folder)}
            second = names["pi-v2.inp"]

            async def importing() -> str:
                found = await agent.saga("import_saga_node_result", attempt=second)
                return "" if found.ok else found.text

            unreadable.add("pi-v2.inp")
            assert "bonds changed since its start is not known" in await importing()
            assert await geometry_of(rehearsal, "pi") == right
            # When the first one's own start is not known, D336 holds as before.
            unreadable.add("pi.inp")
            assert not await importing()
            assert await geometry_of(rehearsal, "pi") != right
            # Undone, the watcher does not ask Saga for it again, now or later.
            await undo_import(rehearsal, "pi", "pi-v2.out")
            unreadable.clear()
            tried = []
            monkeypatch.setattr(saga_watch, "_import", lambda *a: tried.append(a))
            await rehearsal.look()
            assert not tried and await geometry_of(rehearsal, "pi") == right

    anyio.run(exercise)


# About 6 s: seven jobs, and the second child's import tried in each state of the node.
def test_a_second_ts_child_replaces_only_one_that_is_known_to_be_wrong(stage):
    """T-SSH-75, D336: the end of a TS child from a scan's top that has two imaginary modes
    gives way to the request's second child, from the second parent's mode; never when the first
    is verified or not judged, when a job rests on it, or when the second's start is not shown."""
    rehearsal = stage(
        [Fault("wrong_mode", "ts1", "parent", 1), Fault("two_modes", "ts1-scan-top", "child", 1)]
    )

    async def exercise():
        async with rehearsal:
            agent = await one_node(rehearsal, "ts1")
            node_id = rehearsal.ids["ts1"]
            assert await rehearsal.run(agent)
            assert agent.tasks[0].done, agent.tasks[0].stopped
            folder = rehearsal.local.app.state.investigation.folder
            made = {a: d["prepared"] for a, d in saga_records.attempts(folder)}
            children = [a for a, record in made.items() if record.get("kind") == "child"]
            [first] = [a for a in children if made[a].get("scan_attempt")]
            [second] = [a for a in children if a != first]
            parent = made[second]["parent_attempt"]
            files = {a: made[a]["input_name"].replace(".inp", ".out") for a in made}
            right = await geometry_of(rehearsal, "ts1")

            async def importing(attempt: str) -> str:
                """The refusal of an attempt's import; "" when it was imported."""
                found = await agent.saga("import_saga_node_result", attempt=attempt)
                return "" if found.ok else found.text

            def record_of(attempt: str, part: str, **changes) -> dict:
                """Change a part of an attempt's file; what it was before."""
                before = saga_records.load(folder, attempt)[part]
                saga_records.change(
                    folder, attempt, lambda data: {**data, part: {**before, **changes}}
                )
                return before

            # The first child's calculations are beside the node's geometry; the notes, the
            # verdict and the history say what was replaced.
            found = await calculations_of(rehearsal, "ts1")
            old, new = [c for c in found if c["type"] == "ts_optimization"]
            assert new["node_geometry"] and not old["node_geometry"]
            assert not (old["pre_optimization"] or old["warnings"] or new["warnings"])
            warned = (await rehearsal.tool("get_node", node_id=node_id))["warnings"]
            theirs = [c["id"] for c in found if first in c["notes"] or second in c["notes"]]
            assert not {w.get("calculation_id") for w in warned}.intersection(theirs)
            assert f"the end of TS child attempt {first}" in new["notes"]
            history = await rehearsal.http.get("/api/history", params={"record_id": node_id})
            [said] = [
                e["new_value"] for e in history.json() if e["action"] == "saga_geometry_replaced"
            ]
            assert (said["attempt"], said["by"], said["kind"]) == (first, second, "child")
            checked = await agent.saga("verify_saga_node_result", attempt=second)
            assert checked.data["verified"] and checked.data["replaced"] == first

            # Undone, the first one's end is the node's geometry again; and it stays.
            [single] = [f for a, f in files.items() if made[a].get("kind") == "sp"]
            await undo_import(rehearsal, "ts1", single)
            await undo_import(rehearsal, "ts1", files[second])
            wrong = await geometry_of(rehearsal, "ts1")
            assert wrong != right
            assert "coordinates were changed since its import" in await importing(second)
            assert await geometry_of(rehearsal, "ts1") == wrong

            # A verified child is never replaced, nor one that was not judged.
            await undo_import(rehearsal, "ts1", files[first])
            assert not await importing(first)
            assert await geometry_of(rehearsal, "ts1") == wrong
            verdict = record_of(first, "verification", verified=True)
            refused = await importing(second)
            assert f"it is a verified TS. Go on from attempt {first}" in refused
            prepared = await agent.saga("prepare_saga_node_sp", attempt=first)
            for unknown in ({"reason": f"it is {hpc_jobs.UNKNOWN}"}, {"output_sha256": "0" * 64}):
                record_of(first, "verification", **{**verdict, **unknown})
                assert "whether it is the TS is not known" in await importing(second)
            record_of(first, "verification", **verdict)

            # So does an IRC of the node (D345), which its calculations leave out.
            sessions = rehearsal.local.app.state.investigation.sessions
            with sessions.begin() as db:
                irc = Calculation(node_id=node_id, type="other", irc_part="path")
                db.add(irc)
            assert f"the node's IRC (calculation {irc.id}) rests on it" in await importing(second)
            assert await geometry_of(rehearsal, "ts1") == wrong
            with sessions.begin() as db:
                db.delete(db.get(Calculation, irc.id))

            # A single point prepared from it keeps it.
            assert f"Saga attempt {prepared.data['attempt']} was" in await importing(second)
            saga_records.remove(folder, prepared.data["attempt"])

            # The second child must start where the node holds a structure: here its parent's end.
            await undo_import(rehearsal, "ts1", files[parent])
            assert "import that first and then this one again" in await importing(second)
            assert not await importing(parent)
            assert await geometry_of(rehearsal, "ts1") == wrong

            # So is a child from a chosen structure (D303b): its record does not prove where that
            # structure came from. The parent's own guess may come from the wrong TS.
            [seed] = [c["id"] for c in await calculations_of(rehearsal, "ts1")
                      if c["type"] == "ts_optimization"]  # fmt: skip
            record_of(parent, "prepared", seed={**made[parent]["seed"], "calculation_id": seed})
            chosen = {"xyz": "chosen.xyz", "sha256": "0" * 64, "source": "the parent's end"}
            record_of(second, "prepared", structure=chosen, parent_attempt=None)
            assert "it is not shown to belong to the node" in await importing(second)
            record_of(second, "prepared", structure=None, parent_attempt=parent)
            assert not await importing(second)
            assert await geometry_of(rehearsal, "ts1") == right

            # The later child, which is verified, is not replaced by the earlier one.
            await undo_import(rehearsal, "ts1", files[second])
            await undo_import(rehearsal, "ts1", files[first])
            assert not await importing(second)
            assert f"Go on from attempt {second}" in await importing(first)
            record_of(second, "verification", verified=False)
            assert "not known to be the earlier" in await importing(first)

    anyio.run(exercise)


def test_an_output_that_never_comes_home_whole_is_told_after_three_looks(stage):
    """T-SSH-75: a part is not imported, by the watcher or by hand."""
    rehearsal = stage([Fault("slow_copy", "olefin-z", "parent", 1, seconds=9e5)])

    async def exercise():
        async with rehearsal:
            agent = await one_node(rehearsal, "olefin-z")
            await agent.turn()
            rehearsal.cluster.tick()
            while not (looked := await rehearsal.look())[0].get("copy_looks"):
                assert rehearsal.looks < 5, looked
            clock = rehearsal.cluster.clock
            for _ in range(2):
                clock.advance(LOOK)
                looked += await saga_watch.check(
                    rehearsal.local.app, datetime.fromtimestamp(clock.now(), UTC)
                )
            assert [e["state"] for e in looked] == ["running", "running", "ended"]
            assert "look 2 of 3" in looked[1]["progress"]
            told = saga_watch.ended_text(looked[2])
            assert "not imported after 3 looks" in told and "not copied back completely" in told
            await agent.turn(told)
            assert "try again later" in agent.tasks[0].stopped
            assert await calculations_of(rehearsal, "olefin-z") == []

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


def test_a_lost_reply_or_an_unreachable_slurm_costs_no_job(stage, monkeypatch):
    """Also when the agent asks about the lost submission while the wrapper still works: then it
    is told to ask again, and the job is followed to its end (T-SSH-79, D345)."""
    rehearsal = stage()

    async def exercise():
        async with rehearsal:
            agent = await one_node(rehearsal, "olefin-z")
            rehearsal.saga.drop_submit_reply = True
            rehearsal.cluster.slurm.fails()
            rehearsal.interruptions = {3: lambda: rehearsal.cluster.slurm.fails(False)}
            with hidden_receipts(rehearsal):
                await agent.turn()
                listed = await agent.saga("list_saga_node_attempts", node_id=agent.tasks[0].node_id)
                [attempt] = listed.data["attempts"]
                assert attempt["state"] == "submitting" and not agent.tasks[0].stopped
                assert "ask get_prepared_job about the same attempt again" in listed.data["next"]
                again = await agent.saga("submit_prepared_job", attempt=attempt["attempt"])
                assert again.data["state"] == "submitting" and "never submit it" in again.text
                note = await rehearsal.tool("read_node_handover", node_id=agent.tasks[0].node_id)
                assert "submitting, no Slurm receipt (" in note["note"]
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
            assert "uncertain, no Slurm receipt (The wrapper" in note["note"]
            assert "Socket timed out" in note["note"]
            # D345: a later look that finds the claim alone does not take these words away
            with hidden_receipts(rehearsal):
                asked = await agent.saga("get_prepared_job", attempt=attempt["attempt"])
            assert asked.data["state"] == "uncertain"
            assert "Socket timed out" in asked.data["detail"]
            # and it holds a job's place and core-hours
            budget = (await rehearsal.tool("get_saga_budget", server_id="saga"))["budget"]
            assert (budget["in_flight"], budget["spent"]) == (1, 960)

    anyio.run(exercise)
