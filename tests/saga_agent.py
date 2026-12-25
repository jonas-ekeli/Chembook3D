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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from mcp import types

SERVER = "saga"
ACTIVE = ("submitted", "queued", "running")
# What the agent calls the basis sets of the job descriptions and their dispersion correction
OPTIMIZATION_BASIS, SINGLE_POINT_BASIS, DISPERSION = "model-DZ", "model-QZ", "D3M(BJ)"


@dataclass
class Answer:
    ok: bool
    text: str

    @property
    def data(self) -> Any:
        """The answer's JSON, after the sentence some answers start with."""
        for text in (self.text, self.text.partition("\n")[2]):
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
        last = attempts[-1]
        if last["state"] == "prepared":
            await self._submit(task, last["attempt"])
        elif last["state"] in ACTIVE:
            task.waits = True
        elif last["state"] == "imported":
            await self._after_import(task, last, attempts)
        elif last["state"] == "completed":
            await self._import_with_names(task, last)
        else:
            await self._after_failure(task, last)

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
        prepared = await self.saga(
            "prepare_saga_node_parent", node_id=task.node_id, geometry=name, seed=seed, **more
        )
        if not prepared.ok:
            self._stop_or_wait(task, prepared)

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
            return
        text = answer.text
        if "jobs at once" in text and "Wait for one to end" in text:
            self.full = task.waits = True  # the place it waits for frees when a job ends
        elif "standing budget is spent" in text:
            await self._budget_spent(task, text)
        elif "paused" in text:
            self.paused = True
        else:  # a lost reply: ask before anything else (never submit twice)
            await self._after_lost_reply(task, attempt, text)

    async def _budget_spent(self, task: Task, text: str) -> None:
        """The guide says to stop and report. A running job holds its whole allocation, so
        its end gives back most of it: waiting is enough while one runs."""
        budget = (await self.saga("get_saga_budget")).data["budget"]
        if budget["in_flight"] and self.around(1):  # FINDING 1
            self.full = task.waits = True
        else:
            task.stopped = text

    async def _after_lost_reply(self, task: Task, attempt: str, text: str) -> None:
        found = await self.saga("get_prepared_job", attempt=attempt)
        if found.ok and found.data.get("state") == "submitted":
            return
        if found.ok and found.data.get("state") == "prepared":
            task.waits = True  # nothing was submitted; the next turn tries once more
            return
        self._stop_or_wait(task, Answer(False, found.text if not found.ok else text))

    # ---------- an attempt that ended ----------

    async def _import_with_names(self, task: Task, last: dict) -> None:
        """The app could not import a completed job by itself: usually it asks for the names of
        a custom basis set or dispersion correction, which the preview shows."""
        attempt = last["attempt"]
        preview = await self.saga("import_saga_node_result", attempt=attempt, preview=True)
        choices = _names(preview.data, last["kind"]) if preview.ok else {}
        done = await self.saga("import_saga_node_result", attempt=attempt, **choices)
        if not done.ok:
            task.stopped = done.text

    async def _after_failure(self, task: Task, last: dict) -> None:
        failure = await self.saga("get_saga_node_failure", attempt=last["attempt"])
        if not failure.ok:
            self._stop_or_wait(task, failure)
        elif failure.data["retry"]:
            retried = await self.saga("retry_saga_node_job", attempt=last["attempt"])
            if not retried.ok:
                self._stop_or_wait(task, retried)
        else:
            found = failure.data
            task.stopped = f"{found['class']}: {found['evidence']} {found['follow_up']}"

    async def _after_import(self, task: Task, last: dict, attempts: list[dict]) -> None:
        if last["kind"] == "sp":
            if last.get("verified"):
                task.done = True
            else:
                task.stopped = last.get("verdict") or "single point without a verdict"
        elif last["kind"] == "parent" and last.get("freeze"):
            await self._ts_child(task, last)
        elif not last.get("verified"):
            await self._not_verified(task, last)
        elif last["kind"] == "parent" and (changed := await self._slipped(task, last)):
            await self._slip(task, last, attempts, changed)
        else:
            prepared = await self.saga("prepare_saga_node_sp", attempt=last["attempt"])
            if not prepared.ok:
                self._stop_or_wait(task, prepared)

    async def _not_verified(self, task: Task, last: dict) -> None:
        """What the verdict's `follow_up` says: one more minimum from the displaced structure,
        or a report."""
        checked = await self.saga("verify_saga_node_result", attempt=last["attempt"])
        if not checked.ok:
            self._stop_or_wait(task, checked)
            return
        verdict = checked.data
        if "one more minimum with prepare_saga_node_parent" in verdict["follow_up"]:
            seed = {
                "source": f"attempt {last['attempt']}",
                "reason": "displaced along its one imaginary mode",
            }
            await self._parent(task, verdict["displaced_xyz"], seed, last["request_id"])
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
            task.stopped = "The pre-optimization has no usable mode."
            return
        prepared = await self.saga(
            "prepare_ts_from_preoptimization",
            parent_attempt=parent["attempt"],
            mode_index=eligible[0]["mode_index"],
            output_sha256=looked.data["output_sha256"],
            cores=40,
            hours=24,
            bonds=task.bonds,
        )
        if not prepared.ok:
            self._stop_or_wait(task, prepared)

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
        parents = [a for a in attempts if a["kind"] == "parent" and not a.get("retry_of")]
        if len(parents) > 1:
            task.stopped = f"The minimum slipped twice: {changed}"
            return
        seed = {
            "source": "the node's original guess",
            "reason": "the first minimum slipped into another structure",
        }
        await self._parent(task, _xyz_of(self.log, f"{task.name}.xyz"), seed, last["request_id"])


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


def _xyz_of(log: list[tuple[str, dict, Answer]], name: str) -> str:
    """The text of a structure file the agent wrote."""
    return next(a["text"] for n, a, _ in log if n == "write_server_file" and a["path"] == name)
