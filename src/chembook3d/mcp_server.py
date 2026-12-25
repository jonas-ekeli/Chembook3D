"""`chembook3d mcp`: the MCP server through which Claude Code or Claude Desktop works in the
investigation open in the running app (D91, FR-MCP).

It runs on the same computer as the app and talks to it over stdio with Claude and over HTTP
with the app at 127.0.0.1, so every change goes through the app's own rules and history, and
the app's tabs show it at once. It never opens the database itself.
"""

import argparse
import copy
import difflib
import json
import time
from typing import Any
from urllib.parse import quote, urlsplit

import anyio
import httpx
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from chembook3d import __version__
from chembook3d.api.live import AGENT, CLIENT_HEADER, DEFAULT_TIMEOUT, LOOPBACK
from chembook3d.mcp_tools import (
    BY_NAME,
    TOOLS,
    ToolSpec,
    body_fields,
    description,
    input_schema,
    unknown_keys,
)

DEFAULT_URL = "http://127.0.0.1:8765"

INSTRUCTIONS = """\
Chembook3D is the user's local notebook of a computational chemistry mechanism investigation
(e.g. a catalytic cycle). These tools read and change the investigation open in the running
Chembook3D app on this computer. Every change goes through the app's own rules and history,
shows in the app at once, and is marked "claude" in its history.

How the notebook is organised:
- A node is one structure (an intermediate, a transition state, ...): coordinates, role
  (minimum, transition_state, unspecified), status, charge, multiplicity, notes, and the
  calculations imported on it. A node of kind "species" is a free species (a substrate or
  fragment) kept off the canvas; it joins or leaves on transitions so energies stay balanced.
- A reaction step is a stage of the mechanism (a column of the energy profile). It is not a
  transition: intermediates and TSs both belong to steps.
- A transition (edge) is a concrete connection between two nodes or groups. "direct" means no
  TS at either end ("no TS").
- A branch is a mechanistic alternative; its parents form the lineage. A group node stands for
  several nodes (e.g. conformers); its representative is the user's choice.
- A sub-investigation is a box with a canvas of its own for a side mechanism (a conformer
  interconversion, a decomposition path). Nodes and groups inside it have its id as canvas_id.
  It has no energy and no edges: edges end at the real nodes inside, so pathways go through them.
- Calculations are imported from Gaussian, ORCA, xTB or CREST outputs. Changing the
  coordinates of a node that has calculations makes a new derived node; the original keeps the
  geometry its calculations ran on.

Rules:
- Energies are compared only at one composite level of theory, the key
  "levelId~geometryLevelId" from get_energy_options (e.g. a QZ single point on a DZ geometry).
  Never mix levels or subtract energies from different levels. Energy types: E, H, G and G_qh
  (quasi-harmonic free energy). get_energy_view and get_energy_profile give hartree;
  get_energy_table gives the app's formatted values in kcal/mol (or the unit asked).
- Use the app's numbers (energy view, profiles, tables, selectivity and turnover results)
  rather than recomputing them from raw energies.
- Never choose pathways, branches, lineage or a group's representative from energies: ask the
  user (X5).
- Calculations on this computer (D213, D222): start_local_refine optimizes a node's geometry
  here with the tools the user installed (GFN2-xTB, g-xTB when installed, B97-3c, r2SCAN-3c,
  ONIOM), and also runs transition state searches, frequencies after an xTB job and relaxed
  scans. get_local_tools says whether the tools are installed, which methods this computer
  offers and how long each would take for a structure; you cannot install them (the user does,
  in Settings, Local calculations). Jobs run one after another and go on when the app is
  closed: get_local_job tells where one stands, get_local_job_steps gives every structure so
  far with its energy and the optimizer's criteria (D224), and the app imports a finished
  result onto its node by itself. Start only what the user asked for; say the estimate and
  ask first when it is over an hour.
- The steps of a calculation (D101, D224): get_calculation_steps lists every structure of an
  imported optimization or scan with its energy and convergence, get_calculation_step gives
  one as XYZ, and use_calculation_step is the app's "Use this structure" (in place on a scan
  path node, else a new derived node). preview_scan_trim and trim_scan take points out of a
  scan path or put them back (D117): say which and why first. make_irc_end_node makes the
  optimized end point of a TS node's IRC a node of its own.
- A path between two nodes joined by an edge runs on this computer (D318, D226):
  plan_scan_path, tell the user what it found, and send_scan_path once they agree.
- Since D318 the only calculation that goes to a Claude Code cloud session (D93) is a CREST
  conformer search (it also runs on this computer on Linux, WSL included):
  plan_conformer_search, show the user the level, solvent, window and where, then
  start_conformer_search once they agree. For where cloud: start_cloud_job (give the user the
  session link), get_cloud_job with `wait` until it is finished, fetch_cloud_job, then
  import_file its crest_conformers.xyz and look at the preview with the user before
  commit_import. create_cloud_job refuses any other job: optimizations, TS searches, scans
  and frequencies run on this computer (start_local_refine, and send_scan_path for a path).
- Analyses (D83, D86, D171, D81): selectivities, turnovers, conformer equilibria and steric
  profiles are saved records you create from the nodes or pathway the user names and then read
  the result of; overlay_structures and alignment sets compare structures, and
  get_steric_difference two nodes' steric maps in numbers. They show in the app's Analyses
  view.
- Saved energy profiles (D190, D227): the figures of the app's Profile and table drawer.
  create_energy_profile saves one from pathways built with follow_pathway or
  get_branch_pathway, update_energy_profile changes one (its `paths` replace all it had) and
  duplicate_energy_profile copies one, which is the way to try something on a profile the user
  made. The open drawer shows the change at once; set_view opens a profile for the user.
- The thermochemistry (D159, D227): set_thermochemistry changes the G_qh temperature and
  cutoff and the standard state, and with them every G and G_qh. It is the user's choice of
  method: only when they asked for those values, and say what changed.
- Building or changing a structure (D144): build_structure runs the app's structure editor
  tools as steps and changes nothing; check its answer (messages, warnings, metals,
  close_contacts), then save it with set_coordinates or create_node by its build_id (D148).
  Do not write or copy coordinates yourself.
- Comparing geometries across nodes (D151): measure_nodes measures distances, angles,
  dihedrals and vector angles on many nodes or a group's members at once, with each row's
  geometry level and convergence and a summary per column; use reference_node_id or SMARTS
  when the nodes number their atoms differently, rather than matching atoms yourself.
- "This node", "these", "the selected": call get_selection first.
- Waiting for a job (D285): wait_for_jobs waits up to 30 minutes until a job you started
  (local, cloud or Saga) ends. Never build a timer of your own.
- A record by its name (D282): find_nodes gives the id of a node, free species or group from
  its name or part of it (case, dashes and Greek letters do not matter: "pi" finds π), and
  get_neighbours a record's edges with the node or group at each other end. Use them rather
  than long lists. No answer is longer than about 40,000 characters: a longer one comes back
  shortened with a note saying what was left out, so ask again with a filter.
- The app's page (D226): show_in_app selects a record and brings it into view, open_canvas
  opens a sub-investigation's canvas, open_groups expands or collapses groups, set_view
  changes the cards, the energy view and the Profile and table drawer, and tidy_canvas runs
  the page's Tidy (undo_tidy puts the cards back). save_canvas_image and save_profile_image
  save what the page's Export menus draw, and save_read_only_copy the read-only HTML copy, as
  new files in the investigation's `exports` folder: tell the user the path. All but the
  read-only copy need a browser tab with the app open.
- Import only files at paths the user gave you: import_file, check the plan, then
  commit_import. A whole folder at once (D97, D225): import_folder gives one plan for all its
  outputs, preview_folder_import takes the choices and commit_folder_import imports; show the
  user the rows that need a choice first. list_folder gives the names in a folder the user
  named, and summarize_file and get_file_structure read an output on this computer as Inspect
  does, without importing it.
- Building a mechanism from a folder (D263): survey_folder reads every output in it first
  (steps, levels, energies, imaginary frequencies, which files end on the same geometry or
  restart another, what is imported already); compare_structures says what bonds change
  between two structures (whatever their atom order; a side may be a sum of species) and,
  with a TS, whether it links two minima along its imaginary mode; find_ts_partners starts
  from a TS and finds the minima on each side of its mode among the nodes, with that check
  of the best pair (all_ts "unlinked": every TS missing an edge, a few lines each);
  find_direct_links lists the steps with no TS (a free species joining or leaving, a
  conformation or coordination change) between minima, by the core's RMSD;
  group_structures sorts many into isomers, conformers and duplicates.
  They change nothing; import with
  import_folder after showing the user the plan. A TS that no IRC and no bond check along
  its mode settles (D263c): start_local_follow_mode relaxes both ends of its mode briefly,
  get_follow_mode_ends matches them against the nodes (A184) and gives the verdict, and
  make_node_from_end makes a node only from an end that matches nothing (a converged end
  carries its MACE optimization; an unconverged one is coordinates only). In a playground,
  propose_mechanism writes the edges with a confidence (A184) and evidence each, open for
  the user to review, and places nodes in steps and groups; then call tidy_canvas. Never
  accept your own proposals; list_proposals gives those still open (D264).
- Papers and supporting information (D232): read_pdf reads a PDF on this computer, the user's
  or one a web fetch saved. In a long SI, `find` a compound's label first, then read those
  `pages`; `images` shows up to 4 pages as pictures (structures, schemes, tables) and `region`
  a part of one page larger. A page with no text layer is a picture: look at it rather than
  guessing. Say the file and page of what you take, and whether a structure was read from a
  drawing (your reading) or from printed coordinates. Never copy coordinates printed in an SI:
  find_paper_structures lists the sets with their doubts and create_paper_nodes makes nodes of
  them straight from the file (D343); numbers from a paper stay in notes, never as
  calculations.
  Relative energies a paper reports go into record_reported_energies (D343).
  Check a structure read from a drawing with draw_structure (D233): draw your SMILES, compare
  it with the page, and draw the build again before saving it.
- Crystal structures (D234): find_crystal_structures searches the open Crystallography Open
  Database by a paper's DOI or words (by formula or elements only when the user asks);
  get_crystal_structure reads an entry or a CIF on this computer as its molecules, each with a
  build_id for create_node. Say the COD id or file and that it is an X-ray structure (no
  energy, charge not given, hydrogens perhaps missing). The CSD needs a licence: not offered.
- Files on a server such as Saga (D124): when the user is logged in in the app, list_servers,
  list_server_files, read_server_file, summarize_server_file and get_server_structure read
  the files in the server terminal's current directory and below, without importing them.
  They are the user's files: read them when asked about them, and never import them or act on
  them unless asked. When asked to import them (D225), import_server_files copies them down
  and stages them with the server as their origin: one file for commit_import, several of one
  directory for commit_folder_import. You cannot log in, delete or run anything on the server.
- Writing on a server (D126): write_server_file creates NEW files (inputs, job scripts) in the
  terminal's directory or below (on enrolled Saga only new XYZ files in its geometries
  folder), only after the user turned on "Let Claude add new files on this server" in the
  app's server tab. Never edit in place: write a copy (name_v2.ext, based_on the original),
  show the difference, and leave deleting to the user: give them an rm command naming each
  file to copy themselves; never run it.
- Deleting anything, dissolving a group or a sub-investigation and removing coordinates are
  asked in the app's window; the tool waits for the user's answer. Give a short reason. If they
  refuse, do not ask again.
"""


class AppNotRunning(Exception):
    pass


def check_url(url: str) -> str:
    """Only an app on this computer (NFR-SEC-01)."""
    parts = urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in LOOPBACK:
        raise ValueError(f"{url}: the app must be on this computer (http://127.0.0.1:<port>)")
    return url.rstrip("/")


# D149: an answer longer than this is sent without indentation, which roughly halves a long list.
# A187: still one value per line, so an answer the client keeps in a file can be read in parts.
COMPACT_ABOVE = 20_000


def _json_text(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, indent=1)
    if len(text) > COMPACT_ABOVE:
        text = json.dumps(value, ensure_ascii=False, indent=0, separators=(",", ":"))
    return text


# D282: Claude Code keeps an answer over its size limit in a file, and the Claude panel has no
# tool that reads files, so such an answer is lost with every id in it. No answer is longer
# than this: the longest texts in it are cut first (inputs, coordinates), then the longest
# lists, each with a note saying what was left out.
MAX_ANSWER = 40_000
LONG_TEXT = 1_000  # texts shorter than this are never cut
LEFT_OUT = "left out"  # the key of the note in an object that was cut
INPUT_HEAD = 12  # D282: a Saga or HPC input keeps its first lines and every route line


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _places(value: Any, kind: type) -> list[tuple[Any, Any]]:
    """(container, key) of every value of this type inside, depth first."""
    found: list[tuple[Any, Any]] = []
    items = value.items() if isinstance(value, dict) else enumerate(value)
    for key, item in items:
        if isinstance(item, kind):
            found.append((value, key))
        if isinstance(item, dict | list):
            found += _places(item, kind)
    return found


def _fitted(value: Any) -> tuple[Any, str | None]:
    """The answer made short enough to read whole, and a note saying what was cut (D282)."""
    if len(_json_text(value)) <= MAX_ANSWER:
        return value, None
    value = copy.deepcopy(value)
    cut: list[str] = []
    if isinstance(value, dict | list):
        total = _size(value)
        texts = [
            (container, key)
            for container, key in _places(value, str)
            if len(container[key]) >= LONG_TEXT
        ]
        texts.sort(key=lambda place: -len(place[0][place[1]]))
        for container, key in texts:
            if total <= MAX_ANSWER:
                break
            text = container[key]
            container[key] = f"[{len(text):,} characters left out so the answer fits]"
            total -= _size(text) - _size(container[key])
            cut.append(str(key))
        whole = {"": value}  # so the answer itself, when a list, can be cut too
        # The longest lists, then the longest objects (such as the energy view's values by id),
        # keep their first entries and end in a note, which is not one of their entries: kept
        # here with how many real entries each holds and had, so one down to a single entry is
        # never picked again. (Before, such a list was cut again forever, and the MCP server
        # answered nothing more: Jonas's get_energy_view, 2026-12-02.)
        shortened: dict[int, tuple[Any, int, int]] = {}
        list_cuts: dict[int, str] = {}

        def counts(found: Any) -> tuple[int, int]:
            """(entries it holds now, entries it had in the app's answer)"""
            _, real, had = shortened.get(id(found), (found, len(found), len(found)))
            return real, had

        while total > MAX_ANSWER:
            places = [
                (c, k)
                for c, k in _places(whole, list) + _places(whole, dict)
                if counts(c[k])[0] > 1 and not (c is whole and isinstance(c[k], dict))
            ]  # the answer's own fields stay; what they hold is cut
            if not places:
                break
            container, key = max(places, key=lambda place: _size(place[0][place[1]]))
            before = container[key]
            real, had = counts(before)
            entries = list(before.items() if isinstance(before, dict) else before)[:real]
            # at most half at a time, so the cuts are shared among the longest
            room = max(MAX_ANSWER - (total - _size(before)) - 200, _size(before) // 2)
            kept, used = [], 0
            for entry in entries:
                used += _size(entry) + 1
                if used > room and kept:
                    break
                kept.append(entry)
            if len(kept) == len(entries):
                kept = entries[: len(entries) // 2]
            left = had - len(kept)
            note = f"... {left} more left out so the answer fits"
            shorter: Any = (
                {**dict(kept), LEFT_OUT: note} if isinstance(before, dict) else [*kept, note]
            )
            container[key] = shorter
            shortened[id(shorter)] = (shorter, len(kept), had)
            what = "items" if isinstance(before, list) else "entries"
            list_cuts[id(shorter)] = f"{left} of {had} {what} of {key or 'the answer'}"
            list_cuts.pop(id(before), None)
            total = _size(whole[""])
        cut += list_cuts.values()
        value = whole[""]
        if total > MAX_ANSWER:  # no list or long text left to cut: the end of the text goes
            text = _json_text(value)
            value = text[:MAX_ANSWER] + f"\n... {len(text) - MAX_ANSWER:,} more characters left out"
            cut.append("the end of the answer")
    else:
        text = str(value)
        value = text[:MAX_ANSWER] + f"\n... {len(text) - MAX_ANSWER:,} more characters left out"
        cut.append("the end of the text")
    note = (
        "This answer was too long for you to read whole, so it was shortened (left out: "
        + "; ".join(dict.fromkeys(cut))
        + "). Ask for less: the tool's filters, find_nodes for a record by its name, "
        "get_neighbours for one record's edges."
    )
    return value, note


def short_input(text: str) -> str:
    """D282: a job input as Claude reads it: its first lines, then only the route, Link1 and
    % lines of the rest; the person sees the whole input in the app's review."""
    lines = text.splitlines()
    if len(text) < 4 * LONG_TEXT:
        return text
    kept = lines[:INPUT_HEAD]
    shown = 0
    for line in lines[INPUT_HEAD:]:
        if line.lstrip().startswith(("#", "%", "--Link1--")) and shown < 60:
            kept.append(line)
            shown += 1
    return "\n".join(kept) + (
        f"\n[{len(lines)} lines and {len(text):,} characters in all; the lines above are its "
        "start and the route and Link1 lines of its steps. The person sees the whole input in "
        "the app's review before it is submitted.]"
    )


def _shortened_inputs(spec: ToolSpec, value: Any) -> Any:
    """D282: the HPC tools' answers keep their attempt ids, never a whole input."""
    if not spec.path.startswith("/api/hpc-jobs/") or not isinstance(value, dict):
        return value
    for container, key in _places({"": value}, str):
        if key == "input":
            container[key] = short_input(container[key])
    return value


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail", response.json())
    except (ValueError, AttributeError):
        return response.text or response.reason_phrase
    return detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)


def _text(text: str, error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=error)


def _refused_arguments(spec: ToolSpec, arguments: dict[str, Any]) -> str | None:
    """D329: why a call with a misspelt or unknown argument is refused, or None. The app would
    ignore the argument and answer as if it had done what was asked."""
    unknown = unknown_keys(input_schema(spec), arguments)
    if not unknown:
        return None
    where = unknown[0][0]
    takes = unknown[0][2]
    said = []
    for path, key, known in unknown:
        if path != where:
            continue
        close = difflib.get_close_matches(key, known, n=1)
        hint = f" (did you mean '{close[0]}'?)" if close else ""
        said.append(f"'{path}.{key}'{hint}" if path else f"'{key}'{hint}")
    listed = f"{where or 'It'} takes: {', '.join(takes)}." if takes else "It takes no arguments."
    return f"{spec.name} has no argument {', '.join(said)}, so nothing was done. {listed}"


def _answer(value: Any) -> types.CallToolResult:
    """A JSON answer as text; pictures in its `images` (D232: PNG pages of a PDF, each with a
    `page`) follow as image content, which Claude sees, each after a line naming it."""
    images = value.pop("images", None) if isinstance(value, dict) else None
    value, note = _fitted(value)
    text = value if note and isinstance(value, str) else _json_text(value)
    content: list[types.TextContent | types.ImageContent] = [
        types.TextContent(type="text", text=text)
    ]
    if note:
        content.insert(0, types.TextContent(type="text", text=note))
    for image in images or []:
        what = f"Page {image['page']}" if "page" in image else "Picture"
        if image.get("region"):
            what += f", region {','.join(str(v) for v in image['region'])}"
        content.append(
            types.TextContent(type="text", text=f"{what} ({image['width']}x{image['height']} px):")
        )
        content.append(types.ImageContent(type="image", data=image["png"], mime_type="image/png"))
    return types.CallToolResult(content=content, is_error=False)


class Bridge:
    """Turns tool calls into requests to the running app."""

    def __init__(
        self,
        url: str = DEFAULT_URL,
        http: httpx.AsyncClient | None = None,
        confirm_timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.url = check_url(url)
        self.http = http or httpx.AsyncClient(
            base_url=self.url, timeout=httpx.Timeout(600.0, connect=5.0)
        )
        self.confirm_timeout = confirm_timeout

    async def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = {CLIENT_HEADER: AGENT}
        try:
            return await self.http.request(method, path, headers=headers, **kwargs)
        except httpx.ConnectError as exc:
            raise AppNotRunning from exc

    async def call(self, name: str, arguments: dict[str, Any]) -> types.CallToolResult:
        spec = BY_NAME.get(name)
        if spec is None:
            return _text(f"Unknown tool: {name}", error=True)
        refused = _refused_arguments(spec, arguments)
        if refused:
            return _text(refused, error=True)
        try:
            if spec.kind == "confirm":
                return await self._ask(spec, arguments)
            if name == "prepare_saga_scan_top" and arguments.get("while_running"):
                # D303a: a top from a running scan is the person's to approve, in the app
                return await self._ask(BY_NAME["saga_exception"], running_top(arguments))
            return await self._call(spec, arguments)
        except AppNotRunning:
            return _text(
                f"Chembook3D is not running at {self.url}. Ask the user to start it "
                "(uv run chembook3d) and open the investigation, then try again.",
                error=True,
            )

    async def _call(self, spec: ToolSpec, arguments: dict[str, Any]) -> types.CallToolResult:
        if (
            spec.name == "set_coordinates"
            and not str(arguments.get("xyz") or "").strip()
            and not arguments.get("build_id")
        ):
            return _text(
                "Empty coordinates would remove them: use remove_coordinates, which asks the "
                "user first.",
                error=True,
            )
        args = {**spec.defaults, **arguments}
        path = spec.path
        for name in _path_params(spec.path):
            value = args.pop(name, None)
            if isinstance(value, int) and not isinstance(value, bool):
                value = str(value)  # a frame's number (D224); every other one is an id
            if not isinstance(value, str) or not value:
                return _text(f"'{name}' is required", error=True)
            path = path.replace("{" + name + "}", quote(value, safe=""))
        fields = body_fields(spec)
        body = None
        if fields is not None:
            body = {k: args.pop(k) for k in list(args) if k in fields}
        params = {k: v for k, v in args.items() if v is not None}
        extra: dict[str, Any] = {}
        if spec.name == "wait_for_jobs":  # D285: longer than the usual request
            minutes = params.get("minutes", 30)
            if isinstance(minutes, int | float):
                extra["timeout"] = httpx.Timeout(float(minutes) * 60 + 120, connect=5.0)
        response = await self.request(spec.method, path, params=params or None, json=body, **extra)
        if not response.is_success:
            return _text(f"The app refused ({response.status_code}): {_detail(response)}", True)
        if response.status_code == 204 or not response.content:
            return _text("Done.")
        if "json" in response.headers.get("content-type", ""):
            # in a worker thread: a long answer being cut never holds up the other calls
            value = _shortened_inputs(spec, response.json())
            return await anyio.to_thread.run_sync(_answer, value)
        text, note = _fitted(response.text)
        return _text(text if note is None else f"{note}\n{text}")

    async def _ask(self, spec: ToolSpec, arguments: dict[str, Any]) -> types.CallToolResult:
        """D91: the app shows the request; only the user's Confirm there does it."""
        args = dict(arguments)
        reason = str(args.pop("reason", "") or "")
        response = await self.request(
            "POST",
            "/api/confirmations",
            json={
                "action": spec.name,
                "params": args,
                "reason": reason,
                "timeout": self.confirm_timeout,
            },
        )
        if not response.is_success:
            return _text(f"The app refused ({response.status_code}): {_detail(response)}", True)
        asked = response.json()
        deadline = time.monotonic() + self.confirm_timeout + 30
        found = asked
        while found["status"] in ("pending", "running") and time.monotonic() < deadline:
            response = await self.request(
                "GET", f"/api/confirmations/{asked['id']}", params={"wait": 25}
            )
            if not response.is_success:
                return _text(f"The app lost the request: {_detail(response)}", error=True)
            found = response.json()
        summary = asked["summary"]
        standing = found.get("standing_rule")
        if standing and found["status"] == "failed" and not found.get("crashed"):
            return _text(found["error"], True)  # D306: no dialog, and nothing done
        if found["status"] == "done":
            result = found.get("result")
            text = f"The user confirmed; done: {summary}."
            if found.get("choice"):  # D303d: the way the person picked
                text = f"The user confirmed, choosing '{found['choice']}'; done: {summary}."
            if found.get("unasked") and asked["action"] == "submit_prepared_job":
                text = (  # D272b
                    "Submitted without asking, within the standing budget on Saga (the person "
                    f"can stop it from the panel): {summary}."
                )
            elif found.get("unasked"):  # D223
                text = f"Done without asking, as you made it yourself: {summary}."
            elif standing:  # D306: the person's standing rule approved it, not the dialog
                text = (
                    f"Approved on the person's standing rule {standing['id']} (use "
                    f"{standing['use']} of {standing['uses_allowed']}, '{standing['choice']}'), "
                    f"without the dialog; done: {summary}."
                )
            if result:
                text += "\n" + json.dumps(result, ensure_ascii=False, indent=1)
            return _text(text)
        if found["status"] == "refused":
            return _text(f"The user refused, so nothing was changed: {summary}.")
        how = "The user confirmed"
        if found.get("unasked"):
            how = "Not asked"
        elif standing:
            how = f"Approved on the person's standing rule {standing['id']}, without the dialog"
        if found["status"] == "failed":
            but = "and" if found.get("unasked") else "but"
            what = "it did not finish" if found.get("crashed") else "the app refused"
            return _text(f"{how}, {but} {what}: {found['error']}", True)
        if found["status"] == "running":
            return _text(
                f"{how}, and it is still being done: {summary}. It may still succeed; check "
                "before asking again.",
                error=True,
            )
        return _text(
            f"No answer in the app, so nothing was changed: {summary}. The request is shown in "
            "the Chembook3D tab; ask the user whether it is open.",
            error=True,
        )


def running_top(arguments: dict[str, Any]) -> dict[str, Any]:
    """prepare_saga_scan_top with while_running, as the saga_exception request it is (D303d)."""
    asked = {
        "server_id": arguments.get("server_id"),
        "attempt": arguments.get("scan_attempt"),
        "exception": "scan_top_running",
        # D303d: only a suggestion; the person picks in the dialog
        "choice": arguments.get("choice") or "keep_running",
        "reason": arguments.get("reason", ""),
    }
    for name in ("drops", "bonds"):
        if arguments.get(name):
            asked[name] = arguments[name]
    return asked


def _path_params(path: str) -> list[str]:
    return [part[1:-1] for part in path.split("/") if part.startswith("{")]


def build_server(bridge: Bridge) -> Server:
    tools = [
        types.Tool(
            name=spec.name,
            description=description(spec),
            input_schema=input_schema(spec),
            annotations=types.ToolAnnotations(
                read_only_hint=spec.kind == "read",
                destructive_hint=spec.kind == "confirm",
                open_world_hint=False,
            ),
        )
        for spec in TOOLS
    ]

    async def list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools)

    async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        return await bridge.call(params.name, params.arguments or {})

    return Server(
        "chembook3d",
        version=__version__,
        instructions=INSTRUCTIONS,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


async def serve(url: str, confirm_timeout: float) -> None:
    bridge = Bridge(url, confirm_timeout=confirm_timeout)
    server = build_server(bridge)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="chembook3d mcp",
        description="MCP server (stdio) for Claude Code or Claude Desktop, working in the "
        "investigation open in the running Chembook3D app.",
    )
    parser.add_argument("--url", default=DEFAULT_URL, help=f"the app's address ({DEFAULT_URL})")
    parser.add_argument(
        "--confirm-timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help="seconds a delete waits for the user's answer in the app (default %(default)s)",
    )
    args = parser.parse_args(argv)
    try:
        url = check_url(args.url)
    except ValueError as exc:
        parser.error(str(exc))
    anyio.run(serve, url, args.confirm_timeout)


if __name__ == "__main__":
    main()
