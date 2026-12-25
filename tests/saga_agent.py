"""A scripted agent for the rehearsal of a whole catalytic cycle on the simulated Saga
(`tests/test_saga_cycle.py`): it follows the panel's guides (`claude_panel.NOTEBOOK_GUIDE` and
`AUTONOMY_GUIDE`) with the MCP tools alone, and decides from what the tools answer: an
attempt's state, a verdict's reason and `follow_up`, a failure's class and `retry`.

It knows nothing of the simulator, and it does nothing that only the app's page does. Where the
guides and answers lead nowhere although a way exists, it takes that way; each such place is
marked `FINDING n`, numbered as in the rehearsal's report, and is taken only with
`workarounds`. Without them the agent does what it was told, and stops where that ends.
"""

from __future__ import annotations

import json
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from mcp import types

SERVER = "saga"
ACTIVE = ("submitted", "queued", "running")
# What the agent calls the basis sets of the job descriptions and their dispersion correction
OPTIMIZATION_BASIS, SINGLE_POINT_BASIS, DISPERSION = "model-DZ", "model-QZ", "D3M(BJ)"
SCAN_STEPS, SCAN_STEP = 10, 0.05  # a relaxed scan of a bond, Å


@dataclass
class Answer:
    ok: bool
    text: str

    @property
    def data(self) -> Any:
        """The answer's JSON, after the sentence some answers start with."""
        for text in (self.text, self.text[self.text.find("\n{") + 1 :]):
            try:
                return json.loads(text)
            except ValueError:
                continue
        return None


@dataclass
class Task:
    """One node or free species to bring to a verified structure with its single point."""

    name: str
    node_id: str
    bonds: list[dict] = field(default_factory=list)  # a TS's: {atoms, change}
    done: bool = False
    stopped: str = ""  # why the agent gave this node up
    waits: bool = False  # for a job, or for a free place in the budget
    xyz_written: int = 0
    slipped: bool = False  # its first minimum ended as another structure
    made_room: bool = False  # it changed the node once for an import the app refused
    attempt: str = ""  # the last attempt it prepared for the node

    @property
    def open(self) -> bool:
        return not self.done and not self.stopped


class Agent:
    """Works through its tasks. `turn` is one turn of Claude: everything that can be done now;
    afterwards every open task waits for a job."""

    def __init__(
        self,
        call_tool: Callable[[str, dict], Awaitable[types.CallToolResult]],
        tasks: list[Task],
        *,
        workarounds: bool = True,
    ):
        self._call_tool = call_tool
        self.tasks = tasks
        self.workarounds = workarounds
        self.heard: list[str] = []  # what the app said at each wake
        self.log: list[tuple[str, dict, Answer]] = []
        self.went_around: list[int] = []  # the findings it went around, in order
        self.paused = False
        self.checked = False  # it looked at everything since the last job ended
        self.full = False  # a submission of this turn found no free place in the budget

    async def call(self, name: str, /, **arguments) -> Answer:
        result = await self._call_tool(name, arguments)
        answer = Answer(not result.is_error, "\n".join(c.text for c in result.content))
        self.log.append((name, arguments, answer))
        return answer

    async def saga(self, name: str, /, **arguments) -> Answer:
        return await self.call(name, server_id=SERVER, **arguments)

    def around(self, finding: int) -> bool:
        """Whether to go around a finding, noting that it was met."""
        if self.workarounds:
            self.went_around.append(finding)
        return self.workarounds

    async def turn(self, message: str = "") -> None:
        if message:
            self.heard.append(message)
        nothing_new = message.startswith("Work on its own:")  # nothing ended (GOAL_CHECK)
        if nothing_new and self.checked:
            return
        self.checked = nothing_new
        self.full = False
        for task in self.tasks:
            task.waits = False
            while task.open and not task.waits and not self.paused:
                await self._next(task)

    # ---------- one step of one node ----------

    async def _next(self, task: Task) -> None:
        """Do the next thing for a node, by its last Saga attempt."""
        answer = await self.saga("list_saga_node_attempts", node_id=task.node_id)
        if not answer.ok:
            task.waits = True
            return
        attempts = answer.data["attempts"]
        if not attempts:
            await self._first_parent(task)
            return
        last = _latest(attempts, task.attempt)
        if last["state"] == "prepared":
            await self._submit(task, last["attempt"])
        elif last["state"] in ACTIVE:
            task.waits = True
        elif last["state"] == "imported":
            await self._after_import(task, last, attempts)
        elif last["state"] == "completed":
            await self._import(task, last, attempts)
        elif last["state"] in ("uncertain", "rejected"):  # the list says: report it
            task.stopped = f"{last['state']}: {last['detail']}"
        else:
            await self._after_failure(task, last, attempts)

    async def _first_parent(self, task: Task) -> None:
        guess = await self.call("get_node_xyz", node_id=task.node_id)
        seed = {"source": "the node's own guess structure", "reason": "built for this node"}
        await self._parent(task, guess.text, seed)

    async def _parent(self, task: Task, xyz: str, seed: dict, request_id: str = "") -> None:
        """Write the XYZ and prepare a parent: a minimum, or a TS guess with every bond of the
        step held."""
        task.xyz_written += 1
        number = "" if task.xyz_written == 1 else f"-v{task.xyz_written}"
        name = f"{task.name}{number}.xyz"
        written = await self.saga("write_server_file", path=name, text=xyz)
        if not written.ok:
            self._stop_or_wait(task, written)
            return
        more: dict[str, Any] = {"freeze": [b["atoms"] for b in task.bonds]} if task.bonds else {}
        if request_id:
            more["request_id"] = request_id
        await self._prepare(
            task,
            "prepare_saga_node_parent",
            node_id=task.node_id,
            geometry=name,
            seed=seed,
            **more,
        )

    async def _prepare(self, task: Task, tool: str, **arguments) -> bool:
        """One of the tools that prepare a job for the node; the job is submitted next."""
        answer = await self.saga(tool, **arguments)
        if answer.ok:
            task.attempt = answer.data["attempt"]
        else:
            self._stop_or_wait(task, answer)
        return answer.ok

    def _stop_or_wait(self, task: Task, answer: Answer) -> None:
        """A refusal: with no login (or no connection) wait for the person; else give up."""
        if any(words in answer.text for words in ("log in", "Log in", "logged in", "login")):
            task.waits = True
        else:
            task.stopped = answer.text

    async def _submit(self, task: Task, attempt: str) -> None:
        if self.full:
            task.waits = True
            return
        answer = await self.saga("submit_prepared_job", attempt=attempt)
        if answer.ok:
            if answer.data["state"] != "submitted":  # no receipt: never submitted again
                task.stopped = f"{answer.data['state']}: {answer.data['detail']}"
            return
        text = answer.text
        if "jobs at once" in text and "Wait for one to end" in text:
            self.full = task.waits = True  # the place it waits for frees when a job ends
        elif "submit this same attempt again" in text:
            self.full = task.waits = True  # a running job's end frees core-hours
        elif "standing budget is spent" in text:
            task.stopped = text
        elif "paused" in text:
            self.paused = True
        else:  # a lost reply: ask before anything else (never submit twice)
            await self._after_lost_reply(task, attempt, text)

    async def _after_lost_reply(self, task: Task, attempt: str, text: str) -> None:
        found = await self.saga("get_prepared_job", attempt=attempt)
        if found.ok and found.data.get("state") == "submitted":
            return
        if found.ok and found.data.get("state") == "prepared":
            task.waits = True  # nothing was submitted; the next turn tries once more
            return
        self._stop_or_wait(task, Answer(False, found.text if not found.ok else text))

    # ---------- an attempt that ended ----------

    async def _import(self, task: Task, last: dict, attempts: list[dict]) -> None:
        """The app could not import a completed job by itself: usually it asks for the names of
        a custom basis set or dispersion correction, which the preview shows."""
        attempt = last["attempt"]
        preview = await self.saga("import_saga_node_result", attempt=attempt, preview=True)
        choices = _names(preview.data, last["kind"]) if preview.ok else {}
        done = await self.saga("import_saga_node_result", attempt=attempt, **choices)
        if done.ok:
            return
        if "differs from the node" in done.text and not task.made_room:
            task.made_room = True
            if last["kind"] == "parent" and task.slipped and self.around(3):  # FINDING 3
                await self._undo_import(task, next(a for a in attempts if a.get("verified")))
                return
            if last["kind"] == "child" and last.get("retry_of") and self.around(2):  # FINDING 2
                await self._move_node(task, preview.data["xyz"], last, attempts)
                return
        self._stop_or_wait(task, done)

    async def _undo_import(self, task: Task, attempt: dict) -> None:
        """Take one attempt's import off the node, which gets back what it had before."""
        output = attempt["input_name"].replace(".inp", ".out")
        history = await self.call("get_history", record_id=task.node_id)
        entry = next(
            e["id"]
            for e in history.data
            if e["undo"] == "import" and e["new_value"]["file"] == output
        )
        undone = await self.call("undo_import", entry_id=str(entry), reason="to import it anew")
        if not undone.ok:
            task.stopped = undone.text

    async def _move_node(self, task: Task, xyz: str, child: dict, attempts: list[dict]) -> None:
        """Give the node the geometry its TS child's retry ended at, so that the retry can be
        imported. Only a node without calculations is moved, so its parent's import is undone
        for that and made again (it is kept beside the node's geometry). The retry reads its
        basis set from its checkpoint and gets its name from the parent; imported first, it
        has none, so the agent gives it, or the profile has a gap at this node."""
        parent = next(a for a in attempts if a["attempt"] == child["parent_attempt"])
        await self._undo_import(task, parent)
        await self.call("set_coordinates", node_id=task.node_id, xyz=xyz)
        done = await self.saga("import_saga_node_result", attempt=child["attempt"])
        if not done.ok:
            self._stop_or_wait(task, done)
            return
        await self.saga("import_saga_node_result", attempt=parent["attempt"])
        for made in done.data["calculation_ids"]:
            await self.call("update_calculation", calculation_id=made, basis=OPTIMIZATION_BASIS)

    async def _after_failure(self, task: Task, last: dict, attempts: list[dict]) -> None:
        failure = await self.saga("get_saga_node_failure", attempt=last["attempt"])
        if not failure.ok:
            self._stop_or_wait(task, failure)
            return
        found = failure.data
        if found["retry"]:
            await self._prepare(task, "retry_saga_node_job", attempt=last["attempt"])
        elif found["class"] == "completed":
            await self._import(task, last, attempts)
        elif _node_failed(found) and self.around(5):  # FINDING 5
            task.waits = True  # Slurm may have started it again: ask once more at the next wake
        else:
            task.stopped = f"{found['class']}: {found['evidence']} {found['follow_up']}"

    async def _after_import(self, task: Task, last: dict, attempts: list[dict]) -> None:
        if last["kind"] == "scan":
            await self._prepare(
                task, "prepare_saga_scan_top", scan_attempt=last["attempt"], bonds=task.bonds
            )
        elif last["kind"] == "sp":
            if last.get("verified"):
                task.done = True
            else:
                await self._not_verified(task, last)
        elif last["kind"] == "parent" and last.get("freeze"):
            await self._ts_child(task, last)
        elif not last.get("verified"):
            await self._not_verified(task, last)
        elif last["kind"] == "parent" and (changed := await self._slipped(task, last)):
            await self._slip(task, last, attempts, changed)
        else:
            await self._prepare(task, "prepare_saga_node_sp", attempt=last["attempt"])

    async def _not_verified(self, task: Task, last: dict) -> None:
        """What the verdict's `follow_up` says: one more minimum from the displaced structure,
        or a report."""
        checked = await self.saga("verify_saga_node_result", attempt=last["attempt"])
        if not checked.ok:
            self._stop_or_wait(task, checked)
            return
        verdict = checked.data
        if verdict["verified"]:  # the output was not whole at the import, and is now
            await self._undo_import(task, last)
            await self.saga("import_saga_node_result", attempt=last["attempt"])
        elif "steps terminated normally" in verdict["reason"] and self.around(4):  # FINDING 4
            task.waits = True  # the wrapper called it normal: look once more at the next wake
        elif "one more minimum with prepare_saga_node_parent" in verdict["follow_up"]:
            seed = {
                "source": f"attempt {last['attempt']}",
                "reason": "displaced along its one imaginary mode",
            }
            await self._parent(task, verdict["displaced_xyz"], seed, last["request_id"])
        elif "Never submit this input again. Request" in verdict["follow_up"]:
            await self._another_ts(task, last, verdict["follow_up"])
        else:
            task.stopped = f"{verdict['reason']}. {verdict['follow_up']}"

    async def _ts_child(self, task: Task, parent: dict) -> None:
        """The TS child from the constrained parent's mode along the step."""
        looked = await self.saga("inspect_preoptimization_modes", parent_attempt=parent["attempt"])
        if not looked.ok:
            self._stop_or_wait(task, looked)
            return
        eligible = [mode for mode in looked.data["modes"] if mode["eligible"]]
        if not eligible:
            await self._scan(task, parent)
            return
        await self._child_from_mode(task, parent["attempt"], looked.data, eligible[0])

    async def _child_from_mode(self, task: Task, parent: str, looked: dict, mode: dict) -> None:
        await self._prepare(
            task,
            "prepare_ts_from_preoptimization",
            parent_attempt=parent,
            mode_index=mode["mode_index"],
            output_sha256=looked["output_sha256"],
            cores=40,
            hours=24,
            bonds=task.bonds,
        )

    async def _another_ts(self, task: Task, child: dict, allowed: str) -> None:
        """What the follow-up of an unverified TS child lists, the first that applies."""
        parent_attempt = child.get("parent_attempt")
        if "another eligible mode" in allowed:
            looked = await self.saga("inspect_preoptimization_modes", parent_attempt=parent_attempt)
            if looked.ok and await self._other_mode(task, parent_attempt, looked.data):
                return
        if "a second constrained parent" in allowed:
            seed = {"source": "the node's own guess, moved", "reason": "the TS child was wrong"}
            guess = _moved(_xyz_of(self.log, f"{task.name}.xyz"))
            await self._parent(task, guess, seed, child["request_id"])
        else:
            task.stopped = allowed

    async def _other_mode(self, task: Task, parent_attempt: str, looked: dict) -> bool:
        """The TS child from an eligible mode no child of this parent used, if there is one."""
        answer = await self.saga("list_saga_node_attempts", node_id=task.node_id)
        children = sum(a.get("parent_attempt") == parent_attempt for a in answer.data["attempts"])
        eligible = [mode for mode in looked["modes"] if mode["eligible"]]
        if len(eligible) <= children:
            return False
        await self._child_from_mode(task, parent_attempt, looked, eligible[children])
        return True

    # ---------- a relaxed scan, when no mode of the parent fits (D277) ----------

    async def _scan(self, task: Task, parent: dict) -> None:
        """Scan the first bond of the step through its guessed length, the others held."""
        bond, *others = task.bonds
        moved = await self.call(
            "build_structure",
            xyz=_xyz_of(self.log, f"{task.name}.xyz"),
            steps=[{"tool": "distance", "atoms": bond["atoms"], "value": self._scan_start(task)}],
            include_xyz=True,
        )
        if not moved.ok:
            task.stopped = moved.text
            return
        name = f"{task.name}-scan.xyz"
        written = await self.saga("write_server_file", path=name, text=moved.data["xyz"])
        if not written.ok:
            self._stop_or_wait(task, written)
            return
        await self._prepare(
            task,
            "prepare_saga_node_scan",
            node_id=task.node_id,
            geometry=name,
            scan={"atoms": bond["atoms"], "steps": SCAN_STEPS, "step": -SCAN_STEP},
            hold=[other["atoms"] for other in others],
            request_id=parent["request_id"],
            seed={
                "source": "the node's own guess, its first bond made longer",
                "reason": "the pre-optimization has no mode along the step",
            },
        )

    def _scan_start(self, task: Task) -> float:
        """Half the scan above the guessed length, so that the guess is in its middle."""
        first, second = task.bonds[0]["atoms"]
        rows = _xyz_of(self.log, f"{task.name}.xyz").splitlines()[2:]
        ends = [[float(v) for v in rows[n - 1].split()[1:4]] for n in (first, second)]
        return round(math.dist(*ends) + SCAN_STEPS * SCAN_STEP / 2, 3)

    # ---------- a minimum that ended as another structure (D280) ----------

    async def _slipped(self, task: Task, last: dict) -> list[dict]:
        """The bonds that formed or broke between the guess and the imported minimum."""
        guess = _xyz_of(self.log, f"{task.name}.xyz")
        found = await self.call(
            "compare_structures", a={"xyz": guess, "label": "guess"}, b={"node_id": task.node_id}
        )
        if not found.ok:
            return []
        changes = found.data.get("changes") or found.data
        return [*changes.get("formed", []), *changes.get("broken", [])]

    async def _slip(self, task: Task, last: dict, attempts: list[dict], changed: list) -> None:
        """Once more as the request's second parent, from the original guess; then report."""
        task.slipped = True
        parents = [a for a in attempts if a["kind"] == "parent" and not a.get("retry_of")]
        if len(parents) > 1:
            task.stopped = f"The minimum slipped twice: {changed}"
            return
        seed = {
            "source": "the node's original guess",
            "reason": "the first minimum slipped into another structure",
        }
        await self._parent(task, _xyz_of(self.log, f"{task.name}.xyz"), seed, last["request_id"])


def _latest(attempts: list[dict], known: str) -> dict:
    """The attempt to go on from: the last one the agent prepared, or the last listed."""
    return next((a for a in attempts if a["attempt"] == known), attempts[-1])


def _node_failed(failure: dict) -> bool:
    return "NODE FAILURE" in failure["evidence"] or failure["class"] in ("running", "unknown")


def _names(preview: dict, kind: str) -> dict[str, dict[str, str]]:
    """Names for a preview's custom basis sets and dispersion corrections that have none."""
    basis = SINGLE_POINT_BASIS if kind == "sp" else OPTIMIZATION_BASIS
    choices: dict[str, dict[str, str]] = {}
    for found in preview.get("names", []):
        if not found["name"]:
            field_name = f"{found['kind']}_names"
            name = basis if found["kind"] == "basis" else DISPERSION
            choices.setdefault(field_name, {})[found["key"]] = name
    return choices


def _moved(xyz: str) -> str:
    """A changed guess: the last atom a little further along x."""
    *head, last = xyz.strip().splitlines()
    element, x, y, z = last.split()
    return "\n".join([*head, f"{element} {float(x) + 0.02:.6f} {y} {z}"]) + "\n"


def _xyz_of(log: list[tuple[str, dict, Answer]], name: str) -> str:
    """The text of a structure file the agent wrote."""
    return next(a["text"] for n, a, _ in log if n == "write_server_file" and a["path"] == name)
