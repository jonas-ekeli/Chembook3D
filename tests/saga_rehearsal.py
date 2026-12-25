"""The stage of the catalytic-cycle rehearsal (`tests/test_saga_cycle.py`): the app with an
investigation that holds the cycle's guesses, the simulated Saga of `tests/saga_cluster.py`,
what the person does (log in, allow new files, turn "Work on its own" on with Saga jobs), and
the loop around the agent's turns, in which time passes only by the cluster's clock."""

from __future__ import annotations

import itertools
import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Self

import httpx
import numpy as np

from chembook3d import keep_going, saga_watch
from chembook3d.mcp_server import Bridge
from chembook3d.parsers import gaussian
from chembook3d.remote import client
from chembook3d.services import levels
from tests import saga_cluster, saga_gaussian, saga_library
from tests.saga_agent import DISPERSION, OPTIMIZATION_BASIS, SINGLE_POINT_BASIS, Agent, Task
from tests.test_remote import APP, ORIGIN, SAGA_WORK, _allow, _app, _log_in, _point_at

HOOK = {"X-Chembook-Client": "claude-stop"}
ON = {"on": True, "job_limit": 3600, "cloud": False, "saga_jobs": True}
LOOK = saga_watch.EVERY + 1  # seconds between two looks of the watcher
IDLE = 24 * 3600.0  # seconds to the next look when nothing will happen on the cluster
STEPS = ("Association", "Cycloaddition", "Cycloreversion", "Dissociation")
# label: (step, bonds the step changes)
PATHWAY = {
    "carbene": (0, []),
    "pi": (0, []),
    "ts1": (1, [([8, 11], "forms"), ([1, 14], "forms")]),
    "metallacycle": (1, []),
    "ts2": (2, [([1, 8], "breaks"), ([11, 14], "breaks")]),
    "pi2": (3, []),
}
SPECIES = ("olefin-z", "olefin-e")


def xyz_text(elements, positions, comment: str = "") -> str:
    lines = [
        f"{e} {x:.6f} {y:.6f} {z:.6f}" for e, (x, y, z) in zip(elements, positions, strict=True)
    ]
    return f"{len(lines)}\n{comment}\n" + "\n".join(lines) + "\n"


class Stage:
    """The app with the investigation, and what the person does. Use as `async with`."""

    def __init__(self, local, saga, tmp_path):
        self.local, self.saga = local, saga  # of `saga` only its port is used here
        self.tmp_path = tmp_path
        self.library = saga_library.metathesis()
        self.ids: dict[str, str] = {}
        self.restarted = None  # the app that `Rehearsal.app_restarts` started

    # ---------- what the person does ----------

    def person_sets_up(self) -> None:
        folder = {"folder": str(self.tmp_path / "inv"), "name": "Metathesis"}
        response = self.local.post("/api/investigations", json=folder)
        assert response.status_code == 200, response.text
        _point_at(self.local, self.saga)
        self.log_in()

    def log_in(self) -> None:
        assert _log_in(self.local, self.saga)["kind"] == "connected"
        assert _allow(self.local).status_code == 200

    async def __aenter__(self) -> Self:
        self._reach_the_app()
        await self.turn_on()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.http.aclose()
        if self.restarted is not None:
            self.restarted.__exit__(None, None, None)

    def _reach_the_app(self) -> None:
        transport = httpx.ASGITransport(app=self.local.app)
        self.http = httpx.AsyncClient(transport=transport, base_url=APP)
        self.bridge = Bridge(APP, http=self.http)

    async def turn_on(self) -> None:
        """The person ticks "Work on its own" and its Saga jobs in the panel."""
        response = await self.http.put("/api/claude/autonomy", json=ON, headers=ORIGIN)
        assert response.json()["saga_jobs"] is True

    async def tool(self, name: str, /, **arguments):
        """A tool's answer as data, for the stage itself (building the cycle, reading it)."""
        answer = await self.bridge.call(name, arguments)
        assert not answer.is_error, (name, arguments, answer.content[0].text)
        text = answer.content[0].text
        return json.loads(text[text.index("{") if "{" in text else 0 :])

    def know_names(self) -> None:
        """The names of the job descriptions' basis sets and dispersion correction, as the
        first imports of an investigation give them."""
        true = self.library["ts1"]
        step = saga_gaussian.Step(f"#p PBEPBE/GenECP {saga_gaussian.DISPERSION}", "sp", "names")
        names = {"DZ": OPTIMIZATION_BASIS, "QZ": SINGLE_POINT_BASIS}
        with self.local.app.state.investigation.sessions.begin() as db:
            for level, name in names.items():
                job = saga_gaussian.Job(
                    [step], true.elements, true.positions, 0, 1, level, [], None
                )
                text, _ = saga_gaussian.write_output(self.library, job, saga_gaussian.Ending())
                [parsed] = gaussian.parse(text).steps
                definition = parsed.resolved_basis_definition
                prints = gaussian.basis_fingerprints(definition)
                levels.register_basis(db, name, definition, prints)
            route = parsed.route
            iops = gaussian.dispersion_iops(route.iops, route.dispersion)
            levels.register_dispersion(db, DISPERSION, route.dispersion or "", iops)

    # ---------- the start: guesses, edges, steps and a branch ----------

    def guess(self, key: str, size: float = 0.05) -> str:
        """A guess for a structure: its atoms moved by up to `size` Å each."""
        true = self.library[key]
        seed = sum(map(ord, key))
        moved = saga_library.distorted(true.positions, size, seed)
        return xyz_text(true.elements, moved, key)

    async def build(self, only: tuple[str, ...] = (), **guesses: str) -> list[Task]:
        """The cycle, or some of its nodes, as planned nodes with guesses; the agent's tasks."""
        keys = [k for k in PATHWAY if not only or k in only]
        species = [k for k in SPECIES if not only or k in only]
        steps, branch = {}, (await self.tool("create_branch", name="Productive"))["id"]
        for number in sorted({PATHWAY[k][0] for k in keys}):
            steps[number] = (await self.tool("create_step", name=STEPS[number]))["id"]
        tasks = []
        for key in [*keys, *species]:
            step, bonds = PATHWAY.get(key, (None, []))
            place = {"step_id": steps[step], "branch_id": branch} if key in PATHWAY else {}
            node = await self.tool(
                "create_node",
                label=key,
                kind="node" if key in PATHWAY else "species",
                role="transition_state" if bonds else "minimum",
                charge=0,
                multiplicity=1,
                xyz=guesses.get(key) or self.guess(key),
                **place,
            )
            self.ids[key] = node["id"]
            named = [{"atoms": atoms, "change": change} for atoms, change in bonds]
            tasks.append(Task(key, node["id"], named))
        if not only:
            await self._edges()
        self.branch = branch
        return tasks

    async def _edges(self) -> None:
        order = [*PATHWAY, "carbene"]  # the last step gives the starting carbene back
        edges = []
        for a, b in itertools.pairwise(order):
            ends = {"source_id": self.ids[a], "target_id": self.ids[b]}
            edges.append((await self.tool("create_transition", **ends))["id"])
        for edge, species, way in ((0, "olefin-z", "joins"), (-1, "olefin-e", "leaves")):
            await self.tool(
                "set_transition_species",
                transition_id=edges[edge],
                species_id=self.ids[species],
                direction=way,
            )

    # ---------- what the panel's Stop hook asks after a turn ----------

    async def stop_check(self) -> dict:
        body = {"session_id": "rehearsal"}
        response = await self.http.post("/api/claude/stop-check", json=body, headers=HOOK)
        return response.json()

    # ---------- checks against the library ----------

    def energies(self, key: str) -> dict[str, float]:
        """E(QZ) and G at QZ//DZ of a structure, in hartree, from the library alone."""
        true = self.library[key]
        fixed = saga_library.corrections(
            true.elements, np.asarray(true.positions), list(true.frequencies)
        )
        single = true.energies["QZ"]
        return {"E": single, "G": single + fixed["g"], "H": single + fixed["h"]}


class Rehearsal(Stage):
    """The stage with the simulated cluster in this process, and the agent's loop."""

    def __init__(self, local, saga, monkeypatch, tmp_path, **options):
        super().__init__(local, saga, tmp_path)
        self.events: list[str] = []
        saga_cluster.install_helper(saga, SAGA_WORK)
        self.cluster = saga_cluster.install(
            saga, SAGA_WORK, monkeypatch, say=self.events.append, **options
        )
        # the stop check answers "wait" at once; the time passes on the cluster's clock
        monkeypatch.setattr(keep_going, "WAIT", 0.0)
        self.interruptions: dict[int, Callable[[], object]] = {}  # done before the nth look
        self.looks = 0

    # ---------- what interrupts the work ----------

    def app_restarts(self) -> None:
        """The app's process ends and starts anew, and its page opens the investigation. The
        login stays with the keeper; what the person ticked in the panel is gone."""
        self.local.__exit__(None, None, None)
        self.local = self.restarted = _app().__enter__()
        folder = {"folder": str(self.tmp_path / "inv")}
        response = self.local.post("/api/investigations/open", json=folder)
        assert response.status_code == 200, response.text
        self._reach_the_app()

    def login_ends(self) -> None:
        """The connection is lost; a new login needs the person's new code."""
        self.saga.drop_connections()

    def keeper_ends(self) -> None:
        """The keeper's process ends, and the login with it."""
        stopping = threading.Thread(target=client.stop_quietly)  # it has an event loop of its own
        stopping.start()
        stopping.join()

    # ---------- the agent's turns and the time between them ----------

    async def look(self) -> list[dict]:
        """Half an hour passes, or more when nothing happens sooner (the looks between would
        find the same); then the watcher looks. An interruption due now comes first."""
        self.looks += 1
        if interruption := self.interruptions.get(self.looks):
            interruption()
        now, ahead = self.cluster.clock.now(), self.cluster.next_time()
        until = IDLE if ahead is None else ahead - now + 1
        self.cluster.clock.advance(max(LOOK, until))
        self.cluster.tick()
        when = datetime.fromtimestamp(self.cluster.clock.now(), UTC)
        return await saga_watch.check(self.local.app, when)

    async def run(self, agent: Agent, looks: int = 200) -> bool:
        """Give the agent its first turn, then hold and wake it as the panel's Stop hook does,
        until the hook lets it stop. False when it is still held after so many looks."""
        await agent.turn()
        self.cluster.tick()
        last = self.looks + looks
        while (answer := await self.stop_check())["decision"] != "stop":
            if answer["decision"] == "block":
                await agent.turn(answer["reason"])
                self.cluster.tick()
            elif self.looks < last:
                await self.look()
            else:
                return False
        return True
